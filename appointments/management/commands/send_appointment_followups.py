from django.core.management.base import BaseCommand, CommandError

from apps.showcase_site.appointments.notifications import send_due_follow_up_notifications


class Command(BaseCommand):
    help = 'Verzendt opvolgmeldingen voor afspraken naar de eigenaar.'

    def handle(self, *args, **options):
        result = send_due_follow_up_notifications()
        if result.failed:
            raise CommandError(
                f'{result.failed} opvolgmelding(en) konden niet worden verzonden; '
                f'{result.sent} verzonden, {result.skipped} overgeslagen.'
            )
        self.stdout.write(
            self.style.SUCCESS(
                f'{result.sent} opvolgmelding(en) verzonden; {result.skipped} overgeslagen.'
            )
        )
