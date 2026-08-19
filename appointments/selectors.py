from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone

from apps.showcase_site.diensten.models import Service

from .models import (
    Appointment,
    OneOffAvailabilityWindow,
    UnavailabilityPeriod,
    WeeklyAvailabilityWindow,
)


Interval = tuple[datetime, datetime]


@dataclass(frozen=True)
class BookableServicesResult:
    services: tuple[Service, ...] = ()
    error: str = ''

    @property
    def is_valid(self):
        return bool(self.services) and not self.error


@dataclass(frozen=True)
class MonthAvailability:
    month: date
    starts_by_date: dict[str, tuple[datetime, ...]]

    @property
    def available_dates(self):
        return tuple(self.starts_by_date)


def get_bookable_services():
    category_order = Case(
        *[
            When(category=value, then=Value(index))
            for index, (value, _label) in enumerate(Service.Category.choices)
        ],
        default=Value(len(Service.Category.choices)),
        output_field=IntegerField(),
    )
    return (
        Service.objects.filter(is_published=True)
        .annotate(_booking_category_order=category_order)
        .order_by('_booking_category_order', 'display_order', 'pk')
        .only(
            'id',
            'name',
            'category',
            'price_small_car',
            'price_family_break',
            'price_suv_caddy',
            'duration_minutes',
            'display_order',
        )
    )


def get_bookable_services_for_ids(ids):
    """Reload unique published services in canonical display order."""

    try:
        normalized_ids = [int(service_id) for service_id in ids]
    except (TypeError, ValueError):
        return BookableServicesResult(error='invalid_services')
    if not normalized_ids or len(normalized_ids) != len(set(normalized_ids)):
        return BookableServicesResult(error='invalid_services')

    services = tuple(get_bookable_services().filter(pk__in=set(normalized_ids)))
    if len(services) != len(normalized_ids):
        return BookableServicesResult(error='invalid_services')
    return BookableServicesResult(services=services)


def localize_wall_time(local_date, wall_time, *, tz=None):
    """Return one valid local instant, omitting ambiguous/nonexistent DST times."""
    tz = tz or ZoneInfo(settings.TIME_ZONE)
    naive = datetime.combine(local_date, wall_time)
    candidates = []
    for fold in (0, 1):
        candidate = naive.replace(tzinfo=tz, fold=fold)
        if candidate.astimezone(UTC).astimezone(tz).replace(tzinfo=None) == naive:
            candidates.append(candidate)
    if not candidates:
        return None
    if candidates[0].utcoffset() != candidates[-1].utcoffset():
        return None
    return candidates[0]


def merge_intervals(intervals):
    merged = []
    for start, end in sorted(intervals, key=lambda interval: interval[0]):
        if start >= end:
            continue
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return [(start, end) for start, end in merged]


def subtract_intervals(available, unavailable):
    remaining = []
    closures = merge_intervals(unavailable)
    for available_start, available_end in merge_intervals(available):
        fragments = [(available_start, available_end)]
        for closure_start, closure_end in closures:
            next_fragments = []
            for fragment_start, fragment_end in fragments:
                if closure_end <= fragment_start or closure_start >= fragment_end:
                    next_fragments.append((fragment_start, fragment_end))
                    continue
                if closure_start > fragment_start:
                    next_fragments.append((fragment_start, closure_start))
                if closure_end < fragment_end:
                    next_fragments.append((closure_end, fragment_end))
            fragments = next_fragments
        remaining.extend(fragments)
    return remaining


def intervals_overlap(start, end, other_start, other_end):
    # All schedule comparisons use half-open intervals, so touching is allowed.
    return start.astimezone(UTC) < other_end.astimezone(UTC) and end.astimezone(
        UTC
    ) > other_start.astimezone(UTC)


def add_elapsed_duration(start, duration):
    return (start.astimezone(UTC) + duration).astimezone(start.tzinfo)


def _local_day_bounds(local_date):
    tz = ZoneInfo(settings.TIME_ZONE)
    start = datetime.combine(local_date, datetime.min.time(), tzinfo=tz)
    end = start + timedelta(days=1)
    return start, end


