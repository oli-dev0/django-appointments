import secrets

from django.core import signing
from django.utils import formats, timezone

from .pricing import format_euro


SESSION_KEY = 'showcase_booking_draft'
CONFIRMATION_SESSION_KEY = 'showcase_booking_confirmation'
PENDING_NOTIFICATION_SESSION_KEY = 'showcase_booking_pending_notification'
NONCE_SALT = 'showcase-site-appointment-submission'
NONCE_MAX_AGE_SECONDS = 60 * 60


def new_booking_state():
    return {
        'current_step': 'services',
        'data': {},
        'submission_nonce': signing.dumps(secrets.token_urlsafe(32), salt=NONCE_SALT),
    }


def rotate_submission_nonce(state):
    state['submission_nonce'] = signing.dumps(secrets.token_urlsafe(32), salt=NONCE_SALT)


def get_booking_state(request):
    state = request.session.get(SESSION_KEY)
    if not isinstance(state, dict) or not isinstance(state.get('data'), dict):
        state = new_booking_state()
        request.session[SESSION_KEY] = state
    return state


def save_booking_state(request, state):
    request.session[SESSION_KEY] = state
    request.session.modified = True


def restart_booking(request):
    request.session.pop(CONFIRMATION_SESSION_KEY, None)
    state = new_booking_state()
    save_booking_state(request, state)
    return state


def clear_booking_draft(request):
    request.session.pop(SESSION_KEY, None)
    request.session.modified = True


def get_submission_key(state):
    signed_nonce = state.get('submission_nonce', '')
    try:
        return signing.loads(
            signed_nonce,
            salt=NONCE_SALT,
            max_age=NONCE_MAX_AGE_SECONDS,
        )
    except signing.BadSignature:
        return None


def invalidate_after_services(data):
    for key in ('date', 'starts_at', 'quote', 'quote_fingerprint'):
        data.pop(key, None)


def invalidate_after_vehicle(data):
    data.pop('quote', None)
    data.pop('quote_fingerprint', None)


def invalidate_after_date(data):
    for key in ('starts_at', 'quote', 'quote_fingerprint', 'discount_result'):
        data.pop(key, None)


def invalidate_after_address(data):
    for key in ('location_place_id', 'location', 'route', 'quote', 'quote_fingerprint'):
        data.pop(key, None)


def invalidate_after_discount(data):
    for key in ('discount_result', 'quote', 'quote_fingerprint'):
        data.pop(key, None)


def confirmation_summary(appointment):
    local_start = timezone.localtime(appointment.starts_at)
    return {
        'date': formats.date_format(local_start, 'l j F Y'),
        'time': local_start.strftime('%H:%M'),
        'estimated_total': format_euro(appointment.estimated_total),
        'vehicle_type': appointment.get_vehicle_type_display(),
        'vehicle_make_model': appointment.vehicle_make_model,
        'services': list(
            appointment.service_snapshots.order_by('display_order', 'pk').values_list(
                'service_name', flat=True
            )
        ),
    }
