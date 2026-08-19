import hashlib
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from enum import StrEnum

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.showcase_site.acties.models import Announcement
from apps.showcase_site.acties.selectors import get_active_announcement
from apps.showcase_site.kortingscodes.models import DiscountCode
from apps.showcase_site.kortingscodes.selectors import (
    get_displayable_discount_code,
    get_eligible_discount_code,
)
from apps.showcase_site.kortingscodes.services import calculate_discount_amount

from .booking_rate_limits import consume_final_booking_limit
from .constants import (
    FOLLOW_UP_CONSENT_TEXT,
    MAX_ONE_OFF_COPY_DAYS,
    PHOTO_CONSENT_TEXT,
    OneOffCopyMode,
)
from .models import (
    Appointment,
    AppointmentDay,
    AppointmentService,
    OneOffAvailabilityWindow,
)
from .pricing import (
    PRICE_DISCLAIMER,
    Quote,
    build_quote_snapshot,
    calculate_quote,
    quote_fingerprint,
)
from .selectors import (
    add_elapsed_duration,
    get_available_starts,
    get_bookable_services_for_ids,
)


@dataclass(frozen=True)
class ServiceSelectionResult:
    services: tuple
    duration_minutes: int
    error: str = ''

    @property
    def is_valid(self):
        return not self.error


class BookingOutcome(StrEnum):
    CREATED = 'created'
    DUPLICATE = 'duplicate'
    SLOT_UNAVAILABLE = 'slot_unavailable'
    RATE_LIMITED = 'rate_limited'
    INVALID = 'invalid'


@dataclass(frozen=True)
class BookingResult:
    outcome: BookingOutcome
    appointment: Appointment | None = None
    quote: Quote | None = None
    error: str = ''


@dataclass(frozen=True)
class BookingDraft:
    service_ids: tuple[int, ...]
    vehicle_type: str
    starts_at: datetime
    customer_name: str
    customer_email: str
    customer_phone: str
    customer_address: str
    vehicle_make_model: str = ''
    customer_notes: str = ''
    location_place_id: str = ''
    terms_accepted: bool = False
    route_result: object | None = None
    discount_result: object | None = None
    quote_fingerprint: str | None = None
    discount_code: str = ''
    follow_up_opted_in: bool = False
    photo_consent: bool = False


@dataclass(frozen=True)
class DiscountSelection:
    code: DiscountCode | None = None
    source: str = ''
    announcement_title: str = ''
    error: str = ''

    @property
    def is_valid(self):
        return not self.error


@dataclass(frozen=True)
class DiscountedQuoteResult:
    quote: Quote | None = None
    selection: DiscountSelection = DiscountSelection()
    effective_code: DiscountCode | None = None
    error: str = ''

    @property
    def is_valid(self):
        return self.quote is not None and not self.error


class RescheduleOutcome(StrEnum):
    UPDATED = 'updated'
    UNCHANGED = 'unchanged'
    SLOT_UNAVAILABLE = 'slot_unavailable'
    CANCELLED = 'cancelled'


@dataclass(frozen=True)
class RescheduleResult:
    outcome: RescheduleOutcome
    appointment: Appointment


@dataclass(frozen=True)
class OneOffAvailabilityCopyResult:
    created: int
    replaced: int
    skipped: int


class _AppointmentDayChanged(Exception):
    pass


