# Appointments

The appointments feature provides the core server-rendered booking workflow and
owner schedule management for Example Auto Care.

## Current Status

- Public start: `GET|POST /appointments/afspraak/`
- Session-only confirmation: `GET /appointments/afspraak/bevestigd/`
- Owner management: a dedicated two-factor-protected admin site
- Showcase source folder: `appointments/` at the repository root
- Host-project Django app: `apps.showcase_site.appointments`
- App label: `showcase_site_appointments`

The public flow is active and the site's appointment calls to action open it.
The customer address step uses Google Places suggestions, then Django validates
the selected place and calculates the driving distance with Google Routes
before showing the review. The review applies the current eligible discount code
or one valid customer-entered replacement code, records optional six-week
follow-up and photo consent, and revalidates the complete quote before creating
the appointment. A successful booking persists one idempotent, high-priority
owner notification before showing the confirmation page. The shared Post Office
processor then delivers and retries it in the background.

The owner Admin manages availability, including copying one saved one-off window
across a future date range, plus confirmed appointments, cancellation,
rescheduling, discount snapshots, notification state, follow-up withdrawal, and
auditable photo-consent changes.
The `send_appointment_followups` command sends due owner-only reminders. The
booking notification queue is drained by the existing Post Office processor;
both runtime schedules remain deployment concerns outside this feature.

The feature is Dutch-only, noindex, web-only, and has no public appointment
lookup or API. Customer drafts belong to the current database-backed session.

This showcase keeps current-state documentation only. Historical planning,
deployment instructions, and host-project documentation are intentionally
excluded.
