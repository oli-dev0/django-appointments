from datetime import time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.showcase_site.appointments.integrations import (
    FinalSubmissionPreparation,
    IntegrationReadiness,
    NotificationAcceptance,
)
from apps.showcase_site.appointments.location import LocationRouteResult, selection_fingerprint
from apps.showcase_site.appointments.models import Appointment, AppointmentService
from apps.showcase_site.appointments.pricing import quote_fingerprint
from apps.showcase_site.appointments.services import (
    BookingDraft,
    BookingOutcome,
    create_confirmed_appointment,
)
from apps.showcase_site.kortingscodes.models import DiscountCode

from .helpers import (
    GOOGLE_ADDRESS,
    GOOGLE_PLACE_ID,
    add_day_window,
    future_date,
    google_location_provider,
    local_start,
    make_service,
)


class QuotePersistenceTests(TestCase):
    def setUp(self):
        self.service = make_service(duration=60)
        DiscountCode.objects.create(
            code='SAVE5',
            discount_type='fixed',
            discount_value=5,
            max_uses=0,
            is_active=True,
            starts_on=timezone.localdate(),
            ends_on=timezone.localdate() + timedelta(days=14),
        )
        self.local_date = future_date()
        add_day_window(self.local_date, time(9), time(17))
        self.starts_at = local_start(self.local_date, 10)
        self.at = self.starts_at - timedelta(days=1)

    def draft(self, **overrides):
        values = {
            'service_ids': (self.service.pk,),
            'vehicle_type': Appointment.VehicleType.SMALL_CAR,
            'vehicle_make_model': 'Volkswagen Golf',
            'starts_at': self.starts_at,
            'customer_name': 'Jan Janssens',
            'customer_email': 'jan@example.com',
            'customer_phone': '0470',
            'customer_address': 'Voorbeeldstraat 1, Ninove',
            'terms_accepted': True,
            'route_result': {'one_way_distance_metres': 6250},
            'discount_code': 'SAVE5',
        }
        values.update(overrides)
        return BookingDraft(**values)

    def test_final_service_persists_immutable_quote_and_service_price_snapshots(self):
        result = create_confirmed_appointment(self.draft(), 'quote-1', at=self.at)

        self.assertEqual(result.outcome, BookingOutcome.CREATED)
        appointment = result.appointment
        self.assertEqual(appointment.service_subtotal, Decimal('50.00'))
        self.assertEqual(appointment.travel_distance_km, Decimal('12.500'))
        self.assertEqual(appointment.route_distance_metres, 6250)
        self.assertEqual(appointment.travel_fee, Decimal('4.38'))
        self.assertEqual(appointment.discount_amount, Decimal('5.00'))
        self.assertEqual(appointment.discount_code.code, 'SAVE5')
        self.assertEqual(appointment.discount_code_snapshot, 'SAVE5')
        self.assertEqual(appointment.estimated_total, Decimal('49.38'))
        self.assertEqual(appointment.quote_calculated_at, self.at)

        snapshot = appointment.service_snapshots.get()
        self.assertEqual(snapshot.unit_price, Decimal('50.00'))
        self.assertEqual(snapshot.line_total, Decimal('50.00'))

        self.service.price_small_car = Decimal('90.00')
        self.service.save(update_fields=('price_small_car', 'updated_at'))
        appointment.refresh_from_db()
        snapshot.refresh_from_db()
        self.assertEqual(appointment.estimated_total, Decimal('49.38'))
        self.assertEqual(snapshot.unit_price, Decimal('50.00'))

    def test_missing_or_invalid_route_and_discount_create_no_rows(self):
        missing_route = create_confirmed_appointment(
            self.draft(route_result=None),
            'quote-missing-route',
            at=self.at,
        )
        invalid_discount = create_confirmed_appointment(
            self.draft(discount_code='BROKEN'),
            'quote-invalid-discount',
            at=self.at,
        )

        self.assertEqual(missing_route.error, 'missing_route_result')
        self.assertEqual(invalid_discount.error, 'discount_code_unavailable')
        self.assertFalse(Appointment.objects.exists())
        self.assertFalse(AppointmentService.objects.exists())

    def test_quote_fingerprint_rejects_catalogue_or_route_changes_before_persistence(self):
        from apps.showcase_site.appointments.pricing import calculate_quote

        quote = calculate_quote(
            (self.service,),
            Appointment.VehicleType.SMALL_CAR,
            {'one_way_distance_metres': 6250},
            {'amount': Decimal('5.00'), 'code': 'SAVE5'},
        ).quote
        stale = create_confirmed_appointment(
            self.draft(quote_fingerprint=quote_fingerprint(quote), route_result={'one_way_distance_metres': 7000}),
            'quote-stale',
            at=self.at,
        )

        self.assertEqual(stale.error, 'quote_stale')
        self.assertFalse(Appointment.objects.exists())


