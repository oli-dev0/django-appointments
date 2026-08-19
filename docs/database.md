# Appointments Database

Migrations `appointments/migrations/0001_initial.py` through
`appointments/migrations/0010_appointment_vehicle_make_model.py`
define nine models under the stable `showcase_site_appointments` app label.

- `WeeklyAvailabilityWindow` stores active local-time windows by weekday.
- `OneOffAvailabilityWindow` stores active local-time windows for one date.
- `UnavailabilityPeriod` stores aware closure intervals and a fixed reason.
- `AppointmentDay` provides one unique local-date row for write coordination.
- `LocationProviderQuota` stores one internal fixed-window counter per Place
  Details or Routes operation for service-wide application limiting.
- `AppointmentSubmissionQuota` stores the service-wide final-booking
  fixed-window counter without visitor identifiers.
- `Appointment` stores the confirmed or cancelled booking, customer details,
  schedule, duration, terms timestamp, private UUID reference, unique
  submission-key hash, and immutable service subtotal, route distance, travel
  fee, discount code/value/type, estimated total, price disclaimer, follow-up
  follow-up consent, photo-consent state/source/timestamps/exact wording/history,
  and quote timestamp snapshots. The nullable code relation uses `SET_NULL`;
  the code text snapshot preserves booking history.
- `AppointmentEmail` stores one durable booking or follow-up delivery record
  per appointment, its unique idempotency key, safe status/error timestamps,
  dispatch claim, and optional one-to-one Post Office email link.
- `AppointmentService` stores immutable service name, duration, selected
  vehicle price, line total, and display order snapshots while protecting the
  referenced catalogue service.

Database checks enforce valid interval ordering, positive durations, valid
weekdays, consistent confirmed/cancelled timestamps, non-negative quote values,
a discount no greater than the gross amount, an estimated total equal to
subtotal plus travel fee minus discount, consistent follow-up due state,
complete provenance for active or withdrawn photo consent, and non-negative
quota counts. Uniqueness covers the day date, submission hash,
public reference, appointment/service pair, appointment/email kind, email
idempotency key, and provider email link. Indexes support confirmed-appointment
conflict queries and due follow-up selection.

The additive quote migrations use zero defaults so existing appointments remain
migratable when no historical route or vehicle-specific price can be recovered.
New public bookings write the complete quote and service price snapshots
atomically.

Each location quota operation is unique. The count is non-negative and is
updated under `transaction.atomic()` with `select_for_update()` before an
outbound provider call. These internal rows are not registered in any Admin and
contain no session identifier, IP address, customer address, place ID, or
provider response.

The final-booking quota uses one locked row and resets after the configured
window. Successful bookings consume it inside the appointment transaction, so
failed or rolled-back creation does not consume capacity.

`Appointment.day` and `AppointmentService.service` use `PROTECT`;
`Appointment.discount_code` and provider email links use `SET_NULL`;
appointment service and email records use `CASCADE` only when their parent
appointment is removed.
There is no automated retention or hard-delete workflow. Appointments contain
personal data and are exposed only through the dedicated owner Admin.

SQLite is supported for local development and deterministic service tests.
Production row-lock behavior relies on a database backend that supports
`select_for_update()`.
