"""Reference URL wiring for a host site using the expected namespace."""

from django.urls import path

from appointments import views as appointment_views

app_name = 'showcase_site'

urlpatterns = [
    path('afspraak/start/', appointment_views.booking_start, name='booking_start'),
    path('afspraak/', appointment_views.booking, name='booking'),
    path(
        'afspraak/beschikbaarheid/',
        appointment_views.booking_availability,
        name='booking_availability',
    ),
    path(
        'afspraak/bevestigd/',
        appointment_views.booking_confirmation,
        name='booking_confirmation',
    ),
]

# The supplied templates also reverse these host-owned names:
# home, services, prices, contact, privacy, and terms.
