from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import DatabaseError
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from post_office import mail as post_office_mail
from post_office.models import STATUS, Email

from apps.showcase_site.acties.models import Announcement
from apps.showcase_site.appointments.constants import PHOTO_CONSENT_TEXT
from apps.showcase_site.appointments.forms import BookingReviewForm
from apps.showcase_site.appointments.models import (
    Appointment,
    AppointmentEmail,
    AppointmentSubmissionQuota,
)
from apps.showcase_site.appointments.notifications import (
    send_booking_notification,
    send_due_follow_up_notifications,
)
from apps.showcase_site.appointments.services import (
    BookingDraft,
    BookingOutcome,
    calculate_discounted_quote,
    create_confirmed_appointment,
    get_automatic_appointment_discount,
    withdraw_follow_up,
)
from apps.showcase_site.kortingscodes.models import DiscountCode

from .helpers import add_day_window, future_date, local_start, make_service


class _InlineResult:
    def __init__(self, function, args):
        self._value = function(*args)

    def get(self, timeout=None):
        return self._value


class _InlinePool:
    """Run Post Office worker calls inline so test DB connections stay owned."""

    def __init__(self, processes):
        self.processes = processes

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def apply_async(self, function, args=()):
        return _InlineResult(function, args)


def make_code(code, *, discount_type='fixed', value='5.00', max_uses=0):
    today = timezone.localdate()
    return DiscountCode.objects.create(
        code=code,
        discount_type=discount_type,
        discount_value=value,
        max_uses=max_uses,
        is_active=True,
        starts_on=today,
        ends_on=today + timedelta(days=14),
    )


