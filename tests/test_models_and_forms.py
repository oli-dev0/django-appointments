from datetime import time, timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from apps.showcase_site.appointments.constants import PHOTO_CONSENT_TEXT
from apps.showcase_site.appointments.drafts import (
    invalidate_after_address,
    invalidate_after_date,
    invalidate_after_discount,
    invalidate_after_services,
    invalidate_after_vehicle,
)
from apps.showcase_site.appointments.forms import (
    BookingCustomerForm,
    BookingReviewForm,
    BookingServiceForm,
    BookingTimeForm,
    BookingVehicleDateForm,
    WeeklyAvailabilityAdminForm,
)
from apps.showcase_site.appointments.models import (
    Appointment,
    AppointmentDay,
    AppointmentService,
    OneOffAvailabilityWindow,
    UnavailabilityPeriod,
    WeeklyAvailabilityWindow,
)
from apps.showcase_site.diensten.models import Service

from .helpers import (
    GOOGLE_ADDRESS,
    GOOGLE_PLACE_ID,
    add_day_window,
    future_date,
    local_start,
    make_appointment,
    make_service,
)


class AppointmentModelTests(TestCase):
    def setUp(self):
        Service.objects.all().delete()

    def test_interval_models_reject_equal_or_reversed_boundaries(self):
        local_date = future_date()
        invalid_models = (
            WeeklyAvailabilityWindow(
                weekday=local_date.weekday(), starts_at=time(10), ends_at=time(10)
            ),
            OneOffAvailabilityWindow(date=local_date, starts_at=time(11), ends_at=time(10)),
            UnavailabilityPeriod(
                reason=UnavailabilityPeriod.Reason.OTHER,
                starts_at=local_start(local_date, 12),
                ends_at=local_start(local_date, 11),
            ),
        )
        for instance in invalid_models:
            with self.subTest(model=type(instance).__name__), self.assertRaises(ValidationError):
                instance.full_clean()

    def test_past_one_off_cannot_be_created_and_started_schedule_cannot_be_changed(self):
        past_date = timezone.localdate() - timedelta(days=1)
        new = OneOffAvailabilityWindow(date=past_date, starts_at=time(9), ends_at=time(10))
        with self.assertRaises(ValidationError):
            new.full_clean()

        existing = OneOffAvailabilityWindow.objects.create(
            date=past_date,
            starts_at=time(9),
            ends_at=time(10),
            label='Historiek',
        )
        existing.label = 'Nieuw label'
        existing.full_clean()
        existing.starts_at = time(8)
        with self.assertRaises(ValidationError):
            existing.full_clean()

    def test_appointment_defaults_and_cancellation_state_validation(self):
        service = make_service()
        local_date = future_date()
        appointment = make_appointment(service, starts_at=local_start(local_date))
        appointment.refresh_from_db()

        self.assertEqual(appointment.status, Appointment.Status.CONFIRMED)
        self.assertIsNotNone(appointment.public_reference)
        self.assertIn(f'{local_date:%d/%m/%Y} 09:00', str(appointment))
        appointment.cancelled_at = timezone.now()
        with self.assertRaises(ValidationError):
            appointment.full_clean()

    def test_database_uniqueness_and_protection_constraints(self):
        service = make_service()
        local_date = future_date()
        appointment = make_appointment(service, starts_at=local_start(local_date))
        with self.assertRaises(IntegrityError), transaction.atomic():
            AppointmentDay.objects.create(date=local_date)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AppointmentService.objects.create(
                appointment=appointment,
                service=service,
                service_name='Dubbel',
                duration_minutes=1,
                display_order=2,
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Appointment.objects.create(
                day=appointment.day,
                vehicle_type=Appointment.VehicleType.SMALL_CAR,
                starts_at=appointment.starts_at,
                ends_at=appointment.ends_at,
                combined_duration_minutes=60,
                customer_name='Andere klant',
                customer_email='ander@example.com',
                customer_phone='0123',
                customer_address='Een adres',
                terms_accepted_at=timezone.now(),
                submission_key_hash=appointment.submission_key_hash,
            )
        with self.assertRaises(ProtectedError):
            service.delete()
        with self.assertRaises(ProtectedError):
            appointment.day.delete()

    def test_photo_consent_requires_auditable_provenance(self):
        service = make_service()
        appointment = make_appointment(
            service,
            starts_at=local_start(future_date()),
        )
        appointment.photo_consent = True

        with self.assertRaises(ValidationError):
            appointment.full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Appointment.objects.filter(pk=appointment.pk).update(photo_consent=True)

        appointment.photo_consent_snapshot = str(PHOTO_CONSENT_TEXT)
        appointment.photo_consented_at = timezone.now()
        appointment.photo_consent_source = Appointment.PhotoConsentSource.BOOKING_FORM
        appointment.full_clean()

        appointment.photo_consent_withdrawn_at = timezone.now()
        with self.assertRaises(ValidationError):
            appointment.full_clean()

        appointment.photo_consent = False
        appointment.full_clean()

    def test_service_snapshot_survives_catalogue_changes(self):
        service = make_service(name='Oude naam', duration=45)
        appointment = make_appointment(service, starts_at=local_start(future_date()))
        service.name = 'Nieuwe naam'
        service.duration_minutes = 90
        service.is_published = False
        service.save()

        snapshot = appointment.service_snapshots.get()
        self.assertEqual(snapshot.service_name, 'Oude naam')
        self.assertEqual(snapshot.duration_minutes, 45)


class BookingFormTests(TestCase):
    def setUp(self):
        Service.objects.all().delete()
        self.service = make_service()
        self.local_date = future_date()
        add_day_window(self.local_date)

    def test_service_form_accepts_only_currently_published_services(self):
        hidden = make_service(name='Verborgen', published=False)
        valid = BookingServiceForm({
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
            'vehicle_make_model': 'Volkswagen Golf',
        })
        invalid = BookingServiceForm({
            'services': [hidden.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })

        self.assertTrue(valid.is_valid(), valid.errors)
        self.assertFalse(invalid.is_valid())

    def test_service_form_requires_vehicle_make_model_with_fifty_character_limit(self):
        base = {
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        }
        missing = BookingServiceForm(base)
        too_long = BookingServiceForm({**base, 'vehicle_make_model': 'A' * 51})
        valid = BookingServiceForm({**base, 'vehicle_make_model': 'A' * 50})

        self.assertFalse(missing.is_valid())
        self.assertFalse(too_long.is_valid())
        self.assertTrue(valid.is_valid(), valid.errors)
        self.assertEqual(
            valid.fields['vehicle_make_model'].widget.attrs['placeholder'],
            'Voer het merk en model van uw auto in.',
        )

    def test_vehicle_date_form_rejects_past_and_unavailable_dates(self):
        past = BookingVehicleDateForm(
            {'vehicle_type': Appointment.VehicleType.SMALL_CAR, 'date': timezone.localdate()},
            duration_minutes=60,
            at=timezone.now() + timedelta(days=1),
        )
        unavailable = BookingVehicleDateForm(
            {'vehicle_type': Appointment.VehicleType.SMALL_CAR, 'date': future_date(8)},
            duration_minutes=60,
        )

        self.assertFalse(past.is_valid())
        self.assertFalse(unavailable.is_valid())

    def test_time_form_rejects_directly_posted_unavailable_timestamp(self):
        form = BookingTimeForm(
            {'starts_at': local_start(self.local_date, 18).isoformat()},
            selected_date=self.local_date,
            duration_minutes=60,
        )

        self.assertFalse(form.is_valid())

    def test_customer_form_trims_values_and_enforces_bounds(self):
        form = BookingCustomerForm({
            'customer_name': '  Jan  ',
            'customer_email': ' jan@example.com ',
            'customer_phone': ' 0470 00 00 00 ',
            'google_place_id': f' {GOOGLE_PLACE_ID} ',
            'google_place_display': f' {GOOGLE_ADDRESS} ',
            'customer_notes': ' Opmerking ',
        })
        too_long = BookingCustomerForm({
            'customer_name': 'x' * 121,
            'customer_email': 'jan@example.com',
            'customer_phone': '0470',
            'google_place_id': GOOGLE_PLACE_ID,
            'google_place_display': GOOGLE_ADDRESS,
            'customer_notes': '',
        })

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['customer_name'], 'Jan')
        self.assertEqual(form.cleaned_data['google_place_id'], GOOGLE_PLACE_ID)
        self.assertEqual(form.cleaned_data['google_place_display'], GOOGLE_ADDRESS)
        self.assertEqual(form.cleaned_data['customer_notes'], 'Opmerking')
        self.assertFalse(too_long.is_valid())

    def test_customer_form_requires_an_explicit_well_formed_google_selection(self):
        arbitrary_text = BookingCustomerForm({
            'customer_name': 'Jan',
            'customer_email': 'jan@example.com',
            'customer_phone': '0470',
            'google_place_display': GOOGLE_ADDRESS,
        })
        malformed_id = BookingCustomerForm({
            'customer_name': 'Jan',
            'customer_email': 'jan@example.com',
            'customer_phone': '0470',
            'google_place_id': 'not a place id',
            'google_place_display': GOOGLE_ADDRESS,
        })

        self.assertFalse(arbitrary_text.is_valid())
        self.assertFalse(malformed_id.is_valid())

    def test_review_requires_terms(self):
        self.assertFalse(BookingReviewForm({}).is_valid())
        self.assertTrue(BookingReviewForm({'terms_accepted': 'on'}).is_valid())

    def test_review_optional_consents_default_to_off(self):
        form = BookingReviewForm()

        self.assertFalse(form['follow_up_opted_in'].value())
        self.assertFalse(form['photo_consent'].value())

    def test_weekly_admin_rejects_active_overlap_but_allows_touching(self):
        WeeklyAvailabilityWindow.objects.all().delete()
        WeeklyAvailabilityWindow.objects.create(
            weekday=1, starts_at=time(9), ends_at=time(12), is_active=True
        )
        overlap = WeeklyAvailabilityAdminForm({
            'weekday': 1,
            'starts_at': '11:30',
            'ends_at': '13:00',
            'label': '',
            'is_active': 'on',
        })
        touching = WeeklyAvailabilityAdminForm({
            'weekday': 1,
            'starts_at': '12:00',
            'ends_at': '13:00',
            'label': '',
            'is_active': 'on',
        })

        self.assertFalse(overlap.is_valid())
        self.assertTrue(touching.is_valid(), touching.errors)

    def test_draft_invalidation_is_dependency_scoped(self):
        data = {
            'vehicle_type': 'small_car',
            'date': '2026-08-20',
            'starts_at': 'timestamp',
            'route': 'route',
            'quote': 'quote',
            'discount_result': 'discount',
        }
        invalidate_after_vehicle(data)
        self.assertNotIn('quote', data)
        self.assertIn('starts_at', data)
        data['quote'] = 'quote'
        invalidate_after_date(data)
        self.assertNotIn('starts_at', data)
        self.assertIn('route', data)
        data['quote'] = 'quote'
        invalidate_after_address(data)
        self.assertNotIn('route', data)
        self.assertIn('date', data)
        data.update({'starts_at': 'timestamp', 'route': 'route', 'quote': 'quote'})
        invalidate_after_services(data)
        self.assertEqual(
            data,
            {
                'vehicle_type': 'small_car',
                'route': 'route',
            },
        )

        data = {'discount_result': 'discount', 'quote': 'quote', 'route': 'route'}
        invalidate_after_discount(data)
        self.assertEqual(data, {'route': 'route'})
