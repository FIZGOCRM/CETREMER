"""Connect, verify and rotate the credential for the configured Asaas environment."""

from dataclasses import replace
from secrets import token_urlsafe
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.crypto import decrypt, encrypt
from sales.gateway_models import AsaasConnection, GatewayCharge, GatewayEnvironment
from sales.integrations.asaas.client import AsaasClient
from sales.integrations.asaas.config import AsaasConfig
from sales.integrations.asaas.dto import AccountVerification
from sales.integrations.asaas.errors import AsaasError
from users.models import User

from .webhook_services import EVENTS


def _require_admin(actor):
    if not (actor.is_authenticated and actor.is_active and actor.role == User.Role.ADMIN):
        raise PermissionDenied


def current_asaas_connection() -> AsaasConnection | None:
    return AsaasConnection.objects.filter(environment=settings.ASAAS_ENVIRONMENT).first()


@sensitive_variables("api_key")
def _client(api_key):
    environment = settings.ASAAS_ENVIRONMENT
    for prefix, key_environment in (
        ("$aact_prod_", GatewayEnvironment.PRODUCTION),
        ("$aact_hmlg_", GatewayEnvironment.SANDBOX),
    ):
        if api_key.startswith(prefix) and environment != key_environment:
            raise AsaasError("environment_mismatch")
    config = AsaasConfig(
        environment=environment, api_enabled=settings.ASAAS_API_ENABLED,
        api_key=api_key, timeout=settings.ASAAS_TIMEOUT,
    )
    config.validate_api()
    return AsaasClient(config=config)


def _unchanged(connection):
    return AsaasConnection.objects.filter(
        pk=connection.pk, updated_at=connection.updated_at,
        api_key_encrypted=connection.api_key_encrypted,
    )


def _verification_fields(result, actor):
    now = timezone.now()
    return dict(
        display_name=result.display_name, approval_status=result.approval_status,
        verified_at=now, updated_by=actor, updated_at=now,
    )


def asaas_connection_version(connection: AsaasConnection | None) -> str:
    return f"{connection.pk}:{connection.updated_at.isoformat()}" if connection else ""


def _require_version(connection, expected_version):
    if expected_version is not None and expected_version != asaas_connection_version(connection):
        raise AsaasError("connection_changed")


@sensitive_variables("api_key")
def connect_asaas(api_key: str, *, actor: User, expected_version: str | None = None) -> AsaasConnection:
    _require_admin(actor)
    client = _client(api_key)
    connection = current_asaas_connection()
    _require_version(connection, expected_version)
    result = client.get_account_verification()
    if connection and connection.wallet_id != result.wallet_id:
        raise AsaasError("account_mismatch")
    fields = _verification_fields(result, actor)
    try:
        fields["api_key_encrypted"] = encrypt(api_key)
    except (ImproperlyConfigured, ValueError):
        raise AsaasError("invalid_configuration") from None
    if connection:
        if _unchanged(connection).update(**fields) != 1:
            raise AsaasError("connection_changed")
        for field, value in fields.items():
            setattr(connection, field, value)
        return connection
    try:
        with transaction.atomic():
            return AsaasConnection.objects.create(
                environment=client.config.environment, wallet_id=result.wallet_id, **fields,
            )
    except IntegrityError:
        raise AsaasError("connection_changed") from None


@sensitive_variables("api_key")
def verify_asaas_connection(*, actor: User) -> AccountVerification:
    _require_admin(actor)
    connection = current_asaas_connection()
    if connection is None:
        raise AsaasError("not_connected")
    if not settings.ASAAS_API_ENABLED:
        raise AsaasError("integration_disabled")
    try:
        api_key = decrypt(connection.api_key_encrypted)
    except (InvalidToken, ImproperlyConfigured, ValueError):
        raise AsaasError("invalid_configuration") from None
    result = _client(api_key).get_account_verification()
    if connection.wallet_id != result.wallet_id:
        raise AsaasError("account_mismatch")
    if _unchanged(connection).update(**_verification_fields(result, actor)) != 1:
        raise AsaasError("connection_changed")
    return result