class AppointmentDiscountTests(TestCase):
    def setUp(self):
        self.service = make_service()
        self.local_date = future_date()
        add_day_window(self.local_date)
        self.start = local_start(self.local_date, 10)
        self.at = timezone.now()

    def draft(self, **overrides):
        values = {
            'service_ids': (self.service.pk,),
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
            'vehicle_make_model': 'Volkswagen Golf',
            'starts_at': self.start,
            'customer_name': 'Jan Janssens',
            'customer_email': 'jan@example.com',
            'customer_phone': '+32 470 00 00 00',
            'customer_address': 'Voorbeeldstraat 1, Ninove',
            'route_result': {'one_way_distance_metres': 5000},
            'terms_accepted': True,
        }
        values.update(overrides)
        return BookingDraft(**values)

    def test_automatic_actie_and_manual_replacement_are_authoritative(self):
        actie_code = make_code('ACTIE', value='10.00')
        manual_code = make_code('MANUAL', discount_type='percentage', value='20')
        now = timezone.now()
        Announcement.objects.create(
            kind=Announcement.Kind.ACTIE,
            title='Zomeractie',
            subtext='Korting',
            is_published=True,
            starts_at=now - timedelta(hours=1),
            ends_at=now + timedelta(hours=1),
            discount_code=actie_code,
        )

        automatic = get_automatic_appointment_discount(at=now)
        self.assertEqual(automatic.code, actie_code)
        self.assertEqual(automatic.source, 'actie')
        automatic_quote = calculate_discounted_quote(
            (self.service,),
            Appointment.VehicleType.SMALL_CAR,
            {'one_way_distance_metres': 5000},
            at=now,
        )
        self.assertEqual(automatic_quote.quote.discount_amount, Decimal('10.00'))

        replacement = calculate_discounted_quote(
            (self.service,),
            Appointment.VehicleType.SMALL_CAR,
            {'one_way_distance_metres': 5000},
            entered_code=' manual ',
            at=now,
        )
        self.assertEqual(replacement.quote.discount_amount, Decimal('10.00'))
        self.assertEqual(replacement.quote.discount_code, manual_code.code)

    def test_info_announcement_never_supplies_an_automatic_discount(self):
        code = make_code('INFOONLY')
        now = timezone.now()
        Announcement.objects.create(
            kind=Announcement.Kind.INFO,
            title='Informatie',
            subtext='Geen actie',
            is_published=True,
            starts_at=now - timedelta(hours=1),
            ends_at=now + timedelta(hours=1),
            discount_code=code,
        )

        result = get_automatic_appointment_discount(at=now)

        self.assertIsNone(result.code)
        self.assertTrue(result.is_valid)

    def test_invalid_manual_code_is_editable_and_not_replaced_by_automatic_code(self):
        make_code('ACTIE')
        now = timezone.now()
        result = get_automatic_appointment_discount(at=now, entered_code='BAD CODE')
        self.assertEqual(result.error, 'invalid_discount_code')
        quote = calculate_discounted_quote(
            (self.service,),
            Appointment.VehicleType.SMALL_CAR,
            {'one_way_distance_metres': 5000},
            entered_code='BAD CODE',
            at=now,
        )
        self.assertFalse(quote.is_valid)

    def test_booking_persists_discount_and_follow_up_snapshots(self):
        code = make_code('SAVE5')
        result = create_confirmed_appointment(
            self.draft(
                discount_code='SAVE5',
                follow_up_opted_in=True,
                photo_consent=True,
            ),
            'snapshot-key',
            at=self.at,
        )

        self.assertEqual(result.outcome, BookingOutcome.CREATED)
        appointment = result.appointment
        self.assertEqual(appointment.discount_code, code)
        self.assertEqual(appointment.discount_code_snapshot, 'SAVE5')
        self.assertEqual(appointment.discount_type_snapshot, 'fixed')
        self.assertEqual(appointment.discount_value_snapshot, Decimal('5.00'))
        self.assertEqual(appointment.follow_up_due_at, self.start + timedelta(days=42))
        self.assertTrue(appointment.follow_up_consent_snapshot)
        self.assertTrue(appointment.photo_consent)
        self.assertEqual(appointment.photo_consent_snapshot, str(PHOTO_CONSENT_TEXT))
        self.assertEqual(appointment.photo_consented_at, self.at)
        self.assertEqual(
            appointment.photo_consent_source,
            Appointment.PhotoConsentSource.BOOKING_FORM,
        )
        self.assertIsNone(appointment.photo_consent_withdrawn_at)
        self.assertIn(
            'toestemming vastgelegd via online afsprakenformulier',
            appointment.photo_consent_change_log,
        )
        self.assertIn(
            str(PHOTO_CONSENT_TEXT),
            appointment.photo_consent_change_log,
        )
        self.assertTrue(appointment.price_disclaimer_snapshot)

    def test_booking_defaults_photo_consent_to_false(self):
        appointment = create_confirmed_appointment(
            self.draft(),
            'photo-consent-default',
            at=self.at,
        ).appointment

        self.assertFalse(appointment.photo_consent)
        self.assertIsNone(appointment.photo_consent_snapshot)
        self.assertIsNone(appointment.photo_consented_at)
        self.assertEqual(appointment.photo_consent_source, '')
        self.assertIsNone(appointment.photo_consent_withdrawn_at)
        self.assertEqual(appointment.photo_consent_change_log, '')

    def test_limited_code_is_redeemed_once_and_failed_creation_does_not_consume_it(self):
        code = make_code('ONCE', max_uses=1)
        first = create_confirmed_appointment(
            self.draft(discount_code=code.code), 'once-1', at=self.at
        )
        second = create_confirmed_appointment(
            self.draft(discount_code=code.code, starts_at=local_start(self.local_date, 12)),
            'once-2',
            at=self.at,
        )
        self.assertEqual(first.outcome, BookingOutcome.CREATED)
        self.assertEqual(second.error, 'discount_code_unavailable')
        self.assertEqual(Appointment.objects.filter(discount_code=code).count(), 1)
        self.assertEqual(AppointmentSubmissionQuota.objects.get(pk=1).request_count, 1)

        code.max_uses = 2
        code.save(update_fields=('max_uses', 'updated_at'))
        with patch(
            'apps.showcase_site.appointments.models.AppointmentService.objects.bulk_create',
            side_effect=RuntimeError,
        ):
            with self.assertRaises(RuntimeError):
                create_confirmed_appointment(
                    self.draft(
                        discount_code=code.code,
                        starts_at=local_start(self.local_date, 12),
                    ),
                    'once-3',
                    at=self.at,
                )
        self.assertEqual(Appointment.objects.filter(discount_code=code).count(), 1)
        self.assertEqual(AppointmentSubmissionQuota.objects.get(pk=1).request_count, 1)

    @override_settings(
        SHOWCASE_APPOINTMENT_SUBMISSION_LIMIT=1,
        SHOWCASE_APPOINTMENT_SUBMISSION_WINDOW_SECONDS=60,
    )
    def test_final_booking_limit_is_global_atomic_and_rotates(self):
        first = create_confirmed_appointment(self.draft(), 'limit-1', at=self.at)
        limited = create_confirmed_appointment(
            self.draft(starts_at=local_start(self.local_date, 12)),
            'limit-2',
            at=self.at,
        )

        self.assertEqual(first.outcome, BookingOutcome.CREATED)
        self.assertEqual(limited.outcome, BookingOutcome.RATE_LIMITED)
        self.assertEqual(Appointment.objects.count(), 1)
        self.assertEqual(AppointmentSubmissionQuota.objects.get(pk=1).request_count, 1)

        rotated = create_confirmed_appointment(
            self.draft(starts_at=local_start(self.local_date, 12)),
            'limit-3',
            at=self.at + timedelta(seconds=61),
        )

        self.assertEqual(rotated.outcome, BookingOutcome.CREATED)
        self.assertEqual(Appointment.objects.count(), 2)
        self.assertEqual(AppointmentSubmissionQuota.objects.get(pk=1).request_count, 1)

    def test_withdrawal_is_idempotent_and_clears_due_state(self):
        appointment = create_confirmed_appointment(
            self.draft(follow_up_opted_in=True), 'withdraw-1', at=self.at
        ).appointment
        withdrawn, changed = withdraw_follow_up(appointment, at=self.at)
        repeated, changed_again = withdraw_follow_up(appointment, at=self.at)

        self.assertTrue(changed)
        self.assertFalse(changed_again)
        self.assertFalse(withdrawn.follow_up_opted_in)
        self.assertIsNone(withdrawn.follow_up_due_at)
        self.assertEqual(repeated.follow_up_withdrawn_at, self.at)


