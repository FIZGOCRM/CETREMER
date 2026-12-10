from datetime import timedelta
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.core.exceptions import PermissionDenied
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core.crypto import decrypt, encrypt
from sales import asaas_connections
from sales.gateway_models import AsaasConnection
from sales.integrations.asaas.client import AsaasClient
from sales.integrations.asaas.config import AsaasConfig
from sales.integrations.asaas.dto import AccountVerification
from sales.integrations.asaas.errors import AsaasError
from users.models import SiteSettings, User

TEST_KEY = "$aact_prod_test-only-CETREMER"
NEW_KEY = "$aact_prod_test-only-rotated"
SANDBOX_KEY = "$aact_hmlg_test-only-sandbox"
ACCOUNT = AccountVerification("test-wallet", "Conta de teste CETREMER", "APPROVED")
CIPHER_KEY = Fernet.generate_key().decode()


class AsaasAccountClientTests(SimpleTestCase):
    def setUp(self):
        self.client = AsaasClient(config=AsaasConfig(environment="production", api_enabled=True, api_key=TEST_KEY))

    def test_consults_wallet_approval_and_commercial_name(self):
        with patch.object(self.client, "_get", side_effect=[
            {"data": [{"object": "wallet", "id": ACCOUNT.wallet_id}], "hasMore": False},
            {"general": "APPROVED", "documentation": "APPROVED"},
            {"companyName": ACCOUNT.display_name, "cpfCnpj": "ignored"},
        ]) as request:
            self.assertEqual(self.client.get_account_verification(), ACCOUNT)
        self.assertEqual([call.args[0] for call in request.call_args_list], [
            "/wallets/", "/myAccount/status/", "/myAccount/commercialInfo/",
        ])

    def test_requires_unambiguous_wallet_before_further_requests(self):
        for result in (
            {"data": [], "hasMore": False},
            {"data": [{"id": "one"}, {"id": "two"}], "hasMore": False},
            {"data": [{"id": "one"}], "hasMore": True},
        ):
            with self.subTest(result=result), patch.object(self.client, "_get", return_value=result) as request:
                with self.assertRaises(AsaasError) as exc:
                    self.client.get_account_verification()
                self.assertEqual(exc.exception.code, "invalid_response")
                request.assert_called_once_with("/wallets/")

    def test_shows_a_masked_wallet_fallback_when_no_commercial_name_is_present(self):
        with patch.object(self.client, "_get", side_effect=[
            {"data": [{"id": "wallet-fictitious-1234"}], "hasMore": False},
            {"general": "PENDING"},
            {"companyName": None, "name": None, "cpfCnpj": "ignored"},
        ]):
            account = self.client.get_account_verification()
        self.assertEqual(account, AccountVerification("wallet-fictitious-1234", "Carteira final 1234", "PENDING"))


