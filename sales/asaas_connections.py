"""Connect, verify and rotate the credential for the configured Asaas environment."""

from cryptography.fernet import InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.crypto import decrypt, encrypt
from sales.gateway_models import AsaasConnection, GatewayCharge, GatewayEnvironment
from sales.integrations.asaas.client import AsaasClient
from sales.integrations.asaas.config import AsaasConfig
from sales.integrations.asaas.dto import AccountVerification
from sales.integrations.asaas.errors import AsaasError
from users.models import User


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
    if GatewayCharge.objects.filter(environment=connection.environment).exists():
        raise AsaasError("financial_history")
    deleted, _ = _unchanged(connection).delete()
    if deleted != 1:
        raise AsaasError("connection_changed")
