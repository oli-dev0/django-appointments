import json
import socket
from datetime import timedelta
from http.client import IncompleteRead
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.showcase_site.appointments.drafts import restart_booking
from apps.showcase_site.appointments.google_places import (
    PLACES_FIELD_MASK,
    GooglePlacesClient,
)
from apps.showcase_site.appointments.google_routes import (
    ROUTES_ENDPOINT,
    ROUTES_FIELD_MASK,
    GoogleRoutesClient,
)
from apps.showcase_site.appointments.location import (
    LocationError,
    LocationProviderError,
    LocationRouteResult,
    ResolvedPlace,
    selection_fingerprint,
)
from apps.showcase_site.appointments.location_rate_limits import (
    PLACE_DETAILS,
    ROUTES,
    SESSION_KEY,
    consume_location_limit,
)
from apps.showcase_site.appointments.models import LocationProviderQuota

from .helpers import GOOGLE_ADDRESS, GOOGLE_ORIGIN_PLACE_ID, GOOGLE_PLACE_ID


class FakeResponse:
    def __init__(self, payload, *, read_error=None):
        self.body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.read_error = read_error

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size=-1):
        if self.read_error is not None:
            raise self.read_error
        return self.body


class FakeSession(dict):
    modified = False


def complete_place_payload(*, address=GOOGLE_ADDRESS):
    types = ('street_number', 'route', 'postal_code', 'country', 'locality')
    return {
        'id': GOOGLE_PLACE_ID,
        'formattedAddress': address,
        'addressComponents': [{'types': [component_type]} for component_type in types],
    }


class LocationValueTests(TestCase):
    def test_fingerprint_and_session_round_trips_are_stable_and_strict(self):
        at = timezone.now()
        fingerprint = selection_fingerprint(GOOGLE_PLACE_ID, GOOGLE_ADDRESS)
        self.assertEqual(fingerprint, selection_fingerprint(GOOGLE_PLACE_ID, GOOGLE_ADDRESS))
        self.assertNotEqual(
            fingerprint,
            selection_fingerprint(GOOGLE_PLACE_ID, f'Ander {GOOGLE_ADDRESS}'),
        )
        place = ResolvedPlace(GOOGLE_PLACE_ID, GOOGLE_ADDRESS, fingerprint, at)
        route = LocationRouteResult(GOOGLE_ADDRESS, fingerprint, 6250, 12500, at)

        self.assertEqual(ResolvedPlace.from_session(place.to_session()), place)
        self.assertEqual(LocationRouteResult.from_session(route.to_session()), route)
        self.assertIsNone(ResolvedPlace.from_session({**place.to_session(), 'place_id': True}))
        self.assertIsNone(
            ResolvedPlace.from_session({**place.to_session(), 'selection_fingerprint': '0' * 40})
        )
        self.assertIsNone(
            LocationRouteResult.from_session({**route.to_session(), 'one_way_distance_metres': True})
        )
        self.assertIsNone(
            LocationRouteResult.from_session({**route.to_session(), 'round_trip_distance_metres': 1})
        )
        self.assertIsNone(
            LocationRouteResult.from_session({**route.to_session(), 'calculated_at': '2026-01-01'})
        )

    def test_route_freshness_rejects_expired_and_future_values(self):
        at = timezone.now()
        route = LocationRouteResult(
            GOOGLE_ADDRESS,
            selection_fingerprint(GOOGLE_PLACE_ID, GOOGLE_ADDRESS),
            0,
            0,
            at,
        )

        self.assertTrue(route.is_fresh(at=at + timedelta(seconds=900), max_age_seconds=900))
        self.assertFalse(route.is_fresh(at=at + timedelta(seconds=901), max_age_seconds=900))
        self.assertFalse(route.is_fresh(at=at - timedelta(seconds=1), max_age_seconds=900))


