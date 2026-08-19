from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import AppointmentSubmissionQuota


def consume_final_booking_limit(*, at=None):
    """Atomically reserve one site-wide final booking submission."""

    at = at or timezone.now()
    window = timedelta(seconds=settings.SHOWCASE_APPOINTMENT_SUBMISSION_WINDOW_SECONDS)
    with transaction.atomic():
        quota, _created = AppointmentSubmissionQuota.objects.get_or_create(
            pk=1,
            defaults={'window_started_at': at, 'request_count': 0},
        )
        quota = AppointmentSubmissionQuota.objects.select_for_update().get(pk=quota.pk)
        if at < quota.window_started_at or at >= quota.window_started_at + window:
            quota.window_started_at = at
            quota.request_count = 0
        if quota.request_count >= settings.SHOWCASE_APPOINTMENT_SUBMISSION_LIMIT:
            return False
        quota.request_count += 1
        quota.save(update_fields=('window_started_at', 'request_count', 'updated_at'))
    return True
