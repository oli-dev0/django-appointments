from datetime import time, timedelta
from contextlib import contextmanager
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone

from apps.showcase_site.appointments.google_routes import CalculatedRoute
from apps.showcase_site.appointments.location import ResolvedPlace, selection_fingerprint
from apps.showcase_site.appointments.models import (
    Appointment,
    AppointmentDay,
    AppointmentService,
    WeeklyAvailabilityWindow,
)
from apps.showcase_site.appointments.selectors import localize_wall_time
from apps.showcase_site.diensten.models import Service


GOOGLE_PLACE_ID = 'ChIJTestDestination123456789'
GOOGLE_ORIGIN_PLACE_ID = 'ChIJTestOrigin1234567890123'
GOOGLE_ADDRESS = 'Voorbeeldstraat 1, 9400 Ninove'


def make_resolved_place(*, address=GOOGLE_ADDRESS, at=None):
    return ResolvedPlace(
        place_id=GOOGLE_PLACE_ID,
        normalized_address=address,
        selection_fingerprint=selection_fingerprint(GOOGLE_PLACE_ID, address),
        resolved_at=at or timezone.now(),
    )


@contextmanager
def google_location_provider(*, one_way_metres=5000, address=GOOGLE_ADDRESS):
    with (
        override_settings(
            SHOWCASE_GOOGLE_MAPS_SERVER_KEY='server-test-key',
            SHOWCASE_GOOGLE_ROUTES_ORIGIN_PLACE_ID=GOOGLE_ORIGIN_PLACE_ID,
        ),
        patch(
            'apps.showcase_site.appointments.google_places.GooglePlacesClient.resolve',
            return_value=make_resolved_place(address=address),
        ),
        patch(
            'apps.showcase_site.appointments.google_routes.GoogleRoutesClient.calculate',
            return_value=CalculatedRoute(one_way_metres, one_way_metres * 2),
        ),
    ):
        yield


def make_service(
    name='Interieurreiniging',
    *,
    duration=60,
    category=Service.Category.PREMIUM,
    published=True,
):
    return Service.objects.create(
        name=name,
        category=category,
        subtext='Volledige behandeling.',
        price_small_car='50.00',
        price_family_break='60.00',
        price_suv_caddy='70.00',
        duration_minutes=duration,
        is_published=published,
    )


def future_date(days=7):
    return timezone.localdate() + timedelta(days=days)


def add_day_window(local_date, start=time(9), end=time(17)):
    return WeeklyAvailabilityWindow.objects.create(
        weekday=local_date.weekday(),
        starts_at=start,
        ends_at=end,
    )


def local_start(local_date, hour=9, minute=0):
    return localize_wall_time(local_date, time(hour, minute))


def make_appointment(
    service,
    *,
    starts_at,
    duration=None,
    status=Appointment.Status.CONFIRMED,
    submission_hash='a' * 64,
):
    duration = duration or service.duration_minutes
    day, _created = AppointmentDay.objects.get_or_create(
        date=timezone.localtime(starts_at).date()
    )
    appointment = Appointment.objects.create(
        day=day,
        status=status,
        vehicle_type=Appointment.VehicleType.SMALL_CAR,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(minutes=duration),
        combined_duration_minutes=duration,
        customer_name='Jan Janssens',
        customer_email='jan@example.com',
        customer_phone='+32 470 00 00 00',
        customer_address='Voorbeeldstraat 1, Ninove',
        customer_notes='Voorzichtig met de kinderstoel.',
        terms_accepted_at=timezone.now(),
        submission_key_hash=submission_hash,
        cancelled_at=timezone.now() if status == Appointment.Status.CANCELLED else None,
    )
    AppointmentService.objects.create(
        appointment=appointment,
        service=service,
        service_name=service.name,
        duration_minutes=duration,
        display_order=1,
    )
    return appointment
