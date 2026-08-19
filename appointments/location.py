from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from re import fullmatch
from typing import Mapping

from django.utils import timezone
from django.utils.crypto import salted_hmac


MAX_ADDRESS_LENGTH = 500
MAX_PLACE_ID_LENGTH = 255
VALID_ROUTE_STATUS = 'valid'


class LocationError(StrEnum):
    INVALID_SELECTION = 'invalid_selection'
    INCOMPLETE_ADDRESS = 'incomplete_address'
    RATE_LIMITED = 'rate_limited'
    NO_ROUTE = 'no_route'
    TIMEOUT = 'timeout'
    PROVIDER_UNAVAILABLE = 'provider_unavailable'
    INVALID_PROVIDER_RESPONSE = 'invalid_provider_response'
    NOT_CONFIGURED = 'not_configured'


class LocationProviderError(Exception):
    def __init__(self, code: LocationError):
        self.code = code
        super().__init__(code.value)


def is_valid_place_id(value):
    return (
        isinstance(value, str)
        and 10 <= len(value) <= MAX_PLACE_ID_LENGTH
        and fullmatch(r'[A-Za-z0-9_-]+', value) is not None
    )


def selection_fingerprint(place_id, normalized_address):
    if not is_valid_place_id(place_id):
        raise ValueError('invalid_place_id')
    if not _valid_address(normalized_address):
        raise ValueError('invalid_normalized_address')
    value = f'{place_id}\0{normalized_address}'
    # Fingerprints are persisted in the booking session, so keep the current
    # digest stable while making the Django 7 algorithm choice explicit.
    return salted_hmac(
        'showcase-site-location-selection',
        value,
        algorithm='sha1',
    ).hexdigest()


