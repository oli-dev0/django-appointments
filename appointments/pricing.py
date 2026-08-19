"""Pure pricing and travel-fee calculations for appointments."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from typing import Mapping


MONEY_QUANTUM = Decimal('0.01')
DISTANCE_QUANTUM = Decimal('0.001')
DISPLAY_DISTANCE_QUANTUM = Decimal('0.1')
TRAVEL_FREE_DISTANCE_KM = Decimal('10')
TRAVEL_RATE_PER_KM = Decimal('0.35')
METRES_PER_KILOMETRE = Decimal('1000')

SUPPORTED_VEHICLE_TYPES = frozenset({'small_car', 'family_break', 'suv_caddy'})
VEHICLE_PRICE_FIELDS = {
    'small_car': 'price_small_car',
    'family_break': 'price_family_break',
    'suv_caddy': 'price_suv_caddy',
}
PRICE_DISCLAIMER = (
    'De uiteindelijke prijs kan afhangen van de grootte en staat van de wagen. '
    'De weergegeven prijs is een schatting en kan worden aangepast nadat het voertuig is beoordeeld.'
)


class QuoteError(ValueError):
    """Raised only when a caller explicitly asks for an invalid quote value."""


@dataclass(frozen=True)
class EffectiveDiscount:
    """A validated discount result supplied by the discount integration.

    Eligibility, code lookup, and percentage/fixed-value rules belong to the
    discount integration. This boundary receives the resulting money amount
    so pricing never needs to query or trust a mutable discount row.
    """

    amount: Decimal
    code: str | None = None


@dataclass(frozen=True)
class QuoteLine:
    service_id: int
    service_name: str
    duration_minutes: int
    display_order: int
    unit_price: Decimal
    line_total: Decimal


@dataclass(frozen=True)
class Quote:
    lines: tuple[QuoteLine, ...]
    duration_minutes: int
    service_subtotal: Decimal
    one_way_distance_metres: int
    round_trip_distance_km: Decimal
    travel_fee: Decimal
    discount_amount: Decimal
    discount_code: str | None
    estimated_total: Decimal
    calculated_at: datetime

    @property
    def travel_distance_km(self):
        return self.round_trip_distance_km


@dataclass(frozen=True)
class QuoteCalculationResult:
    quote: Quote | None = None
    error: str = ''

    @property
    def is_valid(self):
        return self.quote is not None and not self.error

    @property
    def valid(self):
        return self.is_valid


@dataclass(frozen=True)
class QuoteSnapshot:
    """Database-ready values derived from one already-calculated quote."""

    appointment_fields: dict
    service_fields: tuple[dict, ...]


def _money(value, *, field_name):
    if isinstance(value, float):
        raise QuoteError(f'{field_name}_must_not_be_float')
    try:
        value = Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as error:
        raise QuoteError(f'invalid_{field_name}') from error
    if not value.is_finite():
        raise QuoteError(f'invalid_{field_name}')
    return value.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def _distance_metres(route_result):
    if route_result is None:
        raise QuoteError('missing_route_result')
    if isinstance(route_result, bool):
        raise QuoteError('invalid_route_result')
    if isinstance(route_result, int):
        distance = route_result
    elif isinstance(route_result, Mapping):
        if (
            route_result.get('is_valid') is False
            or route_result.get('error')
            or route_result.get('status') in {'invalid', 'stale', 'rate_limited', 'unavailable', 'failed'}
        ):
            raise QuoteError('invalid_route_result')
        distance = route_result.get('one_way_distance_metres')
    else:
        if (
            getattr(route_result, 'is_valid', True) is False
            or getattr(route_result, 'error', '')
            or getattr(route_result, 'status', '')
            in {'invalid', 'stale', 'rate_limited', 'unavailable', 'failed'}
        ):
            raise QuoteError('invalid_route_result')
        distance = getattr(route_result, 'one_way_distance_metres', None)
    if isinstance(distance, bool) or not isinstance(distance, int) or distance < 0:
        raise QuoteError('invalid_route_distance')
    return distance


def _discount_details(discount_result):
    if discount_result is None:
        return Decimal('0.00'), None
    if isinstance(discount_result, (Decimal, int)) and not isinstance(discount_result, bool):
        return _money(discount_result, field_name='discount_amount'), None
    if isinstance(discount_result, Mapping):
        amount = discount_result.get('discount_amount', discount_result.get('amount'))
        code = discount_result.get('code_snapshot', discount_result.get('code'))
    else:
        amount = getattr(discount_result, 'discount_amount', getattr(discount_result, 'amount', None))
        code = getattr(discount_result, 'code_snapshot', getattr(discount_result, 'code', None))
    if amount is None:
        raise QuoteError('invalid_discount_result')
    amount = _money(amount, field_name='discount_amount')
    if amount < 0:
        raise QuoteError('negative_discount_amount')
    if code is not None:
        code = str(code).strip() or None
    return amount, code


def _service_value(service, field_name):
    try:
        value = getattr(service, field_name)
        service_id = int(service.pk)
        service_name = str(service.name)
        duration = int(service.duration_minutes)
    except (AttributeError, TypeError, ValueError) as error:
        raise QuoteError('invalid_service') from error
    if duration <= 0:
        raise QuoteError('invalid_service_duration')
    price = _money(value, field_name='service_price')
    if price < 0:
        raise QuoteError('negative_service_price')
    return service_id, service_name, duration, price


def calculate_quote(
    services,
    vehicle_type,
    route_result=None,
    discount_result=None,
    *,
    route_distance_metres=None,
    effective_discount=None,
    discount=None,
    calculated_at=None,
):
    """Calculate one complete quote without database, request, or network I/O."""

    try:
        if route_result is not None and route_distance_metres is not None:
            raise QuoteError('duplicate_route_result')
        if route_result is None:
            route_result = route_distance_metres
        discount_aliases = [
            alias for alias in (effective_discount, discount) if alias is not None
        ]
        if discount_result is not None and discount_aliases:
            raise QuoteError('duplicate_discount_result')
        if len(discount_aliases) > 1:
            raise QuoteError('duplicate_discount_result')
        if discount_result is None and discount_aliases:
            discount_result = discount_aliases[0]
        if vehicle_type not in SUPPORTED_VEHICLE_TYPES:
            raise QuoteError('unsupported_vehicle_type')
        services = tuple(services)
        if not services:
            raise QuoteError('empty_services')
        one_way_distance_metres = _distance_metres(route_result)
        discount_amount, discount_code = _discount_details(discount_result)
        lines = []
        duration_minutes = 0
        subtotal = Decimal('0.00')
        price_field = VEHICLE_PRICE_FIELDS[vehicle_type]
        for display_order, service in enumerate(services, start=1):
            service_id, service_name, duration, unit_price = _service_value(service, price_field)
            line_total = unit_price
            lines.append(
                QuoteLine(
                    service_id=service_id,
                    service_name=service_name,
                    duration_minutes=duration,
                    display_order=display_order,
                    unit_price=unit_price,
                    line_total=line_total,
                )
            )
            duration_minutes += duration
            subtotal += line_total
        subtotal = subtotal.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
        round_trip_distance_km = (
            Decimal(one_way_distance_metres) / METRES_PER_KILOMETRE * Decimal('2')
        ).quantize(DISTANCE_QUANTUM, rounding=ROUND_HALF_UP)
        travel_fee = Decimal('0.00')
        if round_trip_distance_km > TRAVEL_FREE_DISTANCE_KM:
            travel_fee = (round_trip_distance_km * TRAVEL_RATE_PER_KM).quantize(
                MONEY_QUANTUM,
                rounding=ROUND_HALF_UP,
            )
        gross_total = subtotal + travel_fee
        if discount_amount > gross_total:
            raise QuoteError('discount_exceeds_total')
        estimated_total = (gross_total - discount_amount).quantize(
            MONEY_QUANTUM,
            rounding=ROUND_HALF_UP,
        )
        return QuoteCalculationResult(
            quote=Quote(
                lines=tuple(lines),
                duration_minutes=duration_minutes,
                service_subtotal=subtotal,
                one_way_distance_metres=one_way_distance_metres,
                round_trip_distance_km=round_trip_distance_km,
                travel_fee=travel_fee,
                discount_amount=discount_amount,
                discount_code=discount_code,
                estimated_total=estimated_total,
                calculated_at=calculated_at or datetime.now(timezone.utc),
            )
        )
    except QuoteError as error:
        return QuoteCalculationResult(error=str(error))


def build_quote_snapshot(quote, *, discount_code=None, calculated_at=None):
    """Map a quote to immutable Appointment and AppointmentService fields."""

    if not isinstance(quote, Quote):
        raise TypeError('build_quote_snapshot expects a Quote instance')
    return QuoteSnapshot(
        appointment_fields={
            'service_subtotal': quote.service_subtotal,
            'travel_distance_km': quote.round_trip_distance_km,
            'route_distance_metres': quote.one_way_distance_metres,
            'travel_fee': quote.travel_fee,
            'discount_amount': quote.discount_amount,
            'discount_code': discount_code,
            'discount_code_snapshot': quote.discount_code,
            'discount_type_snapshot': getattr(discount_code, 'discount_type', None),
            'discount_value_snapshot': getattr(discount_code, 'discount_value', None),
            'estimated_total': quote.estimated_total,
            'quote_calculated_at': calculated_at or quote.calculated_at,
        },
        service_fields=tuple(
            {
                'service_id': line.service_id,
                'service_name': line.service_name,
                'duration_minutes': line.duration_minutes,
                'display_order': line.display_order,
                'unit_price': line.unit_price,
                'line_total': line.line_total,
            }
            for line in quote.lines
        ),
    )


def quote_fingerprint(quote):
    """Return a stable, non-sensitive draft freshness token for one quote."""

    parts = [
        str(quote.duration_minutes),
        str(quote.service_subtotal),
        str(quote.one_way_distance_metres),
        str(quote.round_trip_distance_km),
        str(quote.travel_fee),
        str(quote.discount_amount),
        quote.discount_code or '',
    ]
    parts.extend(
        f'{line.service_id}:{line.unit_price}:{line.line_total}' for line in quote.lines
    )
    return sha256('|'.join(parts).encode('utf-8')).hexdigest()


def format_euro(value):
    """Format stored money for the current Belgian presentation."""

    money = _money(value, field_name='money')
    return f'€{money:.2f}'.replace('.', ',')


def format_kilometres(value):
    """Format kilometres with stable Belgian decimal punctuation."""

    distance = Decimal(value).quantize(DISPLAY_DISTANCE_QUANTUM, rounding=ROUND_HALF_UP)
    formatted = f'{distance:.1f}'.rstrip('0').rstrip('.')
    return f'{formatted.replace(".", ",")} km'
