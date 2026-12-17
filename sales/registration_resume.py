"""Resume an existing in-person registration after email verification."""

from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.core import signing
from courses.templatetags.cetremer import brl
from .transaction_email import send_transaction_email
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from users.models import SiteSettings

from .asaas_connections import checkout_origin
from .hosted_checkout import checkout_route
from .integrations.asaas.errors import AsaasError
from .models import HostedCheckout, InPersonClass


RESUMED_REGISTRATIONS = "resumed_registrations"
TOKEN_SALT = "sales.in-person-resume"
TOKEN_AGE = timedelta(minutes=30)
RESEND_AFTER = timedelta(minutes=2)


def _registrations():
    return HostedCheckout.objects.filter(
        is_catalog=True, environment=settings.ASAAS_ENVIRONMENT,
    ).filter(
        Q(in_person_class__program__in=(InPersonClass.Program.ACLS, InPersonClass.Program.PALS))
        | Q(mentorship_term_months__isnull=False),
    )


def send_resume_link(purchase, *, initial=False):
    if not SiteSettings.load().email_host:
        return False
    try:
        origin = checkout_origin()
    except AsaasError:
        return False

    now = timezone.now()
    pending = _registrations().filter(pk=purchase.pk, status=HostedCheckout.Status.PENDING)
    available = pending.filter(
        Q(resume_requested_at__isnull=True) | Q(resume_requested_at__lte=now - RESEND_AFTER),
    )
    if not available.update(resume_requested_at=now):
        return pending.exists()

    token = signing.dumps([str(purchase.pk), now.isoformat()], salt=TOKEN_SALT)
    path = reverse("resume_in_person_registration", args=[token])
    subject = "Compra iniciada · Plantão Sem GPT" if purchase.mentorship_term_months else "Continue sua inscrição na CETREMER"
    if initial and purchase.in_person_class_id:
        subject = f"Compra iniciada · {purchase.product_title}"
    note = ("Se já pagou por boleto, aguarde a compensação bancária. " if purchase.billing_types == ["BOLETO"]
            else "Se já pagou, aguarde a confirmação do Asaas. ")
    try:
        sent = send_transaction_email(subject, purchase.email, category="Sua compra",
            headline="Aguardando pagamento", name=purchase.name,
            paragraphs=["Se você está pagando no Asaas, basta concluir por lá. Se fechou a página ou teve dificuldade para pagar, use o botão abaixo."],
            facts=[("Curso", purchase.product_title), ("Valor da compra", brl(purchase.amount))],
            action="Continuar pagamento", url=origin + path,
            note=note + "Este link de continuação vale por 30 minutos e pode ser usado uma vez.", fail_silently=True)
    except (OSError, ValueError):
        sent = 0
    if not sent:
        pending.filter(resume_requested_at=now).update(resume_requested_at=None)
    return bool(sent)


def _token_orders(token):
    try:
        checkout_id, requested_at = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_AGE)
        checkout_id = UUID(checkout_id)
        requested_at = parse_datetime(requested_at)
    except (signing.BadSignature, TypeError, ValueError, AttributeError):
        return HostedCheckout.objects.none()
    if requested_at is None or timezone.is_naive(requested_at):
        return HostedCheckout.objects.none()

    return _registrations().filter(
        pk=checkout_id, resume_requested_at=requested_at,
        status__in=(HostedCheckout.Status.PENDING, HostedCheckout.Status.PAID),
    )


@never_cache
@require_http_methods(["GET", "POST"])
def resume_registration(request, token):
    valid = _token_orders(token)
    if request.method == "POST":
        purchase = valid.first()
        if purchase and valid.update(resume_requested_at=None):
            resumed = request.session.get(RESUMED_REGISTRATIONS, [])
            request.session[RESUMED_REGISTRATIONS] = [*resumed[-19:], str(purchase.pk)]
            response = redirect(checkout_route(purchase))
        else:
            response = render(request, "sales/resume_registration.html", {"invalid": True}, status=404)
    else:
        invalid = not valid.exists()
        response = render(request, "sales/resume_registration.html", {"invalid": invalid}, status=404 if invalid else 200)
    response["Referrer-Policy"] = "no-referrer"
    return response