def copy_one_off_availability(
    source,
    start_date,
    end_date,
    conflict_mode,
    *,
    today=None,
):
    today = today or timezone.localdate()
    try:
        mode = OneOffCopyMode(conflict_mode)
    except ValueError as error:
        raise ValueError('Unsupported one-off availability copy mode.') from error
    if not isinstance(start_date, date) or not isinstance(end_date, date):
        raise ValueError('Copy dates must be date values.')
    range_days = (end_date - start_date).days + 1
    if start_date < today or range_days < 1 or range_days > MAX_ONE_OFF_COPY_DAYS:
        raise ValueError('One-off availability copy range is invalid.')

    target_dates = [
        start_date + timedelta(days=offset)
        for offset in range(range_days)
        if start_date + timedelta(days=offset) != source.date
    ]
    if not target_dates:
        raise ValueError('One-off availability copy needs another target date.')

    with transaction.atomic():
        existing = list(
            OneOffAvailabilityWindow.objects.select_for_update().filter(
                date__in=target_dates
            )
        )
        replaced = 0
        skipped = 0
        if mode is OneOffCopyMode.REPLACE:
            replaced = len(existing)
            OneOffAvailabilityWindow.objects.filter(date__in=target_dates).delete()
            dates_to_create = target_dates
        else:
            exact_dates = {
                window.date
                for window in existing
                if window.starts_at == source.starts_at
                and window.ends_at == source.ends_at
                and window.label == source.label
                and window.is_active == source.is_active
            }
            skipped = len(exact_dates)
            dates_to_create = [
                target_date for target_date in target_dates if target_date not in exact_dates
            ]

        OneOffAvailabilityWindow.objects.bulk_create([
            OneOffAvailabilityWindow(
                date=target_date,
                starts_at=source.starts_at,
                ends_at=source.ends_at,
                label=source.label,
                is_active=source.is_active,
            )
            for target_date in dates_to_create
        ])
    return OneOffAvailabilityCopyResult(
        created=len(dates_to_create),
        replaced=replaced,
        skipped=skipped,
    )


def calculate_combined_duration(service_ids):
    result = get_bookable_services_for_ids(service_ids)
    if not result.is_valid:
        return ServiceSelectionResult((), 0, result.error)
    duration = sum(service.duration_minutes for service in result.services)
    if duration <= 0:
        return ServiceSelectionResult((), 0, 'invalid_services')
    return ServiceSelectionResult(result.services, duration)


def _normalize_entered_discount_code(entered_code):
    if entered_code is None:
        return None
    normalized = str(entered_code).strip().upper()
    if not normalized:
        return None
    if re.fullmatch(r'[A-Z0-9]+', normalized) is None:
        return normalized, 'invalid_discount_code'
    return normalized


def _discount_code_has_capacity(code):
    if not code.max_uses:
        return True
    return Appointment.objects.filter(discount_code=code).count() < code.max_uses


def get_automatic_appointment_discount(on_date=None, entered_code=None, *, at=None):
    """Resolve a manual or current published discount code without applying it."""

    at = at or timezone.now()
    on_date = on_date or timezone.localdate(at)
    normalized = _normalize_entered_discount_code(entered_code)
    if isinstance(normalized, tuple):
        return DiscountSelection(error=normalized[1])
    if normalized:
        code = get_eligible_discount_code(normalized, on_date)
        if code is None or not _discount_code_has_capacity(code):
            return DiscountSelection(error='discount_code_unavailable')
        return DiscountSelection(code=code, source='entered')

    announcement = get_active_announcement(at=at, kind=Announcement.Kind.ACTIE)
    code = get_displayable_discount_code(announcement, on_date) if announcement else None
    if code is None or not _discount_code_has_capacity(code):
        return DiscountSelection()
    return DiscountSelection(
        code=code,
        source='actie',
        announcement_title=announcement.title if announcement else '',
    )


def calculate_discounted_quote(
    services,
    vehicle_type,
    route_result,
    *,
    entered_code=None,
    on_date=None,
    at=None,
    calculated_at=None,
):
    """Calculate the current quote using one authoritative discount selection."""

    base_result = calculate_quote(
        services,
        vehicle_type,
        route_result,
        None,
        calculated_at=calculated_at,
    )
    if not base_result.is_valid:
        return DiscountedQuoteResult(error=base_result.error)
    selection = get_automatic_appointment_discount(on_date, entered_code, at=at)
    if not selection.is_valid:
        return DiscountedQuoteResult(selection=selection, error=selection.error)
    if selection.code is None:
        return DiscountedQuoteResult(quote=base_result.quote, selection=selection)
    amount = calculate_discount_amount(
        selection.code,
        base_result.quote.service_subtotal + base_result.quote.travel_fee,
    )
    quote_result = calculate_quote(
        services,
        vehicle_type,
        route_result,
        {'amount': amount, 'code': selection.code.code},
        calculated_at=calculated_at,
    )
    if not quote_result.is_valid:
        return DiscountedQuoteResult(selection=selection, error=quote_result.error)
    return DiscountedQuoteResult(
        quote=quote_result.quote,
        selection=selection,
        effective_code=selection.code,
    )


