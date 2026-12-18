"""Checkout and customer billing page for Plantão Sem GPT."""

from decimal import Decimal
from uuid import UUID, uuid4

from django import forms
from django.conf import settings
from django.core import signing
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
from .catalog_checkout import _read_invoice, open_catalog_checkout
from .hosted_checkout import BROWSER_SESSION, checkout_route, connected_checkout
from .integrations.asaas.client import invoice_url
from .integrations.asaas.errors import AsaasError
from .mentorship import COURSE_SLUG, GRACE_DAYS, MAX_INSTALLMENTS, METHODS, OFFER_CODE, TERM_MONTHS, sync_mentorship_payment
from .models import HostedCheckout, HostedCheckoutItem, Offer
from .registration_resume import RESUMED_REGISTRATIONS, send_resume_link
from .sale_pricing import installment_amounts


TEST_SALT = "mentorship-live-test-v1"
TEST_PRICE = Decimal("10.00")


class MentorshipForm(forms.Form):
    name = forms.CharField(label="Nome completo", max_length=255, widget=forms.TextInput(attrs={"autocomplete": "name"}))
    email = forms.EmailField(label="Seu e-mail", widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    cpf = forms.CharField(label="CPF de quem vai pagar", max_length=20, validators=[validate_cpf])
    method = forms.ChoiceField(label="Forma de pagamento", choices=METHODS, widget=forms.RadioSelect)
    installments = forms.TypedChoiceField(label="Parcelas", coerce=int)
    total = forms.DecimalField(widget=forms.HiddenInput, max_digits=10, decimal_places=2)

    def __init__(self, *args, amount, max_installments=MAX_INSTALLMENTS, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["total"] = amount
        self.fields["installments"].required = False
        choices = []
        self.installment_details = {}
        for count in range(1, max_installments + 1):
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


PAYMENT_COOKIE = "mentorship_checkout"
PAYMENT_COOKIE_AGE = 30 * 86400


def remembers_payment(request, purchase):
    return request.get_signed_cookie(
        PAYMENT_COOKIE, default="", salt="mentorship-payment", max_age=PAYMENT_COOKIE_AGE,
    ) == str(purchase.pk)


def payment_redirect(request, purchase, target):
    from .funnel import record_mentorship_redirect
    record_mentorship_redirect(purchase, request.POST.get("funnel_token"))
    response = redirect(target)
    response.set_signed_cookie(
        PAYMENT_COOKIE, str(purchase.pk), salt="mentorship-payment", max_age=PAYMENT_COOKIE_AGE,
        path=reverse("mentorship_checkout"), secure=request.is_secure(), httponly=True, samesite="Lax",
    )
    return response


@transaction.atomic
def _prepare_order(*, course, offer, connection, buyer, data, browser_id, test_id=None):
    offer = Offer.objects.select_for_update().get(pk=offer.pk)
    if not offer.is_active:
        raise Offer.DoesNotExist
    amount = TEST_PRICE if test_id else offer.amount
    if amount != data["total"]:
        raise Offer.DoesNotExist
    if test_id:
        claimed = mentorship_orders().filter(pk=test_id).first()
        if claimed:
            if claimed.browser_id != UUID(browser_id) or claimed.email != data["email"].lower():
                raise Http404
            return claimed, False
    orders = mentorship_orders().filter(course=course, email=data["email"].lower())
    existing = orders.filter(status=HostedCheckout.Status.PENDING).first()
    if existing:
        if test_id:
            raise forms.ValidationError("Use um e-mail de teste que ainda não tenha uma compra em aberto para esta mentoria.")
        if existing.connection_id != connection.pk:
            raise IntegrityError("A cobrança anterior usa outra conexão.")
        return existing, False
    purchase = HostedCheckout.objects.create(
        pk=test_id or uuid4(),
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
def mentorship_checkout(request, invite=None):
    test_id = None
    if invite:
        try:
            test_id = UUID(signing.loads(invite, salt=TEST_SALT, max_age=86400))
        except (signing.BadSignature, ValueError, TypeError):
            raise Http404
        claimed = mentorship_orders().filter(pk=test_id).first()
        if claimed:
            if not can_open_mentorship_order(request, claimed):
                raise Http404
            return redirect(checkout_route(claimed))
    course = get_object_or_404(Course, slug=COURSE_SLUG, is_published=True)
    buyer = request.user if request.user.is_authenticated else None
    if buyer and buyer.role != User.Role.STUDENT:
        raise Http404
    if buyer:
        existing = mentorship_orders().filter(
            course=course, buyer=buyer, status=HostedCheckout.Status.PENDING,
        ).first()
        if existing and existing.confirmed_at:
            return redirect(checkout_route(existing))
        if has_course_access(buyer.student_profile, course):
            return redirect("member_course", course_slug=course.slug)

    offer = Offer.objects.filter(
        course=course, code=OFFER_CODE, is_active=True, kind=Offer.Kind.ONE_OFF, access_days__gt=0,
    ).first() if settings.ASAAS_MENTORSHIP_CHECKOUT_ENABLED else None
    connection = connected_checkout(require_verified_webhook=True) if offer else None
    amount = TEST_PRICE if test_id else offer.amount if offer else None
    context = {"course": course, "amount": amount, "is_test": bool(test_id), "offer": offer, "grace_days": GRACE_DAYS, "term_months": TERM_MONTHS}
    if not connection:
        return render(request, "sales/mentorship_checkout.html", context, status=503)

    form = MentorshipForm(
        request.POST if request.method == "POST" else None, amount=amount, max_installments=1 if test_id else MAX_INSTALLMENTS,
        initial={"name": buyer.get_full_name() if buyer else "", "email": buyer.email if buyer else "", "installments": 1},
    )
    context["form"] = form
    context["measure_checkout"] = settings.SALES_FUNNEL_ENABLED and not test_id
    if buyer:
        form.fields["email"].disabled = True
    if request.method != "POST":
        return render(request, "sales/mentorship_checkout.html", context)
    if not form.is_valid():
        return render(request, "sales/mentorship_checkout.html", context, status=400)

    data = form.cleaned_data
    if not buyer and User.objects.filter(email__iexact=data["email"]).exists():
        prior = mentorship_orders().filter(course=course, email__iexact=data["email"]).exclude(
            status__in=[HostedCheckout.Status.FAILED, HostedCheckout.Status.CANCELED, HostedCheckout.Status.REFUNDED],
        ).order_by("-created_at").first()
        if not prior or not (can_open_mentorship_order(request, prior) or remembers_payment(request, prior)):
            return redirect(reverse("login") + "?next=" + request.path)
        if prior.confirmed_at or prior.status == HostedCheckout.Status.PAID:
            if can_open_mentorship_order(request, prior):
                return redirect(checkout_route(prior))
            return render(request, "sales/mentorship_payment_confirmed.html")
    browser_id = request.session.setdefault(BROWSER_SESSION, str(uuid4()))
    try:
        purchase, created = _prepare_order(
            course=course, offer=offer, connection=connection, buyer=buyer, data=data, browser_id=browser_id, test_id=test_id,
        )
    except forms.ValidationError as exc:
        form.add_error(None, exc)
        return render(request, "sales/mentorship_checkout.html", context, status=409)
    except Offer.DoesNotExist:
        return redirect("mentorship_checkout")
    except (IntegrityError, OperationalError):
        form.add_error(None, "A solicitação está em processamento. Aguarde e tente novamente.")
        return render(request, "sales/mentorship_checkout.html", context, status=503)
    if not created and not (can_open_mentorship_order(request, purchase) or remembers_payment(request, purchase)):
        sent = send_resume_link(purchase)
        return render(request, "sales/mentorship_resume_sent.html", {
            "sent": sent, "email": data["email"], "retry_url": reverse("mentorship_checkout"),
        }, status=200 if sent else 503)
    selection_changed = (
        purchase.billing_types != [data["method"]] or purchase.installment_count != data["installments"]
        or purchase.amount != data["total"]
    )
    if not created and purchase.confirmed_at:
        return render(request, "sales/mentorship_payment_confirmed.html")
    if not created and (purchase.payment_id or selection_changed):
        try:
            if not purchase.payment_id:
                raise AsaasError("invoice_not_ready")
            api = client_for_connection(purchase.connection)
            if api.config.environment != purchase.environment:
                raise AsaasError("environment_mismatch")
            payment_id, group, payments = _read_invoice(purchase, api.get_payment(purchase.payment_id), api)
            if any(payment.status not in {"PENDING", "OVERDUE"} for payment in payments):
                if any(payment.status in {"CONFIRMED", "RECEIVED"} for payment in payments):
                    sync_mentorship_payment(purchase.pk, payments, payment_id=payment_id, group=group)
                    return render(request, "sales/mentorship_payment_confirmed.html")
                raise AsaasError("payment_under_review")
            if not selection_changed and purchase.hosted_url:
                target = invoice_url(purchase.hosted_url, purchase.environment)
                send_resume_link(purchase)
                return payment_redirect(request, purchase, target)
            if not selection_changed:
                return redirect(checkout_route(purchase))
            api.cancel_unpaid_invoice(payment_id, group)
            with transaction.atomic():
                previous = mentorship_orders().filter(pk=purchase.pk, confirmed_at__isnull=True)
                if not previous.filter(status__in=[HostedCheckout.Status.PENDING, HostedCheckout.Status.CANCELED]).update(
                    status=HostedCheckout.Status.CANCELED, hosted_url="",
                ):
                    raise IntegrityError("O pedido mudou durante a troca.")
                from .operations_email import checkout_status
                checkout_status(purchase, HostedCheckout.Status.CANCELED)
                purchase, created = _prepare_order(
                    course=course, offer=offer, connection=connection, buyer=buyer, data=data, browser_id=browser_id, test_id=test_id,
                )
        except (AsaasError, IntegrityError, OperationalError):
            form.add_error(None, "A troca ainda não foi confirmada. Aguarde um instante e tente novamente.")
            return render(request, "sales/mentorship_checkout.html", context, status=503)
    if created:
        from .funnel import PLANTAO, attribute_order
        if not test_id:
            attribute_order(purchase.pk, PLANTAO, request.POST.get("funnel_token"))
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
            target = invoice_url(purchase.hosted_url, purchase.environment)
            send_resume_link(purchase)
            return payment_redirect(request, purchase, target)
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
