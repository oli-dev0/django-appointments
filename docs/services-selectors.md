# Appointments Services and Selectors

## Selectors

`apps/showcase_site/appointments/selectors.py` owns:

- published service ordering and authoritative ID-set validation for booking;
- Brussels-local schedule construction from weekly and one-off availability;
- closure merging and subtraction;
- half-open overlap checks;
- DST-safe candidate generation at the configured interval;
- confirmed-appointment conflict exclusion; and
- related loading for owner appointment lookup.

Every candidate start is localized separately so nonexistent and ambiguous
wall times are omitted. Duration and overlap comparisons use real elapsed UTC
instants while returned starts remain in the configured local timezone.

## Services

`apps/showcase_site/appointments/pricing.py` owns the pure Decimal quote calculator.
It selects the vehicle-specific price for every published service, totals
duration and service prices, doubles provider metres for the round trip,
applies the 10 km/€0.35 travel rule and already validated discount, and returns
an explicit quote or blocking error. It also maps one quote to database-ready
snapshot fields and creates the non-sensitive freshness fingerprint used by the
review flow.

`apps/showcase_site/appointments/location.py` owns the Google location orchestration
used by the booking view. It validates place IDs and session state, reuses only
a fresh route bound to the same selection fingerprint, coordinates Place
Details and Routes calls, stores only normalized JSON-safe values, and maps
provider or limiter failures to stable booking errors. Place Details success is
retained for a safe route retry, but no valid route is stored when Routes fails.

`apps/showcase_site/appointments/google_places.py` and `google_routes.py` own the
fixed provider request/response contracts. `location_rate_limits.py` owns
separate session and service-wide counters for each operation. These modules do
not calculate prices or create appointments.

`apps/showcase_site/appointments/services.py` owns published-service duration,
automatic/manual discount selection, discounted quotes, follow-up withdrawal,
one-off availability copying, and atomic create, cancel, and reschedule
operations. Manual codes replace an automatic discount code. Final creation locks
the local `AppointmentDay` and any limited-use code, reloads services and
availability, checks code capacity, recomputes the quote, verifies its displayed
fingerprint and slot, consumes the submission limit, then creates the
appointment and ordered immutable snapshots together. A repeated submission
hash returns the existing appointment.

One-off copying locks existing windows across the target dates in one atomic
operation. Add mode preserves different windows and skips a date that already
has an exact copy of the source time, label, and active state. Replace mode
deletes all one-off windows on each target date before creating one source copy.
The source date is excluded even when it falls inside the requested range, and
any creation failure rolls back replacement deletions.

`apps/showcase_site/kortingscodes/selectors.py` remains the source of eligible code
queries, and `apps/showcase_site/kortingscodes/services.py` calculates the bounded
fixed or percentage amount. Appointment code usage is derived from persisted
appointment relations rather than a mutable redemption counter.

`apps/showcase_site/appointments/notifications.py` owns idempotent owner booking and
follow-up email dispatch. The due selector includes only confirmed, opted-in,
non-withdrawn appointments whose due time has passed and whose reminder has not
been sent. `booking_rate_limits.py` owns the separate final-submission counter.

Cancellation is idempotent. Rescheduling locks old and new day rows in date
order, excludes the appointment from its own conflict check, preserves all
customer/service/terms snapshots, and changes only day/start/end fields.
