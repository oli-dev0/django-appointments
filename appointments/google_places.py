import json
import socket
from http.client import HTTPException, IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.utils import timezone

from .location import (
    LocationError,
    LocationProviderError,
    MAX_ADDRESS_LENGTH,
    ResolvedPlace,
    is_valid_place_id,
    selection_fingerprint,
)


PLACES_ENDPOINT = 'https://places.googleapis.com/v1/places/'
PLACES_FIELD_MASK = 'id,formattedAddress,addressComponents'
LOCALITY_TYPES = {
    'locality',
    'postal_town',
    'sublocality',
    'administrative_area_level_2',
}
REQUIRED_ADDRESS_TYPES = {'street_number', 'route', 'postal_code', 'country'}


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


class GooglePlacesClient:
    def __init__(self, *, api_key=None, timeout=None, max_response_bytes=None, transport=None):
        self.api_key = settings.SHOWCASE_GOOGLE_MAPS_SERVER_KEY if api_key is None else api_key
        self.timeout = settings.SHOWCASE_GOOGLE_HTTP_TIMEOUT_SECONDS if timeout is None else timeout
        self.max_response_bytes = (
            settings.SHOWCASE_GOOGLE_MAX_RESPONSE_BYTES
            if max_response_bytes is None
            else max_response_bytes
        )
        self.transport = transport or urlopen

    def resolve(self, place_id, *, at=None):
        if not self.api_key:
            raise LocationProviderError(LocationError.NOT_CONFIGURED)
        if not is_valid_place_id(place_id):
            raise LocationProviderError(LocationError.INVALID_SELECTION)
        query = urlencode({'languageCode': 'nl', 'regionCode': 'BE'})
        request = Request(
            f'{PLACES_ENDPOINT}{quote(place_id, safe="")}?{query}',
            headers={
                'Accept': 'application/json',
                'X-Goog-Api-Key': self.api_key,
                'X-Goog-FieldMask': PLACES_FIELD_MASK,
            },
            method='GET',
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

        returned_id = payload.get('id')
        address = payload.get('formattedAddress')
        components = payload.get('addressComponents')
        if returned_id != place_id:
            raise LocationProviderError(LocationError.INVALID_SELECTION)
        if not isinstance(address, str):
            raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE)
        address = ' '.join(address.split())
        if not address or len(address) > MAX_ADDRESS_LENGTH or not isinstance(components, list):
            raise LocationProviderError(LocationError.INCOMPLETE_ADDRESS)
        component_types = set()
        for component in components:
            if not isinstance(component, dict) or not isinstance(component.get('types'), list):
                raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE)
            if not all(isinstance(item, str) for item in component['types']):
                raise LocationProviderError(LocationError.INVALID_PROVIDER_RESPONSE)
            component_types.update(component['types'])
        if not REQUIRED_ADDRESS_TYPES.issubset(component_types) or not (
            LOCALITY_TYPES & component_types
        ):
            raise LocationProviderError(LocationError.INCOMPLETE_ADDRESS)
        return ResolvedPlace(
            place_id=place_id,
            normalized_address=address,
            selection_fingerprint=selection_fingerprint(place_id, address),
            resolved_at=at or timezone.now(),
        )
