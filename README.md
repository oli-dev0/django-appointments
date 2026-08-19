# Django Appointments Showcase

A sanitized implementation example of a server-rendered Django appointment
workflow for a mobile service business.

## What it demonstrates

- Weekly and one-off availability with closures and daylight-saving handling
- Session-backed multi-step booking with server-side revalidation
- Transactional booking, immutable service snapshots, and duplicate protection
- Distance-based pricing through optional Google Places and Routes integrations
- Discount validation, queued email notifications, follow-up reminders, and
  auditable photo-consent state
- A restricted Django Admin workflow for copying availability, cancelling, and
  rescheduling appointments
- Privacy-oriented response headers, rate limits, and focused Django tests

The public interface is intentionally Dutch because localization is part of the
implemented example.

## Public boundary

This repository is a feature slice, not a standalone Django project. It includes
the appointments app, its migrations, templates, static assets, focused tests,
and current-state documentation. Project settings, URL configuration, the site
shell, deployment, authentication setup, and background-job scheduling are not
included.

The host project must provide:

- service models and price formatting under `apps.showcase_site.diensten`;
- announcement and discount-code models/selectors under
  `apps.showcase_site.acties` and `apps.showcase_site.kortingscodes`;
- a restricted `showcase_admin_site` and owner-only admin mixin;
- Django sessions, email delivery (the implementation uses Django Post Office),
  static files, templates, and URL names referenced by the views;
- `Europe/Brussels` as the project timezone, or an intentional adaptation of
  the scheduling and locale assumptions.

These dependencies remain explicit so the example stays faithful to the
production architecture instead of inventing a misleading standalone system.

## Integration outline

1. Copy the root [`appointments/`](appointments/) folder into the host project's
   `apps/showcase_site/appointments/` package and add
   `apps.showcase_site.appointments.AppointmentsConfig` to `INSTALLED_APPS`.
2. Provide or adapt the host contracts listed above.
3. Include the booking views in the host site's URL configuration.
4. Add the settings documented in
   [`docs/tech-backend-web-api.md`](docs/tech-backend-web-api.md#configuration)
   through the project's normal settings layer. Keep browser and server Google
   credentials separate.
5. Run migrations, collect static files, and configure the email queue and
   `send_appointment_followups` schedule when those integrations are enabled.

## Documentation

- [Feature overview](docs/overview.md)
- [Data model](docs/database.md)
- [Services and selectors](docs/services-selectors.md)
- [Backend and integration design](docs/tech-backend-web-api.md)
- [Product behavior](docs/product-web.md)
- [Security and design decisions](docs/decisions.md)
- [Locale behavior](docs/locale.md)
- [API boundary](docs/api.md)
- [Focused test coverage](docs/tests-backend-web-api.md)

## Verification

Within a compatible host project:

```bash
DJANGO_SETTINGS_MODULE=config.settings.local uv run python manage.py test tests
uv run ruff check appointments tests
node --check appointments/static/showcase_site/appointments/js/google-places.js
```

The tests in this extracted repository cannot run independently because the host
contracts and Django project configuration are intentionally excluded.

## Security and privacy

Never commit live API keys or customer data. Restrict the browser Google key by
website and API, keep the server key private and separately restricted, protect
the owner Admin with strong authentication, and schedule deletion according to
the documented retention policy. Review rate limits and email processing for the
deployment environment before production use.

## License

Licensed under the [MIT License](LICENSE).
