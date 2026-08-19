from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from django.utils import timezone


class LocationRouteResult(Protocol):
    normalized_address: str
    selection_fingerprint: str
    one_way_distance_metres: int
    round_trip_distance_metres: int
    calculated_at: datetime


class QuoteLineResult(Protocol):
    service_id: int
    unit_price: Decimal
    line_total: Decimal


class QuoteResult(Protocol):
    lines: tuple[QuoteLineResult, ...]
    duration_minutes: int
    round_trip_distance_km: Decimal
    travel_fee: Decimal
    discount_amount: Decimal
    estimated_total: Decimal
    calculated_at: datetime


class DiscountResult(Protocol):
    discount_amount: Decimal
    code_snapshot: str


class FollowUpResult(Protocol):
    opted_in: bool


class IntegrationReadiness(StrEnum):
    READY = 'ready'
    BLOCKED = 'blocked'
    RETRY = 'retry'


@dataclass(frozen=True)
class FinalSubmissionPreparation:
    """Result boundary for route, quote, discount, and follow-up specialists."""

    status: IntegrationReadiness
    location_result: LocationRouteResult | None = None
    quote_result: QuoteResult | None = None
    discount_result: DiscountResult | None = None
    follow_up_result: FollowUpResult | None = None
    error: str = ''

    @property
    def is_ready(self):
        return self.status is IntegrationReadiness.READY


@dataclass(frozen=True)
class NotificationAcceptance:
    """A truthful, idempotent owner-notification acceptance result."""

    accepted: bool
    retryable: bool = False
    error: str = ''


@dataclass(frozen=True)
class FollowUpPreparation:
    opted_in: bool


def prepare_final_submission(draft):
    from .services import calculate_combined_duration, calculate_discounted_quote

    selection = calculate_combined_duration(draft.service_ids)
    if not selection.is_valid:
        return FinalSubmissionPreparation(
            status=IntegrationReadiness.BLOCKED,
            error=selection.error,
        )
    quote = calculate_discounted_quote(
        selection.services,
        draft.vehicle_type,
        draft.route_result,
        entered_code=draft.discount_code or None,
        at=timezone.now(),
    )
    if not quote.is_valid:
        return FinalSubmissionPreparation(
            status=IntegrationReadiness.BLOCKED,
            location_result=draft.route_result,
            error=quote.error,
        )
    return FinalSubmissionPreparation(
        status=IntegrationReadiness.READY,
        location_result=draft.route_result,
        quote_result=quote.quote,
        discount_result=(
            {
                'amount': str(quote.quote.discount_amount),
                'code': quote.quote.discount_code,
            }
            if quote.quote.discount_code or quote.quote.discount_amount
            else None
        ),
        follow_up_result=FollowUpPreparation(bool(draft.follow_up_opted_in)),
    )


def accept_owner_notification(appointment):
    from .notifications import send_booking_notification

    result = send_booking_notification(appointment)
    return NotificationAcceptance(result.accepted, result.retryable, result.error)
