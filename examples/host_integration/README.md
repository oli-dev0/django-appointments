# Host Integration Reference

These snippets show the minimum appointments-specific wiring. They are intended
to be adapted inside an existing Django project, not run as a separate project.

## Integration order

1. Add `appointments.AppointmentsConfig` and Django Post Office to
   `INSTALLED_APPS`.
2. Provide the existing host contracts imported by the feature:
   `apps.showcase_site.diensten`, `apps.showcase_site.acties`,
   `apps.showcase_site.kortingscodes`, and `apps.showcase_site.admin_site`.
3. Add the values from `settings_example.py` through the host settings and
   environment layer.
4. Add the booking routes from `urls.py` under the `showcase_site` namespace.
5. Provide the host-owned `home`, `services`, `prices`, `contact`, `privacy`,
   and `terms` URL names used by the reference templates.
6. Run migrations and `collectstatic`, then configure the Post Office queue and
   `send_appointment_followups` schedules.

The app keeps the stable `showcase_site_appointments` label, so its existing
migrations and database relations do not change when the Python package is
installed as root-level `appointments`.
