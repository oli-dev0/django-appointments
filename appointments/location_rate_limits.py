from datetime import datetime, timedelta
from typing import Mapping

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import LocationProviderQuota


SESSION_KEY = 'showcase_booking_location_limits'
PLACE_DETAILS = LocationProviderQuota.Operation.PLACE_DETAILS
ROUTES = LocationProviderQuota.Operation.ROUTES


def _limits(operation):
    if operation == PLACE_DETAILS:
        return (
            settings.SHOWCASE_GOOGLE_PLACE_DETAILS_SESSION_LIMIT,
            settings.SHOWCASE_GOOGLE_PLACE_DETAILS_SERVICE_LIMIT,
        )
    if operation == ROUTES:
        return (
            settings.SHOWCASE_GOOGLE_ROUTES_SESSION_LIMIT,
            settings.SHOWCASE_GOOGLE_ROUTES_SERVICE_LIMIT,
        )
    raise ValueError('unsupported_location_operation')


def _parse_window(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if timezone.is_aware(parsed) else None


def _consume_session(request, operation, *, at, limit):
    state = request.session.get(SESSION_KEY)
    if not isinstance(state, Mapping):
        state = {}
    else:
        state = dict(state)
    counter = state.get(operation)
    window_started_at = None
    count = 0
    if isinstance(counter, Mapping):
        window_started_at = _parse_window(counter.get('window_started_at'))
        candidate_count = counter.get('request_count')
        if isinstance(candidate_count, int) and not isinstance(candidate_count, bool):
            count = max(candidate_count, 0)
    window = timedelta(seconds=settings.SHOWCASE_GOOGLE_SESSION_LIMIT_WINDOW_SECONDS)
    if window_started_at is None or at < window_started_at or at >= window_started_at + window:
        window_started_at = at
        count = 0
    if count >= limit:
        return False
    state[operation] = {
        'window_started_at': window_started_at.isoformat(),
        'request_count': count + 1,
    }
    request.session[SESSION_KEY] = state
    request.session.modified = True
    return True


def _consume_service(operation, *, at, limit):
    window = timedelta(seconds=settings.SHOWCASE_GOOGLE_SERVICE_LIMIT_WINDOW_SECONDS)
    with transaction.atomic():
        row, _created = LocationProviderQuota.objects.get_or_create(
            operation=operation,
            defaults={'window_started_at': at, 'request_count': 0},
        )
        row = LocationProviderQuota.objects.select_for_update().get(pk=row.pk)
        if (
            at < row.window_started_at
            or at >= row.window_started_at + window
        ):
            row.window_started_at = at
            row.request_count = 0
        if row.request_count >= limit:
            return False
        row.request_count += 1
        row.save(update_fields=('window_started_at', 'request_count', 'updated_at'))
    return True


def consume_location_limit(request, operation, *, at=None):
    at = at or timezone.now()
    session_limit, service_limit = _limits(operation)
    if not _consume_session(request, operation, at=at, limit=session_limit):
        return False
    return _consume_service(operation, at=at, limit=service_limit)
