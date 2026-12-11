from unittest.mock import patch

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core.crypto import encrypt
from sales.gateway_models import AsaasConnection, WebhookEvent
from sales.integrations.asaas.errors import AsaasError


TOKEN = "webhook-sandbox-test-token-with-enough-characters"


class ConnectedEventsTests(TestCase):
    def setUp(self):
        self.enterContext(self.settings(
            ASAAS_ENVIRONMENT="sandbox", ASAAS_API_ENABLED=True,
            ASAAS_WEBHOOK_ENABLED=True, ASAAS_WEBHOOK_TOKEN="legacy-reference-token-for-tests-only",
            ASAAS_CHECKOUT_ORIGIN="https://homolog.example.test", ASAAS_WEBHOOK_EMAIL="qa@example.test",
            FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        ))
        self.connection = AsaasConnection.objects.create(
            environment="sandbox", wallet_id="wallet-one", display_name="Example", approval_status="APPROVED",
            api_key_encrypted=encrypt("sandbox-test-key"), verified_at=timezone.now(),
        )
        self.payload = {
            "id": "evt_connected_payment", "event": "PAYMENT_CONFIRMED",
            "payment": {"id": "pay_external", "value": 9},
        }

    def post(self, token=TOKEN):
        return self.client.post("/webhooks/asaas/", self.payload, content_type="application/json",
                                HTTP_ASAAS_ACCESS_TOKEN=token, secure=True)

    def configure_local_token(self):
        AsaasConnection.objects.filter(pk=self.connection.pk).update(
            webhook_id="webhook-test", webhook_token_encrypted=encrypt(TOKEN),
            webhook_configured_at=timezone.now(),
        )

    @patch("sales.asaas_connections.AsaasClient")
    def test_creation_timeout_then_recovers_existing_hook(self, client):
        from sales.asaas_connections import configure_asaas_webhook
        api = client.return_value
        api.find_webhooks.side_effect = [[], ["webhook-test"]]
        api.create_webhook.side_effect = AsaasError("network_error")
        with self.assertRaises(AsaasError):
            configure_asaas_webhook(environment="sandbox")
        self.connection.refresh_from_db()
        first_token = self.connection.webhook_token_encrypted
        self.assertTrue(first_token)
        self.assertEqual(configure_asaas_webhook(environment="sandbox"), "webhook-test")
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.webhook_token_encrypted, first_token)
        api.create_webhook.assert_called_once()

    def test_legacy_token_invalid_for_connected_account(self):
        self.configure_local_token()
        self.assertEqual(self.post("legacy-reference-token-for-tests-only").status_code, 401)
        self.assertFalse(WebhookEvent.objects.exists())

    def test_signed_delivery_is_persisted_once_and_worker_can_ignore_unrelated_payment(self):
        self.configure_local_token()
        self.assertEqual(self.post().status_code, 200)
        self.assertTrue(self.post().json()["duplicate"])
        event = WebhookEvent.objects.get(connection=self.connection)
        self.assertEqual(event.status, "received")
        self.connection.refresh_from_db()
        self.assertIsNotNone(self.connection.webhook_verified_at)
        call_command("process_asaas_events", limit=20)
        event.refresh_from_db()
        self.assertEqual(event.status, "processed")

    def test_temporary_failure_is_retryable(self):
        self.configure_local_token()
        self.assertEqual(self.post().status_code, 200)
        event = WebhookEvent.objects.get()
        with patch("sales.asaas_events.apply_checkout_event", side_effect=AsaasError("network_error")):
            call_command("process_asaas_events", limit=20)
        event.refresh_from_db()
        self.assertEqual(event.status, "retry")
        WebhookEvent.objects.filter(pk=event.pk).update(next_attempt_at=timezone.now())
        call_command("process_asaas_events", limit=20)
        event.refresh_from_db()
        self.assertEqual(event.status, "processed")

    def test_worker_never_processes_when_webhook_is_disabled(self):
        self.configure_local_token()
        self.assertEqual(self.post().status_code, 200)
        with self.settings(ASAAS_WEBHOOK_ENABLED=False), patch("sales.asaas_events.apply_checkout_event") as apply:
            call_command("process_asaas_events")
        apply.assert_not_called()
        self.assertEqual(WebhookEvent.objects.get().status, "received")
