from django.apps import AppConfig


class AppointmentsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'appointments'
    label = 'showcase_site_appointments'
    verbose_name = 'Appointments'
