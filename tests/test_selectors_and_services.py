from concurrent.futures import ThreadPoolExecutor
from datetime import date, time, timedelta
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, override_settings

from apps.showcase_site.appointments.models import (
    Appointment,
    AppointmentService,
    OneOffAvailabilityWindow,
    UnavailabilityPeriod,
    WeeklyAvailabilityWindow,
)
from apps.showcase_site.appointments.selectors import (
    get_available_starts,
    get_bookable_services,
    get_schedule_intervals,
    intervals_overlap,
    localize_wall_time,
    merge_intervals,
    subtract_intervals,
)
from apps.showcase_site.appointments.services import (
    BookingDraft,
    BookingOutcome,
    RescheduleOutcome,
    calculate_combined_duration,
    cancel_appointment,
    create_confirmed_appointment,
    reschedule_appointment,
)
from apps.showcase_site.diensten.models import Service

from .helpers import add_day_window, future_date, local_start, make_appointment, make_service


class IntervalAndSelectorTests(TestCase):
    def setUp(self):
        Service.objects.all().delete()

    def test_merge_and_subtract_cover_touching_middle_and_edges(self):
        local_date = date(2026, 9, 7)
        at_9 = localize_wall_time(local_date, time(9))
        at_10 = localize_wall_time(local_date, time(10))
        at_11 = localize_wall_time(local_date, time(11))
        at_12 = localize_wall_time(local_date, time(12))
        at_13 = localize_wall_time(local_date, time(13))

        self.assertEqual(
            merge_intervals([(at_9, at_11), (at_10, at_12), (at_12, at_13)]),
            [(at_9, at_13)],
        )
        self.assertEqual(
            subtract_intervals([(at_9, at_13)], [(at_10, at_11)]),
            [(at_9, at_10), (at_11, at_13)],
        )
        self.assertEqual(
            subtract_intervals([(at_9, at_13)], [(at_9, at_10), (at_12, at_13)]),
            [(at_10, at_12)],
        )

    def test_schedule_merges_regular_extra_windows_and_closures_win(self):
        local_date = future_date()
        add_day_window(local_date, time(9), time(12))
        OneOffAvailabilityWindow.objects.create(
            date=local_date,
            starts_at=time(11),
            ends_at=time(14),
        )
        UnavailabilityPeriod.objects.create(
            reason=UnavailabilityPeriod.Reason.VACATION,
            starts_at=local_start(local_date, 10),
            ends_at=local_start(local_date, 11),
        )

        self.assertEqual(
            get_schedule_intervals(local_date),
            [
                (local_start(local_date, 9), local_start(local_date, 10)),
                (local_start(local_date, 11), local_start(local_date, 14)),
            ],
        )

    def test_start_generation_fits_duration_and_excludes_only_positive_overlap(self):
        service = make_service(duration=60)
        local_date = future_date()
        add_day_window(local_date, time(9), time(12))
        make_appointment(
            service,
            starts_at=local_start(local_date, 10),
            submission_hash='b' * 64,
        )

        self.assertEqual(
            get_available_starts(local_date, 60),
            [local_start(local_date, 9), local_start(local_date, 11)],
        )
        self.assertTrue(
            intervals_overlap(
                local_start(local_date, 9, 30),
                local_start(local_date, 10, 30),
                local_start(local_date, 10),
                local_start(local_date, 11),
            )
        )
        self.assertFalse(
            intervals_overlap(
                local_start(local_date, 9),
                local_start(local_date, 10),
                local_start(local_date, 10),
                local_start(local_date, 11),
            )
        )

    def test_cancelled_appointments_do_not_block_and_past_starts_are_omitted(self):
        service = make_service()
        local_date = future_date()
        at = local_start(local_date, 10, 15)
        starts_at = local_start(local_date, 11)
        WeeklyAvailabilityWindow.objects.create(
            weekday=local_date.weekday(),
            starts_at=time(9),
            ends_at=time(14),
        )
        make_appointment(
            service,
            starts_at=starts_at,
            status=Appointment.Status.CANCELLED,
            submission_hash='c' * 64,
        )

        starts = get_available_starts(local_date, 60, at=at)
        self.assertTrue(all(start >= at for start in starts))
        self.assertIn(starts_at, starts)

    @override_settings(SHOWCASE_APPOINTMENT_SLOT_INTERVAL_MINUTES=15)
    def test_configured_increment_is_used(self):
        local_date = future_date()
        add_day_window(local_date, time(9), time(10))

        self.assertEqual(
            get_available_starts(local_date, 30),
            [
                local_start(local_date, 9),
                local_start(local_date, 9, 15),
                local_start(local_date, 9, 30),
            ],
        )

    def test_dst_nonexistent_and_ambiguous_times_are_omitted(self):
        spring_date = date(2026, 3, 29)
        autumn_date = date(2026, 10, 25)
        WeeklyAvailabilityWindow.objects.create(
            weekday=WeeklyAvailabilityWindow.Weekday.SUNDAY,
            starts_at=time(1),
            ends_at=time(4),
        )

        self.assertIsNone(localize_wall_time(spring_date, time(2, 30)))
        self.assertIsNone(localize_wall_time(autumn_date, time(2, 30)))
        self.assertEqual(
            get_available_starts(
                spring_date,
                60,
                at=localize_wall_time(spring_date, time(0)),
            ),
            [
                localize_wall_time(spring_date, time(1)),
                localize_wall_time(spring_date, time(1, 30)),
                localize_wall_time(spring_date, time(3)),
            ],
        )
        self.assertEqual(
            get_available_starts(
                autumn_date,
                60,
                at=localize_wall_time(autumn_date, time(0)),
            ),
            [
                localize_wall_time(autumn_date, time(1)),
                localize_wall_time(autumn_date, time(1, 30)),
                localize_wall_time(autumn_date, time(3)),
            ],
        )

    def test_bookable_service_order_and_validation_are_authoritative(self):
        extra = make_service(
            name='Extra', category=Service.Category.EXTRA, duration=20
        )
        premium = make_service(
            name='Premium', category=Service.Category.PREMIUM, duration=40
        )
        hidden = make_service(name='Verborgen', published=False)

        self.assertEqual(list(get_bookable_services()), [premium, extra])
        valid = calculate_combined_duration([extra.pk, premium.pk])
        self.assertTrue(valid.is_valid)
        self.assertEqual(valid.services, (premium, extra))
        self.assertEqual(valid.duration_minutes, 60)
        for invalid_ids in ([premium.pk, premium.pk], [premium.pk, hidden.pk], [999999]):
            with self.subTest(ids=invalid_ids):
                self.assertFalse(calculate_combined_duration(invalid_ids).is_valid)


