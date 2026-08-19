# Appointments Technical Notes

## Web Implementation

- URL integration: supplied by the host project; this showcase does not include
  its URL configuration
- Views: `appointments/views.py`
- Session draft helpers: `appointments/drafts.py`
- Forms: `appointments/forms.py`
- Templates: `appointments/templates/showcase_site/appointments/`
- Reference site shell: `appointments/templates/showcase_site/base.html` and
  `appointments/templates/showcase_site/partials/`
- Reference site theme: `appointments/static/showcase_site/css/site.css` and
  `appointments/static/showcase_site/js/site.js`
- Scoped CSS: `appointments/static/showcase_site/appointments/css/booking.css`
- Service-selection behavior: `appointments/static/showcase_site/appointments/js/booking.js`
- Review discount behavior: `appointments/static/showcase_site/appointments/js/booking-review.js`
- Places enhancement: `appointments/static/showcase_site/appointments/js/google-places.js`

The function-based `booking` view owns an explicit five-step state machine.
Cleaned primitive values are stored below `showcase_booking_draft` in the existing
database session. Each valid POST redirects before rendering the next step.
The submitted hidden step is checked against the server-owned current step
before back, restart, or continue actions are processed.

The bundled reference frontend supplies the same appointment styling and
light/dark token values as the source implementation, with sanitized branding
and no analytics or production-only assets. The templates intentionally keep
the `showcase_site` URL namespace so a host can wire the booking routes and its
own `home`, `services`, `prices`, `contact`, `privacy`, and `terms` pages. A
minimal route example is available in `examples/host_integration/urls.py`.

Authoritative service publication, vehicle prices, duration, availability,
conflicts, place selection, route result, discount result, quote arithmetic,
and terms acceptance are revalidated outside the template and session.
Templates receive formatted quote values but do not calculate money. A signed,
random, one-hour submission nonce is hashed before persistence and rotated on
restart or expiry.

`BookingServiceForm.clean_services()` requires at least one published premium
service whenever services are submitted; this is the authoritative guard
against standalone extras. The services-step template marks extra inputs as
disabled when no premium service is selected, and
`appointments/static/showcase_site/appointments/js/booking.js` keeps that state
in sync in the browser: selecting a premium enables extras, while removing the
last premium clears and disables them. The view supplies each service card's
formatted minimum vehicle price for presentation only; pricing and quote
calculation remain server-owned.

`BookingReviewForm` exposes the optional discount code, terms acceptance, and
default-off follow-up and photo consent. The review form's `apply_discount`
action validates and stores the entered code before redirecting back to the
review; it does not bypass the terms requirement for final submission.
`_review_context()` remains the server-side authority for the refreshed
discount and quote.

The review stores a fingerprint of the displayed quote. Final preparation
revalidates external inputs; if its quote differs, the view stores only
session-safe distance and discount values, redirects to the refreshed review,
and requires another unchanged confirmation. Customer-posted totals, prices,
and distances are ignored.

`appointments/integrations.py` keeps typed preparation and notification boundaries while
delegating implemented behavior to the appointment services. Final preparation
recalculates the authoritative discount and quote. Appointment creation locks
limited-use codes, rechecks capacity and eligibility, consumes the global final
submission quota, and writes the appointment and snapshots atomically. Public
appointment calls to action now route to `/appointments/afspraak/`.

`appointments/notifications.py` owns booking and follow-up message construction, durable
`AppointmentEmail` idempotency, short-lived dispatch claims, Post Office
creation, and safe retry reconciliation. Initial booking mail is stored with
high priority and accepted once the durable Post Office row is linked; the
shared mail processor sends it asynchronously. Follow-up reminders remain
synchronous within their idempotent command. Mail goes only to
`CONTACT_OWNER_EMAIL_SHOWCASE_SITE`, uses `CONTACT_SENDER_EMAIL`, includes optional
customer notes in the initial booking message, and sets the validated customer
email as `Reply-To`. Only safe error categories and the appointment primary key
are logged.

`appointments/booking_rate_limits.py` owns one database-backed fixed-window counter for
final booking submissions. The limit is intentionally service-wide and does
not store an IP address, session key, or customer data.

## Google Location Boundary

`appointments/location.py` owns strict place-ID validation, keyed selection fingerprints,
JSON-safe session values, route freshness, and orchestration. The browser sends
only a selected place ID and display string. Django ignores the display string
as authoritative, resolves the place with Place Details, validates a complete
street address, then requests a driving route from the configured origin. The
server doubles Google's one-way integer metres exactly once for the existing
round-trip pricing contract.

`appointments/google_places.py` and `appointments/google_routes.py` use fixed
HTTPS endpoints, explicit
timeouts, minimal field masks, bounded response bodies, no automatic retries,
and stable safe error codes. The server key is sent only in `X-Goog-Api-Key`.
Provider calls happen before appointment creation enters its atomic database
service. A fresh route bound to the same place fingerprint is reused; stale or
mismatched state is resolved again. If a final refresh changes the normalized
address or distance, the view redirects to the updated review before booking.

`appointments/location_rate_limits.py` applies independent fixed-window counters for Place
Details and Routes. Session counters survive booking restart. Service-wide
counters use `LocationProviderQuota` rows and database locking. Both counters
are consumed before external I/O, and a limiter database error fails closed.
No IP address is collected or stored for location limiting.

