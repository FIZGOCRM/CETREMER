"""Asaas checkout for a physical class, independent of the online course catalog."""

from decimal import Decimal
from uuid import UUID, uuid4

from django import forms
from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from courses.templatetags.cetremer import brl
from users.models import User
from users.validators import validate_cpf

from .catalog_checkout import open_catalog_checkout, priced_payment_choices
from .funnel import attribute_order
from .hosted_checkout import BROWSER_SESSION, PAYMENT_LABELS, checkout_route, connected_checkout
from .integrations.asaas.errors import AsaasError
from .models import AsaasSalesFees, HostedCheckout, InPersonClass
from .registration_resume import RESUMED_REGISTRATIONS, send_resume_link
from .sale_pricing import installment_amounts
from .views import BuyerForm

PILOT_PRICE = Decimal("60.00")
PILOT_TOTAL = Decimal("10.00")


class RegistrationPaymentSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        option["attrs"].update(self.payment_details[str(value)])
        return option


class RegistrationForm(BuyerForm):
    class_id = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    cpf = forms.CharField(
        label="CPF de quem vai pagar", max_length=20, validators=[validate_cpf],
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}),
    )
    payment = forms.ChoiceField(label="Forma de pagamento", widget=RegistrationPaymentSelect)

    def __init__(self, *args, options, pilot_email="", **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs["autocomplete"] = "name"
        self.fields["email"].widget.attrs["autocomplete"] = "email"
        choices = []
        details = {}
        for key, (_, quote) in options.items():
            total = brl(quote.total)
            label = quote.label
            breakdown = ""
            if quote.installments > 1:
                installment, last = installment_amounts(quote.total, quote.installments)
                if installment == last:
                    label = f"{quote.installments}x de {brl(installment)}"
                else:
                    label = f"{quote.installments} parcelas"
                    breakdown = f"{quote.installments - 1} de {brl(installment)} e última de {brl(last)}"
            choices.append((key, f"{label} · total {total}"))
            details[key] = {
                "data-method": quote.method,
                "data-method-label": PAYMENT_LABELS[quote.method],
                "data-total": total,
                "data-discount": brl(quote.discount) if quote.discount else "",
                "data-surcharge": brl(quote.surcharge) if quote.surcharge else "",
                "data-breakdown": breakdown,
            }
        self.fields["payment"].choices = choices
        self.fields["payment"].widget.payment_details = details
        if pilot_email:
            self.fields["email"].disabled = True
            self.initial["email"] = pilot_email

    def clean_cpf(self):
        return validate_cpf(self.cleaned_data["cpf"])


def _available_classes(program):
    classes = InPersonClass.objects.filter(program=program, is_active=True, starts_on__gt=timezone.localdate())
    return classes.filter(amount=PILOT_PRICE) if program == InPersonClass.Program.PILOT else classes


def _payment_options(turma, *, fees=None):
    pilot = turma.program == InPersonClass.Program.PILOT
    options = priced_payment_choices(
        turma.amount, turma.pk, methods=("PIX",) if pilot else settings.ASAAS_IN_PERSON_CHECKOUT_METHODS,
        fees=fees, in_person=True,
    )
    if pilot:
        return {key: value for key, value in options.items() if value[1].total == PILOT_TOTAL}
    return options


@transaction.atomic
def _prepare_registration(*, connection, selected, browser_id, name, email, payment):
    current = _available_classes(selected.program).select_for_update().filter(pk=selected.pk).first()
    if not current or current.registration_label != selected.registration_label:
        raise ValidationError("A turma foi alterada. Escolha a data novamente.")

    reserved_statuses = [HostedCheckout.Status.PENDING, HostedCheckout.Status.PAID]
    if current.program == InPersonClass.Program.PILOT:
        reserved_statuses.append(HostedCheckout.Status.REFUNDED)
    existing = HostedCheckout.objects.filter(
        in_person_class=current, environment=connection.environment, email=email,
        status__in=reserved_statuses,
    ).first()
    if existing:
        if existing.status != HostedCheckout.Status.PENDING:
            raise ValidationError("Já existe uma inscrição concluída para este e-mail nesta turma.")
        if existing.connection_id != connection.pk or (
            current.program == InPersonClass.Program.PILOT and existing.browser_id != browser_id
        ):
            raise ValidationError("Há uma inscrição aguardando pagamento. Retome na sessão original ou fale com a equipe.")
        return existing, False

    choices = _payment_options(current)
    if payment not in choices:
        raise ValidationError("O valor mudou. Confira as formas de pagamento e tente novamente.")
    _, quote = choices[payment]
    purchase = HostedCheckout.objects.create(
        environment=connection.environment, connection=connection, browser_id=browser_id,
        in_person_class=current, email=email, name=name, amount=quote.total, class_label=current.registration_label,
        billing_types=[quote.method], is_catalog=True, installment_count=quote.installments,
        discount=quote.discount, surcharge=quote.surcharge,
    )
    return purchase, True


@never_cache
@sensitive_post_parameters("cpf", "funnel_token")
@sensitive_variables("form", "data")
@require_http_methods(["GET", "HEAD", "POST"])
def in_person_checkout(request, program):
    if program not in InPersonClass.Program.values or getattr(request, "member_preview", False):
        raise Http404

    pilot = program == InPersonClass.Program.PILOT
    pilot_email = settings.ASAAS_IN_PERSON_PILOT_EMAIL.casefold() if pilot else ""
    if pilot:
        if not pilot_email:
            raise Http404
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not (
            request.user.is_active and request.user.role == User.Role.STUDENT
            and request.user.email.casefold() == pilot_email
        ):
            raise Http404
    methods = ("PIX",) if pilot else settings.ASAAS_IN_PERSON_CHECKOUT_METHODS
    enabled = (pilot or settings.ASAAS_IN_PERSON_CHECKOUT_ENABLED) and methods and set(methods).issubset(PAYMENT_LABELS)
    connection = connected_checkout(require_verified_webhook=True) if enabled else None
    submitting = request.method == "POST"
    options_by_class = {}
    if connection:
        fees = AsaasSalesFees.objects.filter(environment=connection.environment).first() or AsaasSalesFees()
        for row in _available_classes(program):
            choices = _payment_options(row, fees=fees)
            if choices:
                options_by_class[str(row.pk)] = (row, choices)
    if pilot and len(options_by_class) != 1:
        options_by_class.clear()
    class_code = request.POST.get("class_id") if submitting else request.GET.get("turma")
    if pilot and not submitting:
        class_code = next(iter(options_by_class), None)
    selected, options = options_by_class.get(class_code, (None, {}))
    form = None
    status = 200
    error = ""
    if submitting and not connection:
        status = 503
    elif submitting and not selected:
        status = 400
        error = "Esta turma não está disponível. Escolha outra data."
    elif selected:
        form = RegistrationForm(
            request.POST.copy() if submitting else None, options=options, initial={"class_id": selected.pk},
            pilot_email=pilot_email,
        )
        if submitting:
            status = 400
            if form.is_valid():
                data = form.cleaned_data
                try:
                    purchase, created = _prepare_registration(
                        connection=connection, selected=selected,
                        browser_id=UUID(request.session.setdefault(BROWSER_SESSION, str(uuid4()))),
                        name=data["name"], email=data["email"].lower(), payment=data["payment"],
                    )
                except ValidationError as exc:
                    form.add_error(None, exc)
                except (IntegrityError, OperationalError):
                    form.add_error(None, "A inscrição está sendo processada. Aguarde e tente novamente.")
                    status = 503
                else:
                    if (
                        not created and purchase.browser_id != UUID(request.session[BROWSER_SESSION])
                        and str(purchase.pk) not in request.session.get(RESUMED_REGISTRATIONS, [])
                    ):
                        sent = send_resume_link(purchase)
                        return render(request, "sales/registration_resume_sent.html", {
                            "sent": sent, "retry_url": f"{request.path}?turma={selected.pk}",
                        }, status=200 if sent else 503)
                    if created:
                        if not pilot and settings.SALES_FUNNEL_ENABLED and request.POST.get("partner_opt_in") == "yes":
                            request.session[f"partner_checkout:{purchase.pk}"] = "created"
                        try:
                            open_catalog_checkout(purchase, document=data["cpf"])
                        except AsaasError:
                            pass
                        if not pilot:
                            purchase.refresh_from_db()
                            if purchase.hosted_url:
                                send_resume_link(purchase, initial=True)
                            attribute_order(purchase.pk, program, request.POST.get("funnel_token"))
                    return redirect(checkout_route(purchase))
            form.data["cpf"] = ""
    elif class_code:
        error = "Esta turma não está disponível. Escolha outra data."

    response = render(request, "sales/in_person_checkout.html", {
        "program": program, "title": InPersonClass.Program(program).label,
        "dates": [row for row, _ in options_by_class.values()],
        "selected": selected, "form": form, "error": error,
        "checkout_action": request.path, "pilot": pilot,
        "sales_funnel_enabled": settings.SALES_FUNNEL_ENABLED and not pilot,
    }, status=status)
    if request.GET.get("jornada"):
        response["Referrer-Policy"] = "no-referrer"
    return response
