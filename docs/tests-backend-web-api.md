# Appointments Backend and Web Tests

Relevant files:

- `tests/showcase_site/appointments/test_models_and_forms.py`
- `tests/showcase_site/appointments/test_google_location.py`
- `tests/showcase_site/appointments/test_location_integration.py`
- `tests/showcase_site/appointments/test_pricing.py`
- `tests/showcase_site/appointments/test_quote_integration.py`
- `tests/showcase_site/appointments/test_discounts_and_notifications.py`
- `tests/showcase_site/appointments/test_migrations.py`
- `tests/showcase_site/appointments/test_availability_copy.py`
- `tests/showcase_site/appointments/test_selectors_and_services.py`
- `tests/showcase_site/appointments/test_views_and_admin.py`
- `tests/showcase_site/appointments/helpers.py`
- `tests/showcase_site/test_admin.py`
- `tests/showcase_site/test_permission_grouping.py`
- `tests/my_website/test_site.py` (`ProductionSettingsTests`)

Coverage includes model validation and database constraints; service snapshots
and protected deletes; published-service selection; weekly, one-off, closure,
overlap, interval, and DST behavior; configured slot spacing; atomic creation,
rollback, idempotency, cancellation, and rescheduling; session invalidation,
stale tabs, restart, slot loss, notification retry, and single-use confirmation;
private headers and host restrictions; accessible error rendering; and
dedicated Admin registration, OTP/host permissions, read-only details,
cancellation, rescheduling, POST-only idempotent follow-up withdrawal, and
owner-only photo-consent updates with mandatory evidence.
The booking view tests also verify that extras render disabled without a
selected premium service and that an extras-only POST remains on the services
step with a validation error.
One-off copy coverage includes inclusive range validation, the 732-day limit,
Dutch native-date defaults, add and replace modes, exact-duplicate skipping,
inactive copies, source-date preservation, rollback after creation failure,
operation messages, delete permission, OTP/dedicated-host isolation, and unsafe
HTTP methods.

Pricing coverage includes every vehicle price, multiple service lines, duration
totals, the exact 10 km threshold, travel rounding, discounts, invalid route and
discount results, immutable database snapshots, stale quote rejection, complete
review content, blocked estimates, ignored posted totals, and the required
redirect before confirming a changed discount or freshly validated route.

The review UI is manually checked for the in-field discount action, disabled and
enabled states, invalid-code feedback, default-off consent checkboxes, shared
privacy note, and confirmation total.

Discount and notification coverage includes automatic Actie selection, manual
replacement, invalid/unavailable code errors, limited-use capacity and rollback,
immutable discount/consent/disclaimer snapshots, unchecked consent, 42-day due
times, global submission limiting, owner-only sender/recipient/`Reply-To`
headers, complete message content, durable mail idempotency, provider failure
retry, customer-note inclusion, high-priority queue acceptance, the shared
minute processor's delivery path, Post Office requeue behavior, linked-queue
reconciliation, due/withdrawn/cancelled selection, command output, and
forward/reverse migration preservation.

Photo-consent coverage includes default-off forms and session state, online
wording/time/source/history persistence, database provenance constraints,
existing-row migration defaults, dedicated-host and OTP isolation, Admin
filtering, required exact wording and evidence notes, withdrawal, re-consent,
and preservation of both earlier and current consent wording in the history.

Google location coverage includes strict session serialization and
fingerprints; route freshness; exact Place Details and Routes request contracts;
complete-address and response-shape validation; body-size, timeout, HTTP,
network, truncated-response, rate-limit, and no-route failures; valid zero
distance; independent session/service counters and restart resistance; and
fail-closed limiter database errors.

Booking integration coverage proves that an explicit suggestion is required,
browser display text is ignored, a house number is required, the
server-normalized address and distance drive the quote, safe contact values
survive errors, stale changed routes return to review, private credentials
never render, browser configuration is limited to the customer step, and the
widget asset contains the origin-only referrer policy, 50 km bias,
numbered-address suggestion lookup, search-state visibility behavior, and
`gmp-error` fallback. Template assertions cover the address-completion controls
and booking-step icon hooks. Pricing tests cover the one-decimal kilometre
presentation independently from stored precision. The privacy page discloses
Google processing. Production settings tests require all three Google
credential/origin values and reject a shared browser/server key.

The concurrency test runs only when the database backend supports row locks and
is skipped explicitly on SQLite.

Targeted commands:

```bash
UV_CACHE_DIR=/tmp/host-project-uv-cache DJANGO_SETTINGS_MODULE=config.settings.local uv run python manage.py test tests.showcase_site.appointments.test_availability_copy
UV_CACHE_DIR=/tmp/host-project-uv-cache DJANGO_SETTINGS_MODULE=config.settings.local uv run python manage.py test tests.showcase_site.appointments tests.showcase_site.test_admin tests.showcase_site.test_permission_grouping
UV_CACHE_DIR=/tmp/host-project-uv-cache DJANGO_SETTINGS_MODULE=config.settings.local uv run python manage.py test tests.showcase_site
UV_CACHE_DIR=/tmp/host-project-uv-cache DJANGO_SETTINGS_MODULE=config.settings.local uv run python manage.py test tests.my_website.test_site.ProductionSettingsTests
UV_CACHE_DIR=/tmp/host-project-uv-cache DJANGO_SETTINGS_MODULE=config.settings.local uv run python manage.py makemigrations --check --dry-run
UV_CACHE_DIR=/tmp/host-project-uv-cache uv run ruff check apps/showcase_site/appointments tests/showcase_site/appointments
node --check apps/showcase_site/appointments/static/showcase_site/appointments/js/google-places.js
```