class QuoteReviewResponseTests(TestCase):
    host = 'example.com'

    def setUp(self):
        self.service = make_service(duration=60)
        DiscountCode.objects.create(
            code='SAVE5',
            discount_type='fixed',
            discount_value=5,
            max_uses=0,
            is_active=True,
            starts_on=timezone.localdate(),
            ends_on=timezone.localdate() + timedelta(days=7),
        )
        self.local_date = future_date()
        add_day_window(self.local_date, time(9), time(17))
        self.start = local_start(self.local_date, 10)

    def post(self, data):
        data = data.copy()
        if data.get('step') == 'services' and data.get('action') == 'continue':
            data.setdefault('vehicle_make_model', 'Volkswagen Golf')
        return self.client.post(
            reverse('showcase_site:booking'),
            data,
            HTTP_HOST=self.host,
        )

    def reach_review(self):
        for data in (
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
                'customer_name': 'Jan Janssens',
                'customer_email': 'jan@example.com',
                'customer_phone': '0470',
                'google_place_id': GOOGLE_PLACE_ID,
                'google_place_display': GOOGLE_ADDRESS,
                'customer_notes': '',
            },
        ):
            with google_location_provider(one_way_metres=6250):
                self.assertEqual(self.post(data).status_code, 302)

    def add_validated_quote_inputs(self):
        session = self.client.session
        state = session['showcase_booking_draft']
        state['data']['discount_code_input'] = 'SAVE5'
        session['showcase_booking_draft'] = state
        session.save()

    def test_review_renders_complete_quote_values_and_required_copy(self):
        self.reach_review()
        self.add_validated_quote_inputs()

        response = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        self.assertContains(response, '€50,00')
        self.assertContains(response, '12,5 km')
        self.assertContains(response, '€4,38')
        self.assertContains(response, '€5,00')
        self.assertContains(response, '€49,38')
        self.assertContains(response, 'cash of Payconiq')
        self.assertContains(response, 'https://bosa.belgium.be/nl/news/het-staatsblad-kilometervergoeding-vanaf-1-juli-2026')
        self.assertContains(response, 'grootte en staat van de wagen')
        self.assertContains(response, self.start.strftime('%H:%M'))

    def test_route_failure_does_not_render_a_complete_estimate_or_submit_control(self):
        self.reach_review()
        session = self.client.session
        state = session['showcase_booking_draft']
        state['data'].pop('route')
        session['showcase_booking_draft'] = state
        session.save()

        response = self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        self.assertContains(response, 'De prijsraming is nog niet beschikbaar')
        self.assertContains(response, 'Neem contact op')
        self.assertNotContains(response, 'Geschat totaal')
        self.assertNotContains(response, 'Afspraak bevestigen')

    @patch(
        'apps.showcase_site.appointments.views.integrations.prepare_final_submission',
        return_value=FinalSubmissionPreparation(
            IntegrationReadiness.READY,
            location_result={'one_way_distance_metres': 6250},
            discount_result={'amount': Decimal('5.00'), 'code': 'SAVE5'},
        ),
    )
    @patch(
        'apps.showcase_site.appointments.views.integrations.accept_owner_notification',
        return_value=NotificationAcceptance(accepted=True),
    )
    def test_hidden_posted_quote_values_are_ignored(self, _notify, _prepare):
        self.reach_review()
        self.add_validated_quote_inputs()
        self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        response = self.post({
            'step': 'review',
            'action': 'continue',
            'terms_accepted': 'on',
            'discount_code': 'SAVE5',
            'service_subtotal': '0.00',
            'travel_distance_km': '0.00',
            'travel_fee': '0.00',
            'estimated_total': '0.00',
        })

        self.assertEqual(response.status_code, 302)
        appointment = Appointment.objects.get()
        self.assertEqual(appointment.service_subtotal, Decimal('50.00'))
        self.assertEqual(appointment.travel_distance_km, Decimal('12.500'))
        self.assertEqual(appointment.estimated_total, Decimal('49.38'))

    @patch(
        'apps.showcase_site.appointments.views.integrations.prepare_final_submission',
        return_value=FinalSubmissionPreparation(
            IntegrationReadiness.READY,
            location_result={'one_way_distance_metres': 6250},
            discount_result={'amount': Decimal('5.00'), 'code': 'SAVE5'},
        ),
    )
    def test_changed_discount_redirects_to_updated_quote_before_creation(self, _prepare):
        self.reach_review()
        session = self.client.session
        state = session['showcase_booking_draft']
        session['showcase_booking_draft'] = state
        session.save()
        self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        response = self.post({
            'step': 'review',
            'action': 'continue',
            'terms_accepted': 'on',
            'discount_code': 'save5',
        })

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Appointment.objects.exists())
        review = self.client.get(response['Location'], HTTP_HOST=self.host)
        self.assertContains(review, 'De prijsraming is bijgewerkt')
        self.assertContains(review, 'SAVE5')
        self.assertContains(review, '€49,38')

        confirmed = self.post({
            'step': 'review',
            'action': 'continue',
            'terms_accepted': 'on',
            'discount_code': 'SAVE5',
        })
        self.assertEqual(confirmed.status_code, 302)
        self.assertEqual(Appointment.objects.get().estimated_total, Decimal('49.38'))

    @patch(
        'apps.showcase_site.appointments.views.integrations.prepare_final_submission',
        return_value=FinalSubmissionPreparation(
            IntegrationReadiness.READY,
            location_result=LocationRouteResult(
                normalized_address=GOOGLE_ADDRESS,
                selection_fingerprint=selection_fingerprint(GOOGLE_PLACE_ID, GOOGLE_ADDRESS),
                one_way_distance_metres=7000,
                round_trip_distance_metres=14000,
                calculated_at=timezone.now(),
            ),
            discount_result={'amount': Decimal('5.00'), 'code': 'SAVE5'},
        ),
    )
    def test_fresh_route_change_redirects_to_updated_quote_before_creation(self, _prepare):
        self.reach_review()
        self.add_validated_quote_inputs()
        self.client.get(reverse('showcase_site:booking'), HTTP_HOST=self.host)

        response = self.post({
            'step': 'review',
            'action': 'continue',
            'terms_accepted': 'on',
            'discount_code': 'SAVE5',
        })

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Appointment.objects.exists())
        review = self.client.get(response['Location'], HTTP_HOST=self.host)
        self.assertContains(review, 'De prijsraming is bijgewerkt')
        self.assertContains(review, '14 km')
        self.assertContains(review, '€4,90')
