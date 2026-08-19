import logging
from dataclasses import dataclass
from datetime import timedelta
from django.conf import settings
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from post_office import mail
from post_office.models import STATUS

from .constants import FOLLOW_UP_CONSENT_TEXT
from .models import Appointment, AppointmentEmail
from .pricing import PRICE_DISCLAIMER, format_euro, format_kilometres


logger = logging.getLogger(__name__)

BOOKING_SUBJECT = _('Nieuwe afspraak')
FOLLOW_UP_SUBJECT = _('Opvolging afspraak')


@dataclass(frozen=True)
class NotificationResult:
    accepted: bool
    retryable: bool = False
    error: str = ''


@dataclass(frozen=True)
class FollowUpDispatchResult:
    sent: int = 0
    skipped: int = 0
    failed: int = 0


def _get_email_record(appointment, kind):
    key = f'appointment:{appointment.pk}:{kind}'
    try:
        with transaction.atomic():
            record, _created = AppointmentEmail.objects.get_or_create(
                appointment=appointment,
                kind=kind,
                defaults={'idempotency_key': key},
            )
    except IntegrityError:
        record = AppointmentEmail.objects.get(idempotency_key=key)
    return record


def _mark_failure(record, category):
    record.status = AppointmentEmail.Status.FAILED
    record.error_category = category
    record.claimed_at = None
    record.failed_at = timezone.now()
    record.save(update_fields=('status', 'error_category', 'claimed_at', 'failed_at'))


def _mark_accepted(record, email, appointment, *, follow_up=False):
    sent_at = record.sent_at or timezone.now()
    status = getattr(email, 'status', AppointmentEmail.Status.SENT)
    record.post_office_email = email
    record.status = (
        AppointmentEmail.Status.SENT
        if status == STATUS.sent
        else AppointmentEmail.Status.QUEUED
    )
    if status == STATUS.sent:
        record.sent_at = sent_at
    record.error_category = ''
    record.claimed_at = None
    record.save(
        update_fields=(
            'post_office_email',
            'status',
            'sent_at',
            'error_category',
            'claimed_at',
        )
    )
    update_fields = ('updated_at',)
    if follow_up:
        appointment.follow_up_sent_at = sent_at
        update_fields = ('follow_up_sent_at', 'updated_at')
    else:
        appointment.booking_notification_sent_at = sent_at
        update_fields = ('booking_notification_sent_at', 'updated_at')
    appointment.save(update_fields=update_fields)


def _prepare_post_office_email(
    record,
    *,
    sender,
    recipient,
    subject,
    body,
    reply_to,
    priority,
):
    """Persist and link one durable email before delivery."""

    with transaction.atomic():
        current = (
            AppointmentEmail.objects.select_for_update()
            .get(pk=record.pk)
        )
        if current.post_office_email_id:
            return current, current.post_office_email
        email = mail.create(
            sender=sender,
            recipients=[recipient],
            subject=subject,
            message=body,
            headers={'Reply-To': reply_to},
            backend='transactional',
            priority=priority,
        )
        current.post_office_email = email
        current.save(update_fields=('post_office_email',))
        return current, email


def _claim_record(record):
    now = timezone.now()
    with transaction.atomic():
        current = (
            AppointmentEmail.objects.select_for_update()
            .get(pk=record.pk)
        )
        if (
            current.post_office_email_id
            and current.post_office_email.status in {STATUS.sent, STATUS.queued}
        ):
            return current, 'reconcile'
        if current.status in {AppointmentEmail.Status.SENT, AppointmentEmail.Status.QUEUED}:
            return current, 'accepted'
        if current.claimed_at and current.claimed_at > now - timedelta(minutes=15):
            return current, 'in_progress'
        current.claimed_at = now
        current.save(update_fields=('claimed_at',))
        return current, 'claimed'


def _send(
    record,
    appointment,
    *,
    subject,
    body,
    follow_up=False,
    claimed=False,
    priority='now',
):
    if not claimed:
        record, claim_status = _claim_record(record)
        if claim_status == 'accepted':
            if record.post_office_email_id:
                _mark_accepted(
                    record,
                    record.post_office_email,
                    appointment,
                    follow_up=follow_up,
                )
            return NotificationResult(accepted=True)
        if claim_status == 'reconcile':
            _mark_accepted(
                record,
                record.post_office_email,
                appointment,
                follow_up=follow_up,
            )
            return NotificationResult(accepted=True)
        if claim_status == 'in_progress':
            return NotificationResult(False, retryable=True, error='in_progress')
    email = None
    try:
        sender = settings.CONTACT_SENDER_EMAIL
        recipient = settings.CONTACT_OWNER_EMAIL_SHOWCASE_SITE
        validate_email(sender)
        validate_email(recipient)
        validate_email(appointment.customer_email)
        record, email = _prepare_post_office_email(
            record,
            sender=sender,
            recipient=recipient,
            subject=subject,
            body=body,
            reply_to=appointment.customer_email,
            priority=priority,
        )
        if email.status in {STATUS.sent, STATUS.queued}:
            delivery_status = email.status
        else:
            delivery_status = email.dispatch()
        if delivery_status == STATUS.failed:
            _mark_failure(record, 'provider_failed')
            return NotificationResult(False, retryable=True, error='provider_failed')
    except Exception:
        if email is not None and email.status == STATUS.sent:
            _mark_accepted(record, email, appointment, follow_up=follow_up)
            return NotificationResult(accepted=True)
        _mark_failure(record, 'delivery_error')
        logger.warning(
            'Appointment notification was not accepted for appointment %s',
            appointment.pk,
        )
        return NotificationResult(False, retryable=True, error='delivery_error')
    _mark_accepted(record, email, appointment, follow_up=follow_up)
    return NotificationResult(accepted=True)