The feature-owned JavaScript loads the quarterly Google Maps JavaScript API on
the customer step only. It requests Dutch/Belgian presentation, uses a soft
50 km Brussels bias, sends only the site origin for browser-key validation, and
handles load, widget, selection, required house-number completion, replacement,
stale asynchronous results, and fallback states. A street-only choice is not
accepted as a complete selection: `AutocompleteSuggestion` resolves the entered
number and the script compares its number, street, and available postcode with
the chosen street before storing the final place ID. The displayed address is
reduced to street/number and postcode/city while the complete formatted provider
value remains in the hidden field for the existing server validation boundary.
Search-specific guidance and the privacy notice share the widget's visibility
state. The script does not use browser geolocation, IP-derived bias, Routes, or
a public Django proxy.

`format_kilometres()` rounds presentation to at most one decimal with Belgian
punctuation. Quote calculation and persistence continue to use the three-decimal
distance value.

## Admin and Permissions

`appointments/admin.py` registers availability and appointment
models only with `showcase_admin_site`. The existing owner group, staff, active-user,
dedicated-host, and OTP checks apply. Internal day and service-snapshot models
are registered as hidden internal models and expose no module or object
permissions.

Appointment fields and inline snapshots are read-only except for the
photo-consent controls. `AppointmentPhotoConsentAdminForm` requires an evidence
note for every transition and the exact customer-facing wording for every
manual grant. The wording is prefilled from the current snapshot or canonical
online text but remains editable. Each grant and withdrawal appends an audit
entry; grant entries include source and wording so later re-consent cannot erase
earlier evidence. Custom cancel, reschedule, and follow-up-withdrawal views
require change permission and POST for mutation. `AppointmentEmail` and
`AppointmentSubmissionQuota` are internal models and are not registered on any
Admin surface.

The one-off availability change page links to a custom copy form. Opening it
requires view, change, and add permission for the source window; replace mode
also requires delete permission. The form accepts an inclusive range starting
today or later and spanning at most 732 days, excludes the source date, and uses
ISO values for its native date inputs so Dutch localization cannot blank their
defaults. The POST uses CSRF protection and redirects to the unchanged source
window with operation totals.

## Configuration

`SHOWCASE_APPOINTMENT_SLOT_INTERVAL_MINUTES` controls candidate spacing. It is an
optional positive integer and defaults to `30`; invalid non-positive values
stop settings startup with `ImproperlyConfigured`.

Google location configuration must be added through the host project's settings
and environment layer:

| Variable | Purpose | Default outside production |
| --- | --- | --- |
| `SHOWCASE_GOOGLE_MAPS_BROWSER_KEY` | Public browser key for Maps JavaScript/Places; must use website/API restrictions | blank, which shows Contact fallback |
| `SHOWCASE_GOOGLE_MAPS_SERVER_KEY` | Private Django key for Places API (New) and Routes API | blank, which blocks resolution |
| `SHOWCASE_GOOGLE_ROUTES_ORIGIN_PLACE_ID` | Fixed server-only business origin place ID | blank, which blocks resolution |
| `SHOWCASE_GOOGLE_HTTP_TIMEOUT_SECONDS` | Timeout for each provider request | `5` |
| `SHOWCASE_GOOGLE_MAX_RESPONSE_BYTES` | Maximum provider response body | `65536` |
| `SHOWCASE_GOOGLE_ROUTE_MAX_AGE_SECONDS` | Fresh route reuse window | `900` |
| `SHOWCASE_GOOGLE_SESSION_LIMIT_WINDOW_SECONDS` | Per-session fixed window | `900` |
| `SHOWCASE_GOOGLE_PLACE_DETAILS_SESSION_LIMIT` | Place Details calls per session window | `8` |
| `SHOWCASE_GOOGLE_ROUTES_SESSION_LIMIT` | Routes calls per session window | `4` |
| `SHOWCASE_GOOGLE_SERVICE_LIMIT_WINDOW_SECONDS` | Service-wide fixed window | `300` |
| `SHOWCASE_GOOGLE_PLACE_DETAILS_SERVICE_LIMIT` | Place Details calls per service window | `60` |
| `SHOWCASE_GOOGLE_ROUTES_SERVICE_LIMIT` | Routes calls per service window | `30` |
| `SHOWCASE_APPOINTMENT_SUBMISSION_LIMIT` | Final booking submissions per service-wide window | `10` |
| `SHOWCASE_APPOINTMENT_SUBMISSION_WINDOW_SECONDS` | Final booking fixed-window duration | `900` |

All numeric values must be positive integers. The three Google credential/origin
values are required in production. Browser and server keys must be different;
the browser key is public by design and the server key must never be rendered.
The origin must be a valid Google place ID. Production setup must apply website
and API restrictions to the browser key and API plus egress-IP restrictions to
the server key where supported. Google Cloud quotas and budget alerts remain
separate release-time controls.

Notification delivery reuses the existing transactional Post Office backend and
the server-side `CONTACT_OWNER_EMAIL_SHOWCASE_SITE` and `CONTACT_SENDER_EMAIL`
settings. The existing `python manage.py process_newsletter_mail` task invokes
Post Office's global queue sender and must run regularly for booking mail; the
current deployment schedules it every minute. Post Office applies the shared
`MAX_RETRIES` and `RETRY_INTERVAL` settings after a transient delivery failure.
`python manage.py send_appointment_followups` processes due reminders
idempotently and exits with an operator-visible error when any delivery fails.
The appointments feature does not configure either scheduler and sends no
customer email.

The feature otherwise uses the project timezone (`Europe/Brussels`), existing
database, session middleware, CSRF protection, static pipeline, and dedicated
owner admin host. It introduces no package dependency or dedicated worker.
