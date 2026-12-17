"""Hosted checkout and fulfillment bounded by the Asaas configuration."""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from courses.models import AccessPeriod, Enrollment
from users.first_access import issue_code
from users.models import User
from users.services import first_access_message, send_first_access_code

from .asaas_connections import checkout_origin, client_for_connection, current_asaas_connection, webhook_config
from .integrations.asaas.client import checkout_uuid, hosted_url
from .operations_email import enroll_checkout_student
from .integrations.asaas.errors import AsaasError
from .mentorship import OFFER_CODE as MENTORSHIP_OFFER_CODE
from .models import HostedCheckout, HostedCheckoutItem, Offer, Order, OrderBump, WebhookEvent


STATUS = HostedCheckout.Status
BROWSER_SESSION = "hosted_checkout_browser"
PAYMENT_LABELS = {"PIX": "Pix", "BOLETO": "Boleto", "CREDIT_CARD": "Cartão de crédito"}
HOSTED_METHODS = {"PIX", "CREDIT_CARD"}
CONFIRMED_STATES = {"CONFIRMED", "RECEIVED"}
CLOSE_EVENTS = {"CHECKOUT_EXPIRED": STATUS.EXPIRED, "CHECKOUT_CANCELED": STATUS.CANCELED}
PAYMENT_EVENTS = {
    "PAYMENT_CONFIRMED", "PAYMENT_RECEIVED", "PAYMENT_REFUNDED",
    "PAYMENT_PARTIALLY_REFUNDED", "PAYMENT_CHARGEBACK_REQUESTED",
}
CHECKOUT_NOT_LINKED = "checkout_not_linked"


def catalog_checkout_enabled():
    return settings.ASAAS_CATALOG_CHECKOUT_ENABLED and settings.ASAAS_CHECKOUT_MODE == "public"


def checkout_connection(request, course):
    mode = settings.ASAAS_CHECKOUT_MODE
    environment = settings.ASAAS_ENVIRONMENT
    catalog = catalog_checkout_enabled()
    if not catalog and mode != "pilot" and (environment != "sandbox" or mode != "public"):
        return None
    methods = settings.ASAAS_CHECKOUT_METHODS
    allowed_methods = PAYMENT_LABELS if catalog else HOSTED_METHODS
    if not methods or not set(methods).issubset(allowed_methods):
        return None
    if not catalog and environment == "production" and len(methods) != 1:
        return None
    if mode == "pilot" and not (
        request.user.is_authenticated and request.user.is_active
        and request.user.role == User.Role.STUDENT
        and request.user.email.casefold() == settings.ASAAS_PILOT_EMAIL.casefold()
        and course.slug == settings.ASAAS_PILOT_COURSE
    ):
        return None
    return connected_checkout(require_verified_webhook=mode == "public")


def connected_checkout(*, require_verified_webhook):
    connection = current_asaas_connection()
    if not connection or connection.approval_status != "APPROVED" or not connection.webhook_id:
        return None
    if require_verified_webhook and not connection.webhook_verified_at:
        return None
    try:
        checkout_origin()
        webhook_config(connection)
        client_for_connection(connection)
    except AsaasError:
        return None
    return connection


def checkout_offer(course, *, connection=None):
    offers = list(Offer.objects.filter(
        course=course, kind=Offer.Kind.ONE_OFF, is_active=True, access_days__gt=0, amount__gt=0,
    ).exclude(code=MENTORSHIP_OFFER_CODE).order_by("pk")[:2])
    if len(offers) != 1:
        return None
    offer = offers[0]
    if connection and catalog_checkout_enabled():
        from .catalog_checkout import catalog_choices
        from landing.selectors import course_class_options

        has_classes, classes = course_class_options(course)
        if (has_classes and not classes) or not catalog_choices(offer):
            return None
    if connection and connection.environment == "production" and not catalog_checkout_enabled():
        try:
            approved_amount = Decimal(settings.ASAAS_PILOT_AMOUNT)
        except (InvalidOperation, TypeError, ValueError):
            return None
        if not approved_amount.is_finite() or offer.amount != approved_amount:
            return None
    return offer


def available_bumps(course):
    if settings.ASAAS_ENVIRONMENT == "production":
        return []
    return [(bump, offer) for bump in OrderBump.objects.filter(
        parent_course=course, bump_course__is_published=True, discount_price__gt=0,
    ).exclude(bump_course=course).select_related("bump_course").order_by("pk")
        if (offer := checkout_offer(bump.bump_course)) is not None]


