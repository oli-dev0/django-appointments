from datetime import time, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import staticfiles_storage
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.showcase_site.appointments.drafts import SESSION_KEY, new_booking_state
from apps.showcase_site.appointments.google_routes import CalculatedRoute
from apps.showcase_site.appointments.location import (
    LocationError,
    LocationProviderError,
    LocationRouteResult,
    ResolvedPlace,
    resolve_location_route,
    selection_fingerprint,
)
from apps.showcase_site.appointments.models import Appointment
from apps.showcase_site.diensten.models import Service

from .helpers import (
    GOOGLE_ADDRESS,
    GOOGLE_ORIGIN_PLACE_ID,
    GOOGLE_PLACE_ID,
    add_day_window,
    future_date,
    google_location_provider,
    local_start,
    make_resolved_place,
    make_service,
)


class FakeSession(dict):
    modified = False


@override_settings(
    SHOWCASE_GOOGLE_MAPS_SERVER_KEY='server-test-key',
    SHOWCASE_GOOGLE_ROUTES_ORIGIN_PLACE_ID=GOOGLE_ORIGIN_PLACE_ID,
)
class LocationOrchestrationTests(TestCase):
    def request(self):
        return SimpleNamespace(session=FakeSession({SESSION_KEY: new_booking_state()}))

    def test_success_is_json_safe_and_a_fresh_matching_route_avoids_new_calls(self):
        request = self.request()
        places = Mock(resolve=Mock(return_value=make_resolved_place()))
        routes = Mock(calculate=Mock(return_value=CalculatedRoute(6250, 12500)))
        at = timezone.now()

        first = resolve_location_route(
            request,
            GOOGLE_PLACE_ID,
            at=at,
            places_client=places,
            routes_client=routes,
        )
        second = resolve_location_route(
            request,
            GOOGLE_PLACE_ID,
            at=at + timedelta(seconds=10),
            places_client=places,
            routes_client=routes,
        )

        self.assertTrue(first.is_valid)
        self.assertEqual(second.route_result, first.route_result)
        places.resolve.assert_called_once_with(GOOGLE_PLACE_ID, at=at)
        routes.calculate.assert_called_once_with(GOOGLE_ORIGIN_PLACE_ID, GOOGLE_PLACE_ID)
        data = request.session[SESSION_KEY]['data']
        self.assertEqual(data['location']['place_id'], GOOGLE_PLACE_ID)
        self.assertEqual(data['route']['round_trip_distance_metres'], 12500)
        self.assertNotIn('coordinates', data['location'])

    def test_stale_route_refreshes_and_replaces_changed_address_and_distance(self):
        request = self.request()
        at = timezone.now()
        old_place = make_resolved_place(at=at - timedelta(minutes=20))
        old_route = LocationRouteResult(
            GOOGLE_ADDRESS,
            old_place.selection_fingerprint,
            5000,
            10000,
            at - timedelta(minutes=20),
        )
        request.session[SESSION_KEY]['data'].update({
            'location': old_place.to_session(),
            'route': old_route.to_session(),
        })
        new_address = 'Nieuwe straat 2, 9400 Ninove'
        new_place = ResolvedPlace(
            GOOGLE_PLACE_ID,
            new_address,
            selection_fingerprint(GOOGLE_PLACE_ID, new_address),
            at,
        )

        result = resolve_location_route(
            request,
            GOOGLE_PLACE_ID,
            at=at,
            places_client=Mock(resolve=Mock(return_value=new_place)),
            routes_client=Mock(calculate=Mock(return_value=CalculatedRoute(7000, 14000))),
        )

        self.assertTrue(result.is_valid)
        self.assertEqual(result.route_result.normalized_address, new_address)
        self.assertEqual(result.route_result.one_way_distance_metres, 7000)

    def test_local_limit_and_database_failure_make_no_provider_call(self):
        request = self.request()
        places = Mock()
        with patch(
            'apps.showcase_site.appointments.location_rate_limits.consume_location_limit',
            return_value=False,
        ):
            limited = resolve_location_route(
                request,
                GOOGLE_PLACE_ID,
                places_client=places,
            )
        self.assertEqual(limited.error, LocationError.RATE_LIMITED)
        places.resolve.assert_not_called()

        with patch(
            'apps.showcase_site.appointments.location_rate_limits.consume_location_limit',
            side_effect=DatabaseError,
        ):
            failed = resolve_location_route(
                self.request(),
                GOOGLE_PLACE_ID,
                places_client=places,
            )
        self.assertEqual(failed.error, LocationError.PROVIDER_UNAVAILABLE)
        places.resolve.assert_not_called()

    def test_place_success_and_route_failure_retains_only_the_safe_resolved_place(self):
        request = self.request()
        places = Mock(resolve=Mock(return_value=make_resolved_place()))
        routes = Mock(
            calculate=Mock(
                side_effect=LocationProviderError(LocationError.NO_ROUTE)
            )
        )

        result = resolve_location_route(
            request,
            GOOGLE_PLACE_ID,
            places_client=places,
            routes_client=routes,
        )

        self.assertEqual(result.error, LocationError.NO_ROUTE)
        data = request.session[SESSION_KEY]['data']
        self.assertEqual(data['location']['place_id'], GOOGLE_PLACE_ID)
        self.assertNotIn('route', data)

        retry_places = Mock()
        retry = resolve_location_route(
            request,
            GOOGLE_PLACE_ID,
            places_client=retry_places,
            routes_client=Mock(
                calculate=Mock(return_value=CalculatedRoute(5000, 10000))
            ),
        )
        self.assertTrue(retry.is_valid)
        retry_places.resolve.assert_not_called()