@transaction.atomic
def disconnect_asaas(*, actor: User, expected_version: str | None = None) -> None:
    _require_admin(actor)
    connection = current_asaas_connection()
    _require_version(connection, expected_version)
    if connection is None:
        return
    from .models import HostedCheckout

    if (connection.webhook_attempted_at or connection.webhook_id
        or connection.webhook_events.exists() or HostedCheckout.objects.filter(connection=connection).exists()
        or GatewayCharge.objects.filter(environment=connection.environment).exists()):
        raise AsaasError("financial_history")
    deleted, _ = _unchanged(connection).delete()
    if deleted != 1:
        raise AsaasError("connection_changed")


def checkout_origin():
    try:
        origin = urlsplit(settings.ASAAS_CHECKOUT_ORIGIN)
        if (
            origin.scheme == "https" and origin.hostname and origin.username is None
            and origin.password is None and origin.port in (None, 443)
            and origin.path in ("", "/") and not origin.query and not origin.fragment
        ):
            return origin.geturl().rstrip("/")
    except ValueError:
        pass
    raise AsaasError("invalid_configuration")


def _secret(ciphertext):
    try:
        return decrypt(ciphertext)
    except (InvalidToken, ImproperlyConfigured, ValueError):
        raise AsaasError("invalid_configuration") from None


def client_for_connection(connection):
    if connection.environment != settings.ASAAS_ENVIRONMENT:
        raise AsaasError("environment_mismatch")
    return _client(_secret(connection.api_key_encrypted))


@sensitive_variables("token")
def webhook_config(connection):
    config = AsaasConfig.from_settings()
    if connection:
        token = _secret(connection.webhook_token_encrypted) if connection.webhook_token_encrypted else ""
        config = replace(config, webhook_token=token)
    elif not settings.ASAAS_ALLOW_LEGACY_WEBHOOK:
        raise AsaasError("not_connected")
    config.validate_webhook()
    return config


@sensitive_variables("token")
def configure_asaas_webhook(*, environment):
    if environment not in GatewayEnvironment.values or environment != settings.ASAAS_ENVIRONMENT:
        raise AsaasError("environment_mismatch")
    if not settings.ASAAS_WEBHOOK_ENABLED:
        raise AsaasError("integration_disabled")
    connection = current_asaas_connection()
    if connection is None or connection.approval_status != "APPROVED":
        raise AsaasError("not_connected")
    url = checkout_origin() + reverse("asaas_webhook")
    email = settings.ASAAS_WEBHOOK_EMAIL
    try:
        validate_email(email)
    except ValidationError:
        raise AsaasError("invalid_configuration") from None

    client = client_for_connection(connection)
    if environment == GatewayEnvironment.PRODUCTION:
        verified = client.get_account_verification()
        if verified.wallet_id != connection.wallet_id:
            raise AsaasError("account_mismatch")
        if verified.approval_status != "APPROVED":
            raise AsaasError("account_approval_pending")

    name = f"CETREMER {connection.get_environment_display()} {connection.pk}"
    matches = client.find_webhooks(name=name, url=url)
    if len(matches) > 1:
        raise AsaasError("webhook_review_required")
    if connection.webhook_id:
        if matches != [connection.webhook_id]:
            raise AsaasError("webhook_review_required")
        return connection.webhook_id

    if matches:
        if not connection.webhook_token_encrypted or not connection.webhook_attempted_at:
            raise AsaasError("webhook_review_required")
        remote_id = matches[0]
    else:
        if connection.webhook_attempted_at:
            raise AsaasError("webhook_review_required")
        token = token_urlsafe(36)
        claimed = _unchanged(connection).filter(webhook_attempted_at__isnull=True).update(
            webhook_token_encrypted=encrypt(token), webhook_attempted_at=timezone.now(),
        )
        if not claimed:
            raise AsaasError("connection_changed")
        try:
            remote_id = client.create_webhook({
                "name": name, "url": url, "email": email, "authToken": token,
                "enabled": True, "interrupted": False, "sendType": "SEQUENTIALLY",
                "apiVersion": 3, "events": list(EVENTS),
            })
        except AsaasError as error:
            if error.code in {"request_rejected", "authentication_failed", "rate_limited"}:
                AsaasConnection.objects.filter(pk=connection.pk, webhook_id="").update(
                    webhook_attempted_at=None, webhook_token_encrypted="",
                )
            raise
    changed = AsaasConnection.objects.filter(pk=connection.pk, webhook_id="").update(
        webhook_id=remote_id, webhook_configured_at=timezone.now(),
    )
    if not changed and not AsaasConnection.objects.filter(pk=connection.pk, webhook_id=remote_id).exists():
        raise AsaasError("connection_changed")
    return remote_id