class BookingFormConsentTests(SimpleTestCase):
    def test_follow_up_is_unchecked_by_default(self):
        form = BookingReviewForm({'terms_accepted': 'on'})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.cleaned_data['follow_up_opted_in'])
        self.assertFalse(form.cleaned_data['photo_consent'])


class AppointmentNotificationTests(TransactionTestCase):
    def setUp(self):
        self.thread_pool_patch = patch.object(post_office_mail, 'ThreadPool', _InlinePool)
        self.thread_pool_patch.start()
        self.addCleanup(self.thread_pool_patch.stop)
        self.service = make_service()
        local_date = future_date()
        add_day_window(local_date)
        self.start = local_start(local_date, 10)
        self.appointment = create_confirmed_appointment(
            BookingDraft(
                service_ids=(self.service.pk,),
                vehicle_type=Appointment.VehicleType.SMALL_CAR,
                vehicle_make_model='Volkswagen Golf',
                starts_at=self.start,
                customer_name='Jan Janssens',
                customer_email='jan@example.com',
                customer_phone='0470',
                customer_address='Voorbeeldstraat 1, Ninove',
                customer_notes='Bel eerst aan.',
                route_result={'one_way_distance_metres': 5000},
                terms_accepted=True,
                follow_up_opted_in=True,
            ),
            'notification-1',
            at=timezone.now(),
        ).appointment

    @override_settings(
        CONTACT_OWNER_EMAIL_SHOWCASE_SITE='owner@example.com',
        CONTACT_SENDER_EMAIL='sender@example.com',
    )
    def test_booking_email_is_owner_only_complete_and_idempotent(self):
        result = send_booking_notification(self.appointment)
        repeated = send_booking_notification(self.appointment)

        self.assertTrue(result.accepted)
        self.assertTrue(repeated.accepted)
        self.assertEqual(AppointmentEmail.objects.filter(kind='booking').count(), 1)
        record = AppointmentEmail.objects.get(kind='booking')
        email = record.post_office_email
        self.assertEqual(email.to, ['owner@example.com'])
        self.assertEqual(email.from_email, 'sender@example.com')
        self.assertEqual(email.headers['Reply-To'], 'jan@example.com')
        self.assertEqual(email.status, STATUS.queued)
        for value in (
            'Jan Janssens',
            '47',
            'Voorbeeldstraat',
            'Bel eerst aan.',
            'Interieurreiniging',
            '€50,00',
        ):
            self.assertIn(value, email.message)
        self.assertNotIn('jan@example.com', email.to)
        self.appointment.refresh_from_db()
        self.assertIsNotNone(self.appointment.booking_notification_sent_at)

    def test_notification_queue_failure_is_retryable_and_preserves_booking(self):
        with patch(
            'apps.showcase_site.appointments.notifications.mail.create',
            side_effect=DatabaseError('queue unavailable'),
        ):
            result = send_booking_notification(self.appointment)

        self.assertFalse(result.accepted)
        record = AppointmentEmail.objects.get(kind='booking')
        self.assertEqual(record.status, AppointmentEmail.Status.FAILED)
        self.assertTrue(Appointment.objects.filter(pk=self.appointment.pk).exists())

    @override_settings(NEWSLETTER_DELIVERY_ENABLED=True)
    def test_minute_processor_sends_queued_booking_email(self):
        result = send_booking_notification(self.appointment)
        output = StringIO()

        call_command('process_newsletter_mail', stdout=output)

        self.assertTrue(result.accepted)
        self.assertIn('Post Office sent 1, failed 0, requeued 0', output.getvalue())
        email = AppointmentEmail.objects.get(kind='booking').post_office_email
        email.refresh_from_db()
        self.assertEqual(email.status, STATUS.sent)

    def test_post_office_worker_requeues_failed_booking_email(self):
        send_booking_notification(self.appointment)

        with patch.object(Email, 'dispatch', side_effect=RuntimeError('SMTP unavailable')):
            sent, failed, requeued = post_office_mail.send_queued(processes=1)

        self.assertEqual((sent, failed, requeued), (0, 0, 1))
        email = AppointmentEmail.objects.get(kind='booking').post_office_email
        email.refresh_from_db()
        self.assertEqual(email.status, STATUS.requeued)
        self.assertEqual(email.number_of_retries, 1)

    def test_retry_reconciles_linked_queued_email_after_database_failure(self):
        with (
            patch(
                'apps.showcase_site.appointments.notifications._mark_accepted',
                side_effect=DatabaseError('status update unavailable'),
            ),
            self.assertRaises(DatabaseError),
        ):
            send_booking_notification(self.appointment)

        record = AppointmentEmail.objects.get(kind='booking')
        email_id = record.post_office_email_id
        self.assertIsNotNone(email_id)
        self.assertEqual(record.post_office_email.status, STATUS.queued)
        self.assertEqual(Email.objects.count(), 1)

        with patch.object(Email, 'dispatch') as dispatch:
            result = send_booking_notification(self.appointment)

        self.assertTrue(result.accepted)
        dispatch.assert_not_called()
        record.refresh_from_db()
        self.assertEqual(record.post_office_email_id, email_id)
        self.assertEqual(record.status, AppointmentEmail.Status.QUEUED)
        self.assertEqual(Email.objects.count(), 1)
        self.appointment.refresh_from_db()
        self.assertIsNotNone(self.appointment.booking_notification_sent_at)

    def test_due_follow_up_is_owner_only_and_not_resent(self):
        Appointment.objects.filter(pk=self.appointment.pk).update(
            follow_up_due_at=timezone.now() - timedelta(minutes=1)
        )
        first = send_due_follow_up_notifications()
        second = send_due_follow_up_notifications()

        self.assertEqual(first.sent, 1)
        self.assertEqual(second.sent, 0)
        self.assertEqual(AppointmentEmail.objects.filter(kind='follow_up').count(), 1)
        self.appointment.refresh_from_db()
        self.assertIsNotNone(self.appointment.follow_up_sent_at)

    def test_management_command_reports_success(self):
        with patch(
            'apps.showcase_site.appointments.management.commands.send_appointment_followups.send_due_follow_up_notifications',
            return_value=type('Result', (), {'sent': 1, 'skipped': 2, 'failed': 0})(),
        ):
            call_command('send_appointment_followups')