def get_schedule_intervals(local_date):
    available = []
    weekly = WeeklyAvailabilityWindow.objects.filter(
        weekday=local_date.weekday(),
        is_active=True,
    ).values_list('starts_at', 'ends_at')
    one_off = OneOffAvailabilityWindow.objects.filter(
        date=local_date,
        is_active=True,
    ).values_list('starts_at', 'ends_at')
    for starts_at, ends_at in (*weekly, *one_off):
        start = localize_wall_time(local_date, starts_at)
        end = localize_wall_time(local_date, ends_at)
        if start is not None and end is not None and start < end:
            available.append((start, end))

    day_start, day_end = _local_day_bounds(local_date)
    closures = list(
        UnavailabilityPeriod.objects.filter(
            starts_at__lt=day_end,
            ends_at__gt=day_start,
        ).values_list('starts_at', 'ends_at')
    )
    clipped_closures = [
        (max(start, day_start), min(end, day_end))
        for start, end in closures
        if max(start, day_start) < min(end, day_end)
    ]
    return subtract_intervals(available, clipped_closures)


def get_available_starts(
    local_date,
    duration_minutes,
    *,
    at=None,
    exclude_appointment_id=None,
):
    if duration_minutes <= 0:
        return []
    at = at or timezone.now()
    day_start, day_end = _local_day_bounds(local_date)
    appointments = Appointment.objects.filter(
        status=Appointment.Status.CONFIRMED,
        starts_at__lt=day_end,
        ends_at__gt=day_start,
    )
    if exclude_appointment_id is not None:
        appointments = appointments.exclude(pk=exclude_appointment_id)
    occupied = list(appointments.values_list('starts_at', 'ends_at'))

    duration = timedelta(minutes=duration_minutes)
    increment = timedelta(minutes=settings.SHOWCASE_APPOINTMENT_SLOT_INTERVAL_MINUTES)
    tz = ZoneInfo(settings.TIME_ZONE)
    at_utc = at.astimezone(UTC)
    starts = []
    for window_start, window_end in get_schedule_intervals(local_date):
        candidate_wall_time = timezone.localtime(window_start, tz).replace(tzinfo=None)
        window_end_wall_time = timezone.localtime(window_end, tz).replace(tzinfo=None)
        window_end_utc = window_end.astimezone(UTC)
        while candidate_wall_time < window_end_wall_time:
            candidate = localize_wall_time(
                candidate_wall_time.date(),
                candidate_wall_time.time(),
                tz=tz,
            )
            candidate_wall_time += increment
            if candidate is None:
                continue
            candidate_end = add_elapsed_duration(candidate, duration)
            if candidate_end.astimezone(UTC) > window_end_utc:
                continue
            if candidate.astimezone(UTC) >= at_utc and not any(
                intervals_overlap(candidate, candidate_end, occupied_start, occupied_end)
                for occupied_start, occupied_end in occupied
            ):
                starts.append(candidate)
    return starts


def get_month_availability(year, month, duration_minutes, *, at=None):
    """Return bookable starts per future date for one calendar month."""

    at = at or timezone.now()
    month_start = date(year, month, 1)
    today = timezone.localdate(at)
    first_day = max(month_start, today)
    last_day = date(year, month, monthrange(year, month)[1])
    starts_by_date = {}
    if first_day <= last_day:
        current_date = first_day
        while current_date <= last_day:
            starts = tuple(
                get_available_starts(
                    current_date,
                    duration_minutes,
                    at=at,
                )
            )
            if starts:
                starts_by_date[current_date.isoformat()] = starts
            if current_date == last_day:
                break
            current_date += timedelta(days=1)
    return MonthAvailability(month=month_start, starts_by_date=starts_by_date)


def has_future_availability_schedule(*, at=None):
    """Report whether configured windows could offer a future appointment."""

    at = at or timezone.now()
    return WeeklyAvailabilityWindow.objects.filter(is_active=True).exists() or (
        OneOffAvailabilityWindow.objects.filter(
            is_active=True,
            date__gte=timezone.localdate(at),
        ).exists()
    )


def get_owner_appointment(reference):
    return (
        Appointment.objects.select_related('day')
        .prefetch_related('service_snapshots__service')
        .filter(public_reference=reference)
        .first()
    )