def session_key(course_id):
    flow = "catalog" if catalog_checkout_enabled() else "hosted"
    return f"{flow}_checkout_{course_id}"


def checkout_context(request, course):
    connection = checkout_connection(request, course)
    offer = checkout_offer(course, connection=connection) if connection else None
    if offer:
        key = session_key(course.pk)
        if BROWSER_SESSION not in request.session:
            request.session[BROWSER_SESSION] = str(uuid4())
        prior = HostedCheckout.objects.filter(
            pk=request.session.get(key), connection=connection,
            browser_id=request.session[BROWSER_SESSION],
        ).first()
        if key not in request.session or (prior and prior.status != STATUS.PENDING):
            request.session[key] = str(uuid4())
    return {
        "course": course, "offer": offer,
        "payment_labels": [PAYMENT_LABELS[method] for method in settings.ASAAS_CHECKOUT_METHODS] if offer else [],
        "bumps": available_bumps(course) if offer else [],
    }


def matches_pilot_snapshot(checkout, offer):
    return (
        offer and checkout.amount == offer.amount
        and tuple(checkout.billing_types) == tuple(settings.ASAAS_CHECKOUT_METHODS)
    )


@transaction.atomic
def prepare_checkout(reference, course, offer, *, connection, browser_id, buyer, email, name, selection):
    identity = {
        "course": course, "environment": connection.environment,
        "connection": connection, "browser_id": browser_id,
    }
    existing = HostedCheckout.objects.filter(pk=reference, **identity).first()
    if connection.environment == "production":
        if buyer is None:
            raise ValidationError("Entre com a conta autorizada para o piloto.")
        if existing and (existing.buyer_id != buyer.pk or not matches_pilot_snapshot(existing, offer)):
            raise ValidationError("A autorização do piloto mudou. Confira o checkout anterior com a equipe.")
        if not existing and HostedCheckout.objects.filter(
            connection=connection, course=course, buyer=buyer, status=STATUS.PENDING,
        ).exists():
            raise ValidationError("Já existe uma compra pendente para este piloto. Retome na sessão original.")
    if existing:
        return existing, False
    if User.objects.filter(email__iexact=email).exclude(role=User.Role.STUDENT, is_active=True).exists():
        raise ValidationError("Não foi possível usar este e-mail para a compra.")
    choices = {str(bump.pk): (bump, term) for bump, term in available_bumps(course)}
    if not selection.issubset(choices):
        raise ValidationError("Revise os cursos adicionais selecionados.")
    items = [HostedCheckoutItem(course=course, name=course.title, amount=offer.amount, access_days=offer.access_days)]
    seen = {course.pk}
    for item in sorted(selection):
        bump, term = choices[item]
        if bump.bump_course_id in seen:
            raise ValidationError("Este curso já faz parte da compra.")
        seen.add(bump.bump_course_id)
        items.append(HostedCheckoutItem(course=bump.bump_course, name=bump.bump_course.title,
                                       amount=bump.discount_price, access_days=term.access_days))
    amount = sum((item.amount for item in items), Decimal("0.00"))
    if amount > Decimal("99999999.99"):
        raise ValidationError("O valor total excede o limite permitido.")
    days_available = (date.max - timezone.localdate()).days
    if any(item.access_days > days_available for item in items):
        raise ValidationError("Revise o prazo de acesso dos cursos selecionados.")
    checkout, created = HostedCheckout.objects.get_or_create(
        pk=reference, **identity, defaults={
            "buyer": buyer, "email": email, "name": name, "amount": amount,
            "billing_types": list(settings.ASAAS_CHECKOUT_METHODS),
        },
    )
    if created:
        for item in items:
            item.checkout = checkout
        HostedCheckoutItem.objects.bulk_create(items)
    return checkout, created


def checkout_route(checkout):
    return reverse("hosted_checkout_status", args=[checkout.pk])


def open_hosted_checkout(checkout, *, client=None):
    client = client or client_for_connection(checkout.connection)
    if client.config.environment != checkout.environment:
        raise AsaasError("environment_mismatch")
    try:
        result = client.create_checkout(
            checkout.pk,
            [{"name": item.name, "description": item.name, "quantity": 1, "value": float(item.amount)}
             for item in checkout.items.all()],
            checkout_origin() + checkout_route(checkout),
            billing_types=tuple(checkout.billing_types),
        )
    except AsaasError as exc:
        # An uncertain response can still have created a session. Let the webhook recover it.
        if exc.code in {"request_rejected", "authentication_failed"}:
            if HostedCheckout.objects.filter(pk=checkout.pk, provider_id="", status=STATUS.PENDING).update(status=STATUS.FAILED):
                from .operations_email import checkout_status
                checkout_status(checkout, STATUS.FAILED)
        return
    _link_provider(checkout, result.gateway_id, result.url)


