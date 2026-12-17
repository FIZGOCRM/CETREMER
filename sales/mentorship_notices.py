"""Send purpose-specific reminders for open Plantão Sem GPT installments."""

from datetime import timedelta

from django.conf import settings
from .transaction_email import send_transaction_email
from django.urls import reverse
from django.utils import timezone

from courses.templatetags.cetremer import brl
from users.models import EmailLog, SiteSettings
from users.notifications import claim_email_delivery

from .asaas_connections import checkout_origin, client_for_connection
from .integrations.asaas.errors import AsaasError
from .mentorship import GRACE_DAYS
from .models import HostedCheckout, MentorshipInstallment


MENTORSHIP_NOTICE_KIND = "mentorship_payment_notice"
NOTICE_DAYS = (-3, 1, GRACE_DAYS)


def _message(installment, offset, origin):
    due = installment.due_on.strftime("%d/%m/%Y")
    cut = (installment.due_on + timedelta(days=GRACE_DAYS + 1)).strftime("%d/%m/%Y")
    link = origin + reverse("hosted_checkout_status", args=[installment.checkout_id])
    if offset < 0:
        subject = "Sua próxima parcela do Plantão Sem GPT"
        notice = f"A parcela {installment.number} vence em {due}."
    elif offset == GRACE_DAYS:
        subject = "Último dia de tolerância · Plantão Sem GPT"
        notice = f"A parcela {installment.number} venceu em {due}. O acesso às aulas será suspenso a partir de {cut} se ela continuar em aberto."
    else:
        subject = "Parcela em aberto · Plantão Sem GPT"
        notice = f"A parcela {installment.number} venceu em {due}. O acesso às aulas segue ativo até o fim da tolerância. A suspensão começa em {cut}."
    body = (
        f"{notice}\n\nValor da parcela: {brl(installment.amount)}\n\nConsulte e pague sua parcela:\n{link}\n\n"
        "Se você já pagou por boleto, aguarde a confirmação do banco antes de tentar pagar novamente."
    )
    return subject, body, notice, link


def send_mentorship_notices(*, today=None):
    if not settings.ASAAS_MENTORSHIP_NOTICES_ENABLED or not SiteSettings.load().email_host:
        return 0
    today = today or timezone.localdate()
    origin = checkout_origin()
    due_dates = [today - timedelta(days=offset) for offset in NOTICE_DAYS]
    candidates = MentorshipInstallment.objects.filter(
        checkout__environment=settings.ASAAS_ENVIRONMENT, checkout__buyer__is_active=True,
        checkout__status=HostedCheckout.Status.PENDING, number__gt=1, confirmed_at__isnull=True, due_on__in=due_dates,
    ).exclude(status__in=("CONFIRMED", "RECEIVED", "DELETED", "REFUNDED")).select_related(
        "checkout__buyer", "checkout__connection",
    )
    sent = 0
    for installment in candidates.iterator():
        offset = (today - installment.due_on).days
        reference = f"{installment.pk}:{installment.due_on.isoformat()}:{offset}"
        if EmailLog.objects.filter(kind=MENTORSHIP_NOTICE_KIND, reference=reference, status="sent").exists():
            continue
        try:
            observed = client_for_connection(installment.checkout.connection).get_payment(installment.gateway_id)
        except AsaasError:
            continue
        if (
            observed.status not in {"PENDING", "OVERDUE"} or observed.external_reference != str(installment.checkout_id)
            or observed.due_on != installment.due_on or observed.amount != installment.amount
            or observed.customer_id != installment.checkout.gateway_customer_id
            or observed.billing_type not in installment.checkout.billing_types
        ):
            continue
        subject, body, notice, link = _message(installment, offset, origin)
        log, _ = EmailLog.objects.get_or_create(
            kind=MENTORSHIP_NOTICE_KIND, reference=reference,
            defaults={"user": installment.checkout.buyer, "subject": subject, "body": body},
        )
        token = claim_email_delivery(log.pk)
        if not token:
            continue
        delivered = False
        try:
            delivered = bool(send_transaction_email(subject, installment.checkout.email, category="Parcelas da mentoria",
                headline=subject.split(" · ")[0], name=installment.checkout.name, paragraphs=[notice],
                facts=[("Valor da parcela", brl(installment.amount))], action="Consultar parcela", url=link,
                note="Se já pagou por boleto, aguarde a confirmação do banco.", fail_silently=True))
        except (OSError, ValueError):
            pass
        finally:
            EmailLog.objects.filter(pk=log.pk, delivery_token=token).update(
                status="sent" if delivered else "failed", delivery_token="",
                delivery_claimed_at=None if delivered else timezone.now(),
            )
        sent += delivered
    return sent