def _local_appointment_lines(appointment, *, include_notes=False):
    local_start = timezone.localtime(appointment.starts_at)
    services = appointment.service_snapshots.order_by('display_order', 'pk')
    lines = [
        f'- {service.service_name}: {format_euro(service.line_total)} '
        f'({service.duration_minutes} min.)'
        for service in services
    ]
    customer_lines = [
        f'{_("Klant")}: {appointment.customer_name}',
        f'{_("E-mailadres")}: {appointment.customer_email}',
        f'{_("Telefoonnummer")}: {appointment.customer_phone}',
        f'{_("Adres")}: {appointment.customer_address}',
    ]
    if include_notes and appointment.customer_notes:
        customer_lines.append(f'{_("Opmerkingen")}: {appointment.customer_notes}')
    discount = format_euro(appointment.discount_amount)
    if appointment.discount_code_snapshot:
        discount = f'{appointment.discount_code_snapshot} — {discount}'
    follow_up = _('Ja') if appointment.follow_up_opted_in else _('Nee')
    terms = _('Ja') if appointment.terms_accepted_at else _('Nee')
    return [
        *customer_lines,
        '',
        f'{_("Diensten")}:',
        *lines,
        f'{_("Voertuig")}: {appointment.get_vehicle_type_display()}',
        f'{_("Merk en model")}: {appointment.vehicle_make_model}',
        f'{_("Duur")}: {appointment.combined_duration_minutes} min.',
        f'{_("Datum")}: {local_start:%d/%m/%Y}',
        f'{_("Tijdstip")}: {local_start:%H:%M}',
        f'{_("Heen-en-terugafstand")}: {format_kilometres(appointment.travel_distance_km)}',
        f'{_("Transportkost")}: {format_euro(appointment.travel_fee)}',
        f'{_("Subtotaal diensten")}: {format_euro(appointment.service_subtotal)}',
        f'{_("Korting")}: {discount}',
        f'{_("Geschat totaal")}: {format_euro(appointment.estimated_total)}',
        f'{_("Prijsdisclaimer")}: {appointment.price_disclaimer_snapshot or PRICE_DISCLAIMER}',
        f'{_("Algemene voorwaarden aanvaard")}: {terms}',
        f'{_("Opvolgcontact gewenst")}: {follow_up}',
    ]


def _booking_body(appointment):
    return '\n'.join(_local_appointment_lines(appointment, include_notes=True) + [
        '',
        f'{_("Toestemmingstekst")}: {appointment.follow_up_consent_snapshot or FOLLOW_UP_CONSENT_TEXT}',
    ])


def _follow_up_body(appointment):
    lines = _local_appointment_lines(appointment)
    return '\n'.join([
        _('Dit is de geplande opvolging voor een klant die hiervoor toestemming gaf.'),
        '',
        *lines,
        f'{_("Opvolgdatum")}: {timezone.localtime(appointment.follow_up_due_at):%d/%m/%Y}',
    ])


def send_booking_notification(appointment):
    record = _get_email_record(appointment, AppointmentEmail.Kind.BOOKING)
    return _send(
        record,
        appointment,
        subject=BOOKING_SUBJECT,
        body=_booking_body(appointment),
        priority='high',
    )


def send_follow_up_notification(appointment):
    record = _get_email_record(appointment, AppointmentEmail.Kind.FOLLOW_UP)
    return _send(
        record,
        appointment,
        subject=FOLLOW_UP_SUBJECT,
        body=_follow_up_body(appointment),
        follow_up=True,
    )


def send_due_follow_up_notifications(now=None):
    now = now or timezone.now()
    candidate_ids = list(
        Appointment.objects.filter(
            status=Appointment.Status.CONFIRMED,
            follow_up_opted_in=True,
            follow_up_withdrawn_at__isnull=True,
            follow_up_due_at__lte=now,
            follow_up_sent_at__isnull=True,
        ).values_list('pk', flat=True)
    )
    result = FollowUpDispatchResult()
    for appointment_id in candidate_ids:
        with transaction.atomic():
            appointment = (
                Appointment.objects.select_for_update()
                .prefetch_related('service_snapshots')
                .filter(pk=appointment_id)
                .first()
            )
            if (
                appointment is None
                or appointment.status != Appointment.Status.CONFIRMED
                or not appointment.follow_up_opted_in
                or appointment.follow_up_withdrawn_at is not None
                or appointment.follow_up_due_at is None
                or appointment.follow_up_due_at > now
                or appointment.follow_up_sent_at is not None
            ):
                result = FollowUpDispatchResult(
                    result.sent, result.skipped + 1, result.failed
                )
                continue
            record = _get_email_record(appointment, AppointmentEmail.Kind.FOLLOW_UP)
            record, claim_status = _claim_record(record)
            if claim_status == 'accepted' or claim_status == 'in_progress':
                result = FollowUpDispatchResult(
                    result.sent, result.skipped + 1, result.failed
                )
                continue
        notification = _send(
            record,
            appointment,
            subject=FOLLOW_UP_SUBJECT,
            body=_follow_up_body(appointment),
            follow_up=True,
            claimed=True,
        )
        if notification.accepted:
            result = FollowUpDispatchResult(result.sent + 1, result.skipped, result.failed)
        else:
            result = FollowUpDispatchResult(result.sent, result.skipped, result.failed + 1)
    return result
