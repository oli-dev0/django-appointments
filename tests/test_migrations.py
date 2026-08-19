from datetime import timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class AppointmentDiscountMigrationTests(TransactionTestCase):
    migrate_from = ('showcase_site_appointments', '0004_locationproviderquota')
    migrate_to = ('showcase_site_appointments', '0005_appointmentemail_and_more')
    discount_migration = ('showcase_site_kortingscodes', '0001_initial')

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state(
            [self.migrate_from, self.discount_migration]
        ).apps
        DiscountCode = old_apps.get_model('showcase_site_kortingscodes', 'DiscountCode')
        AppointmentDay = old_apps.get_model('showcase_site_appointments', 'AppointmentDay')
        Appointment = old_apps.get_model('showcase_site_appointments', 'Appointment')
        now = timezone.now()
        DiscountCode.objects.create(
            code='LEGACY5',
            discount_type='fixed',
            discount_value='5.00',
            is_active=True,
            starts_on=timezone.localdate(),
            ends_on=timezone.localdate() + timedelta(days=7),
        )
        day = AppointmentDay.objects.create(date=timezone.localdate() + timedelta(days=1))
        Appointment.objects.create(
            day=day,
            status='confirmed',
            vehicle_type='small_car',
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=1),
            combined_duration_minutes=60,
            service_subtotal='50.00',
            travel_distance_km='0.000',
            route_distance_metres=0,
            travel_fee='0.00',
            discount_amount='5.00',
            estimated_total='45.00',
            discount_code='LEGACY5',
            quote_calculated_at=now,
            customer_name='Testklant',
            customer_email='test@example.com',
            customer_phone='0470',
            customer_address='Teststraat 1',
            terms_accepted_at=now,
            submission_key_hash='a' * 64,
        )

    def tearDown(self):
        MigrationExecutor(connection).migrate(
            MigrationExecutor(connection).loader.graph.leaf_nodes()
        )
        super().tearDown()

    def test_discount_snapshot_survives_forward_and_reverse_migration(self):
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])
        new_apps = executor.loader.project_state([self.migrate_to]).apps
        Appointment = new_apps.get_model('showcase_site_appointments', 'Appointment')
        migrated = Appointment.objects.get()
        self.assertEqual(migrated.discount_code_snapshot, 'LEGACY5')
        self.assertEqual(migrated.discount_code.code, 'LEGACY5')

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps
        rolled_back = old_apps.get_model(
            'showcase_site_appointments', 'Appointment'
        ).objects.get()
        self.assertEqual(rolled_back.discount_code, 'LEGACY5')


class AppointmentPhotoConsentMigrationTests(TransactionTestCase):
    migrate_from = ('showcase_site_appointments', '0008_appointmentsubmissionquota')
    migrate_to = ('showcase_site_appointments', '0009_appointment_photo_consent')

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps
        AppointmentDay = old_apps.get_model('showcase_site_appointments', 'AppointmentDay')
        Appointment = old_apps.get_model('showcase_site_appointments', 'Appointment')
        now = timezone.now()
        day = AppointmentDay.objects.create(date=timezone.localdate() + timedelta(days=1))
        Appointment.objects.create(
            day=day,
            status='confirmed',
            vehicle_type='small_car',
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=1),
            combined_duration_minutes=60,
            service_subtotal='50.00',
            travel_distance_km='0.000',
            route_distance_metres=0,
            travel_fee='0.00',
            discount_amount='0.00',
            estimated_total='50.00',
            customer_name='Bestaande klant',
            customer_email='bestaand@example.com',
            customer_phone='0470',
            customer_address='Teststraat 1',
            terms_accepted_at=now,
            submission_key_hash='b' * 64,
        )

    def tearDown(self):
        MigrationExecutor(connection).migrate(
            MigrationExecutor(connection).loader.graph.leaf_nodes()
        )
        super().tearDown()

    def test_existing_appointment_defaults_to_opted_out(self):
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])
        new_apps = executor.loader.project_state([self.migrate_to]).apps
        Appointment = new_apps.get_model('showcase_site_appointments', 'Appointment')

        appointment = Appointment.objects.get()
        self.assertFalse(appointment.photo_consent)
        self.assertIsNone(appointment.photo_consent_snapshot)
        self.assertIsNone(appointment.photo_consented_at)
        self.assertEqual(appointment.photo_consent_source, '')
        self.assertIsNone(appointment.photo_consent_withdrawn_at)
        self.assertEqual(appointment.photo_consent_change_log, '')
