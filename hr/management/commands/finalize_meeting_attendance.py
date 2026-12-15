from django.core.management.base import BaseCommand

from hr.meeting_service import MeetingService


class Command(BaseCommand):
    help = (
        "Idempotently finalizes elapsed meetings (marks un-checked-in participants as absent) "
        "and dispatches due meeting reminder notifications."
    )

    def handle(self, *args, **options):
        finalized = MeetingService.finalize_elapsed_meetings()
        reminders = MeetingService.send_due_reminders()
        self.stdout.write(
            self.style.SUCCESS(
                f"Meeting maintenance complete: finalized={finalized['finalized_meetings']} "
                f"(absent={finalized['marked_absent']}), reminders_sent={reminders}."
            )
        )
