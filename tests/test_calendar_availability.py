from datetime import time, timedelta

from django.contrib.staticfiles.storage import staticfiles_storage
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.showcase_site.appointments.drafts import SESSION_KEY, new_booking_state
from apps.showcase_site.appointments.models import (
    Appointment,
    UnavailabilityPeriod,
    WeeklyAvailabilityWindow,
)
from apps.showcase_site.appointments.selectors import get_month_availability
from apps.showcase_site.diensten.models import Service

from .helpers import (
    add_day_window,
    future_date,
    local_start,
    make_appointment,
    make_service,
)


PRIVATE_HEADERS = {
    'X-Robots-Tag': 'noindex, nofollow, noarchive',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'same-origin',
}


class MonthAvailabilitySelectorTests(TestCase):
    def setUp(self):
        Service.objects.all().delete()
        self.service = make_service(duration=60)
        self.local_date = future_date(7)
        add_day_window(self.local_date, time(9), time(10))

    def availability(self, duration=60):
        return get_month_availability(
            self.local_date.year,
            self.local_date.month,
            duration,
        )

    def test_month_contains_only_dates_with_a_fitting_start(self):
        availability = self.availability()

        self.assertIn(self.local_date.isoformat(), availability.available_dates)
        self.assertEqual(
            availability.starts_by_date[self.local_date.isoformat()],
            (local_start(self.local_date, 9),),
        )
        self.assertNotIn(self.local_date.isoformat(), self.availability(61).available_dates)

    def test_month_excludes_closed_and_fully_occupied_dates(self):
        UnavailabilityPeriod.objects.create(
            reason=UnavailabilityPeriod.Reason.VACATION,
            starts_at=local_start(self.local_date, 9),
            ends_at=local_start(self.local_date, 10),
        )
        self.assertNotIn(self.local_date.isoformat(), self.availability().available_dates)

        UnavailabilityPeriod.objects.all().delete()
        make_appointment(
            self.service,
            starts_at=local_start(self.local_date, 9),
            submission_hash='z' * 64,
        )
        self.assertNotIn(self.local_date.isoformat(), self.availability().available_dates)

    def test_month_omits_dates_before_the_authoritative_today(self):
        later_day = self.local_date + timedelta(days=7)
        at = local_start(later_day, 8)
        availability = get_month_availability(
            self.local_date.year,
            self.local_date.month,
            60,
            at=at,
        )

        self.assertNotIn(self.local_date.isoformat(), availability.available_dates)


