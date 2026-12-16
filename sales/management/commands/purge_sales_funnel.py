from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from sales.funnel import RETENTION_DAYS
from sales.models import SalesJourney


class Command(BaseCommand):
    help = "Remove jornadas de navegação vencidas, preservando os pedidos de venda."

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(days=RETENTION_DAYS)
        expired = SalesJourney.objects.filter(started_at__lt=cutoff)
        total = 0
        while journey_ids := list(expired.order_by("started_at").values_list("pk", flat=True)[:500]):
            _, counts = expired.filter(pk__in=journey_ids).delete()
            total += counts.get(SalesJourney._meta.label, 0)
        self.stdout.write(f"Jornadas removidas: {total}")