def _link_provider(checkout, provider_id, url):
    matched = HostedCheckout.objects.filter(pk=checkout.pk).filter(
        Q(provider_id="") | Q(provider_id=provider_id)
    ).update(provider_id=provider_id, hosted_url=url)
    if not matched:
        raise AsaasError("checkout_identity_mismatch")
    WebhookEvent.objects.filter(
        connection_id=checkout.connection_id, environment=checkout.environment,
        status=WebhookEvent.Status.PROCESSED, last_error_code=CHECKOUT_NOT_LINKED,
        payload__payment__checkoutSession=provider_id,
    ).update(status=WebhookEvent.Status.RECEIVED, last_error_code="")


def _apply_refund(checkout):
    if checkout.status == STATUS.REFUNDED:
        return
    for item in checkout.items.select_related("order").filter(order__isnull=False):
        order = item.order
        order.status = Order.Status.REFUNDED
        order.save(update_fields=["status"])
    periods = AccessPeriod.objects.filter(source=AccessPeriod.Source.PAYMENT, reference=str(checkout.pk))
    for period in periods:
        period.ends_on = max(period.starts_on, min(period.ends_on, timezone.localdate()))
        period.ended_early = True
        period.grace_days = 0
        period.save(update_fields=["ends_on", "ended_early", "grace_days"])
    checkout.status = STATUS.REFUNDED
    checkout.save(update_fields=["status"])


@transaction.atomic
def _apply_payment(checkout_id, payment):
    checkout = HostedCheckout.objects.select_for_update().get(pk=checkout_id)
    if (
        checkout.payment_id and checkout.payment_id != payment.gateway_id
        or payment.amount != checkout.amount
        or payment.billing_type not in checkout.billing_types
        or payment.external_reference not in ("", str(checkout.pk))
        or payment.subscription_id is not None
    ):
        raise AsaasError("checkout_payment_mismatch")
    if checkout.status == STATUS.REFUNDED:
        return
    if payment.status == "REFUNDED":
        checkout.payment_id = payment.gateway_id
        checkout.save(update_fields=["payment_id"])
        _apply_refund(checkout)
        return
    if checkout.status != STATUS.PAID:
        fulfill_checkout(checkout, billing_type=payment.billing_type, payment_id=payment.gateway_id)


def fulfill_checkout(checkout, *, billing_type, payment_id):
    """Grant one access period per item inside the caller's payment transaction."""
    checkout.confirmed_at = checkout.confirmed_at or timezone.now()
    if checkout.in_person_class_id:
        from .purchase_email import record_purchase_confirmation

        checkout.payment_id = payment_id
        checkout.status = STATUS.PAID
        checkout.save(update_fields=["payment_id", "status", "confirmed_at"])
        record_purchase_confirmation(None, checkout, billing_type=billing_type, installments=checkout.installment_count)
        return

    today = timezone.localdate()
    items = list(checkout.items.select_related("course").order_by("pk"))
    if not items:
        raise AsaasError("checkout_items_missing")
    if checkout.environment == "production" and checkout.buyer_id is None and not checkout.is_catalog:
        raise AsaasError("checkout_buyer_missing")
    for item in items:
        try:
            user = enroll_checkout_student(
                course=item.course, student_id=checkout.buyer_id, email=checkout.email,
                full_name=checkout.name,
            )
        except ValidationError:
            raise AsaasError("checkout_student_unavailable") from None
        if not user.is_active:
            raise AsaasError("checkout_student_inactive")
        enrollment = Enrollment.objects.get(student=user.student_profile, course=item.course)
        if enrollment.access_policy == Enrollment.AccessPolicy.PERIODS and enrollment.plan_started_on is None:
            enrollment.plan_started_on = today
            enrollment.save(update_fields=["plan_started_on"])
        AccessPeriod.objects.create(
            enrollment=enrollment, source=AccessPeriod.Source.PAYMENT, reference=str(checkout.pk),
            starts_on=today, ends_on=today + timedelta(days=item.access_days),
        )
        item.order = Order.objects.create(student=user.student_profile, course=item.course, amount=item.amount,
                                          payment_method=billing_type, status=Order.Status.COMPLETED,
                                          transaction_id=payment_id)
        item.save(update_fields=["order"])
    checkout.payment_id = payment_id
    checkout.status = STATUS.PAID
    checkout.save(update_fields=["payment_id", "status", "confirmed_at"])
    if checkout.is_catalog:
        from .purchase_email import record_purchase_confirmation

        record_purchase_confirmation(user, checkout, billing_type=billing_type, installments=checkout.installment_count)
    else:
        transaction.on_commit(lambda: _send_first_access(user.pk), robust=True)


