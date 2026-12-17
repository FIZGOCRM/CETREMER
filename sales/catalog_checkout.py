"""Asaas invoices for the public catalog, independent of the hosted pilot."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from courses.templatetags.cetremer import brl
from users.models import User

from .asaas_connections import checkout_origin, client_for_connection
from .hosted_checkout import CONFIRMED_STATES, _apply_refund, fulfill_checkout
from .integrations.asaas.errors import AsaasError
from .models import AsaasSalesFees, HostedCheckout, HostedCheckoutItem
from .sale_pricing import in_person_sale_estimates, installment_amounts, sale_estimates


STATUS = HostedCheckout.Status
PAYMENT_EVENTS = {
    "PAYMENT_CONFIRMED", "PAYMENT_RECEIVED", "PAYMENT_REFUNDED",
    "PAYMENT_PARTIALLY_REFUNDED", "PAYMENT_CHARGEBACK_REQUESTED",
    "PAYMENT_DELETED", "PAYMENT_BANK_SLIP_CANCELLED",
}


def catalog_choices(offer):
    return priced_payment_choices(offer.amount, f"{offer.pk}:{offer.access_days}")


def priced_payment_choices(amount, quote_reference, *, methods=None, fees=None, in_person=False):
    if methods is None:
        methods = settings.ASAAS_CHECKOUT_METHODS
    if fees is None:
        fees = AsaasSalesFees.objects.filter(environment=settings.ASAAS_ENVIRONMENT).first() or AsaasSalesFees()
    choices = {}
    estimates = in_person_sale_estimates(amount, fees) if in_person else sale_estimates(amount, fees)
    for quote in estimates:
        if (
            quote.method not in methods or quote.total is None
            or quote.total > Decimal("99999999.99")
            or (quote.method == "CREDIT_CARD" and quote.total < quote.installments * Decimal("5.00"))
        ):
            continue
        label = f"{quote.label} · total {brl(quote.total)}"
        if quote.installments > 1:
            installment, last = installment_amounts(quote.total, quote.installments)
            if last == installment:
                label = f"{quote.installments}x de {brl(installment)} · total {brl(quote.total)}"
            else:
                label = f"{quote.installments - 1}x de {brl(installment)} + última de {brl(last)} · total {brl(quote.total)}"
        key = f"{quote.method}:{quote.installments}:{quote.total}:{quote_reference}"
        choices[key] = (label, quote)
    return choices


@transaction.atomic
def prepare_catalog_checkout(
    reference, course, offer, *, connection, browser_id, buyer, email, name, quote,
    class_code="", class_label="",
):
    existing = HostedCheckout.objects.filter(
        pk=reference, course=course, connection=connection, browser_id=browser_id, is_catalog=True,
    ).first()
    if existing:
        if existing.buyer_id != getattr(buyer, "pk", None) or existing.email != email:
            raise ValidationError("Retome a compra com o e-mail usado no pedido.")
        return existing, False
    if buyer is None and User.objects.filter(email__iexact=email).exists():
        raise ValidationError("Se já tem acesso à plataforma, entre na sua conta para concluir a compra.")
    if HostedCheckout.objects.filter(
        course=course, connection=connection, email=email, is_catalog=True, status=STATUS.PENDING,
    ).exists():
        raise ValidationError("Há um pedido em aberto. Retome na sessão original ou fale com a equipe.")
    if not 1 <= offer.access_days <= (date.max - timezone.localdate()).days:
        raise ValidationError("O prazo de acesso desta oferta precisa ser revisado.")

    purchase = HostedCheckout.objects.create(
        pk=reference, course=course, environment=connection.environment, connection=connection,
        browser_id=browser_id, buyer=buyer, email=email, name=name, amount=quote.total,
        billing_types=[quote.method], is_catalog=True, installment_count=quote.installments,
        discount=quote.discount, surcharge=quote.surcharge, class_code=class_code, class_label=class_label,
    )
    HostedCheckoutItem.objects.create(
        checkout=purchase, course=course, name=course.title, amount=quote.total, access_days=offer.access_days,
    )
    return purchase, True


@sensitive_variables("document")
def open_catalog_checkout(checkout, *, document):
    client = client_for_connection(checkout.connection)
    if client.config.environment != checkout.environment:
        raise AsaasError("environment_mismatch")
    try:
        customer = client.create_catalog_customer(
            checkout.pk, name=checkout.name, email=checkout.email, document=document,
        )
        HostedCheckout.objects.filter(pk=checkout.pk).update(gateway_customer_id=customer)
        due_on = timezone.localdate() + timedelta(days=3)
        if checkout.in_person_class_id:
            due_on = min(due_on, checkout.in_person_class.starts_on)
        options = {}
        if checkout.mentorship_term_months:
            options["return_url"] = checkout_origin() + reverse("hosted_checkout_status", args=[checkout.pk]) + "?retorno=asaas"
        invoice = client.create_catalog_payment(
            checkout.pk, customer=customer, billing_type=checkout.billing_types[0],
            count=checkout.installment_count, amount=checkout.amount, **options,
            due_on=due_on, title=checkout.product_title if checkout.in_person_class_id else checkout.items.get().name,
        )
    except AsaasError as error:
        if error.code in {"request_rejected", "authentication_failed"}:
            if HostedCheckout.objects.filter(pk=checkout.pk, payment_id="", status=STATUS.PENDING).update(status=STATUS.FAILED):
                from .operations_email import checkout_status
                checkout_status(checkout, STATUS.FAILED)
        return
    _link_invoice(checkout, invoice, due_on=due_on)
    if checkout.mentorship_term_months:
        from .mentorship import sync_mentorship_payment

        checkout.refresh_from_db()
        payment_id, group, payments = _read_invoice(checkout, client.get_payment(invoice.payment_id), client)
        sync_mentorship_payment(checkout.pk, payments, payment_id=payment_id, group=group)


def _link_invoice(checkout, invoice, *, due_on):
    matched = HostedCheckout.objects.filter(
        pk=checkout.pk, payment_id__in=("", invoice.payment_id),
        gateway_installment_id__in=("", invoice.installment_id or ""),
    ).update(
        payment_id=invoice.payment_id, gateway_installment_id=invoice.installment_id or "", hosted_url=invoice.url,
        payment_due_on=due_on,
    )
    if not matched:
        raise AsaasError("catalog_invoice_mismatch")


def recover_catalog_invoice(checkout):
    """Recover an already created invoice without repeating the payment request."""
    if checkout.hosted_url or not checkout.gateway_customer_id:
        return
    client = client_for_connection(checkout.connection)
    if client.config.environment != checkout.environment:
        raise AsaasError("environment_mismatch")
    candidates = client.find_payments(str(checkout.pk), limit=20)
    if candidates.has_more or not candidates.payments:
        return
    possible = [record for record in candidates.payments if record.installment_number in (None, 1)]
    if len(possible) != 1 or len(candidates.payments) != checkout.installment_count:
        raise AsaasError("catalog_invoice_mismatch")
    payment_id, group, payments = _read_invoice(checkout, possible[0], client)
    invoice = client.get_catalog_invoice(payment_id)
    if (invoice.installment_id or "") != group:
        raise AsaasError("catalog_invoice_mismatch")
    _link_invoice(checkout, invoice, due_on=possible[0].due_on)
    if checkout.mentorship_term_months:
        from .mentorship import sync_mentorship_payment

        sync_mentorship_payment(checkout.pk, payments, payment_id=payment_id, group=group)


def _matched_payment(checkout, payment):
    return (
        bool(checkout.gateway_customer_id) and payment.customer_id == checkout.gateway_customer_id
        and payment.external_reference == str(checkout.pk) and payment.billing_type == checkout.billing_types[0]
        and payment.subscription_id is None
    )


def _confirmed_statuses(checkout):
    return {"RECEIVED"} if checkout.billing_types == ["BOLETO"] else CONFIRMED_STATES


def _read_invoice(checkout, source, client):
    if not _matched_payment(checkout, source):
        raise AsaasError("catalog_invoice_mismatch")
    if checkout.installment_count == 1:
        if source.installment_id or source.amount != checkout.amount or checkout.payment_id not in ("", source.gateway_id):
            raise AsaasError("catalog_invoice_mismatch")
        return source.gateway_id, "", (source,)

    group = source.installment_id
    if not group or checkout.gateway_installment_id not in ("", group):
        raise AsaasError("catalog_invoice_mismatch")
    installments = client.list_installment_payments(group)
    if (
        len(installments) != checkout.installment_count
        or {payment.installment_number for payment in installments} != set(range(1, checkout.installment_count + 1))
        or any(not _matched_payment(checkout, payment) or payment.installment_id != group for payment in installments)
        or sum((payment.amount for payment in installments), Decimal("0.00")) != checkout.amount
        or source.gateway_id not in {payment.gateway_id for payment in installments}
    ):
        raise AsaasError("catalog_invoice_mismatch")
    first = next(payment for payment in installments if payment.installment_number == 1)
    if checkout.payment_id not in ("", first.gateway_id):
        raise AsaasError("catalog_invoice_mismatch")
    return first.gateway_id, group, installments


@transaction.atomic
def _apply_invoice(checkout_id, *, payment_id, group, payments, event_type):
    checkout = HostedCheckout.objects.select_for_update().get(pk=checkout_id)
    if checkout.status == STATUS.REFUNDED:
        return
    anchor_matches = checkout.payment_id in ("", payment_id) and checkout.gateway_installment_id in ("", group)
    if not anchor_matches:
        raise AsaasError("catalog_invoice_mismatch")
    states = {payment.status for payment in payments}
    if event_type == "PAYMENT_REFUNDED":
        if states != {"REFUNDED"}:
            raise AsaasError("checkout_payment_review")
        checkout.payment_id = payment_id
        checkout.save(update_fields=["payment_id"])
        _apply_refund(checkout)
    elif event_type in {"PAYMENT_DELETED", "PAYMENT_BANK_SLIP_CANCELLED"}:
        if checkout.status == STATUS.PENDING:
            checkout.status = STATUS.CANCELED
            checkout.save(update_fields=["status"])
    elif checkout.status != STATUS.PAID:
        if not states <= _confirmed_statuses(checkout):
            if checkout.billing_types == ["BOLETO"] and event_type == "PAYMENT_CONFIRMED":
                return
            raise AsaasError("checkout_payment_unverified")
        checkout.gateway_installment_id = group
        checkout.save(update_fields=["gateway_installment_id"])
        fulfill_checkout(checkout, billing_type=checkout.billing_types[0], payment_id=payment_id)


def apply_catalog_event(event, *, client=None):
    if not event.connection_id or event.event_type not in PAYMENT_EVENTS:
        return False
    purchases = HostedCheckout.objects.filter(
        connection_id=event.connection_id, environment=event.environment, is_catalog=True,
    )
    checkout = purchases.filter(payment_id=event.resource_id).first()
    reference = event.payload["payment"].get("externalReference")
    if reference:
        try:
            by_reference = purchases.filter(pk=UUID(reference)).first()
        except ValueError:
            by_reference = None
        if checkout and by_reference != checkout:
            raise AsaasError("catalog_invoice_mismatch")
        checkout = by_reference
    if checkout is None:
        return False
    if event.event_type in {"PAYMENT_PARTIALLY_REFUNDED", "PAYMENT_CHARGEBACK_REQUESTED"}:
        raise AsaasError("checkout_payment_review")
    if checkout.status == STATUS.REFUNDED:
        return True
    if checkout.mentorship_term_months and checkout.status == STATUS.CANCELED and event.event_type == "PAYMENT_DELETED":
        return True
    api = client or client_for_connection(event.connection)
    if api.config.environment != checkout.environment:
        raise AsaasError("environment_mismatch")
    if event.event_type == "PAYMENT_DELETED" and checkout.payment_id == event.resource_id:
        if checkout.installment_count == 1:
            _apply_invoice(checkout.pk, payment_id=checkout.payment_id, group="", payments=(), event_type=event.event_type)
            return True
        raise AsaasError("checkout_payment_review")
    source = api.get_payment(event.resource_id)
    payment_id, group, payments = _read_invoice(checkout, source, api)
    if checkout.mentorship_term_months:
        from .mentorship import sync_mentorship_payment

        sync_mentorship_payment(checkout.pk, payments, payment_id=payment_id, group=group)
        return True
    _apply_invoice(checkout.pk, payment_id=payment_id, group=group, payments=payments, event_type=event.event_type)
    return True
