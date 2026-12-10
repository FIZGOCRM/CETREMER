from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from sales.asaas_connections import configure_asaas_webhook
from sales.integrations.asaas.errors import AsaasError


class Command(BaseCommand):
    help = "Register or confirm the webhook for the connected Asaas account."

    def handle(self, **options):
        try:
            webhook_id = configure_asaas_webhook(environment=settings.ASAAS_ENVIRONMENT)
        except AsaasError as error:
            raise CommandError(error.code) from None
        self.stdout.write(self.style.SUCCESS(f"Asaas webhook configured: {webhook_id}"))