@override_settings(ASAAS_API_ENABLED=True, ASAAS_ENVIRONMENT="production", FIELD_ENCRYPTION_KEY=CIPHER_KEY)
class AsaasConnectionsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(username="config-asaas-admin", role=User.Role.ADMIN)
        cls.creator = User.objects.create_user(username="config-asaas-creator", role=User.Role.CREATOR)

    def test_connects_with_encryption_and_persists_the_account_metadata(self):
        with patch.object(AsaasClient, "get_account_verification", autospec=True, return_value=ACCOUNT) as check:
            connection = asaas_connections.connect_asaas(TEST_KEY, actor=self.admin)
        self.assertEqual(check.call_args.args[0].config.environment, "production")
        self.assertEqual(connection.updated_by, self.admin)
        self.assertEqual(connection.wallet_id, ACCOUNT.wallet_id)
        self.assertEqual(connection.approval_status, "APPROVED")
        self.assertIsNotNone(connection.verified_at)
        self.assertEqual(decrypt(connection.api_key_encrypted), TEST_KEY)
        self.assertNotIn(TEST_KEY, repr(connection))
        self.assertNotIn(TEST_KEY, repr(check.call_args.args[0].config))
        self.assertNotIn(TEST_KEY, connection.api_key_encrypted)

    def test_status_pending_is_a_valid_connection_and_can_be_refreshed(self):
        pending = AccountVerification(ACCOUNT.wallet_id, ACCOUNT.display_name, "AWAITING_APPROVAL")
        with patch.object(AsaasClient, "get_account_verification", side_effect=[pending, ACCOUNT]):
            connection = asaas_connections.connect_asaas(TEST_KEY, actor=self.admin)
            self.assertEqual(connection.approval_status, "AWAITING_APPROVAL")
            self.assertEqual(asaas_connections.verify_asaas_connection(actor=self.admin), ACCOUNT)
        connection.refresh_from_db()
        self.assertEqual(connection.approval_status, "APPROVED")

    def test_rejects_a_sandbox_key_on_production_without_using_the_api(self):
        with patch.object(AsaasClient, "get_account_verification") as check:
            with self.assertRaises(AsaasError) as exc:
                asaas_connections.connect_asaas(SANDBOX_KEY, actor=self.admin)
        self.assertEqual(exc.exception.code, "environment_mismatch")
        check.assert_not_called()
        self.assertFalse(AsaasConnection.objects.exists())

    def test_disabled_server_never_calls_the_provider(self):
        with override_settings(ASAAS_API_ENABLED=False), patch.object(AsaasClient, "get_account_verification") as check:
            with self.assertRaises(AsaasError) as exc:
                asaas_connections.connect_asaas(TEST_KEY, actor=self.admin)
        self.assertEqual(exc.exception.code, "integration_disabled")
        check.assert_not_called()

    def test_ignores_legacy_configuration_when_testing_an_unlinked_account(self):
        SiteSettings.objects.filter(pk=SiteSettings.load().pk).update(gateway_key_encrypted=encrypt(TEST_KEY))
        with override_settings(ASAAS_API_KEY=TEST_KEY), patch.object(AsaasClient, "get_account_verification") as check:
            with self.assertRaises(AsaasError) as exc:
                asaas_connections.verify_asaas_connection(actor=self.admin)
        self.assertEqual(exc.exception.code, "not_connected")
        check.assert_not_called()

    def test_rejects_a_different_wallet_and_failed_rotation_without_replacing_the_key(self):
        other = AccountVerification("other-wallet", "Conta errada", "APPROVED")
        with patch.object(AsaasClient, "get_account_verification", return_value=ACCOUNT):
            connection = asaas_connections.connect_asaas(TEST_KEY, actor=self.admin)
        original_verification = connection.verified_at
        for result, code in ((other, "account_mismatch"), (AsaasError("network_error"), "network_error")):
            with self.subTest(code=code), patch.object(AsaasClient, "get_account_verification", side_effect=[result]):
                with self.assertRaises(AsaasError) as exc:
                    asaas_connections.connect_asaas(NEW_KEY, actor=self.admin)
                self.assertEqual(exc.exception.code, code)
                connection.refresh_from_db()
                self.assertEqual(decrypt(connection.api_key_encrypted), TEST_KEY)
                self.assertEqual(connection.verified_at, original_verification)

    def test_successful_rotation_uses_existing_wallet(self):
        with patch.object(AsaasClient, "get_account_verification", return_value=ACCOUNT):
            old = asaas_connections.connect_asaas(TEST_KEY, actor=self.admin)
            new = asaas_connections.connect_asaas(NEW_KEY, actor=self.admin)
        self.assertEqual(old.pk, new.pk)
        self.assertEqual(decrypt(new.api_key_encrypted), NEW_KEY)

    def test_concurrent_change_is_not_overwritten(self):
        with patch.object(AsaasClient, "get_account_verification", return_value=ACCOUNT):
            connection = asaas_connections.connect_asaas(TEST_KEY, actor=self.admin)

        def concurrent_change():
            AsaasConnection.objects.filter(pk=connection.pk).update(
                api_key_encrypted=encrypt("$aact_prod_test-only-concurrent"),
                updated_at=connection.updated_at + timedelta(seconds=1),
            )
            return ACCOUNT

        with patch.object(AsaasClient, "get_account_verification", side_effect=concurrent_change):
            with self.assertRaises(AsaasError) as exc:
                asaas_connections.connect_asaas(NEW_KEY, actor=self.admin)
        self.assertEqual(exc.exception.code, "connection_changed")
        connection.refresh_from_db()
        self.assertEqual(decrypt(connection.api_key_encrypted), "$aact_prod_test-only-concurrent")

    def test_disconnect_is_local_and_creator_cannot_change_the_connection(self):
        with patch.object(AsaasClient, "get_account_verification", return_value=ACCOUNT) as check:
            asaas_connections.connect_asaas(TEST_KEY, actor=self.admin)
            with self.assertRaises(PermissionDenied):
                asaas_connections.disconnect_asaas(actor=self.creator)
            self.assertTrue(AsaasConnection.objects.exists())
            asaas_connections.disconnect_asaas(actor=self.admin)
        check.assert_called_once()
        self.assertFalse(AsaasConnection.objects.exists())

    def test_sandbox_connection_does_not_replace_production_connection(self):
        with patch.object(AsaasClient, "get_account_verification", return_value=ACCOUNT):
            asaas_connections.connect_asaas(TEST_KEY, actor=self.admin)
            with override_settings(ASAAS_ENVIRONMENT="sandbox"):
                asaas_connections.connect_asaas(SANDBOX_KEY, actor=self.admin)
        self.assertEqual(AsaasConnection.objects.count(), 2)
        self.assertEqual(decrypt(AsaasConnection.objects.get(environment="production").api_key_encrypted), TEST_KEY)
