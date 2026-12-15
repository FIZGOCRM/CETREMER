"""Purchase receipts are queued with enrollment and delivered after commit."""

from functools import partial

from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import F
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.views.decorators.debug import sensitive_variables

from courses.templatetags.cetremer import brl
from users.models import EmailLog, SiteSettings, User
from users.notifications import PURCHASE_CONFIRMATION_KIND, available_email_deliveries, claim_email_delivery

from .asaas_connections import checkout_origin
from .models import HostedCheckout


def record_purchase_confirmation(user, checkout, *, billing_type, installments):
    """Persist the receipt in the same transaction that confirms the purchase."""
    if checkout.status != HostedCheckout.Status.PAID:
        raise ValueError("O e-mail de compra exige um pagamento confirmado.")
    method = {"PIX": "Pix", "BOLETO": "Boleto", "CREDIT_CARD": "Cartão de crédito"}[billing_type]
    if billing_type == "CREDIT_CARD" and installments and installments > 1:
        method += f" ({installments} parcelas)"
    details = render_to_string("sales/purchase_receipt.txt", {
        "titles": [checkout.product_title] if checkout.in_person_class_id else checkout.items.order_by("pk").values_list("name", flat=True),
        "total": brl(checkout.amount),
        "method": method,
        "reference": checkout.pk,
        "class_label": checkout.class_label,
        "in_person": bool(checkout.in_person_class_id),
    }).strip()
    receipt, created = EmailLog.objects.get_or_create(
        kind=PURCHASE_CONFIRMATION_KIND, reference=str(checkout.pk),
        defaults={
            "user": user, "body": details,
            "subject": "Inscrição confirmada na CETREMER" if checkout.in_person_class_id else "Pagamento confirmado na CETREMER",
        },
    )
    if receipt.user_id != getattr(user, "pk", None):
        raise ValueError("O registro da compra pertence a outro aluno.")
    if created:
        transaction.on_commit(partial(_deliver_purchase_confirmation, receipt.pk), robust=True)


@sensitive_variables("body", "token", "activation_url")
def _send_receipt(receipt, checkout):
    user = receipt.user
    body = receipt.body
    if checkout.status == HostedCheckout.Status.REFUNDED:
        body += "\n\nEste pagamento foi estornado."
    elif user and user.is_active and user.role == User.Role.STUDENT and user.email.casefold() == checkout.email.casefold():
        origin = checkout_origin()
        course_url = origin + reverse("member_course", args=[checkout.course.slug])
        if user.has_usable_password():
            body += f"\n\nAcesse o curso com sua conta CETREMER:\n{course_url}"
        else:
            token = default_token_generator.make_token(user)
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            activation_url = origin + reverse("password_reset_confirm", args=[uid, token])
            body += (
                f"\n\nCrie sua senha para o primeiro acesso:\n{activation_url}"
                f"\n\nDepois de criar sua senha, entre com o e-mail da compra e acesse o curso:\n{course_url}"
            )
    return send_mail(receipt.subject, body, None, [checkout.email], fail_silently=False)


def _deliver_purchase_confirmation(log_id, *, smtp_configured=False):
    if not smtp_configured and not SiteSettings.load().email_host:
        return False
    token = claim_email_delivery(log_id)
    if not token:
        return False
    status = "failed"
    try:
        receipt = EmailLog.objects.select_related("user").get(pk=log_id)
        checkout = HostedCheckout.objects.select_related("course").get(pk=receipt.reference)
        if _send_receipt(receipt, checkout):
            status = "sent"
    except Exception:
        # SMTP exceptions may include transport details. The receipt remains retryable.
        pass
    finally:
        EmailLog.objects.filter(pk=log_id, delivery_token=token).update(
            status=status, delivery_token="", delivery_claimed_at=None if status == "sent" else timezone.now(),
        )
    return status == "sent"


def retry_purchase_confirmations(*, limit=20):
    """Retry a bounded batch and return the number delivered by this worker."""
    if not SiteSettings.load().email_host:
        return 0
    pending = EmailLog.objects.filter(kind=PURCHASE_CONFIRMATION_KIND).exclude(status="sent")
    log_ids = list(pending.filter(available_email_deliveries(timezone.now())).order_by(
        F("delivery_claimed_at").asc(nulls_first=True), "pk",
    ).values_list("pk", flat=True)[:limit])
    return sum(_deliver_purchase_confirmation(pk, smtp_configured=True) for pk in log_ids)
