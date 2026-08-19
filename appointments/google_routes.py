import json
import socket
from dataclasses import dataclass
from http.client import HTTPException, IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings

from .location import LocationError, LocationProviderError, is_valid_place_id


ROUTES_ENDPOINT = 'https://routes.googleapis.com/directions/v2:computeRoutes'
ROUTES_FIELD_MASK = 'routes.distanceMeters'


@dataclass(frozen=True)
class CalculatedRoute:
    one_way_distance_metres: int
    round_trip_distance_metres: int


def _read_json(response, max_bytes):
    body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE)
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE) from error
    if not isinstance(payload, dict):
        raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE)
    return payload


class GoogleRoutesClient:
    def __init__(self, *, api_key=None, timeout=None, max_response_bytes=None, transport=None):
        self.api_key = settings.SHOWCASE_GOOGLE_MAPS_SERVER_KEY if api_key is None else api_key
        self.timeout = settings.SHOWCASE_GOOGLE_HTTP_TIMEOUT_SECONDS if timeout is None else timeout
        self.max_response_bytes = (
            settings.SHOWCASE_GOOGLE_MAX_RESPONSE_BYTES
            if max_response_bytes is None
            else max_response_bytes
        )
        self.transport = transport or urlopen

    def calculate(self, origin_place_id, destination_place_id):
        if not self.api_key or not is_valid_place_id(origin_place_id):
            raise LocationProviderError(LocationError.NOT_CONFIGURED)
        if not is_valid_place_id(destination_place_id):
            raise LocationProviderError(LocationError.INVALID_SELECTION)
        body = json.dumps(
            {
                'origin': {'placeId': origin_place_id},
                'destination': {'placeId': destination_place_id},
                'travelMode': 'DRIVE',
                'routingPreference': 'TRAFFIC_UNAWARE',
                'computeAlternativeRoutes': False,
                'languageCode': 'nl-BE',
                'regionCode': 'BE',
                'units': 'METRIC',
            },
            separators=(',', ':'),
        ).encode('utf-8')
        request = Request(
            ROUTES_ENDPOINT,
            data=body,
            headers={
                'Accept': 'application/json',
                'Content-Type': 'application/json',
                'X-Goog-Api-Key': self.api_key,
                'X-Goog-FieldMask': ROUTES_FIELD_MASK,
            },
            method='POST',
        )
        try:
            with self.transport(request, timeout=self.timeout) as response:
                payload = _read_json(response, self.max_response_bytes)
        except HTTPError as error:
            code = LocationError.RATE_LIMITED if error.code == 429 else LocationError.PROVIDER_UNAVAILABLE
            raise LocationProviderError(code) from error
        except (TimeoutError, socket.timeout) as error:
            raise LocationProviderError(LocationError.TIMEOUT) from error
        except IncompleteRead as error:
            raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE) from error
        except (URLError, OSError, HTTPException) as error:
            if isinstance(getattr(error, 'reason', None), (TimeoutError, socket.timeout)):
                raise LocationProviderError(LocationError.TIMEOUT) from error
            raise LocationProviderError(LocationError.PROVIDER_UNAVAILABLE) from error

        routes = payload.get('routes')
        if not isinstance(routes, list):
            raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE)
        if not routes:
            raise LocationProviderError(LocationError.NO_ROUTE)
        if len(routes) != 1 or not isinstance(routes[0], dict):
            raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE)
        distance = routes[0].get('distanceMeters')
        if isinstance(distance, bool) or not isinstance(distance, int) or distance < 0:
            raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE)
        return CalculatedRoute(distance, distance * 2)
