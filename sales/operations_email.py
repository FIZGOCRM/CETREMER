"""Queue administrative summaries independently of the buyer's messages."""
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from courses.models import Enrollment
from courses.templatetags.cetremer import brl
from users.models import User
from .models import HostedCheckout, MentorshipInstallment, OperationsEmail
from .transaction_email import send_transaction_email


def queue(event, headline, facts):
    with transaction.atomic():
        for recipient in settings.OPERATIONS_EMAIL_RECIPIENTS:
            OperationsEmail.objects.get_or_create(event=event, recipient=recipient,
                defaults={"headline": headline, "facts": facts})


@receiver(post_save, sender=User)
def student_created(sender, instance, created, raw=False, **kwargs):
    if created and not raw and instance.role == User.Role.STUDENT and settings.OPERATIONS_EMAIL_RECIPIENTS:
        queue(f"student:{instance.pk}", "Novo aluno cadastrado", [("Aluno", instance.email or instance.username)])


@receiver(post_save, sender=Enrollment)
def enrollment_created(sender, instance, created, raw=False, **kwargs):
    if created and not raw and settings.OPERATIONS_EMAIL_RECIPIENTS:
        queue(f"enrollment:{instance.pk}", "Nova matrícula registrada", [
            ("Aluno", instance.student.user.email), ("Curso", instance.course.title), ("Origem", instance.get_source_display())])


def checkout_status(checkout, status):
    if not settings.OPERATIONS_EMAIL_RECIPIENTS or checkout.environment != "production":
        return
    labels = {"PENDING": "Compra iniciada", "PAID": "Pagamento confirmado", "REFUNDED": "Compra estornada",
              "FAILED": "Falha no checkout", "EXPIRED": "Checkout expirado", "CANCELED": "Compra cancelada"}
    if status not in labels:
        return
    facts = [("Comprador", checkout.email), ("Curso", checkout.product_title), ("Valor do pedido", brl(checkout.amount)),
             ("Forma de pagamento", ", ".join({"PIX": "Pix", "BOLETO": "Boleto", "CREDIT_CARD": "Cartão de crédito"}.get(m, m)
                                             for m in checkout.billing_types)), ("Pedido", str(checkout.pk))]
    queue(f"checkout:{checkout.pk}:{status}", labels[status], facts)


@receiver(post_save, sender=HostedCheckout)
def purchase_saved(sender, instance, created, raw=False, update_fields=None, **kwargs):
    if not raw and (created or (instance.status != HostedCheckout.Status.PENDING
                              and (update_fields is None or "status" in update_fields))):
        checkout_status(instance, instance.status)


@receiver(post_save, sender=MentorshipInstallment)
def installment_saved(sender, instance, raw=False, **kwargs):
    if raw or not settings.OPERATIONS_EMAIL_RECIPIENTS:
        return
    checkout = instance.checkout
    if checkout.environment != "production" or checkout.installment_count <= 1:
        return
    status = "PAGA" if instance.confirmed_at else instance.status
    labels = {"PAGA": "Parcela paga", "OVERDUE": "Parcela vencida", "REFUNDED": "Parcela estornada"}
    if status in labels:
        queue(f"installment:{instance.pk}:{status}", labels[status], [
            ("Comprador", checkout.email), ("Curso", checkout.product_title),
            ("Parcela", f"{instance.number} de {checkout.installment_count}"), ("Valor da parcela", brl(instance.amount)),
            ("Pedido", str(checkout.pk))])


def access_notice(checkout, stage):
    if not settings.OPERATIONS_EMAIL_RECIPIENTS or checkout.environment != "production":
        return
    labels = {"email": "E-mail de acesso enviado", "activated": "Primeiro acesso concluído"}
    queue(f"access:{checkout.pk}:{stage}", labels[stage], [
        ("Aluno", checkout.email), ("Curso", checkout.product_title), ("Pedido", str(checkout.pk))])


def deliver_operations_emails(limit=40):
    pending = OperationsEmail.objects.filter(sent_at__isnull=True, recipient__in=settings.OPERATIONS_EMAIL_RECIPIENTS)
    due = pending.filter(next_attempt_at__lte=timezone.now()).order_by("next_attempt_at", "pk")
    sent = 0
    for item in list(due[:limit]):
        lease = timezone.now() + timedelta(minutes=10)
        if not pending.filter(pk=item.pk, next_attempt_at=item.next_attempt_at).update(next_attempt_at=lease):
            continue
        delivered = send_transaction_email("Controle · " + item.headline, item.recipient, category="Acompanhamento da plataforma",
            headline=item.headline, paragraphs=["Registro administrativo da Emergensimples."], facts=item.facts,
            fail_silently=True)
        if delivered:
            pending.filter(pk=item.pk, next_attempt_at=lease).update(sent_at=timezone.now())
            sent += 1
    return sent