def _send_first_access(user_id):
    user = User.objects.get(pk=user_id)
    if not user.is_active or user.has_usable_password():
        return
    code = issue_code(user, replace_existing=False)
    if code:
        url = checkout_origin() + reverse("first_access")
        send_first_access_code(user, first_access_message(user, code, url))


def _resolve_checkout(event):
    purchases = HostedCheckout.objects.filter(
        connection_id=event.connection_id, environment=event.environment, is_catalog=False,
    )
    if event.event_type.startswith("CHECKOUT_"):
        info = event.payload["checkout"]
        purchase = purchases.filter(provider_id=info["id"]).first()
        reference = info.get("externalReference")
        if reference:
            try:
                by_reference = purchases.filter(pk=UUID(reference)).first()
            except (ValueError, ValidationError):
                by_reference = None
            if purchase and purchase != by_reference:
                raise AsaasError("checkout_identity_mismatch")
            return by_reference
        return purchase

    payment = event.payload["payment"]
    purchase = purchases.filter(payment_id=event.resource_id).first()
    if not purchase and payment.get("checkoutSession"):
        purchase = purchases.filter(provider_id=payment["checkoutSession"]).first()
    return purchase


def apply_checkout_event(event, *, client=None):
    supported = {"CHECKOUT_CREATED", "CHECKOUT_PAID", *CLOSE_EVENTS, *PAYMENT_EVENTS}
    if not event.connection_id or event.event_type not in supported:
        return
    checkout = _resolve_checkout(event)
    if checkout is None:
        if event.event_type in PAYMENT_EVENTS and event.payload["payment"].get("checkoutSession"):
            return CHECKOUT_NOT_LINKED
        return
    provider_id = checkout.provider_id
    if event.event_type.startswith("CHECKOUT_"):
        info = event.payload["checkout"]
        provider_id = checkout_uuid(info["id"])
        if checkout.provider_id and checkout.provider_id != provider_id:
            raise AsaasError("checkout_identity_mismatch")
        link = checkout.hosted_url or hosted_url(provider_id, checkout.environment, info.get("link"))
        _link_provider(checkout, provider_id, link)
    if event.event_type == "CHECKOUT_CREATED":
        return
    if event.event_type in CLOSE_EVENTS:
        if HostedCheckout.objects.filter(pk=checkout.pk, status=STATUS.PENDING).update(status=CLOSE_EVENTS[event.event_type]):
            from .operations_email import checkout_status
            checkout_status(checkout, CLOSE_EVENTS[event.event_type])
        return
    if event.event_type in {"PAYMENT_PARTIALLY_REFUNDED", "PAYMENT_CHARGEBACK_REQUESTED"}:
        raise AsaasError("checkout_payment_review")
    if checkout.status == STATUS.REFUNDED:
        return
    if checkout.status == STATUS.PAID and event.event_type != "PAYMENT_REFUNDED":
        if event.event_type.startswith("PAYMENT_") and checkout.payment_id != event.resource_id:
            raise AsaasError("checkout_payment_mismatch")
        return

    api = client or client_for_connection(event.connection)
    if api.config.environment != checkout.environment:
        raise AsaasError("environment_mismatch")
    if event.event_type == "PAYMENT_REFUNDED" and checkout.payment_id:
        payment = api.get_payment(event.resource_id)
        if payment.status != "REFUNDED":
            raise AsaasError("checkout_refund_unverified")
    else:
        page = api.find_checkout_payments(provider_id)
        relevant = CONFIRMED_STATES | {"REFUNDED"}
        payments = [record for record in page.payments if record.status in relevant]
        if page.has_more or len(payments) != 1:
            raise AsaasError("checkout_payment_unverified")
        payment = payments[0]
        if event.event_type.startswith("PAYMENT_") and payment.gateway_id != event.resource_id:
            raise AsaasError("checkout_payment_mismatch")
        if event.event_type == "PAYMENT_REFUNDED" and payment.status != "REFUNDED":
            raise AsaasError("checkout_refund_unverified")
    _apply_payment(checkout.pk, payment)
