"""Queue administrative summaries independently of the buyer's messages."""
from contextvars import ContextVar
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from courses.models import Enrollment
from courses.templatetags.cetremer import brl
from users.models import EmailLog, User
from users.notifications import PURCHASE_CONFIRMATION_KIND
from users.services import enroll_student
from .models import HostedCheckout, MentorshipInstallment, OperationsEmail
from .transaction_email import send_transaction_email


_purchase_enrollment = ContextVar("purchase_enrollment", default=False)


def enroll_checkout_student(**kwargs):
    token = _purchase_enrollment.set(True)
    try:
        return enroll_student(source="purchase", **kwargs)
    finally:
        _purchase_enrollment.reset(token)


def queue(event, headline, facts):
    with transaction.atomic():
        for recipient in settings.OPERATIONS_EMAIL_RECIPIENTS:
            OperationsEmail.objects.get_or_create(event=event, recipient=recipient,
                defaults={"headline": headline, "facts": facts})


@receiver(post_save, sender=User)
def student_created(sender, instance, created, raw=False, **kwargs):
    if created and not raw and not _purchase_enrollment.get() and instance.role == User.Role.STUDENT and settings.OPERATIONS_EMAIL_RECIPIENTS:
        queue(f"student:{instance.pk}", "Novo aluno cadastrado", [("Aluno", instance.email or instance.username)])


@receiver(post_save, sender=Enrollment)
def enrollment_created(sender, instance, created, raw=False, **kwargs):
    if created and not raw and not _purchase_enrollment.get() and settings.OPERATIONS_EMAIL_RECIPIENTS:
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
    if status == "PAID" and checkout.mentorship_term_months and checkout.installment_count > 1:
        # The final installment already reports this payment.
        return
    if status == "PAID":
        facts.append(("Inscrição" if checkout.in_person_class_id else "Matrícula",
                      "Confirmada" if checkout.in_person_class_id else "Ativa"))
        if checkout.mentorship_term_months:
            facts.append(("E-mail de acesso", "Aguardando envio"))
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
        facts = []
        if status == "PAGA" and instance.number == 1:
            facts.extend([("Matrícula", "Ativa"), ("E-mail de acesso", "Aguardando envio")])
        queue(f"installment:{instance.pk}:{status}", labels[status], [
            ("Comprador", checkout.email), ("Curso", checkout.product_title),
            ("Parcela", f"{instance.number} de {checkout.installment_count}"), ("Valor da parcela", brl(instance.amount)),
            ("Pedido", str(checkout.pk)), *facts])


def first_access_completed(checkout):
    if not settings.OPERATIONS_EMAIL_RECIPIENTS or checkout.environment != "production":
        return
    queue(f"access:{checkout.pk}:activated", "Primeiro acesso concluído", [
        ("Aluno", checkout.email), ("Curso", checkout.product_title), ("Pedido", str(checkout.pk))])


def deliver_operations_emails(limit=40):
    pending = OperationsEmail.objects.filter(sent_at__isnull=True, recipient__in=settings.OPERATIONS_EMAIL_RECIPIENTS)
    due = pending.filter(next_attempt_at__lte=timezone.now()).order_by("next_attempt_at", "pk")
    sent = 0
    for item in list(due[:limit]):
        lease = timezone.now() + timedelta(minutes=10)
        if not pending.filter(pk=item.pk, next_attempt_at=item.next_attempt_at).update(next_attempt_at=lease):
            continue
        facts = dict(item.facts)
        if "E-mail de acesso" in facts:
            receipt = EmailLog.objects.filter(reference=facts["Pedido"], kind=PURCHASE_CONFIRMATION_KIND).first()
            if receipt:
                facts["E-mail de acesso"] = "Enviado" if receipt.status == "sent" else "Aguardando envio"
        subject = " · ".join(filter(None, ("Controle", item.headline, facts.get("Curso"))))
        person = facts.get("Comprador") or facts.get("Aluno")
        preview = " · ".join(filter(None, (person, facts.get("Valor da parcela") or facts.get("Valor do pedido"))))
        delivered = send_transaction_email(subject, item.recipient, category="Operação CETREMER",
            headline=item.headline, paragraphs=[preview or item.headline], facts=list(facts.items()),
            fail_silently=True)
        if delivered:
            pending.filter(pk=item.pk, next_attempt_at=lease).update(sent_at=timezone.now())
            sent += 1
    return sent
