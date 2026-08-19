from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase

from apps.showcase_site.appointments.pricing import (
    TRAVEL_FREE_DISTANCE_KM,
    TRAVEL_RATE_PER_KM,
    calculate_quote,
    format_euro,
    format_kilometres,
)


def service(pk, name, *, small, family, suv, duration):
    return SimpleNamespace(
        pk=pk,
        name=name,
        price_small_car=Decimal(small),
        price_family_break=Decimal(family),
        price_suv_caddy=Decimal(suv),
        duration_minutes=duration,
    )


class PricingTests(SimpleTestCase):
    def setUp(self):
        self.services = (
            service(1, 'Interieur', small='50.00', family='60.00', suv='70.00', duration=45),
            service(2, 'Extra', small='12.50', family='15.00', suv='18.00', duration=30),
        )

    def test_each_vehicle_applies_its_price_to_every_line(self):
        expected = {
            'small_car': (Decimal('62.50'), ('50.00', '12.50')),
            'family_break': (Decimal('75.00'), ('60.00', '15.00')),
            'suv_caddy': (Decimal('88.00'), ('70.00', '18.00')),
        }
        for vehicle, (subtotal, line_prices) in expected.items():
            with self.subTest(vehicle=vehicle):
                result = calculate_quote(self.services, vehicle, {'one_way_distance_metres': 5000})

                self.assertTrue(result.is_valid, result.error)
                self.assertEqual(result.quote.duration_minutes, 75)
                self.assertEqual(result.quote.service_subtotal, subtotal)
                self.assertEqual(
                    tuple(line.unit_price for line in result.quote.lines),
                    tuple(Decimal(price) for price in line_prices),
                )

    def test_travel_threshold_is_round_trip_and_exactly_ten_is_free(self):
        at_threshold = calculate_quote(
            self.services,
            'small_car',
            {'one_way_distance_metres': 5000},
        ).quote
        above_threshold = calculate_quote(
            self.services,
            'small_car',
            {'one_way_distance_metres': 6250},
        ).quote

        self.assertEqual(at_threshold.round_trip_distance_km, TRAVEL_FREE_DISTANCE_KM)
        self.assertEqual(at_threshold.travel_fee, Decimal('0.00'))
        self.assertEqual(above_threshold.round_trip_distance_km, Decimal('12.500'))
        self.assertEqual(above_threshold.travel_fee, Decimal('4.38'))
        self.assertEqual(TRAVEL_RATE_PER_KM, Decimal('0.35'))

    def test_money_rounding_and_discount_total_are_decimal_only(self):
        result = calculate_quote(
            self.services,
            'small_car',
            {'one_way_distance_metres': 12350},
            {'amount': Decimal('5.25'), 'code': 'SAVE5'},
        )

        self.assertTrue(result.is_valid, result.error)
        self.assertEqual(result.quote.travel_fee, Decimal('8.65'))
        self.assertEqual(result.quote.discount_amount, Decimal('5.25'))
        self.assertEqual(result.quote.estimated_total, Decimal('65.90'))
        self.assertEqual(format_euro(result.quote.estimated_total), '€65,90')
        self.assertEqual(format_kilometres(result.quote.round_trip_distance_km), '24,7 km')
        self.assertEqual(format_kilometres(Decimal('12.345')), '12,3 km')

    def test_invalid_inputs_are_blocking_results(self):
        cases = (
            ('unsupported_vehicle_type', self.services, 'van', {'one_way_distance_metres': 1}, None),
            ('empty_services', (), 'small_car', {'one_way_distance_metres': 1}, None),
            ('missing_route_result', self.services, 'small_car', None, None),
            ('invalid_route_distance', self.services, 'small_car', {'one_way_distance_metres': -1}, None),
            ('invalid_discount_result', self.services, 'small_car', {'one_way_distance_metres': 1}, {'code': 'NO_AMOUNT'}),
            ('discount_exceeds_total', self.services, 'small_car', {'one_way_distance_metres': 1}, {'amount': Decimal('999.00')}),
        )
        for error, selected, vehicle, route, discount in cases:
            with self.subTest(error=error):
                result = calculate_quote(selected, vehicle, route, discount)
                self.assertFalse(result.is_valid)
                self.assertEqual(result.error, error)