def _discount_selection_for_draft(draft, *, at):
    entered_code = (draft.discount_code or '').strip()
    if entered_code:
        return get_automatic_appointment_discount(
            timezone.localdate(at), entered_code, at=at
        ), None
    return get_automatic_appointment_discount(timezone.localdate(at), at=at), None


def _quote_for_draft(draft, services, selection, *, at, lock_code=False):
    base_result = calculate_quote(
        services,
        draft.vehicle_type,
        draft.route_result,
        None,
        calculated_at=at,
    )
    if not base_result.is_valid:
        return DiscountedQuoteResult(error=base_result.error)
    discount_result = None
    effective_code = None
    if selection.error:
        return DiscountedQuoteResult(selection=selection, error=selection.error)
    if selection.code is not None:
        code = selection.code
        if lock_code:
            code = DiscountCode.objects.select_for_update().get(pk=code.pk)
            validated = get_automatic_appointment_discount(
                timezone.localdate(at),
                code.code if selection.source == 'entered' else None,
                at=at,
            )
            if not validated.is_valid or validated.code is None or validated.code.pk != code.pk:
                return DiscountedQuoteResult(
                    selection=DiscountSelection(error='discount_code_unavailable'),
                    error='discount_code_unavailable',
                )
            if not _discount_code_has_capacity(code):
                return DiscountedQuoteResult(
                    selection=DiscountSelection(error='discount_code_unavailable'),
                    error='discount_code_unavailable',
                )
        amount = calculate_discount_amount(
            code,
            base_result.quote.service_subtotal + base_result.quote.travel_fee,
        )
        discount_result = {'amount': amount, 'code': code.code}
        effective_code = code
    quote_result = calculate_quote(
        services,
        draft.vehicle_type,
        draft.route_result,
        discount_result,
        calculated_at=at,
    )
    if not quote_result.is_valid:
        return DiscountedQuoteResult(selection=selection, error=quote_result.error)
    return DiscountedQuoteResult(
        quote=quote_result.quote,
        selection=selection,
        effective_code=effective_code,
    )


def _hash_submission_key(submission_key):
    return hashlib.sha256(submission_key.encode('utf-8')).hexdigest()


def _lock_days(local_dates):
    dates = sorted(set(local_dates))
    for local_date in dates:
        AppointmentDay.objects.get_or_create(date=local_date)
    # Stable date ordering prevents cross-day reschedules from taking day locks differently.
    return {
        day.date: day
        for day in AppointmentDay.objects.select_for_update().filter(date__in=dates).order_by('date')
    }


def _duplicate_result(submission_key_hash):
    appointment = Appointment.objects.filter(submission_key_hash=submission_key_hash).first()
    if appointment is None:
        return None
    return BookingResult(BookingOutcome.DUPLICATE, appointment)


