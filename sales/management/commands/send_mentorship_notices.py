from django.core.management.base import BaseCommand

from sales.mentorship_notices import send_mentorship_notices


class Command(BaseCommand):
    help = "Envia os lembretes de parcelas em aberto da Mentoria Plantão Sem GPT."

    def handle(self, *args, **options):
        self.stdout.write(f"Lembretes de parcelas enviados: {send_mentorship_notices()}")