class AppointmentServiceTests(TestCase):
    def setUp(self):
        Service.objects.all().delete()
        self.service = make_service(duration=45)
        self.extra = make_service(
            name='Extra behandeling',
            duration=30,
            category=Service.Category.EXTRA,
        )
        self.local_date = future_date()
        add_day_window(self.local_date, time(9), time(17))
        self.start = local_start(self.local_date, 10)
        self.at = self.start - timedelta(days=1)

    def draft(self, **overrides):
        values = {
            'service_ids': (self.service.pk, self.extra.pk),
            'vehicle_type': Appointment.VehicleType.FAMILY_BREAK,
            'vehicle_make_model': 'Volvo V60',
            'starts_at': self.start,
            'customer_name': 'Jan Janssens',
            'customer_email': 'jan@example.com',
            'customer_phone': '+32 470 00 00 00',
            'customer_address': 'Voorbeeldstraat 1, Ninove',
            'customer_notes': 'Bel bij aankomst.',
            'terms_accepted': True,
            'route_result': {'one_way_distance_metres': 5000},
        }
        values.update(overrides)
        return BookingDraft(**values)

    def test_creation_snapshots_authoritative_services_and_is_idempotent(self):
        created = create_confirmed_appointment(self.draft(), 'nonce-1', at=self.at)
        duplicate = create_confirmed_appointment(self.draft(), 'nonce-1', at=self.at)

        self.assertEqual(created.outcome, BookingOutcome.CREATED)
        self.assertEqual(duplicate.outcome, BookingOutcome.DUPLICATE)
        self.assertEqual(created.appointment, duplicate.appointment)
        self.assertEqual(Appointment.objects.count(), 1)
        appointment = created.appointment
        self.assertEqual(appointment.combined_duration_minutes, 75)
        self.assertEqual(appointment.ends_at, self.start + timedelta(minutes=75))
        self.assertEqual(appointment.terms_accepted_at, self.at)
        self.assertEqual(
            list(appointment.service_snapshots.values_list('service_name', flat=True)),
            [self.service.name, self.extra.name],
        )

    def test_creation_recomputes_publication_and_slot_under_lock(self):
        self.extra.is_published = False
        self.extra.save()
        invalid = create_confirmed_appointment(self.draft(), 'nonce-2', at=self.at)
        self.assertEqual(invalid.outcome, BookingOutcome.INVALID)
        self.assertFalse(Appointment.objects.exists())

        self.extra.is_published = True
        self.extra.save()
        make_appointment(
            self.service,
            starts_at=self.start,
            duration=90,
            submission_hash='d' * 64,
        )
        unavailable = create_confirmed_appointment(self.draft(), 'nonce-3', at=self.at)
        self.assertEqual(unavailable.outcome, BookingOutcome.SLOT_UNAVAILABLE)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_snapshot_failure_rolls_back_parent_and_children(self):
        with patch.object(AppointmentService.objects, 'bulk_create', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                create_confirmed_appointment(self.draft(), 'nonce-4', at=self.at)

        self.assertFalse(Appointment.objects.exists())
        self.assertFalse(AppointmentService.objects.exists())

    def test_cancel_is_idempotent_and_releases_slot(self):
        appointment = create_confirmed_appointment(
            self.draft(service_ids=(self.service.pk,)), 'nonce-5', at=self.at
        ).appointment
        first, first_changed = cancel_appointment(appointment, at=self.at)
        second, second_changed = cancel_appointment(appointment, at=self.at)

        self.assertTrue(first_changed)
        self.assertFalse(second_changed)
        self.assertEqual(first.status, Appointment.Status.CANCELLED)
        self.assertIn(self.start, get_available_starts(self.local_date, 45, at=self.at))
        self.assertEqual(second.cancelled_at, self.at)

    def test_reschedule_preserves_snapshots_and_rejects_conflicts(self):
        appointment = create_confirmed_appointment(self.draft(), 'nonce-6', at=self.at).appointment
        original_values = (
            appointment.customer_email,
            list(appointment.service_snapshots.values_list('service_name', flat=True)),
            appointment.terms_accepted_at,
        )
        new_start = local_start(self.local_date, 13)
        moved = reschedule_appointment(appointment, new_start, at=self.at)

        self.assertEqual(moved.outcome, RescheduleOutcome.UPDATED)
        moved.appointment.refresh_from_db()
        self.assertEqual(moved.appointment.starts_at, new_start)
        self.assertEqual(
            (
                moved.appointment.customer_email,
                list(moved.appointment.service_snapshots.values_list('service_name', flat=True)),
                moved.appointment.terms_accepted_at,
            ),
            original_values,
        )

        blocker = make_appointment(
            self.service,
            starts_at=local_start(self.local_date, 15),
            submission_hash='e' * 64,
        )
        rejected = reschedule_appointment(
            moved.appointment,
            blocker.starts_at,
            at=self.at,
        )
        self.assertEqual(rejected.outcome, RescheduleOutcome.SLOT_UNAVAILABLE)
        rejected.appointment.refresh_from_db()
        self.assertEqual(rejected.appointment.starts_at, new_start)

    def test_create_and_reschedule_use_elapsed_duration_across_dst(self):
        spring_date = date(2026, 3, 29)
        WeeklyAvailabilityWindow.objects.all().delete()
        WeeklyAvailabilityWindow.objects.create(
            weekday=WeeklyAvailabilityWindow.Weekday.SUNDAY,
            starts_at=time(1),
            ends_at=time(4),
        )
        self.service.duration_minutes = 60
        self.service.save(update_fields=('duration_minutes',))
        at = localize_wall_time(spring_date, time(0))
        starts_at = localize_wall_time(spring_date, time(1, 30))

        created = create_confirmed_appointment(
            self.draft(service_ids=(self.service.pk,), starts_at=starts_at),
            'dst-create',
            at=at,
        )

        self.assertEqual(created.outcome, BookingOutcome.CREATED)
        self.assertEqual(
            created.appointment.ends_at,
            localize_wall_time(spring_date, time(3, 30)),
        )

        new_start = localize_wall_time(spring_date, time(1))
        moved = reschedule_appointment(created.appointment, new_start, at=at)

        self.assertEqual(moved.outcome, RescheduleOutcome.UPDATED)
        self.assertEqual(
            moved.appointment.ends_at,
            localize_wall_time(spring_date, time(3)),
        )


@skipUnless(connection.features.has_select_for_update, 'Backend has no row-level lock support.')
class AppointmentConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def test_simultaneous_overlapping_submissions_create_exactly_one_appointment(self):
        Service.objects.all().delete()
        service = make_service(duration=60)
        local_date = future_date()
        add_day_window(local_date, time(9), time(12))
        starts_at = local_start(local_date, 9)
        at = starts_at - timedelta(days=1)

        def submit(nonce):
            connections.close_all()
            try:
                draft = BookingDraft(
                    service_ids=(service.pk,),
                    vehicle_type=Appointment.VehicleType.SMALL_CAR,
                    vehicle_make_model='Volkswagen Golf',
                    starts_at=starts_at,
                    customer_name='Jan Janssens',
                    customer_email=f'{nonce}@example.com',
                    customer_phone='0470',
                    customer_address='Adres',
                    terms_accepted=True,
                    route_result={'one_way_distance_metres': 5000},
                )
                return create_confirmed_appointment(draft, nonce, at=at).outcome
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(submit, ('first', 'second')))

        self.assertEqual(outcomes.count(BookingOutcome.CREATED), 1)
        self.assertEqual(outcomes.count(BookingOutcome.SLOT_UNAVAILABLE), 1)
        self.assertEqual(Appointment.objects.filter(status=Appointment.Status.CONFIRMED).count(), 1)