def create_confirmed_appointment(
    draft,
    submission_key,
    *,
    route_result=None,
    discount_result=None,
    at=None,
):
    at = at or timezone.now()
    if not isinstance(submission_key, str) or not submission_key:
        return BookingResult(BookingOutcome.INVALID, error='invalid_submission_key')
    submission_key_hash = _hash_submission_key(submission_key)
    duplicate = _duplicate_result(submission_key_hash)
    if duplicate:
        return duplicate
    if (
        not draft.terms_accepted
        or draft.vehicle_type not in Appointment.VehicleType.values
        or not draft.vehicle_make_model.strip()
        or len(draft.vehicle_make_model) > 50
        or not isinstance(draft.starts_at, datetime)
        or not timezone.is_aware(draft.starts_at)
    ):
        return BookingResult(BookingOutcome.INVALID, error='invalid_draft')

    route_result = draft.route_result if route_result is None else route_result
    draft = replace(
        draft,
        route_result=route_result,
    )

    selection = calculate_combined_duration(draft.service_ids)
    if not selection.is_valid:
        return BookingResult(BookingOutcome.INVALID, error=selection.error)
    discount_selection, _unused = _discount_selection_for_draft(draft, at=at)
    preliminary_quote = _quote_for_draft(
        draft,
        selection.services,
        discount_selection,
        at=at,
    )
    if not preliminary_quote.is_valid:
        return BookingResult(BookingOutcome.INVALID, error=preliminary_quote.error)
    if (
        draft.quote_fingerprint
        and quote_fingerprint(preliminary_quote.quote) != draft.quote_fingerprint
    ):
        return BookingResult(BookingOutcome.INVALID, error='quote_stale')

    local_date = timezone.localtime(draft.starts_at).date()
    try:
        with transaction.atomic():
            days = _lock_days([local_date])
            duplicate = _duplicate_result(submission_key_hash)
            if duplicate:
                return duplicate

            selection = calculate_combined_duration(draft.service_ids)
            if not selection.is_valid:
                return BookingResult(BookingOutcome.INVALID, error=selection.error)
            starts = get_available_starts(
                local_date,
                selection.duration_minutes,
                at=at,
            )
            if draft.starts_at not in starts:
                return BookingResult(BookingOutcome.SLOT_UNAVAILABLE, error='slot_unavailable')

            discount_selection, _unused = _discount_selection_for_draft(draft, at=at)
            quote_result = _quote_for_draft(
                draft,
                selection.services,
                discount_selection,
                at=at,
                lock_code=True,
            )
            if not quote_result.is_valid:
                return BookingResult(BookingOutcome.INVALID, error=quote_result.error)
            quote = quote_result.quote
            if draft.quote_fingerprint and quote_fingerprint(quote) != draft.quote_fingerprint:
                return BookingResult(BookingOutcome.INVALID, error='quote_stale')
            if not consume_final_booking_limit(at=at):
                return BookingResult(BookingOutcome.RATE_LIMITED, error='rate_limited')
            snapshot = build_quote_snapshot(quote, discount_code=quote_result.effective_code)
            follow_up_opted_in = bool(draft.follow_up_opted_in)
            photo_consent = bool(draft.photo_consent)
            photo_consent_snapshot = str(PHOTO_CONSENT_TEXT) if photo_consent else None
            photo_consent_change_log = ''
            if photo_consent:
                photo_consent_change_log = _(
                    '%(date)s — toestemming vastgelegd via online afsprakenformulier. '
                    'Toestemmingstekst: %(snapshot)s'
                ) % {
                    'date': timezone.localtime(at).strftime('%d/%m/%Y %H:%M'),
                    'snapshot': photo_consent_snapshot,
                }

            appointment = Appointment.objects.create(
                day=days[local_date],
                vehicle_type=draft.vehicle_type,
                vehicle_make_model=draft.vehicle_make_model.strip(),
                starts_at=draft.starts_at,
                ends_at=add_elapsed_duration(
                    draft.starts_at,
                    timedelta(minutes=selection.duration_minutes),
                ),
                combined_duration_minutes=selection.duration_minutes,
                **snapshot.appointment_fields,
                price_disclaimer_snapshot=PRICE_DISCLAIMER,
                customer_name=draft.customer_name,
                customer_email=draft.customer_email,
                customer_phone=draft.customer_phone,
                customer_address=draft.customer_address,
                customer_notes=draft.customer_notes,
                terms_accepted_at=at,
                submission_key_hash=submission_key_hash,
                follow_up_opted_in=follow_up_opted_in,
                follow_up_consent_snapshot=str(FOLLOW_UP_CONSENT_TEXT)
                if follow_up_opted_in
                else None,
                follow_up_consented_at=at if follow_up_opted_in else None,
                follow_up_due_at=(draft.starts_at + timedelta(days=42))
                if follow_up_opted_in
                else None,
                photo_consent=photo_consent,
                photo_consent_snapshot=photo_consent_snapshot,
                photo_consented_at=at if photo_consent else None,
                photo_consent_source=Appointment.PhotoConsentSource.BOOKING_FORM
                if photo_consent
                else '',
                photo_consent_change_log=photo_consent_change_log,
            )
            AppointmentService.objects.bulk_create([
                AppointmentService(
                    appointment=appointment,
                    service=service,
                    **next(
                        snapshot_fields
                        for snapshot_fields in snapshot.service_fields
                        if snapshot_fields['service_id'] == service.pk
                    ),
                )
                for service in selection.services
            ])
            return BookingResult(BookingOutcome.CREATED, appointment, quote)
    except IntegrityError:
        duplicate = _duplicate_result(submission_key_hash)
        if duplicate:
            return duplicate
        raise