class GooglePlacesClientTests(TestCase):
    def test_request_is_fixed_bounded_and_returns_a_complete_normalized_address(self):
        captured = {}

        def transport(request, *, timeout):
            captured.update(request=request, timeout=timeout)
            return FakeResponse(complete_place_payload(address=f'  {GOOGLE_ADDRESS}  '))

        result = GooglePlacesClient(
            api_key='server-key',
            timeout=3,
            max_response_bytes=4096,
            transport=transport,
        ).resolve(GOOGLE_PLACE_ID)

        request = captured['request']
        self.assertEqual(request.get_method(), 'GET')
        self.assertIn(f'/v1/places/{GOOGLE_PLACE_ID}?', request.full_url)
        self.assertIn('languageCode=nl', request.full_url)
        self.assertIn('regionCode=BE', request.full_url)
        self.assertEqual(request.get_header('X-goog-api-key'), 'server-key')
        self.assertEqual(request.get_header('X-goog-fieldmask'), PLACES_FIELD_MASK)
        self.assertEqual(captured['timeout'], 3)
        self.assertEqual(result.normalized_address, GOOGLE_ADDRESS)

    def test_response_validation_rejects_mismatch_incomplete_and_malformed_payloads(self):
        cases = (
            ({**complete_place_payload(), 'id': 'ChIJDifferentPlace12345'}, LocationError.INVALID_SELECTION),
            ({**complete_place_payload(), 'addressComponents': []}, LocationError.INCOMPLETE_ADDRESS),
            ({**complete_place_payload(), 'formattedAddress': ''}, LocationError.INCOMPLETE_ADDRESS),
            (b'{broken', LocationError.INVALID_PROVIDER_RESPONSE),
            (b'x' * 20, LocationError.INVALID_PROVIDER_RESPONSE),
        )
        for payload, expected in cases:
            with self.subTest(expected=expected):
                client = GooglePlacesClient(
                    api_key='server-key',
                    max_response_bytes=10 if payload == b'x' * 20 else 4096,
                    transport=lambda *_args, **_kwargs: FakeResponse(payload),
                )
                with self.assertRaises(LocationProviderError) as raised:
                    client.resolve(GOOGLE_PLACE_ID)
                self.assertEqual(raised.exception.code, expected)

    def test_transport_failures_map_to_stable_safe_errors(self):
        cases = (
            (HTTPError('url', 429, 'limited', {}, None), LocationError.RATE_LIMITED),
            (HTTPError('url', 503, 'down', {}, None), LocationError.PROVIDER_UNAVAILABLE),
            (socket.timeout(), LocationError.TIMEOUT),
            (URLError('dns'), LocationError.PROVIDER_UNAVAILABLE),
        )
        for failure, expected in cases:
            with self.subTest(expected=expected):
                def transport(*_args, **_kwargs):
                    raise failure

                with self.assertRaises(LocationProviderError) as raised:
                    GooglePlacesClient(api_key='server-key', transport=transport).resolve(
                        GOOGLE_PLACE_ID
                    )
                self.assertEqual(raised.exception.code, expected)

    def test_truncated_response_maps_to_invalid_provider_response(self):
        client = GooglePlacesClient(
            api_key='server-key',
            transport=lambda *_args, **_kwargs: FakeResponse(
                b'',
                read_error=IncompleteRead(b'{', 10),
            ),
        )

        with self.assertRaises(LocationProviderError) as raised:
            client.resolve(GOOGLE_PLACE_ID)

        self.assertEqual(raised.exception.code, LocationError.INVALID_PROVIDER_RESPONSE)


class GoogleRoutesClientTests(TestCase):
    def test_request_uses_place_waypoints_and_distance_only_response(self):
        captured = {}

        def transport(request, *, timeout):
            captured.update(request=request, timeout=timeout)
            return FakeResponse({'routes': [{'distanceMeters': 6250}]})

        result = GoogleRoutesClient(
            api_key='server-key',
            timeout=4,
            transport=transport,
        ).calculate(GOOGLE_ORIGIN_PLACE_ID, GOOGLE_PLACE_ID)

        request = captured['request']
        body = json.loads(request.data)
        self.assertEqual(request.full_url, ROUTES_ENDPOINT)
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.get_header('X-goog-api-key'), 'server-key')
        self.assertEqual(request.get_header('X-goog-fieldmask'), ROUTES_FIELD_MASK)
        self.assertEqual(body['origin'], {'placeId': GOOGLE_ORIGIN_PLACE_ID})
        self.assertEqual(body['destination'], {'placeId': GOOGLE_PLACE_ID})
        self.assertEqual(body['travelMode'], 'DRIVE')
        self.assertEqual(body['routingPreference'], 'TRAFFIC_UNAWARE')
        self.assertIs(body['computeAlternativeRoutes'], False)
        self.assertEqual(body['units'], 'METRIC')
        self.assertEqual(captured['timeout'], 4)
        self.assertEqual(result.one_way_distance_metres, 6250)
        self.assertEqual(result.round_trip_distance_metres, 12500)

    def test_zero_is_valid_and_invalid_route_shapes_fail_closed(self):
        zero = GoogleRoutesClient(
            api_key='server-key',
            transport=lambda *_args, **_kwargs: FakeResponse(
                {'routes': [{'distanceMeters': 0}]}
            ),
        ).calculate(GOOGLE_ORIGIN_PLACE_ID, GOOGLE_PLACE_ID)
        self.assertEqual(zero.round_trip_distance_metres, 0)

        cases = (
            ({'routes': []}, LocationError.NO_ROUTE),
            ({'routes': [{}, {}]}, LocationError.INVALID_PROVIDER_RESPONSE),
            ({'routes': [{'distanceMeters': -1}]}, LocationError.INVALID_PROVIDER_RESPONSE),
            ({'routes': [{'distanceMeters': '1'}]}, LocationError.INVALID_PROVIDER_RESPONSE),
            (b'not-json', LocationError.INVALID_PROVIDER_RESPONSE),
        )
        for payload, expected in cases:
            with self.subTest(expected=expected):
                client = GoogleRoutesClient(
                    api_key='server-key',
                    transport=lambda *_args, **_kwargs: FakeResponse(payload),
                )
                with self.assertRaises(LocationProviderError) as raised:
                    client.calculate(GOOGLE_ORIGIN_PLACE_ID, GOOGLE_PLACE_ID)
                self.assertEqual(raised.exception.code, expected)

        oversized = GoogleRoutesClient(
            api_key='server-key',
            max_response_bytes=10,
            transport=lambda *_args, **_kwargs: FakeResponse(b'x' * 20),
        )
        with self.assertRaises(LocationProviderError) as raised:
            oversized.calculate(GOOGLE_ORIGIN_PLACE_ID, GOOGLE_PLACE_ID)
        self.assertEqual(raised.exception.code, LocationError.INVALID_PROVIDER_RESPONSE)

    def test_transport_failures_map_to_stable_safe_errors(self):
        cases = (
            (HTTPError('url', 429, 'limited', {}, None), LocationError.RATE_LIMITED),
            (HTTPError('url', 500, 'down', {}, None), LocationError.PROVIDER_UNAVAILABLE),
            (socket.timeout(), LocationError.TIMEOUT),
            (URLError('dns'), LocationError.PROVIDER_UNAVAILABLE),
        )
        for failure, expected in cases:
            with self.subTest(expected=expected):
                def transport(*_args, **_kwargs):
                    raise failure

                client = GoogleRoutesClient(api_key='server-key', transport=transport)
                with self.assertRaises(LocationProviderError) as raised:
                    client.calculate(GOOGLE_ORIGIN_PLACE_ID, GOOGLE_PLACE_ID)
                self.assertEqual(raised.exception.code, expected)

    def test_truncated_response_maps_to_invalid_provider_response(self):
        client = GoogleRoutesClient(
            api_key='server-key',
            transport=lambda *_args, **_kwargs: FakeResponse(
                b'',
                read_error=IncompleteRead(b'{', 10),
            ),
        )

        with self.assertRaises(LocationProviderError) as raised:
            client.calculate(GOOGLE_ORIGIN_PLACE_ID, GOOGLE_PLACE_ID)

        self.assertEqual(raised.exception.code, LocationError.INVALID_PROVIDER_RESPONSE)


