"""Asaas checkout for a physical class, independent of the online course catalog."""

from uuid import UUID, uuid4

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from users.validators import validate_cpf

from .catalog_checkout import open_catalog_checkout, priced_payment_choices
from .hosted_checkout import BROWSER_SESSION, PAYMENT_LABELS, checkout_route, connected_checkout
from .integrations.asaas.errors import AsaasError
from .models import AsaasSalesFees, HostedCheckout, InPersonClass
from .views import BuyerForm


class RegistrationForm(BuyerForm):
    class_id = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    cpf = forms.CharField(
        label="CPF de quem vai pagar", max_length=20, validators=[validate_cpf],
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}),
    )
    payment = forms.ChoiceField(label="Forma de pagamento")

    def __init__(self, *args, options, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["payment"].choices = [(key, label) for key, (label, _) in options.items()]

    def clean_cpf(self):
        return validate_cpf(self.cleaned_data["cpf"])


def _connection():
    methods = settings.ASAAS_IN_PERSON_CHECKOUT_METHODS
    if not settings.ASAAS_IN_PERSON_CHECKOUT_ENABLED or not methods or not set(methods).issubset(PAYMENT_LABELS):
        return None
    return connected_checkout(require_verified_webhook=True)


def _available_classes(program):
    return InPersonClass.objects.filter(program=program, is_active=True, starts_on__gt=timezone.localdate())


@transaction.atomic
def _prepare_registration(*, connection, selected, browser_id, name, email, payment):
    current = _available_classes(selected.program).select_for_update().filter(pk=selected.pk).first()
    if not current or current.registration_label != selected.registration_label:
        raise ValidationError("A turma foi alterada. Escolha a data novamente.")

    existing = HostedCheckout.objects.filter(
        in_person_class=current, environment=connection.environment, email=email,
        status__in=[HostedCheckout.Status.PENDING, HostedCheckout.Status.PAID],
    ).first()
    if existing:
        if existing.status == HostedCheckout.Status.PAID:
            raise ValidationError("Já existe uma inscrição confirmada para este e-mail nesta turma.")
        if existing.browser_id != browser_id or existing.connection_id != connection.pk:
            raise ValidationError("Há uma inscrição aguardando pagamento. Retome na sessão original ou fale com a equipe.")
        return existing, False

    choices = priced_payment_choices(
        current.amount, current.pk, methods=settings.ASAAS_IN_PERSON_CHECKOUT_METHODS, in_person=True,
    )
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
@sensitive_post_parameters("cpf")
@sensitive_variables("form", "data")
@require_http_methods(["GET", "HEAD", "POST"])
def in_person_checkout(request, program):
    if program not in InPersonClass.Program.values or getattr(request, "member_preview", False):
        raise Http404

    connection = _connection()
    submitting = request.method == "POST"
    options_by_class = {}
    if connection:
        fees = AsaasSalesFees.objects.filter(environment=connection.environment).first() or AsaasSalesFees()
        for row in _available_classes(program):
            choices = priced_payment_choices(
                row.amount, row.pk, methods=settings.ASAAS_IN_PERSON_CHECKOUT_METHODS, fees=fees, in_person=True,
            )
            if choices:
                options_by_class[str(row.pk)] = (row, choices)
    class_code = request.POST.get("class_id") if submitting else request.GET.get("turma")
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
                    if created:
                        try:
                            open_catalog_checkout(purchase, document=data["cpf"])
                        except AsaasError:
                            pass
                    return redirect(checkout_route(purchase))
            form.data["cpf"] = ""
    elif class_code:
        error = "Esta turma não está disponível. Escolha outra data."

    return render(request, "sales/in_person_checkout.html", {
        "program": program, "title": InPersonClass.Program(program).label,
        "dates": [row for row, _ in options_by_class.values()],
        "selected": selected, "form": form, "error": error,
    }, status=status)
