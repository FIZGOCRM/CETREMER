"""Checkout and customer billing page for Plantão Sem GPT."""

from uuid import uuid4

from django import forms
from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from courses.access import has_course_access
from courses.models import Course
from courses.templatetags.cetremer import brl
from users.models import User
from users.validators import validate_cpf

from .asaas_connections import client_for_connection
from .catalog_checkout import open_catalog_checkout
from .hosted_checkout import BROWSER_SESSION, checkout_route, connected_checkout
from .integrations.asaas.client import invoice_url
from .integrations.asaas.errors import AsaasError
from .mentorship import COURSE_SLUG, GRACE_DAYS, MAX_INSTALLMENTS, METHODS, OFFER_CODE, TERM_MONTHS
from .models import HostedCheckout, HostedCheckoutItem, Offer
from .registration_resume import RESUMED_REGISTRATIONS, send_resume_link
from .sale_pricing import installment_amounts


class MentorshipForm(forms.Form):
    name = forms.CharField(label="Nome completo", max_length=255, widget=forms.TextInput(attrs={"autocomplete": "name"}))
    email = forms.EmailField(label="Seu e-mail", widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    cpf = forms.CharField(label="CPF de quem vai pagar", max_length=20, validators=[validate_cpf])
    method = forms.ChoiceField(label="Forma de pagamento", choices=METHODS, widget=forms.RadioSelect)
    installments = forms.TypedChoiceField(label="Parcelas", coerce=int)
    total = forms.DecimalField(widget=forms.HiddenInput, max_digits=10, decimal_places=2)

    def __init__(self, *args, amount, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["total"] = amount
        self.fields["installments"].required = False
        choices = []
        self.installment_details = {}
        for count in range(1, MAX_INSTALLMENTS + 1):
            installment, last = installment_amounts(amount, count)
            if count == 1:
                label = f"À vista · {brl(amount)}"
            else:
                label = f"{count}x de {brl(installment)}"
            if installment != last:
                self.installment_details[count] = (
                    f"As primeiras {count - 1} parcelas são de {brl(installment)} cada. "
                    f"A última é de {brl(last)}."
                )
            choices.append((count, label))
        self.fields["installments"].choices = choices

    def clean(self):
        data = super().clean()
        method = data.get("method")
        count = data.get("installments")
        if method == "PIX":
            if count and count != 1:
                self.add_error("installments", "O pagamento por Pix é à vista.")
            else:
                data["installments"] = 1
        elif method == "BOLETO" and not count and "installments" not in self.errors:
            self.add_error("installments", "Selecione o número de parcelas do boleto.")
        return data

    def clean_cpf(self):
        return validate_cpf(self.cleaned_data["cpf"])


def mentorship_orders():
    return HostedCheckout.objects.filter(
        mentorship_term_months__isnull=False, environment=settings.ASAAS_ENVIRONMENT,
    )


def can_open_mentorship_order(request, purchase):
    return (
        request.session.get(BROWSER_SESSION) == str(purchase.browser_id)
        or str(purchase.pk) in request.session.get(RESUMED_REGISTRATIONS, [])
        or (request.user.is_authenticated and request.user.role == User.Role.STUDENT and purchase.buyer_id == request.user.pk)
    )


@transaction.atomic
def _prepare_order(*, course, offer, connection, buyer, data, browser_id):
    offer = Offer.objects.select_for_update().get(pk=offer.pk)
    if not offer.is_active:
        raise Offer.DoesNotExist
    if offer.amount != data["total"]:
        raise Offer.DoesNotExist
    orders = mentorship_orders().filter(course=course, email=data["email"].lower())
    existing = orders.filter(status=HostedCheckout.Status.PENDING).first()
    if existing:
        if existing.connection_id != connection.pk:
            raise IntegrityError("A cobrança anterior usa outra conexão.")
        return existing, False
    amount = offer.amount
    purchase = HostedCheckout.objects.create(
        course=course, environment=connection.environment, connection=connection, buyer=buyer,
        browser_id=browser_id, email=data["email"].lower(), name=data["name"], amount=amount,
        is_catalog=True, billing_types=[data["method"]], installment_count=data["installments"],
        mentorship_term_months=TERM_MONTHS,
    )
    HostedCheckoutItem.objects.create(
        checkout=purchase, course=course, name=course.title, amount=amount, access_days=offer.access_days,
    )
    return purchase, True


@never_cache
@sensitive_post_parameters("cpf")
@require_http_methods(["GET", "HEAD", "POST"])
def mentorship_checkout(request):
    course = get_object_or_404(Course, slug=COURSE_SLUG, is_published=True)
    buyer = request.user if request.user.is_authenticated else None
    if buyer and buyer.role != User.Role.STUDENT:
        raise Http404
    if buyer:
        existing = mentorship_orders().filter(
            course=course, buyer=buyer, status=HostedCheckout.Status.PENDING,
        ).first()
        if existing:
            return redirect(checkout_route(existing))
        if has_course_access(buyer.student_profile, course):
            return redirect("member_course", course_slug=course.slug)

    offer = Offer.objects.filter(
        course=course, code=OFFER_CODE, is_active=True, kind=Offer.Kind.ONE_OFF, access_days__gt=0,
    ).first() if settings.ASAAS_MENTORSHIP_CHECKOUT_ENABLED else None
    connection = connected_checkout(require_verified_webhook=True) if offer else None
    context = {"course": course, "offer": offer, "grace_days": GRACE_DAYS, "term_months": TERM_MONTHS}
    if not connection:
        return render(request, "sales/mentorship_checkout.html", context, status=503)

    form = MentorshipForm(
        request.POST if request.method == "POST" else None, amount=offer.amount,
        initial={"name": buyer.get_full_name() if buyer else "", "email": buyer.email if buyer else "", "installments": 1},
    )
    context["form"] = form
    if buyer:
        form.fields["email"].disabled = True
    if request.method != "POST":
        return render(request, "sales/mentorship_checkout.html", context)
    if not form.is_valid():
        return render(request, "sales/mentorship_checkout.html", context, status=400)

    data = form.cleaned_data
    if not buyer and User.objects.filter(email__iexact=data["email"]).exists():
        return redirect(reverse("login") + "?next=" + reverse("mentorship_checkout"))
    browser_id = request.session.setdefault(BROWSER_SESSION, str(uuid4()))
    try:
        purchase, created = _prepare_order(
            course=course, offer=offer, connection=connection, buyer=buyer, data=data, browser_id=browser_id,
        )
    except Offer.DoesNotExist:
        return redirect("mentorship_checkout")
    except (IntegrityError, OperationalError):
        form.add_error(None, "A solicitação está em processamento. Aguarde e tente novamente.")
        return render(request, "sales/mentorship_checkout.html", context, status=503)
    if not created and not can_open_mentorship_order(request, purchase):
        sent = send_resume_link(purchase)
        return render(request, "sales/registration_resume_sent.html", {
            "sent": sent, "retry_url": reverse("mentorship_checkout"),
        }, status=200 if sent else 503)
    if created:
        try:
            open_catalog_checkout(purchase, document=data["cpf"])
        except AsaasError:
            return redirect(checkout_route(purchase))
        purchase.refresh_from_db()
    if (
        purchase.status == HostedCheckout.Status.PENDING and not purchase.confirmed_at and purchase.hosted_url
        and purchase.billing_types == [data["method"]] and purchase.installment_count == data["installments"]
        and purchase.amount == data["total"]
    ):
        try:
            return redirect(invoice_url(purchase.hosted_url, purchase.environment))
        except AsaasError:
            pass
    return redirect(checkout_route(purchase))


@never_cache
@require_safe
def mentorship_installment(request, checkout_id, number):
    purchase = get_object_or_404(mentorship_orders(), pk=checkout_id)
    if not can_open_mentorship_order(request, purchase):
        raise Http404
    installment = get_object_or_404(purchase.mentorship_installments, number=number)
    if installment.confirmed_at or installment.status in {"REFUNDED", "DELETED"}:
        return redirect(checkout_route(purchase))
    try:
        return redirect(client_for_connection(purchase.connection).get_catalog_invoice(installment.gateway_id).url)
    except AsaasError:
        return render(request, "sales/mentorship_installment_unavailable.html", {"purchase": purchase}, status=503)
