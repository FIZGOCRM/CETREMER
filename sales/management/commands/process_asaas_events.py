from django.core.management.base import BaseCommand, CommandError

from sales.asaas_events import process_asaas_events


class Command(BaseCommand):
    help = "Process a bounded batch of receipts from the configured Asaas Sandbox account."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20)

    def handle(self, *, limit, **options):
        if not 1 <= limit <= 100:
            raise CommandError("--limit must be between 1 and 100.")
        count = process_asaas_events(limit=limit)
        self.stdout.write(f"Asaas receipts handled: {count}")
