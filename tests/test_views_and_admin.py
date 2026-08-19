from datetime import time, timedelta
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.core.admin_sites import dev_admin_site
from apps.showcase_site.admin_site import showcase_admin_site
from apps.showcase_site.appointments.constants import PHOTO_CONSENT_TEXT
from apps.showcase_site.appointments.integrations import (
    FinalSubmissionPreparation,
    IntegrationReadiness,
    NotificationAcceptance,
)
from apps.showcase_site.appointments.models import (
    Appointment,
    AppointmentDay,
    AppointmentService,
    OneOffAvailabilityWindow,
    UnavailabilityPeriod,
    WeeklyAvailabilityWindow,
)
from apps.showcase_site.appointments.services import BookingOutcome, BookingResult
from apps.showcase_site.diensten.models import Service

from .helpers import (
    GOOGLE_ADDRESS,
    GOOGLE_PLACE_ID,
    add_day_window,
    future_date,
    google_location_provider,
    local_start,
    make_appointment,
    make_service,
)


PRIVATE_HEADERS = {
    'X-Robots-Tag': 'noindex, nofollow, noarchive',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'same-origin',
}


class BookingViewTests(TestCase):
    host = 'example.com'

    def assert_private(self, response):
        for header, value in PRIVATE_HEADERS.items():
            self.assertEqual(response[header], value)

    def setUp(self):
        Service.objects.all().delete()
        self.service = make_service(duration=60)
        self.local_date = future_date()
        add_day_window(self.local_date, time(9), time(17))
        self.start = local_start(self.local_date, 10)

    def post(self, data, *, follow=False):
        data = data.copy()
        if data.get('step') == 'services' and data.get('action') == 'continue':
            data.setdefault('vehicle_make_model', 'Volkswagen Golf')
        return self.client.post(
            reverse('showcase_site:booking'),
            data,
            HTTP_HOST=self.host,
            follow=follow,
        )

    def reach_review(self):
        steps = (
            {
                'step': 'services',
                'action': 'continue',
                'services': [self.service.pk],
                'vehicle_type': Appointment.VehicleType.SMALL_CAR,
            },
            {
                'step': 'vehicle_date',
                'action': 'continue',
                'date': self.local_date.isoformat(),
                'starts_at': self.start.isoformat(),
            },
            {
                'step': 'customer',
                'action': 'continue',
                'customer_name': '  Jan Janssens  ',
                'customer_email': 'jan@example.com',
                'customer_phone': '0470 00 00 00',
                'google_place_id': GOOGLE_PLACE_ID,
                'google_place_display': GOOGLE_ADDRESS,
                'customer_notes': '<strong>geen HTML</strong>',
            },
        )
        for data in steps:
            with google_location_provider():
                response = self.post(data)
            self.assertEqual(response.status_code, 302)
            self.assert_private(response)
        return self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

    def test_empty_services_state_and_all_booking_responses_are_private(self):
        self.service.is_published = False
        self.service.save()
        response = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'showcase_site/appointments/booking.html')
        self.assertContains(response, 'Online boeken is tijdelijk niet beschikbaar')
        self.assertContains(response, reverse('showcase_site:contact'))
        self.assert_private(response)

    def test_services_page_uses_compact_service_cards_and_simple_intro(self):
        make_service(name='Waxbehandeling', category=Service.Category.EXTRA)
        response = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Bekijk al onze')
        self.assertContains(response, f'href="{reverse("showcase_site:services")}"', html=False)
        self.assertContains(response, f'href="{reverse("showcase_site:prices")}"', html=False)
        self.assertNotContains(response, 'Stap 1 van 5: Diensten en voertuig')
        self.assertContains(response, 'vanaf €50')
        self.assertContains(response, 'booking-duration-icon', html=False)
        self.assertContains(response, '~ 60 min')
        self.assertNotContains(response, 'Ongeveer')
        self.assertNotContains(response, 'minuten')
        self.assertContains(response, 'booking-label-icon--sparkle', html=False)
        self.assertContains(response, 'booking-label-icon--hand', html=False)
        self.assert_private(response)

    def test_site_entry_route_restarts_an_existing_draft_at_step_one(self):
        self.post({
            'step': 'services',
            'action': 'continue',
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })
        old_nonce = self.client.session['showcase_booking_draft']['submission_nonce']

        response = self.client.get(
            reverse('showcase_site:booking_start'),
            HTTP_HOST=self.host,
        )

        self.assertRedirects(
            response,
            reverse('showcase_site:booking'),
            fetch_redirect_response=False,
        )
        self.assert_private(response)
        state = self.client.session['showcase_booking_draft']
        self.assertEqual(state['current_step'], 'services')
        self.assertEqual(state['data'], {})
        self.assertNotEqual(state['submission_nonce'], old_nonce)

    def test_extra_services_are_disabled_until_a_premium_service_is_selected(self):
        extra = make_service(name='Waxbehandeling', category=Service.Category.EXTRA)

        initial = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        self.assertContains(
            initial,
            f'id="service-{extra.pk}" type="checkbox"',
            html=False,
        )
        self.assertContains(
            initial,
            f'id="service-{extra.pk}" type="checkbox" name="services" '
            f'value="{extra.pk}" data-service-category="extra" disabled',
            html=False,
        )

        premium = self.post({
            'step': 'services',
            'action': 'continue',
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })
        self.assertEqual(premium.status_code, 302)

    def test_vehicle_is_on_services_step_and_date_reveals_times_on_same_step(self):
        initial = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)
        self.assertContains(initial, 'Selecteer een type voertuig:', html=False)
        self.assertContains(initial, 'name="vehicle_make_model"', html=False)
        self.assertContains(
            initial,
            'placeholder="Voer het merk en model van uw auto in."',
            html=False,
        )
        self.assertContains(initial, 'maxlength="50"', html=False)

        first = self.post({
            'step': 'services',
            'action': 'continue',
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })

        self.assertEqual(first.status_code, 302)
        second = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)
        self.assertContains(second, 'Bekijk al onze')
        self.assertNotContains(second, 'Stap 2 van 5: Datum en tijdstip')
        self.assertContains(second, 'name="date"', html=False)
        self.assertContains(second, 'booking-section-label', html=False)
        self.assertContains(second, '<circle cx="12" cy="12" r="9"', html=False)
        self.assertNotContains(second, 'Voertuigtype')

        date_only = self.post({
            'step': 'vehicle_date',
            'action': 'continue',
            'date': self.local_date.isoformat(),
        })

        self.assertEqual(date_only.status_code, 200)
        self.assertContains(date_only, 'name="starts_at"', html=False)
        self.assertContains(date_only, self.start.strftime('%H:%M'))
        self.assertEqual(
            self.client.session['showcase_booking_draft']['current_step'],
            'vehicle_date',
        )

    def test_entering_date_step_from_services_clears_stored_date_and_time(self):
        session = self.client.session
        session['showcase_booking_draft'] = {
            'current_step': 'services',
            'data': {
                'service_ids': [self.service.pk],
                'duration_minutes': self.service.duration_minutes,
                'vehicle_type': Appointment.VehicleType.SMALL_CAR,
                'date': self.local_date.isoformat(),
                'starts_at': self.start.isoformat(),
            },
            'submission_nonce': 'stale-test-nonce',
        }
        session.save()

        response = self.post({
            'step': 'services',
            'action': 'continue',
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })

        self.assertEqual(response.status_code, 302)
        state = self.client.session['showcase_booking_draft']
        self.assertEqual(state['current_step'], 'vehicle_date')
        self.assertNotIn('date', state['data'])
        self.assertNotIn('starts_at', state['data'])

    def test_returning_from_customer_clears_selected_date_and_time(self):
        self.post({
            'step': 'services',
            'action': 'continue',
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })
        self.post({
            'step': 'vehicle_date',
            'action': 'continue',
            'date': self.local_date.isoformat(),
            'starts_at': self.start.isoformat(),
        })

        response = self.post({
            'step': 'customer',
            'action': 'back',
        })

        self.assertEqual(response.status_code, 302)
        state = self.client.session['showcase_booking_draft']
        self.assertEqual(state['current_step'], 'vehicle_date')
        self.assertNotIn('date', state['data'])
        self.assertNotIn('starts_at', state['data'])

    def test_extra_services_cannot_be_submitted_without_a_premium_service(self):
        extra = make_service(name='Waxbehandeling', category=Service.Category.EXTRA)

        response = self.post({
            'step': 'services',
            'action': 'continue',
            'services': [extra.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Kies minstens één premium behandeling')
        self.assertEqual(self.client.session['showcase_booking_draft']['current_step'], 'services')

    def test_flow_uses_prg_visible_semantics_and_escaped_customer_data(self):
        review = self.reach_review()

        self.assertEqual(review.status_code, 200)
        self.assertContains(review, '<h1 id="booking-title">Maak een afspraak</h1>', html=True)
        self.assertContains(review, 'Bekijk al onze')
        self.assertNotContains(review, 'Stap 4 van 5: Controleren')
        self.assertContains(review, 'aria-current="step"', html=False)
        self.assertContains(review, '<label for="id_terms_accepted">', html=False)
        self.assertContains(review, 'Algemene Voorwaarden')
        self.assertContains(review, GOOGLE_ADDRESS)
        self.assertNotContains(review, '<strong>geen HTML</strong>', html=False)
        self.assert_private(review)

        session_data = self.client.session['showcase_booking_draft']['data']
        self.assertEqual(session_data['customer_name'], 'Jan Janssens')
        self.assertEqual(session_data['customer_notes'], '<strong>geen HTML</strong>')

    def test_stale_post_does_not_mutate_current_step(self):
        self.post({
            'step': 'services',
            'action': 'continue',
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })
        stale = self.post({
            'step': 'services',
            'action': 'continue',
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })

        self.assertEqual(stale.status_code, 302)
        self.assertEqual(
            self.client.session['showcase_booking_draft']['current_step'],
            'vehicle_date',
        )

    def test_stale_restart_does_not_clear_the_current_draft(self):
        self.post({
            'step': 'services',
            'action': 'continue',
            'services': [self.service.pk],
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
        })

        stale = self.post({'step': 'services', 'action': 'restart'})
        state = self.client.session['showcase_booking_draft']

        self.assertEqual(stale.status_code, 302)
        self.assertEqual(state['current_step'], 'vehicle_date')
        self.assertEqual(state['data']['service_ids'], [self.service.pk])

    def test_service_error_link_has_a_target_when_only_extra_services_exist(self):
        self.service.category = Service.Category.EXTRA
        self.service.save()

        response = self.post({'step': 'services', 'action': 'continue'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="#booking-services"', html=False)
        self.assertContains(response, 'id="booking-services"', html=False)
        self.assertContains(response, 'id="id_services_error"', html=False)
        self.assertContains(response, 'aria-describedby="id_services_error"', html=False)

    def test_restart_clears_pii_and_rotates_nonce(self):
        self.reach_review()
        old_nonce = self.client.session['showcase_booking_draft']['submission_nonce']
        response = self.post({'step': 'review', 'action': 'restart'})
        state = self.client.session['showcase_booking_draft']

        self.assertEqual(response.status_code, 302)
        self.assertEqual(state['current_step'], 'services')
        self.assertEqual(state['data'], {})
        self.assertNotEqual(state['submission_nonce'], old_nonce)

    def test_final_submission_uses_integrated_specialists(self):
        self.reach_review()
        response = self.post({
            'step': 'review',
            'action': 'continue',
            'terms_accepted': 'on',
            'photo_consent': 'on',
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Appointment.objects.count(), 1)
        appointment = Appointment.objects.get()
        self.assertTrue(appointment.photo_consent)
        self.assertEqual(appointment.photo_consent_snapshot, str(PHOTO_CONSENT_TEXT))
        self.assertIsNotNone(appointment.photo_consented_at)
        self.assertEqual(
            appointment.photo_consent_source,
            Appointment.PhotoConsentSource.BOOKING_FORM,
        )
        self.assertEqual(response['Location'], reverse('showcase_site:booking_confirmation'))
        self.assert_private(response)

    def test_review_terms_error_is_rendered_beside_the_checkbox(self):
        self.reach_review()

        response = self.post({'step': 'review', 'action': 'continue'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="id_terms_accepted_error"', html=False)
        self.assertContains(response, 'aria-describedby="id_terms_accepted_error"', html=False)
        self.assertContains(response, 'U moet de Algemene Voorwaarden aanvaarden.')

    def test_discount_can_be_applied_without_accepting_terms(self):
        self.reach_review()

        response = self.post({
            'step': 'review',
            'action': 'apply_discount',
            'discount_code': 'not-a-real-code',
            'photo_consent': 'on',
        })
        state = self.client.session['showcase_booking_draft']

        self.assertEqual(response.status_code, 302)
        self.assertEqual(state['current_step'], 'review')
        self.assertEqual(state['data']['discount_code_input'], 'NOT-A-REAL-CODE')
        self.assertTrue(state['data']['photo_consent'])
        self.assertNotIn('terms_accepted', state['data'])
        self.assertEqual(Appointment.objects.count(), 0)

    def test_unpublished_service_returns_to_selection_without_dropping_customer_pii(self):
        self.reach_review()
        self.service.is_published = False
        self.service.save()

        response = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)
        state = self.client.session['showcase_booking_draft']

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Uw dienstenkeuze is gewijzigd')
        self.assertEqual(state['current_step'], 'services')
        self.assertNotIn('service_ids', state['data'])
        self.assertNotIn('starts_at', state['data'])
        self.assertEqual(state['data']['customer_email'], 'jan@example.com')

    @patch(
        'apps.showcase_site.appointments.views.integrations.accept_owner_notification',
        return_value=NotificationAcceptance(accepted=True),
    )
    @patch(
        'apps.showcase_site.appointments.views.integrations.prepare_final_submission',
        return_value=FinalSubmissionPreparation(
            IntegrationReadiness.READY,
            location_result={'one_way_distance_metres': 5000},
        ),
    )
    def test_integrated_success_creates_once_clears_draft_and_confirms_once(
        self,
        _prepare,
        _notify,
    ):
        self.reach_review()
        submitted = self.post({
            'step': 'review',
            'action': 'continue',
            'terms_accepted': 'on',
        })

        self.assertEqual(submitted.status_code, 302)
        self.assertEqual(submitted['Location'], reverse('showcase_site:booking_confirmation'))
        self.assertEqual(Appointment.objects.count(), 1)
        self.assertFalse(Appointment.objects.get().photo_consent)
        self.assertNotIn('showcase_booking_draft', self.client.session)
        self.assert_private(submitted)

        confirmation = self.client.get(submitted['Location'], HTTP_HOST=self.host)
        self.assertContains(confirmation, 'Uw afspraak is bevestigd.')
        self.assertContains(confirmation, '€50,00')
        self.assertContains(confirmation, self.service.name)
        self.assertContains(confirmation, 'Kleine wagen — Volkswagen Golf')
        self.assertContains(confirmation, self.start.strftime('%H:%M'))
        self.assertNotContains(confirmation, 'Jan Janssens')
        self.assert_private(confirmation)
        repeated = self.client.get(submitted['Location'], HTTP_HOST=self.host)
        self.assertEqual(repeated.status_code, 302)
        self.assertEqual(repeated['Location'], reverse('showcase_site:booking'))

    @patch(
        'apps.showcase_site.appointments.views.integrations.accept_owner_notification',
        side_effect=(
            NotificationAcceptance(accepted=False, retryable=True),
            NotificationAcceptance(accepted=True),
        ),
    )
    @patch(
        'apps.showcase_site.appointments.views.integrations.prepare_final_submission',
        return_value=FinalSubmissionPreparation(
            IntegrationReadiness.READY,
            location_result={'one_way_distance_metres': 5000},
        ),
    )
    def test_notification_failure_keeps_one_booking_and_retries_without_session_pii(
        self,
        _prepare,
        notify,
    ):
        self.reach_review()
        failed = self.post({
            'step': 'review',
            'action': 'continue',
            'terms_accepted': 'on',
        })

        self.assertEqual(failed.status_code, 302)
        self.assertEqual(Appointment.objects.count(), 1)
        self.assertNotIn('showcase_booking_draft', self.client.session)

        retry_page = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)
        self.assertContains(retry_page, 'Uw afspraakgegevens zijn veilig bewaard.')
        self.assertNotContains(retry_page, 'jan@example.com')

        recovered = self.post({'action': 'retry_notification'})
        self.assertEqual(recovered.status_code, 302)
        self.assertEqual(recovered['Location'], reverse('showcase_site:booking_confirmation'))
        self.assertEqual(Appointment.objects.count(), 1)
        self.assertEqual(notify.call_count, 2)

    @patch('apps.showcase_site.appointments.views.integrations.accept_owner_notification')
    @patch(
        'apps.showcase_site.appointments.views.integrations.prepare_final_submission',
        return_value=FinalSubmissionPreparation(
            IntegrationReadiness.READY,
            location_result={'one_way_distance_metres': 5000},
        ),
    )
    @patch(
        'apps.showcase_site.appointments.views.create_confirmed_appointment',
        return_value=BookingResult(BookingOutcome.RATE_LIMITED, error='rate_limited'),
    )
    def test_final_booking_rate_limit_is_recoverable_and_sends_no_email(
        self,
        _create,
        _prepare,
        notify,
    ):
        self.reach_review()

        response = self.post({
            'step': 'review',
            'action': 'continue',
            'terms_accepted': 'on',
        })

        self.assertEqual(response.status_code, 429)
        self.assertContains(response, 'Er zijn tijdelijk te veel boekingsaanvragen', status_code=429)
        self.assertFalse(Appointment.objects.exists())
        self.assertEqual(
            self.client.session['showcase_booking_draft']['current_step'],
            'review',
        )
        notify.assert_not_called()

    @patch(
        'apps.showcase_site.appointments.views.integrations.prepare_final_submission',
        return_value=FinalSubmissionPreparation(IntegrationReadiness.READY),
    )
    @patch(
        'apps.showcase_site.appointments.views.create_confirmed_appointment',
        return_value=BookingResult(BookingOutcome.SLOT_UNAVAILABLE),
    )
    def test_slot_loss_returns_to_time_and_preserves_customer_values(self, _create, _prepare):
        self.reach_review()
        response = self.post({
            'step': 'review',
            'action': 'continue',
            'terms_accepted': 'on',
        })
        state = self.client.session['showcase_booking_draft']

        self.assertEqual(response.status_code, 302)
        self.assertEqual(state['current_step'], 'vehicle_date')
        self.assertNotIn('starts_at', state['data'])
        self.assertEqual(state['data']['customer_email'], 'jan@example.com')
        self.assertFalse(Appointment.objects.exists())

    def test_booking_route_is_not_available_on_an_unrelated_host(self):
        response = self.client.get(reverse('showcase_site:booking'), HTTP_HOST='other.example.test')
        self.assertEqual(response.status_code, 404)

    def test_booking_and_confirmation_reject_unsupported_methods_privately(self):
        booking = self.client.put(reverse('showcase_site:booking'), HTTP_HOST=self.host)
        confirmation = self.client.post(
            reverse('showcase_site:booking_confirmation'),
            HTTP_HOST=self.host,
        )

        self.assertEqual(booking.status_code, 405)
        self.assertEqual(confirmation.status_code, 405)
        self.assert_private(booking)
        self.assert_private(confirmation)


class AppointmentAdminTests(TestCase):
    def setUp(self):
        Service.objects.all().delete()
        self.user = get_user_model().objects.create_user(
            username='showcase-appointments',
            is_staff=True,
            is_active=True,
        )
        self.user.groups.add(Group.objects.create(name='Showcase site'))
        device = TOTPDevice.objects.create(user=self.user, name='default', confirmed=True)
        self.client.force_login(self.user)
        session = self.client.session
        session[DEVICE_ID_SESSION_KEY] = device.persistent_id
        session.save()
        self.service = make_service()
        self.local_date = future_date()
        add_day_window(self.local_date)
        self.appointment = make_appointment(
            self.service,
            starts_at=local_start(self.local_date, 10),
            submission_hash='f' * 64,
        )

    def test_every_appointment_model_is_registered_only_on_dedicated_admin(self):
        models = (
            WeeklyAvailabilityWindow,
            OneOffAvailabilityWindow,
            UnavailabilityPeriod,
            AppointmentDay,
            Appointment,
            AppointmentService,
        )
        for model in models:
            with self.subTest(model=model.__name__):
                self.assertIn(model, showcase_admin_site._registry)
                self.assertNotIn(model, admin.site._registry)
                self.assertNotIn(model, dev_admin_site._registry)

    def test_owner_can_view_read_only_details_cancel_and_reschedule(self):
        change_url = reverse(
            'showcase_admin:showcase_site_appointments_appointment_change',
            args=(self.appointment.pk,),
        )
        detail = self.client.get(change_url, HTTP_HOST='admin.example.test')
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, self.appointment.customer_email)
        self.assertContains(detail, self.service.name)
        self.assertContains(detail, f'{self.local_date:%d/%m/%Y} 10:00')
        self.assertNotContains(detail, 'name="customer_email"', html=False)
        self.assertContains(detail, 'name="photo_consent"', html=False)
        self.assertContains(detail, 'name="photo_consent_text"', html=False)
        self.assertContains(detail, 'name="photo_consent_change_note"', html=False)
        self.assertContains(detail, 'Afspraak verplaatsen')
        self.assertContains(detail, 'Afspraak annuleren')

        new_start = local_start(self.local_date, 13)
        reschedule_url = reverse(
            'showcase_admin:showcase_site_appointments_appointment_reschedule',
            args=(self.appointment.pk,),
        )
        moved = self.client.post(
            reschedule_url,
            {'date': self.local_date.isoformat(), 'time': new_start.strftime('%H:%M')},
            HTTP_HOST='admin.example.test',
        )
        self.assertEqual(moved.status_code, 302)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.starts_at, new_start)

        cancel_url = reverse(
            'showcase_admin:showcase_site_appointments_appointment_cancel',
            args=(self.appointment.pk,),
        )
        confirmation = self.client.get(cancel_url, HTTP_HOST='admin.example.test')
        self.assertEqual(confirmation.status_code, 200)
        self.assertEqual(self.appointment.status, Appointment.Status.CONFIRMED)
        cancelled = self.client.post(cancel_url, HTTP_HOST='admin.example.test')
        self.assertEqual(cancelled.status_code, 302)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.status, Appointment.Status.CANCELLED)

    def test_owner_can_filter_and_update_photo_consent_only(self):
        opted_in = make_appointment(
            self.service,
            starts_at=local_start(self.local_date, 12),
            submission_hash='e' * 64,
        )
        opted_in.photo_consent = True
        opted_in.photo_consent_snapshot = str(PHOTO_CONSENT_TEXT)
        opted_in.photo_consented_at = opted_in.created_at
        opted_in.photo_consent_source = Appointment.PhotoConsentSource.BOOKING_FORM
        opted_in.save(
            update_fields=(
                'photo_consent',
                'photo_consent_snapshot',
                'photo_consented_at',
                'photo_consent_source',
                'updated_at',
            )
        )
        changelist_url = reverse(
            'showcase_admin:showcase_site_appointments_appointment_changelist'
        )

        filtered = self.client.get(
            changelist_url,
            {'photo_consent__exact': '1'},
            HTTP_HOST='admin.example.test',
        )

        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(list(filtered.context['cl'].result_list), [opted_in])

        change_url = reverse(
            'showcase_admin:showcase_site_appointments_appointment_change',
            args=(self.appointment.pk,),
        )
        service_snapshot = self.appointment.service_snapshots.get()
        inline_data = {
            'service_snapshots-TOTAL_FORMS': '1',
            'service_snapshots-INITIAL_FORMS': '1',
            'service_snapshots-MIN_NUM_FORMS': '0',
            'service_snapshots-MAX_NUM_FORMS': '1000',
            'service_snapshots-0-id': str(service_snapshot.pk),
            'service_snapshots-0-appointment': str(self.appointment.pk),
        }
        manual_consent_text = (
            'Ik geef toestemming om de foto\'s van mijn wagen op de website te gebruiken.'
        )
        enabled = self.client.post(
            change_url,
            {
                **inline_data,
                'photo_consent': 'on',
                'photo_consent_text': manual_consent_text,
                'photo_consent_change_note': 'Telefonisch bevestigd door de klant.',
                '_save': 'Opslaan',
            },
            HTTP_HOST='admin.example.test',
        )
        self.assertEqual(enabled.status_code, 302)
        self.appointment.refresh_from_db()
        self.assertTrue(self.appointment.photo_consent)
        self.assertEqual(
            self.appointment.photo_consent_source,
            Appointment.PhotoConsentSource.OWNER_RECORDED,
        )
        self.assertEqual(
            self.appointment.photo_consent_snapshot,
            manual_consent_text,
        )
        self.assertIsNotNone(self.appointment.photo_consented_at)
        self.assertIsNone(self.appointment.photo_consent_withdrawn_at)
        self.assertIn(
            'toestemming vastgelegd door showcase-appointments',
            self.appointment.photo_consent_change_log,
        )
        self.assertIn(
            'Telefonisch bevestigd door de klant.',
            self.appointment.photo_consent_change_log,
        )
        self.assertIn(
            'Bron: door de eigenaar vastgelegd.',
            self.appointment.photo_consent_change_log,
        )
        self.assertIn(
            manual_consent_text,
            self.appointment.photo_consent_change_log,
        )

        disabled = self.client.post(
            change_url,
            {
                **inline_data,
                'photo_consent_change_note': 'Intrekking per e-mail ontvangen.',
                '_save': 'Opslaan',
            },
            HTTP_HOST='admin.example.test',
        )
        self.assertEqual(disabled.status_code, 302)
        self.appointment.refresh_from_db()
        self.assertFalse(self.appointment.photo_consent)
        self.assertIsNotNone(self.appointment.photo_consent_withdrawn_at)
        self.assertIn(
            'toestemming ingetrokken door showcase-appointments',
            self.appointment.photo_consent_change_log,
        )
        self.assertIn(
            'Intrekking per e-mail ontvangen.',
            self.appointment.photo_consent_change_log,
        )

        renewed_consent_text = (
            'Ik geef toestemming om de foto\'s van mijn wagen op sociale media te gebruiken.'
        )
        renewed = self.client.post(
            change_url,
            {
                **inline_data,
                'photo_consent': 'on',
                'photo_consent_text': renewed_consent_text,
                'photo_consent_change_note': 'Opnieuw telefonisch bevestigd.',
                '_save': 'Opslaan',
            },
            HTTP_HOST='admin.example.test',
        )
        self.assertEqual(renewed.status_code, 302)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.photo_consent_snapshot, renewed_consent_text)
        self.assertIn(manual_consent_text, self.appointment.photo_consent_change_log)
        self.assertIn(renewed_consent_text, self.appointment.photo_consent_change_log)

    def test_owner_must_record_evidence_when_changing_photo_consent(self):
        change_url = reverse(
            'showcase_admin:showcase_site_appointments_appointment_change',
            args=(self.appointment.pk,),
        )
        service_snapshot = self.appointment.service_snapshots.get()

        response = self.client.post(
            change_url,
            {
                'photo_consent': 'on',
                'service_snapshots-TOTAL_FORMS': '1',
                'service_snapshots-INITIAL_FORMS': '1',
                'service_snapshots-MIN_NUM_FORMS': '0',
                'service_snapshots-MAX_NUM_FORMS': '1000',
                'service_snapshots-0-id': str(service_snapshot.pk),
                'service_snapshots-0-appointment': str(self.appointment.pk),
                '_save': 'Opslaan',
            },
            HTTP_HOST='admin.example.test',
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Noteer hoe de klant deze toestemming gaf of introk.')
        self.assertContains(response, 'Bewaar de exacte tekst waarmee de klant instemde.')
        self.appointment.refresh_from_db()
        self.assertFalse(self.appointment.photo_consent)
        self.assertEqual(self.appointment.photo_consent_change_log, '')

    def test_wrong_host_cannot_update_photo_consent(self):
        change_url = reverse(
            'showcase_admin:showcase_site_appointments_appointment_change',
            args=(self.appointment.pk,),
        )

        response = self.client.post(
            change_url,
            {
                'photo_consent': 'on',
                'photo_consent_change_note': 'Telefonisch bevestigd.',
                '_save': 'Opslaan',
            },
            HTTP_HOST='admin.example.test',
        )

        self.assertNotEqual(response.status_code, 302)
        self.appointment.refresh_from_db()
        self.assertFalse(self.appointment.photo_consent)

        session = self.client.session
        session.pop(DEVICE_ID_SESSION_KEY, None)
        session.save()
        self.client.post(
            change_url,
            {
                'photo_consent': 'on',
                'photo_consent_change_note': 'Telefonisch bevestigd.',
                '_save': 'Opslaan',
            },
            HTTP_HOST='admin.example.test',
        )
        self.appointment.refresh_from_db()
        self.assertFalse(self.appointment.photo_consent)

    def test_unverified_or_wrong_host_cannot_reach_appointment_actions(self):
        cancel_url = reverse(
            'showcase_admin:showcase_site_appointments_appointment_cancel',
            args=(self.appointment.pk,),
        )
        self.assertNotEqual(
            self.client.get(cancel_url, HTTP_HOST='admin.example.test').status_code,
            200,
        )
        session = self.client.session
        session.pop(DEVICE_ID_SESSION_KEY, None)
        session.save()
        self.assertNotEqual(
            self.client.get(cancel_url, HTTP_HOST='admin.example.test').status_code,
            200,
        )

    def test_one_off_changelist_shows_short_weekday_with_date(self):
        OneOffAvailabilityWindow.objects.create(
            date=self.local_date,
            starts_at=time(14),
            ends_at=time(16),
        )
        changelist_url = reverse(
            'showcase_admin:showcase_site_appointments_oneoffavailabilitywindow_changelist'
        )

        response = self.client.get(changelist_url, HTTP_HOST='admin.example.test')

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'{("Ma", "Di", "Woe", "Do", "Vr", "Za", "Zo")[self.local_date.weekday()]}, '
            f'{self.local_date.day} '
            f'{("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[self.local_date.month - 1]} '
            f'{self.local_date.year}',
            html=False,
        )

    def test_follow_up_withdrawal_is_post_only_idempotent_and_admin_bound(self):
        self.appointment.follow_up_opted_in = True
        self.appointment.follow_up_due_at = self.appointment.starts_at + timedelta(days=42)
        self.appointment.save(update_fields=('follow_up_opted_in', 'follow_up_due_at', 'updated_at'))
        withdraw_url = reverse(
            'showcase_admin:showcase_site_appointments_appointment_withdraw_follow_up',
            args=(self.appointment.pk,),
        )

        self.assertEqual(
            self.client.get(withdraw_url, HTTP_HOST='admin.example.test').status_code,
            405,
        )
        first = self.client.post(withdraw_url, HTTP_HOST='admin.example.test')
        second = self.client.post(withdraw_url, HTTP_HOST='admin.example.test')

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.appointment.refresh_from_db()
        self.assertFalse(self.appointment.follow_up_opted_in)
        self.assertIsNone(self.appointment.follow_up_due_at)
        self.assertIsNotNone(self.appointment.follow_up_withdrawn_at)
