from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from courses.models import Course
from sales.mentorship import COURSE_SLUG, OFFER_CODE, PRICE
from sales.models import Offer


class Command(BaseCommand):
    help = "Cadastra a oferta específica da VSL da mentoria, sem habilitar o checkout no ambiente."

    @transaction.atomic
    def handle(self, *args, **options):
        course = Course.objects.filter(slug=COURSE_SLUG, is_published=True).first()
        if not course:
            raise CommandError("Publique o curso Plantão Sem GPT antes de cadastrar a oferta.")
        offer = Offer.objects.filter(course=course, code=OFFER_CODE).first()
        if offer:
            if offer.amount != PRICE or offer.kind != Offer.Kind.ONE_OFF or not offer.is_active:
                raise CommandError("A oferta da VSL já existe com outra configuração. Revise antes de publicar.")
        else:
            offer = Offer(
                course=course, code=OFFER_CODE, name="Plantão Sem GPT · VSL", kind=Offer.Kind.ONE_OFF,
                amount=PRICE, access_days=365, is_active=True,
            )
            offer.full_clean()
            offer.save()
        self.stdout.write("Oferta Plantão Sem GPT · VSL: R$ 7.200,00.")
