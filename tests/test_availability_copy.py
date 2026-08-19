from datetime import time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation
from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.showcase_site.appointments.admin import OneOffAvailabilityAdmin
from apps.showcase_site.appointments.constants import OneOffCopyMode
from apps.showcase_site.appointments.forms import OneOffAvailabilityCopyForm
from apps.showcase_site.appointments.models import OneOffAvailabilityWindow
from apps.showcase_site.appointments.selectors import get_schedule_intervals
from apps.showcase_site.appointments.services import copy_one_off_availability


class OneOffAvailabilityCopyFormTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.source_date = self.today + timedelta(days=10)

    def form(self, start_date, end_date, mode=OneOffCopyMode.ADD):
        return OneOffAvailabilityCopyForm(
            {
                'start_date': start_date.isoformat(),
                'end_date': end_date.isoformat(),
                'conflict_mode': mode,
            },
            source_date=self.source_date,
            today=self.today,
        )

    def test_accepts_an_inclusive_732_day_range(self):
        form = self.form(self.today, self.today + timedelta(days=731))

        self.assertTrue(form.is_valid(), form.errors)

    def test_dutch_locale_renders_native_date_defaults_in_iso_format(self):
        initial_date = self.source_date + timedelta(days=1)

        with translation.override('nl'):
            form = OneOffAvailabilityCopyForm(
                source_date=self.source_date,
                today=self.today,
            )

            self.assertIn(
                f'value="{initial_date.isoformat()}"',
                form['start_date'].as_widget(),
            )
            self.assertIn(
                f'value="{initial_date.isoformat()}"',
                form['end_date'].as_widget(),
            )

    def test_rejects_past_reversed_oversized_and_source_only_ranges(self):
        cases = (
            self.form(self.today - timedelta(days=1), self.today),
            self.form(self.today + timedelta(days=2), self.today + timedelta(days=1)),
            self.form(self.today, self.today + timedelta(days=732)),
            self.form(self.source_date, self.source_date),
        )

        for form in cases:
            with self.subTest(data=form.data):
                self.assertFalse(form.is_valid())


class OneOffAvailabilityCopyServiceTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.source = OneOffAvailabilityWindow.objects.create(
            date=self.today + timedelta(days=1),
            starts_at=time(9),
            ends_at=time(12),
            label='Ochtend',
            is_active=True,
        )

    def test_add_preserves_different_windows_and_skips_exact_duplicates(self):
        first_target = self.today + timedelta(days=2)
        second_target = self.today + timedelta(days=3)
        OneOffAvailabilityWindow.objects.create(
            date=first_target,
            starts_at=self.source.starts_at,
            ends_at=self.source.ends_at,
            label=self.source.label,
            is_active=self.source.is_active,
        )
        different = OneOffAvailabilityWindow.objects.create(
            date=second_target,
            starts_at=time(14),
            ends_at=time(16),
            label='Namiddag',
        )

        result = copy_one_off_availability(
            self.source,
            first_target,
            second_target,
            OneOffCopyMode.ADD,
            today=self.today,
        )

        self.assertEqual((result.created, result.replaced, result.skipped), (1, 0, 1))
        self.assertTrue(OneOffAvailabilityWindow.objects.filter(pk=different.pk).exists())
        copied = OneOffAvailabilityWindow.objects.get(
            date=second_target,
            starts_at=self.source.starts_at,
        )
        self.assertEqual(copied.ends_at, self.source.ends_at)
        self.assertEqual(copied.label, self.source.label)
        self.assertEqual(copied.is_active, self.source.is_active)
        self.assertEqual(len(get_schedule_intervals(second_target)), 2)

    def test_replace_clears_target_windows_but_never_changes_source_date(self):
        target = self.today + timedelta(days=2)
        source_companion = OneOffAvailabilityWindow.objects.create(
            date=self.source.date,
            starts_at=time(14),
            ends_at=time(15),
        )
        for starts_at in (time(7), time(15)):
            OneOffAvailabilityWindow.objects.create(
                date=target,
                starts_at=starts_at,
                ends_at=time(starts_at.hour + 1),
            )

        result = copy_one_off_availability(
            self.source,
            self.source.date,
            target,
            OneOffCopyMode.REPLACE,
            today=self.today,
        )

        self.assertEqual((result.created, result.replaced, result.skipped), (1, 2, 0))
        self.assertTrue(OneOffAvailabilityWindow.objects.filter(pk=self.source.pk).exists())
        self.assertTrue(OneOffAvailabilityWindow.objects.filter(pk=source_companion.pk).exists())
        self.assertEqual(OneOffAvailabilityWindow.objects.filter(date=target).count(), 1)

    def test_inactive_source_creates_inactive_non_bookable_copies(self):
        self.source.is_active = False
        self.source.save(update_fields=('is_active', 'updated_at'))
        target = self.today + timedelta(days=2)

        copy_one_off_availability(
            self.source,
            target,
            target,
            OneOffCopyMode.ADD,
            today=self.today,
        )

        copied = OneOffAvailabilityWindow.objects.get(date=target)
        self.assertFalse(copied.is_active)
        self.assertEqual(get_schedule_intervals(target), [])

    def test_replace_rolls_back_deletions_when_creation_fails(self):
        target = self.today + timedelta(days=2)
        existing = OneOffAvailabilityWindow.objects.create(
            date=target,
            starts_at=time(14),
            ends_at=time(15),
        )

        with (
            patch.object(
                OneOffAvailabilityWindow.objects,
                'bulk_create',
                side_effect=RuntimeError('write failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            copy_one_off_availability(
                self.source,
                target,
                target,
                OneOffCopyMode.REPLACE,
                today=self.today,
            )

        self.assertTrue(OneOffAvailabilityWindow.objects.filter(pk=existing.pk).exists())


class OneOffAvailabilityCopyAdminTests(TestCase):
    host = 'admin.example.test'

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='showcase-availability-copy',
            is_staff=True,
            is_active=True,
        )
        self.user.groups.add(Group.objects.create(name='Showcase site'))
        device = TOTPDevice.objects.create(user=self.user, name='default', confirmed=True)
        self.client.force_login(self.user)
        session = self.client.session
        session[DEVICE_ID_SESSION_KEY] = device.persistent_id
        session.save()
        self.source = OneOffAvailabilityWindow.objects.create(
            date=timezone.localdate() + timedelta(days=1),
            starts_at=time(9),
            ends_at=time(12),
            label='Ochtend',
        )
        self.change_url = reverse(
            'showcase_admin:showcase_site_appointments_oneoffavailabilitywindow_change',
            args=(self.source.pk,),
        )
        self.copy_url = reverse(
            'showcase_admin:showcase_site_appointments_oneoffavailabilitywindow_copy',
            args=(self.source.pk,),
        )

    def test_change_page_links_to_copy_page_and_get_shows_saved_source(self):
        change_page = self.client.get(self.change_url, HTTP_HOST=self.host)
        copy_page = self.client.get(self.copy_url, HTTP_HOST=self.host)

        self.assertContains(change_page, self.copy_url)
        self.assertContains(change_page, 'Kopiëren naar datums')
        self.assertEqual(copy_page.status_code, 200)
        self.assertContains(copy_page, 'Eenmalige beschikbaarheid kopiëren')
        self.assertContains(copy_page, self.source.label)
        self.assertContains(copy_page, '09:00')
        self.assertContains(copy_page, 'Bestaande eenmalige beschikbaarheid')

    def test_valid_post_copies_and_redirects_to_the_source(self):
        target = self.source.date + timedelta(days=1)

        response = self.client.post(
            self.copy_url,
            {
                'start_date': target.isoformat(),
                'end_date': target.isoformat(),
                'conflict_mode': OneOffCopyMode.ADD,
            },
            HTTP_HOST=self.host,
            follow=True,
        )

        self.assertRedirects(response, self.change_url)
        self.assertContains(response, 'Aangemaakt: 1')
        self.assertTrue(
            OneOffAvailabilityWindow.objects.filter(
                date=target,
                starts_at=self.source.starts_at,
                ends_at=self.source.ends_at,
            ).exists()
        )

    def test_invalid_post_and_replace_without_delete_permission_do_not_write(self):
        invalid = self.client.post(
            self.copy_url,
            {
                'start_date': self.source.date.isoformat(),
                'end_date': self.source.date.isoformat(),
                'conflict_mode': OneOffCopyMode.ADD,
            },
            HTTP_HOST=self.host,
        )
        target = self.source.date + timedelta(days=1)
        with patch.object(
            OneOffAvailabilityAdmin,
            'has_delete_permission',
            return_value=False,
        ):
            forbidden_replace = self.client.post(
                self.copy_url,
                {
                    'start_date': target.isoformat(),
                    'end_date': target.isoformat(),
                    'conflict_mode': OneOffCopyMode.REPLACE,
                },
                HTTP_HOST=self.host,
            )

        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, 'Kies minstens één andere datum')
        self.assertEqual(forbidden_replace.status_code, 200)
        self.assertContains(forbidden_replace, 'geen toestemming')
        self.assertEqual(OneOffAvailabilityWindow.objects.count(), 1)

    def test_copy_route_requires_dedicated_host_and_otp_and_rejects_put(self):
        self.assertNotEqual(
            self.client.get(self.copy_url, HTTP_HOST='admin.example.test').status_code,
            200,
        )
        self.assertEqual(
            self.client.put(self.copy_url, HTTP_HOST=self.host).status_code,
            405,
        )
        session = self.client.session
        session.pop(DEVICE_ID_SESSION_KEY, None)
        session.save()
        self.assertNotEqual(
            self.client.get(self.copy_url, HTTP_HOST=self.host).status_code,
            200,
        )
