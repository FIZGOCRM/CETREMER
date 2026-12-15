"""Process account-bound receipts independently of the sales switch."""

from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, OperationalError
from django.db.models import F, Q
from django.utils import timezone

from .catalog_checkout import apply_catalog_event
from .gateway_models import GatewayEnvironment, WebhookEvent
from .hosted_checkout import CHECKOUT_NOT_LINKED, apply_checkout_event
from .integrations.asaas.errors import AsaasError
from .models import HostedCheckout


STATUS = WebhookEvent.Status
RETRYABLE = {"checkout_payment_unverified", "checkout_refund_unverified"}
MAX_ATTEMPTS = 8


def process_asaas_events(*, limit):
    if not settings.ASAAS_WEBHOOK_ENABLED or settings.ASAAS_ENVIRONMENT not in GatewayEnvironment.values:
        return 0
    now = timezone.now()
    available = WebhookEvent.objects.filter(
        environment=settings.ASAAS_ENVIRONMENT, connection__environment=settings.ASAAS_ENVIRONMENT,
    ).filter(
        Q(status=STATUS.RECEIVED)
        | Q(status=STATUS.RETRY, next_attempt_at__lte=now)
        | Q(status=STATUS.PROCESSING, lease_until__lte=now)
    )
    receipt_ids = list(available.order_by("received_at", "pk").values_list("pk", flat=True)[:limit])
    processed = 0
    for receipt_id in receipt_ids:
        lease = timezone.now() + timedelta(minutes=5)
        claimed = available.filter(pk=receipt_id).update(
            status=STATUS.PROCESSING, attempts=F("attempts") + 1, lease_until=lease,
        )
        if not claimed:
            continue
        claim = WebhookEvent.objects.filter(pk=receipt_id, status=STATUS.PROCESSING, lease_until=lease)
        event = claim.select_related("connection").get()
        status, code, retry_at = STATUS.PROCESSED, "", None
        try:
            if not apply_catalog_event(event):
                code = apply_checkout_event(event) or ""
        except (AsaasError, IntegrityError, OperationalError) as error:
            if isinstance(error, AsaasError):
                code = error.code
                retryable = error.retryable or code in RETRYABLE
            elif isinstance(error, IntegrityError):
                code = "checkout_database_conflict"
                retryable = False
            else:
                code = "database_unavailable"
                retryable = True
            status = STATUS.REVIEW
            if retryable and event.attempts < MAX_ATTEMPTS:
                status = STATUS.RETRY
                retry_at = timezone.now() + timedelta(seconds=min(1800, 30 * 2 ** (event.attempts - 1)))
        claim.update(status=status, next_attempt_at=retry_at, lease_until=None, last_error_code=code)
        # Cover a link committed by another process while this receipt was still leased.
        if code == CHECKOUT_NOT_LINKED and HostedCheckout.objects.filter(
            connection_id=event.connection_id, environment=event.environment,
            provider_id=event.payload["payment"]["checkoutSession"],
        ).exists():
            WebhookEvent.objects.filter(pk=receipt_id, last_error_code=code).update(
                status=STATUS.RECEIVED, last_error_code="",
            )
        processed += 1
    return processed
