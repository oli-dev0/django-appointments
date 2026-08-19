# Appointments Locale Notes

The feature is Dutch-only and inherits `lang="nl"` from the host site shell.
Routes are not language-prefixed. Public and Admin labels, validation errors,
status messages, and confirmation copy use Django gettext strings.

Dates and times use `Europe/Brussels`; public time choices use 24-hour
formatting. The Admin copy form renders native date-input values in HTML's ISO
format so their defaults remain valid when Django's active locale is Dutch.
Google Places loads with Dutch language and Belgian region hints;
Place Details uses `nl`/`BE`, and Routes uses `nl-BE`/`BE`. Autocomplete has a
soft 50 km bias around Brussels but no country restriction. Browser geolocation,
IP-derived location, and the customer address are never used to select the
interface language or bias origin. Discount errors, follow-up consent, Admin
status, management-command output, and email subjects/body labels use Dutch
gettext source strings. Appointment and follow-up email dates are rendered in
Brussels local time and euro amounts use the existing Belgian formatter. There
are no appointment-specific gettext catalogs, translated routes, database
translations, public API language headers, or mobile locale surfaces yet.