class BookingAvailabilityViewTests(TestCase):
    host = 'example.com'

    def setUp(self):
        Service.objects.all().delete()
        self.service = make_service(duration=60)
        self.local_date = future_date(7)
        add_day_window(self.local_date, time(9), time(12))
        self.url = reverse('showcase_site:booking_availability')

    def select_services(self, *services):
        state = new_booking_state()
        state['current_step'] = 'vehicle_date'
        state['data'] = {
            'service_ids': [service.pk for service in services],
            'duration_minutes': 1,
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        }
        session = self.client.session
        session[SESSION_KEY] = state
        session.save()

    def get(self, month=None, **query):
        if month is not None:
            query['month'] = month
        return self.client.get(self.url, query, HTTP_HOST=self.host)

    def assert_private(self, response):
        for header, value in PRIVATE_HEADERS.items():
            self.assertEqual(response[header], value)

    def test_valid_month_returns_available_dates_and_current_times(self):
        self.select_services(self.service)

        response = self.get(self.local_date.strftime('%Y-%m'))

        self.assertEqual(response.status_code, 200)
        self.assert_private(response)
        payload = response.json()
        date_value = self.local_date.isoformat()
        self.assertEqual(payload['month'], self.local_date.strftime('%Y-%m'))
        self.assertIn(date_value, payload['available_dates'])
        self.assertEqual(
            payload['times_by_date'][date_value][0],
            {
                'value': local_start(self.local_date, 9).isoformat(),
                'label': '09:00',
            },
        )
        self.assertIn('can_navigate_previous', payload)
        self.assertTrue(payload['can_navigate_next'])

    def test_response_marks_when_no_future_schedule_exists(self):
        self.select_services(self.service)
        WeeklyAvailabilityWindow.objects.all().delete()

        response = self.get(self.local_date.strftime('%Y-%m'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['available_dates'], [])
        self.assertFalse(response.json()['has_future_schedule'])

    def test_duration_and_services_come_only_from_the_session(self):
        second_service = make_service(name='Tweede dienst', duration=180)
        self.select_services(self.service, second_service)

        response = self.get(
            self.local_date.strftime('%Y-%m'),
            duration_minutes='1',
            service_ids=str(self.service.pk),
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.local_date.isoformat(), response.json()['available_dates'])

    def test_closed_or_occupied_date_is_not_returned(self):
        self.select_services(self.service)
        UnavailabilityPeriod.objects.create(
            reason=UnavailabilityPeriod.Reason.VACATION,
            starts_at=local_start(self.local_date, 9),
            ends_at=local_start(self.local_date, 12),
        )

        closed = self.get(self.local_date.strftime('%Y-%m'))
        self.assertNotIn(self.local_date.isoformat(), closed.json()['available_dates'])

        UnavailabilityPeriod.objects.all().delete()
        for hour in (9, 10, 11):
            make_appointment(
                self.service,
                starts_at=local_start(self.local_date, hour),
                submission_hash=f'{hour:064x}',
            )
        occupied = self.get(self.local_date.strftime('%Y-%m'))
        self.assertNotIn(self.local_date.isoformat(), occupied.json()['available_dates'])

    def test_missing_or_invalid_session_selection_fails_safely(self):
        missing = self.get(self.local_date.strftime('%Y-%m'))
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.json()['error'], 'Kies eerst uw diensten.')
        self.assert_private(missing)

        state = new_booking_state()
        state['data']['service_ids'] = [999999]
        session = self.client.session
        session[SESSION_KEY] = state
        session.save()
        invalid = self.get(self.local_date.strftime('%Y-%m'))
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json()['error'], 'Kies eerst opnieuw uw diensten.')

    def test_invalid_and_past_months_fail_safely(self):
        self.select_services(self.service)
        invalid_values = (None, '2026-1', 'geen-maand', '2026-13')
        for month in invalid_values:
            with self.subTest(month=month):
                self.assertEqual(self.get(month).status_code, 400)

        current_month = timezone.localdate().replace(day=1)
        previous_month_end = current_month - timedelta(days=1)
        past = self.get(previous_month_end.strftime('%Y-%m'))
        self.assertEqual(past.status_code, 400)

    def test_date_step_contains_dutch_calendar_fallback_and_script(self):
        self.select_services(self.service)

        response = self.client.get(
            reverse('showcase_site:booking'),
            HTTP_HOST=self.host,
        )

        self.assertContains(response, 'id="booking-calendar"', html=False)
        self.assertContains(response, 'aria-label="Vorige maand"', html=False)
        self.assertContains(response, 'aria-label="Volgende maand"', html=False)
        self.assertContains(response, 'data-date-fallback', html=False)
        self.assertContains(response, 'name="date"', html=False)
        self.assertContains(
            response,
            staticfiles_storage.url('showcase_site/appointments/js/calendar.js'),
            html=False,
        )
        self.assertContains(response, reverse('showcase_site:contact'))
        self.assert_private(response)

    def test_date_and_time_errors_link_to_enhanced_controls(self):
        self.select_services(self.service)

        missing_time = self.client.post(
            reverse('showcase_site:booking'),
            {
                'step': 'vehicle_date',
                'action': 'continue',
                'date': self.local_date.isoformat(),
                'calendar_enhanced': '1',
            },
            HTTP_HOST=self.host,
        )
        self.assertContains(missing_time, 'Kies een beschikbaar tijdstip.')
        self.assertContains(missing_time, 'href="#booking-times"', html=False)

        response = self.client.post(
            reverse('showcase_site:booking'),
            {
                'step': 'vehicle_date',
                'action': 'continue',
                'date': self.local_date.isoformat(),
                'starts_at': local_start(self.local_date, 18).isoformat(),
                'calendar_enhanced': '1',
            },
            HTTP_HOST=self.host,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="#booking-times"', html=False)
        self.assertContains(response, 'id="id_starts_at_error"', html=False)

        missing_date = self.client.post(
            reverse('showcase_site:booking'),
            {
                'step': 'vehicle_date',
                'action': 'continue',
                'calendar_enhanced': '1',
            },
            HTTP_HOST=self.host,
        )
        self.assertContains(missing_date, 'href="#id_date"', html=False)
        self.assertContains(missing_date, 'data-calendar-error-link', html=False)