@override_settings(
    SHOWCASE_GOOGLE_MAPS_BROWSER_KEY='browser-public-test-key',
    SHOWCASE_GOOGLE_MAPS_SERVER_KEY='server-private-test-key',
    SHOWCASE_GOOGLE_ROUTES_ORIGIN_PLACE_ID=GOOGLE_ORIGIN_PLACE_ID,
)
class BookingLocationViewTests(TestCase):
    host = 'example.com'

    def setUp(self):
        Service.objects.all().delete()
        self.service = make_service(duration=60)
        self.local_date = future_date()
        add_day_window(self.local_date, time(9), time(17))
        self.start = local_start(self.local_date, 10)

    def post(self, data):
        data = data.copy()
        if data.get('step') == 'services' and data.get('action') == 'continue':
            data.setdefault('vehicle_make_model', 'Volkswagen Golf')
        return self.client.post(
            reverse('showcase_site:booking'),
            data,
            HTTP_HOST=self.host,
        )

    def advance_to_customer(self):
        steps = (
            {
                'step': 'services',
                'action': 'continue',
                'services': [self.service.pk],
                'vehicle_type': Appointment.VehicleType.SMALL_CAR,
            },
            {
                'step': 'vehicle_date',
                'action': 'continue',
                'date': self.local_date.isoformat(),
                'starts_at': self.start.isoformat(),
            },
        )
        for data in steps:
            self.assertEqual(self.post(data).status_code, 302)

    def customer_data(self, **overrides):
        data = {
            'step': 'customer',
            'action': 'continue',
            'customer_name': 'Jan Janssens',
            'customer_email': 'jan@example.com',
            'customer_phone': '0470 00 00 00',
            'google_place_id': GOOGLE_PLACE_ID,
            'google_place_display': GOOGLE_ADDRESS,
            'customer_notes': 'Bel eerst aan.',
        }
        data.update(overrides)
        return data

    def reach_review(self, *, one_way_metres=5000):
        self.advance_to_customer()
        with google_location_provider(one_way_metres=one_way_metres):
            response = self.post(self.customer_data())
        self.assertEqual(response.status_code, 302)
        return self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

    def test_widget_configuration_is_customer_only_and_private_credentials_never_render(self):
        first = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)
        self.assertNotContains(first, 'browser-public-test-key')
        self.assertNotContains(first, 'server-private-test-key')
        self.advance_to_customer()

        customer = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        self.assertContains(customer, 'browser-public-test-key')
        self.assertContains(
            customer,
            staticfiles_storage.url('showcase_site/appointments/js/google-places.js'),
        )
        self.assertContains(customer, 'Ander adres kiezen')
        self.assertNotContains(customer, 'Adres geselecteerd.')
        self.assertContains(customer, 'Huisnummer')
        self.assertContains(customer, 'Adres controleren')
        self.assertContains(customer, 'data-location-prompt', html=False)
        self.assertContains(customer, 'data-location-privacy', html=False)
        self.assertContains(customer, 'booking-field-label', count=5, html=False)
        self.assertContains(customer, 'booking-label-icon--warning', html=False)
        self.assertContains(customer, 'aria-live="polite"', html=False)
        self.assertContains(customer, reverse('showcase_site:privacy'))
        self.assertContains(customer, reverse('showcase_site:contact'))
        self.assertNotContains(customer, 'server-private-test-key')
        self.assertNotContains(customer, GOOGLE_ORIGIN_PLACE_ID)
        script_path = finders.find('showcase_site/appointments/js/google-places.js')
        self.assertIsNotNone(script_path)
        script_source = Path(script_path).read_text(encoding='utf-8')
        self.assertIn("auth_referrer_policy: 'origin'", script_source)
        self.assertIn('callback: callbackName', script_source)
        self.assertNotIn('script.onload = resolve', script_source)
        self.assertIn("script.referrerPolicy = 'strict-origin-when-cross-origin'", script_source)
        self.assertIn('radius: 50000', script_source)
        self.assertNotIn('radius: 200000', script_source)
        self.assertIn(
            "autocomplete.addEventListener('gmp-error', showUnavailable)",
            script_source,
        )
        self.assertIn("componentValue(place, 'street_number')", script_source)
        self.assertIn('AutocompleteSuggestion.fetchAutocompleteSuggestions', script_source)
        self.assertIn('setAddressSearchVisible(false)', script_source)
        self.assertIn('privacy.hidden = !visible', script_source)
        self.assertIn('renderSelectedAddress(streetLine, cityLine)', script_source)
        self.assertIn("includedPrimaryTypes: ['street_address', 'premise', 'subpremise']", script_source)

        with google_location_provider():
            self.assertEqual(self.post(self.customer_data()).status_code, 302)
        review = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)
        self.assertNotContains(review, 'browser-public-test-key')
        self.assertNotContains(review, 'google-places.js')

    def test_arbitrary_text_or_missing_selection_cannot_advance(self):
        self.advance_to_customer()

        response = self.post(self.customer_data(google_place_id=''))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Kies een adres uit de suggesties van Google')
        state = self.client.session[SESSION_KEY]
        self.assertEqual(state['current_step'], 'customer')
        self.assertNotIn('route', state['data'])

    def test_browser_display_is_ignored_and_server_address_drives_the_quote(self):
        self.advance_to_customer()
        browser_text = '<script>browser address</script>'
        with google_location_provider(one_way_metres=6250):
            response = self.post(self.customer_data(google_place_display=browser_text))

        self.assertEqual(response.status_code, 302)
        data = self.client.session[SESSION_KEY]['data']
        self.assertEqual(data['customer_address'], GOOGLE_ADDRESS)
        self.assertNotIn(browser_text, str(data))
        self.assertEqual(data['route']['one_way_distance_metres'], 6250)
        review = self.client.get(response['Location'], HTTP_HOST=self.host)
        self.assertContains(review, GOOGLE_ADDRESS)
        self.assertContains(review, '12,5 km')
        self.assertNotContains(review, browser_text)

    def test_provider_error_preserves_safe_contact_values_without_route_or_appointment(self):
        self.advance_to_customer()
        with patch(
            'apps.showcase_site.appointments.google_places.GooglePlacesClient.resolve',
            side_effect=LocationProviderError(LocationError.TIMEOUT),
        ):
            response = self.post(self.customer_data())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'reageerde niet op tijd')
        self.assertContains(response, 'jan@example.com')
        self.assertContains(response, reverse('showcase_site:contact'))
        data = self.client.session[SESSION_KEY]['data']
        self.assertEqual(data['customer_email'], 'jan@example.com')
        self.assertNotIn('route', data)
        self.assertFalse(Appointment.objects.exists())

    def test_stale_changed_route_returns_to_revised_review_before_integration(self):
        self.reach_review(one_way_metres=5000)
        session = self.client.session
        state = session[SESSION_KEY]
        route = LocationRouteResult.from_session(state['data']['route'])
        stale = LocationRouteResult(
            route.normalized_address,
            route.selection_fingerprint,
            route.one_way_distance_metres,
            route.round_trip_distance_metres,
            timezone.now() - timedelta(minutes=20),
        )
        state['data']['route'] = stale.to_session()
        session[SESSION_KEY] = state
        session.save()
        self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        with (
            patch(
                'apps.showcase_site.appointments.google_places.GooglePlacesClient.resolve',
                return_value=make_resolved_place(),
            ),
            patch(
                'apps.showcase_site.appointments.google_routes.GoogleRoutesClient.calculate',
                return_value=CalculatedRoute(7000, 14000),
            ),
            patch(
                'apps.showcase_site.appointments.views.integrations.prepare_final_submission'
            ) as prepare,
        ):
            response = self.post({
                'step': 'review',
                'action': 'continue',
                'terms_accepted': 'on',
            })

        self.assertEqual(response.status_code, 302)
        prepare.assert_not_called()
        self.assertFalse(Appointment.objects.exists())
        review = self.client.get(response['Location'], HTTP_HOST=self.host)
        self.assertContains(review, 'De route en prijsraming zijn bijgewerkt')
        self.assertContains(review, '14 km')

    def test_privacy_page_discloses_google_search_and_route_processing(self):
        response = self.client.get(reverse('showcase_site:privacy'), HTTP_HOST=self.host)

        self.assertContains(response, 'Adreskeuze en routeberekening met Google')
        self.assertContains(response, 'tekst die u intypt')
        self.assertContains(response, 'geen zoekgeschiedenis')
