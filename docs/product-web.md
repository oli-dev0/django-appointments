# Appointments Web Behavior

## Customer Flow

The booking route uses five POST/redirect/GET steps:

1. choose one or more published services;
2. choose a vehicle type and available date;
3. choose a server-calculated start time;
4. enter name, email, telephone, an address selected from Google suggestions,
   and optional notes;
5. review the appointment, validated price estimate, optional discount, terms,
   follow-up consent, and photo consent.

Back navigation preserves still-valid values. Restart clears the draft and
rotates its submission nonce. A submission from an obsolete browser tab is
redirected to the session-owned current step without changing the newer draft.
Changing a service, date, vehicle, address, or discount invalidates only its
dependent quote state.

No published services produces a calm unavailable state linking to Contact.
Forms provide a linked error summary and field-level errors. Time choices omit
past, occupied, closed, too-short, nonexistent, and ambiguous Brussels-local
starts.

The address step loads Google's Places widget only on the customer step. A
customer must explicitly select a suggestion; arbitrary typed text cannot
advance. Selecting a street without a number opens a required house-number
step; the browser validates the resulting numbered suggestion before enabling
the next step. A validated selection replaces the search controls with a
two-line street/number and postcode/city summary. `Ander adres kiezen` restores
the search field, its label, and its Google privacy notice. The server ignores
the browser display value, resolves the place ID, requires a complete street
address including a house number, and uses the normalized provider address.
Missing configuration, script/widget failure, invalid or incomplete addresses,
provider errors, unavailable routes, timeouts, and rate limits block progress
with a Dutch message and Contact fallback. Safe contact values remain editable
after a recoverable failure.

The review shows each selected service's duration and line total, the service
subtotal, round-trip distance, travel fee, discount, and estimated total. An
eligible published discount code is applied automatically. A customer may enter
one code and apply it with the in-field `Toevoegen` action; surrounding
whitespace is ignored and letters are normalized to uppercase. That code
replaces the automatic or previous code and discounts never stack. Invalid,
inactive, expired, ineligible, or exhausted codes remain editable with a field
error. Round trips up to and including 10 km are free; longer routes cost
€0.35 per kilometre for the complete round trip. The review also explains
payment by cash or Payconiq, links to the official kilometre information, and
states that vehicle size and condition can affect the final price. Displayed
distances use Belgian punctuation and at most one decimal; calculation and
stored values retain their existing precision.

On the first page, premium treatments are the required base selection. Extra
treatments are initially disabled and visually muted; selecting at least one
premium treatment enables them. Removing the last selected premium treatment
automatically unchecks and disables every extra treatment again. The server
enforces the same rule, so an extra treatment cannot be submitted on its own.
Service cards show the lowest available vehicle price as a small `vanaf` label
and show duration with a clock icon in the `~ N min` format.

A missing or invalid route blocks the complete estimate and confirmation. The
server ignores posted addresses, prices, or distance values as authoritative.
The route is refreshed before final submission when stale; a changed normalized
address or distance redirects to a newly rendered estimate and requires a
second, unchanged confirmation before persistence. Final preparation also
revalidates the discount.

Follow-up consent and photo consent are separate optional native checkboxes and
both default to off. Follow-up opt-in stores the consent wording and time and
schedules an owner-only reminder 42 days after the appointment start. It never
sends a customer email. Photo opt-in stores the exact wording, consent time,
online-form source, and an initial history entry. One shared privacy note
applies to both optional consents, and booking does not require either one.

A successful final submission creates an immediately confirmed appointment
with immutable service, route, price, discount, disclaimer, and consent
snapshots. It then persists one high-priority transactional notification for
the owner, using the customer email address only as `Reply-To`, and redirects once to
the session-only confirmation summary, which contains the date, time, total, and
service names. The message includes any customer notes.
The shared Post Office processor delivers the queued message and applies its
configured retries in the background. If the durable queue entry cannot be
created, the confirmed appointment remains stored and the session exposes a
private retry screen without retaining the booking draft. Duplicate submissions
and retries do not create another appointment or booking email. A small
service-wide fixed-window limit returns a recoverable `429` response before
excessive final submissions are persisted.

## Privacy and Presentation

Booking responses use `no-store`, `Referrer-Policy: same-origin`, and
`X-Robots-Tag: noindex, nofollow, noarchive`. Cross-origin Google script
requests receive only the site origin, not the booking path or query. Customer
details are never placed in routes or metadata. Confirmation contains only the
booked date, time, and service names and is removed from the session after it is
displayed.

The address field explains that typed search text and the selected location are
shared with Google for suggestions and route calculation and links to the host
privacy page. Confirmed appointments retain the normalized address and distance
needed for the appointment and quote; the application does not retain search
history, coordinates, or raw provider payloads.

The templates use the existing host shell, light/dark tokens, native controls,
visible labels, fieldsets, progress text, decorative field icons, and
`aria-current`. The layout is mobile-first and keeps form controls
touch-friendly. The Google address component follows the same background,
border, focus, and hover treatment as the native fields.

## Owner Flow

Authorized owners manage weekly and one-off availability plus closures for
holidays, public holidays, vacations, and other reasons. A saved one-off window
can be copied to every day in an inclusive future date range. The owner chooses
whether exact copies are skipped while other windows remain, or all one-off
windows on each target date are replaced. The source date is never changed, and
the page reports created, replaced, and skipped totals.

Appointment details, quote fields, and service price snapshots are read-only.
Explicit confirmation routes cancel or reschedule appointments through the same
locked service layer used by public booking. Cancelled time becomes available
again; rescheduling revalidates the current schedule and conflicts before
changing the appointment. An explicit POST-only action withdraws follow-up
consent idempotently, clears the due reminder, and preserves the withdrawal
timestamp.

The appointment detail page permits only the photo-consent state and its two
evidence inputs to change. Granting consent requires the owner to verify or edit the
prefilled exact wording communicated to the customer and record how consent was
received. Withdrawal also requires an evidence note. Each transition records
the time, Admin actor, action, note, and, for a grant, its source and exact
wording. Later withdrawal and re-consent retain the earlier history.
