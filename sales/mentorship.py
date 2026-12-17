"""Financial and access rules for the annual Plantão Sem GPT offer."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from courses.models import AccessPeriod, Enrollment
from courses.services import add_calendar_months

from .operations_email import enroll_checkout_student
from .integrations.asaas.errors import AsaasError
from .models import HostedCheckout, MentorshipInstallment, Order


COURSE_SLUG = "plantao-sem-gpt"
OFFER_CODE = "plantao-vsl"
PRICE = Decimal("7200.00")
TERM_MONTHS = 12
GRACE_DAYS = 5
MAX_INSTALLMENTS = 12
METHODS = (("PIX", "Pix"), ("BOLETO", "Boleto"))


def _installments_received(checkout, payments):
    accepted = {"RECEIVED"} if checkout.billing_types == ["BOLETO"] else {"RECEIVED", "CONFIRMED"}
    total_received = 0
    for payment in payments:
        if payment.status not in accepted:
            break
        total_received += 1
    return total_received, accepted


@transaction.atomic
def sync_mentorship_payment(checkout_id, payments, *, payment_id, group):
    checkout = HostedCheckout.objects.select_for_update().get(pk=checkout_id)
    if not checkout.mentorship_term_months or checkout.status == HostedCheckout.Status.CANCELED:
        return
    if checkout.payment_id not in ("", payment_id) or checkout.gateway_installment_id not in ("", group):
        raise AsaasError("catalog_invoice_mismatch")
    payments = sorted(payments, key=lambda payment: payment.installment_number or 1)
    if (
        len(payments) != checkout.installment_count
        or [payment.installment_number or 1 for payment in payments] != list(range(1, len(payments) + 1))
        or sum((payment.amount for payment in payments), Decimal("0.00")) != checkout.amount
        or any(
            payment.customer_id != checkout.gateway_customer_id or payment.external_reference != str(checkout.pk)
            or payment.billing_type not in checkout.billing_types or (payment.installment_id or "") != group
            or payment.subscription_id is not None
            for payment in payments
        )
    ):
        raise AsaasError("catalog_invoice_mismatch")
    total_received, accepted = _installments_received(checkout, payments)
    now = timezone.now()
    existing = {item.number: item for item in checkout.mentorship_installments.all()}
    for number, payment in enumerate(payments, start=1):
        installment = existing.get(number)
        if installment and installment.gateway_id != payment.gateway_id:
            raise AsaasError("catalog_invoice_mismatch")
        previous_confirmation = installment.confirmed_at if installment else None
        confirmed_at = (previous_confirmation or now) if payment.status in accepted else None
        checkout.mentorship_installments.update_or_create(number=number, defaults={
            "gateway_id": payment.gateway_id, "due_on": payment.due_on, "amount": payment.amount,
            "status": payment.status, "confirmed_at": confirmed_at,
        })
    previous_status = checkout.status
    if all(payment.status == "REFUNDED" for payment in payments):
        checkout.status = HostedCheckout.Status.REFUNDED
    elif total_received == len(payments):
        checkout.status = HostedCheckout.Status.PAID
    else:
        checkout.status = HostedCheckout.Status.PENDING
    checkout.payment_id = payment_id
    checkout.gateway_installment_id = group
    checkout.payment_due_on = payments[total_received].due_on if total_received < len(payments) else payments[0].due_on
    new_enrollment = bool(total_received and not checkout.confirmed_at)
    if new_enrollment:
        checkout.confirmed_at = now
    checkout.save(update_fields=["status", "payment_id", "gateway_installment_id", "payment_due_on", "confirmed_at"])
    if not checkout.confirmed_at:
        return
    user = _sync_access(checkout, total_received, payments)
    if new_enrollment:
        from .purchase_email import record_purchase_confirmation

        record_purchase_confirmation(user, checkout, billing_type=payments[0].billing_type, installments=len(payments))
    if checkout.status == HostedCheckout.Status.PAID:
        item = checkout.items.get()
        if not item.order_id:
            item.order = Order.objects.create(
                student=user.student_profile, course=checkout.course, amount=checkout.amount,
                payment_method=payments[0].billing_type, status=Order.Status.COMPLETED, transaction_id=payment_id,
            )
            item.save(update_fields=["order"])
        elif previous_status != HostedCheckout.Status.PAID:
            Order.objects.filter(pk=item.order_id).update(status=Order.Status.COMPLETED)
    elif previous_status == HostedCheckout.Status.PAID:
        order_id = checkout.items.values_list("order_id", flat=True).get()
        Order.objects.filter(pk=order_id).update(
            status=Order.Status.REFUNDED if checkout.status == HostedCheckout.Status.REFUNDED else Order.Status.PENDING,
        )


def _sync_access(checkout, total_received, payments):
    try:
        user = enroll_checkout_student(
            course=checkout.course, email=checkout.email, full_name=checkout.name,
            student_id=checkout.buyer_id,
        )
    except ValidationError:
        raise AsaasError("checkout_student_unavailable") from None
    if not user.is_active:
        raise AsaasError("checkout_student_inactive")
    if checkout.buyer_id is None:
        checkout.buyer = user
        checkout.save(update_fields=["buyer"])
    enrollment = Enrollment.objects.get(student=user.student_profile, course=checkout.course)
    period = enrollment.access_periods.filter(source=AccessPeriod.Source.PAYMENT, reference=str(checkout.pk)).first()
    since = period.starts_on if period else timezone.localdate()
    if enrollment.access_policy == Enrollment.AccessPolicy.PERIODS and enrollment.plan_started_on is None:
        enrollment.plan_started_on = since
        enrollment.save(update_fields=["plan_started_on"])
    until = add_calendar_months(since, checkout.mentorship_term_months)
    if total_received == 0:
        until, grace, ended = since, 0, True
    elif total_received < len(payments):
        until = min(until, max(since, payments[total_received].due_on) + timedelta(days=1))
        grace, ended = GRACE_DAYS, False
    else:
        grace, ended = 0, False
    AccessPeriod.objects.update_or_create(
        enrollment=enrollment, source=AccessPeriod.Source.PAYMENT, reference=str(checkout.pk),
        defaults={"starts_on": since, "ends_on": until, "grace_days": grace, "ended_early": ended},
    )
    return user