def withdraw_follow_up(appointment, *, at=None):
    at = at or timezone.now()
    with transaction.atomic():
        locked = Appointment.objects.select_for_update().get(pk=appointment.pk)
        if locked.follow_up_withdrawn_at is not None:
            return locked, False
        locked.follow_up_opted_in = False
        locked.follow_up_withdrawn_at = at
        locked.follow_up_due_at = None
        locked.save(
            update_fields=(
                'follow_up_opted_in',
                'follow_up_withdrawn_at',
                'follow_up_due_at',
                'updated_at',
            )
        )
        return locked, True


def cancel_appointment(appointment, *, at=None):
    at = at or timezone.now()
    for _attempt in range(2):
        try:
            with transaction.atomic():
                current_date = Appointment.objects.values_list('day__date', flat=True).get(
                    pk=appointment.pk
                )
                _lock_days([current_date])
                locked = Appointment.objects.select_for_update().select_related('day').get(
                    pk=appointment.pk
                )
                if locked.day.date != current_date:
                    raise _AppointmentDayChanged
                if locked.status == Appointment.Status.CANCELLED:
                    return locked, False
                locked.status = Appointment.Status.CANCELLED
                locked.cancelled_at = at
                locked.save(update_fields=('status', 'cancelled_at', 'updated_at'))
                return locked, True
        except _AppointmentDayChanged:
            continue
    raise RuntimeError('Appointment day kept changing during cancellation.')


def reschedule_appointment(appointment, new_start, *, at=None):
    at = at or timezone.now()
    if not timezone.is_aware(new_start):
        return RescheduleResult(RescheduleOutcome.SLOT_UNAVAILABLE, appointment)
    new_date = timezone.localtime(new_start).date()
    for _attempt in range(2):
        try:
            with transaction.atomic():
                old_date = Appointment.objects.values_list('day__date', flat=True).get(
                    pk=appointment.pk
                )
                days = _lock_days([old_date, new_date])
                locked = Appointment.objects.select_for_update().select_related('day').get(
                    pk=appointment.pk
                )
                if locked.day.date != old_date:
                    raise _AppointmentDayChanged
                if locked.status != Appointment.Status.CONFIRMED:
                    return RescheduleResult(RescheduleOutcome.CANCELLED, locked)
                if new_start == locked.starts_at:
                    return RescheduleResult(RescheduleOutcome.UNCHANGED, locked)
                starts = get_available_starts(
                    new_date,
                    locked.combined_duration_minutes,
                    at=at,
                    exclude_appointment_id=locked.pk,
                )
                if new_start not in starts:
                    return RescheduleResult(RescheduleOutcome.SLOT_UNAVAILABLE, locked)

                locked.day = days[new_date]
                locked.starts_at = new_start
                locked.ends_at = add_elapsed_duration(
                    new_start,
                    timedelta(minutes=locked.combined_duration_minutes),
                )
                update_fields = ['day', 'starts_at', 'ends_at', 'updated_at']
                if locked.follow_up_opted_in and locked.follow_up_due_at is not None:
                    locked.follow_up_due_at = new_start + timedelta(days=42)
                    update_fields.append('follow_up_due_at')
                locked.save(update_fields=update_fields)
                return RescheduleResult(RescheduleOutcome.UPDATED, locked)
        except _AppointmentDayChanged:
            continue
    raise RuntimeError('Appointment day kept changing during reschedule.')