def _aware_datetime(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if timezone.is_aware(parsed) else None


def _valid_address(value):
    return (
        isinstance(value, str)
        and bool(value)
        and value == value.strip()
        and len(value) <= MAX_ADDRESS_LENGTH
    )


def _valid_fingerprint(value):
    return isinstance(value, str) and fullmatch(r'[0-9a-f]{40}', value) is not None


@dataclass(frozen=True)
class ResolvedPlace:
    place_id: str
    normalized_address: str
    selection_fingerprint: str
    resolved_at: datetime

    def to_session(self):
        return {
            'place_id': self.place_id,
            'normalized_address': self.normalized_address,
            'selection_fingerprint': self.selection_fingerprint,
            'resolved_at': self.resolved_at.isoformat(),
        }

    @classmethod
    def from_session(cls, value):
        if not isinstance(value, Mapping):
            return None
        place_id = value.get('place_id')
        address = value.get('normalized_address')
        fingerprint = value.get('selection_fingerprint')
        resolved_at = _aware_datetime(value.get('resolved_at'))
        if (
            not is_valid_place_id(place_id)
            or not _valid_address(address)
            or not _valid_fingerprint(fingerprint)
            or resolved_at is None
        ):
            return None
        try:
            expected = selection_fingerprint(place_id, address)
        except ValueError:
            return None
        if fingerprint != expected:
            return None
        return cls(place_id, address, fingerprint, resolved_at)


@dataclass(frozen=True)
class LocationRouteResult:
    normalized_address: str
    selection_fingerprint: str
    one_way_distance_metres: int
    round_trip_distance_metres: int
    calculated_at: datetime

    def to_session(self):
        return {
            'status': VALID_ROUTE_STATUS,
            'normalized_address': self.normalized_address,
            'selection_fingerprint': self.selection_fingerprint,
            'one_way_distance_metres': self.one_way_distance_metres,
            'round_trip_distance_metres': self.round_trip_distance_metres,
            'calculated_at': self.calculated_at.isoformat(),
        }

    @classmethod
    def from_session(cls, value):
        if not isinstance(value, Mapping) or value.get('status') != VALID_ROUTE_STATUS:
            return None
        address = value.get('normalized_address')
        fingerprint = value.get('selection_fingerprint')
        one_way = value.get('one_way_distance_metres')
        round_trip = value.get('round_trip_distance_metres')
        calculated_at = _aware_datetime(value.get('calculated_at'))
        if (
            not _valid_address(address)
            or not _valid_fingerprint(fingerprint)
            or isinstance(one_way, bool)
            or not isinstance(one_way, int)
            or one_way < 0
            or isinstance(round_trip, bool)
            or not isinstance(round_trip, int)
            or round_trip != one_way * 2
            or calculated_at is None
        ):
            return None
        return cls(address, fingerprint, one_way, round_trip, calculated_at)

    def is_fresh(self, *, at, max_age_seconds):
        age = at - self.calculated_at
        return timedelta(0) <= age <= timedelta(seconds=max_age_seconds)


@dataclass(frozen=True)
class LocationResolution:
    route_result: LocationRouteResult | None = None
    error: LocationError | None = None

    @property
    def is_valid(self):
        return self.route_result is not None and self.error is None


def resolve_location_route(
    request,
    place_id,
    *,
    at=None,
    places_client=None,
    routes_client=None,
):
    from django.conf import settings
    from django.db import DatabaseError

    from .drafts import get_booking_state, save_booking_state
    from .google_places import GooglePlacesClient
    from .google_routes import GoogleRoutesClient
    from .location_rate_limits import PLACE_DETAILS, ROUTES, consume_location_limit

    at = at or timezone.now()
    if not is_valid_place_id(place_id):
        return LocationResolution(error=LocationError.INVALID_SELECTION)

    state = get_booking_state(request)
    data = state['data']
    cached_place = ResolvedPlace.from_session(data.get('location'))
    cached_route = LocationRouteResult.from_session(data.get('route'))
    if (
        cached_place is not None
        and cached_place.place_id == place_id
        and cached_route is not None
        and cached_route.selection_fingerprint == cached_place.selection_fingerprint
        and cached_route.normalized_address == cached_place.normalized_address
        and cached_route.is_fresh(
            at=at,
            max_age_seconds=settings.SHOWCASE_GOOGLE_ROUTE_MAX_AGE_SECONDS,
        )
    ):
        return LocationResolution(route_result=cached_route)
    if not settings.SHOWCASE_GOOGLE_MAPS_SERVER_KEY or not is_valid_place_id(
        settings.SHOWCASE_GOOGLE_ROUTES_ORIGIN_PLACE_ID
    ):
        return LocationResolution(error=LocationError.NOT_CONFIGURED)

    data.pop('route', None)
    places_client = places_client or GooglePlacesClient()
    routes_client = routes_client or GoogleRoutesClient()
    cached_place_is_reusable = (
        cached_place is not None
        and cached_place.place_id == place_id
        and cached_route is None
        and timedelta(0) <= at - cached_place.resolved_at
        <= timedelta(seconds=settings.SHOWCASE_GOOGLE_ROUTE_MAX_AGE_SECONDS)
    )
    if cached_place_is_reusable:
        resolved_place = cached_place
    else:
        try:
            if not consume_location_limit(request, PLACE_DETAILS, at=at):
                save_booking_state(request, state)
                return LocationResolution(error=LocationError.RATE_LIMITED)
            resolved_place = places_client.resolve(place_id, at=at)
        except DatabaseError:
            save_booking_state(request, state)
            return LocationResolution(error=LocationError.PROVIDER_UNAVAILABLE)
        except LocationProviderError as error:
            if error.code in {LocationError.INVALID_SELECTION, LocationError.INCOMPLETE_ADDRESS}:
                data.pop('location', None)
                data.pop('location_place_id', None)
            save_booking_state(request, state)
            return LocationResolution(error=error.code)

    data['location'] = resolved_place.to_session()
    data['location_place_id'] = resolved_place.place_id
    save_booking_state(request, state)
    try:
        if not consume_location_limit(request, ROUTES, at=at):
            return LocationResolution(error=LocationError.RATE_LIMITED)
        calculated_route = routes_client.calculate(
            settings.SHOWCASE_GOOGLE_ROUTES_ORIGIN_PLACE_ID,
            resolved_place.place_id,
        )
    except DatabaseError:
        return LocationResolution(error=LocationError.PROVIDER_UNAVAILABLE)
    except LocationProviderError as error:
        return LocationResolution(error=error.code)

    route_result = LocationRouteResult(
        normalized_address=resolved_place.normalized_address,
        selection_fingerprint=resolved_place.selection_fingerprint,
        one_way_distance_metres=calculated_route.one_way_distance_metres,
        round_trip_distance_metres=calculated_route.round_trip_distance_metres,
        calculated_at=at,
    )
    data['route'] = route_result.to_session()
    save_booking_state(request, state)
    return LocationResolution(route_result=route_result)
