# Appointments Decisions

## Keep the flow server-rendered and session-backed

Five ordinary Django forms and POST/redirect/GET transitions keep the state
machine inspectable without adding formtools or client-side state. The session
stores draft values only; current database state remains authoritative.

## Require a premium treatment before extras

Extra treatments are optional add-ons rather than standalone services. The
browser disables and clears them when no premium treatment is selected, while
`BookingServiceForm` rejects an extras-only POST. Keeping the rule in the form
as well as the small progressive enhancement script prevents disabled-control
behavior from becoming a validation boundary.

## Lock one row per local appointment date

`AppointmentDay` provides a portable coordination row for final creation,
cancellation, and rescheduling. Cross-day operations lock dates in stable order.
This avoids a PostgreSQL-only range constraint while still serializing booking
writes on production databases with row-lock support.

## Use half-open appointment intervals

Schedule comparisons use `[start, end)`, allowing back-to-back appointments
while rejecting every positive overlap.

## Treat service duration as elapsed time across DST

Candidate labels follow Brussels wall time, but service duration and overlap
checks use UTC instants. Nonexistent and ambiguous local starts are omitted.

## Keep immutable catalogue snapshots

Existing appointments retain the selected service names, durations, order,
vehicle-specific prices, route distance, travel fee, discount, and total when
catalogue or discount data later changes.

## Require confirmation of the latest validated quote

The review fingerprints the server-calculated quote. If final route or discount
validation changes any quoted value, booking redirects to the updated review
instead of persisting immediately. This keeps the progressive server-rendered
flow and guarantees that the customer confirms the amount that is saved.

## Keep pricing pure and provider-independent

The pricing module accepts validated route and discount results and uses only
Decimal arithmetic. Google calls and discount eligibility stay behind their
integration boundaries, outside the appointment transaction.

## Accept only a server-validated Google place selection

The browser widget improves address entry but is not authoritative. Django
accepts a well-formed selected place ID, resolves it through Place Details,
requires a complete street address, and calculates Routes server-side. This
keeps browser-supplied address text, coordinates, and distances out of the
pricing trust boundary.

## Keep browser and server credentials separate

The browser key is intentionally public and restricted by website origin and
API. The server key is never rendered and is restricted to the two server APIs
and production egress IPs where supported. Settings reject equal non-empty keys
because one credential cannot safely satisfy both restriction models.

Booking responses use `same-origin`. The Google loader sets its own
`strict-origin-when-cross-origin` element policy and requests origin-only
referrer authorization, so Google can validate the website-restricted browser
key without receiving the booking path or query string.

## Limit provider calls without storing visitor IP addresses

Independent session counters protect one booking session, and small locked
database counters cap service-wide Place Details and Routes traffic. Booking
restart does not reset the session counters. Google Cloud quotas remain the
separate billing safeguard. This is simpler and more privacy-preserving than
adding an IP-address retention boundary for a session-owned booking flow.

## Cache only fingerprint-bound location results

Resolved places and routes are serialized as strict primitive session values.
A keyed fingerprint binds the normalized address and place ID, and route reuse
is limited to a short configured freshness window. Changed, malformed, future,
or stale state is rejected or refreshed before pricing and final submission.

## Keep one discount authority

Appointment selection uses the existing eligible kortingscode selectors and
calculation service. A manual code replaces the current discount code, while the
final transaction locks limited-use codes and derives usage from persisted
appointments. This avoids a second discount lifecycle or a mutable counter that
can drift from booking history.

## Queue booking mail before confirming to the customer

Each appointment and email kind has one durable `AppointmentEmail` record and
one Post Office relation. A short claim prevents overlapping sends, while retry
reconciliation treats an already accepted provider record as success. This is
slightly more state than a timestamp alone but protects the owner from duplicate
booking and follow-up mail. Initial booking mail uses the existing high-priority
Post Office queue, allowing the customer to see the confirmation page after the
queue record is durable instead of waiting for SMTP. The shared minute processor
then handles delivery and bounded retries.

## Keep follow-up owner-only and scheduler-agnostic

Consent, withdrawal, and the 42-day due time are stored with the appointment.
The idempotent management command sends the reminder only to the owner; it does not
contact the customer or configure an operating-system scheduler.

## Preserve photo-consent evidence with the appointment

Photo consent defaults to off and remains independent of booking and follow-up
consent. An opt-in stores its exact wording, timestamp, and source. Online and
owner-recorded grants are also appended to the consent history, while Admin
withdrawals and later grants add new entries instead of replacing earlier
evidence. For a manual grant, the owner verifies or edits a prefilled wording field
and records the channel in a separate required note. Keeping this lifecycle on
the appointment is simpler than adding a second consent model for this small,
owner-only workflow while retaining the evidence needed after re-consent.

## Limit final submissions without visitor identifiers

A small locked database counter protects the expensive final booking boundary.
It is intentionally global rather than IP- or session-based, keeping the model
simple and avoiding another personal-data retention boundary.
