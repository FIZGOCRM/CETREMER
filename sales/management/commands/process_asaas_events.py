from django.core.management.base import BaseCommand, CommandError

from sales.asaas_events import process_asaas_events
from sales.operations_email import deliver_operations_emails
from sales.purchase_email import retry_purchase_confirmations


class Command(BaseCommand):
    help = "Process a bounded batch of receipts from the configured Asaas account."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20)

    def handle(self, *, limit, **options):
        if not 1 <= limit <= 100:
            raise CommandError("--limit must be between 1 and 100.")
        count = process_asaas_events(limit=limit)
        self.stdout.write(f"Asaas receipts handled: {count}")
        delivered = retry_purchase_confirmations(limit=min(limit, 5))
        if delivered:
            self.stdout.write(f"Purchase confirmations delivered: {delivered}")

        deliver_operations_emails()