@override_settings(
    SHOWCASE_GOOGLE_PLACE_DETAILS_SESSION_LIMIT=2,
    SHOWCASE_GOOGLE_ROUTES_SESSION_LIMIT=1,
    SHOWCASE_GOOGLE_PLACE_DETAILS_SERVICE_LIMIT=2,
    SHOWCASE_GOOGLE_ROUTES_SERVICE_LIMIT=1,
    SHOWCASE_GOOGLE_SESSION_LIMIT_WINDOW_SECONDS=60,
    SHOWCASE_GOOGLE_SERVICE_LIMIT_WINDOW_SECONDS=60,
)
class LocationRateLimitTests(TestCase):
    def request(self):
        return SimpleNamespace(session=FakeSession())

    def test_operation_counters_are_independent_and_rotate(self):
        request = self.request()
        at = timezone.now()

        self.assertTrue(consume_location_limit(request, PLACE_DETAILS, at=at))
        self.assertTrue(consume_location_limit(request, PLACE_DETAILS, at=at))
        self.assertFalse(consume_location_limit(request, PLACE_DETAILS, at=at))
        self.assertTrue(consume_location_limit(request, ROUTES, at=at))
        self.assertFalse(consume_location_limit(request, ROUTES, at=at))
        self.assertTrue(
            consume_location_limit(request, PLACE_DETAILS, at=at + timedelta(seconds=61))
        )

    def test_restart_does_not_reset_session_limits(self):
        request = self.request()
        at = timezone.now()
        self.assertTrue(consume_location_limit(request, ROUTES, at=at))

        restart_booking(request)

        self.assertIn(SESSION_KEY, request.session)
        self.assertFalse(consume_location_limit(request, ROUTES, at=at))

    def test_service_limit_is_shared_and_database_failure_is_not_treated_as_success(self):
        at = timezone.now()
        self.assertTrue(consume_location_limit(self.request(), ROUTES, at=at))
        self.assertFalse(consume_location_limit(self.request(), ROUTES, at=at))
        row = LocationProviderQuota.objects.get(operation=ROUTES)
        self.assertEqual(row.request_count, 1)

        with (
            self.assertRaises(DatabaseError),
            self.settings(SHOWCASE_GOOGLE_PLACE_DETAILS_SERVICE_LIMIT=3),
            patch.object(
                LocationProviderQuota.objects,
                'get_or_create',
                side_effect=DatabaseError,
            ),
        ):
            consume_location_limit(self.request(), PLACE_DETAILS, at=at)
