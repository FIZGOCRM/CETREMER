from datetime import date
from decimal import Decimal
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.crypto import encrypt
from core.portal_routing import allows_path
from courses.models import Course, Enrollment
from users.models import User

from .asaas_connections import configure_asaas_webhook
from .integrations.asaas.dto import AccountVerification, CheckoutSnapshot, PaymentPage, PaymentSnapshot
from .integrations.asaas.errors import AsaasError
from .models import AsaasConnection, HostedCheckout, Offer, OrderBump, WebhookEvent

STUDENT_HOST = "student.example.test"
PRODUCER_HOST = "producer.example.test"
EMAIL = "pilot-approved@example.test"
TOKEN = "test-token-production-pilot-with-40-characters"
CHECKOUT_ID = "f6b4c216-7879-453d-b993-ede4bcba674f"


@override_settings(
    FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    ASAAS_ENVIRONMENT="production",
    ASAAS_API_ENABLED=True,
    ASAAS_WEBHOOK_ENABLED=True,
    ASAAS_ALLOW_LEGACY_WEBHOOK=False,
    ASAAS_CHECKOUT_MODE="pilot",
    ASAAS_PILOT_EMAIL=EMAIL,
    ASAAS_PILOT_COURSE="approved-pilot",
    ASAAS_PILOT_AMOUNT="9.00",
    ASAAS_CHECKOUT_METHODS=("CREDIT_CARD",),
    ASAAS_CHECKOUT_ORIGIN=f"https://{STUDENT_HOST}",
    ASAAS_WEBHOOK_EMAIL="alerts@example.test",
)
class ProductionPilotTests(TestCase):
    def setUp(self):
        creator = User.objects.create_user(username="pilot-creator", role=User.Role.CREATOR)
        self.student = User.objects.create_user(username="pilot-student", email=EMAIL, role=User.Role.STUDENT)
        self.course = Course.objects.create(title="Pilot Course", slug="approved-pilot", creator=creator.creator_profile,
                                            is_published=True, price=9)
        self.offer = Offer.objects.create(course=self.course, code="pilot", name="Pilot", kind=Offer.Kind.ONE_OFF,
                                          amount=9, access_days=30, is_active=True)
        self.connection = AsaasConnection.objects.create(
            environment="production", wallet_id="approved-wallet", display_name="Approved Account",
            approval_status="APPROVED", api_key_encrypted=encrypt("$aact_prod_test-pilot-only"),
            webhook_id="production-webhook", webhook_token_encrypted=encrypt(TOKEN),
            verified_at=timezone.now(), webhook_configured_at=timezone.now(),
        )
        self.url = reverse("checkout", args=[self.course.slug])
        self.submit = reverse("process_checkout", args=[self.course.slug])
        self.data = {"email": "other@example.test", "name": "Fictitious Pilot"}

    @patch("sales.hosted_checkout.client_for_connection")
    def test_checkout_restricted_to_approved_user_offer_and_amount(self, client):
        client.return_value.config.environment = "production"
        client.return_value.create_checkout.return_value = CheckoutSnapshot(
            CHECKOUT_ID, f"https://asaas.com/checkoutSession/show/{CHECKOUT_ID}",
        )
        self.assertEqual(self.client.post(self.submit, self.data).status_code, 503)
        self.client.force_login(self.student)
        with self.settings(ASAAS_CHECKOUT_MODE="public"):
            self.assertEqual(self.client.post(self.submit, self.data).status_code, 503)
        with self.settings(ASAAS_PILOT_AMOUNT="8.99"):
            self.assertEqual(self.client.post(self.submit, self.data).status_code, 503)
        for methods in ((), ("PIX", "CREDIT_CARD")):
            with self.settings(ASAAS_CHECKOUT_METHODS=methods):
                self.assertEqual(self.client.post(self.submit, self.data).status_code, 503)
        self.assertContains(self.client.get(self.url), "Pagar no Asaas")
        response = self.client.post(self.submit, self.data)
        self.assertEqual(response.status_code, 302)
        purchase = HostedCheckout.objects.get()
        self.assertEqual((purchase.email, purchase.amount), (EMAIL, Decimal("9.00")))
        client.return_value.create_checkout.assert_called_once()

    @patch("sales.hosted_checkout.client_for_connection")
    def test_pilot_cannot_include_addons(self, client):
        other = Course.objects.create(title="Other Course", slug="other", creator=self.course.creator, is_published=True)
        Offer.objects.create(course=other, code="public", name="Other", kind=Offer.Kind.ONE_OFF,
                             amount=5, access_days=30, is_active=True)
        bump = OrderBump.objects.create(parent_course=self.course, bump_course=other, discount_price=5)
        self.client.force_login(self.student)
        self.assertNotContains(self.client.get(self.url), "Other Course")
        self.assertEqual(self.client.post(self.submit, {**self.data, "bumps": [bump.pk]}).status_code, 400)
        self.assertFalse(HostedCheckout.objects.exists())
        client.return_value.create_checkout.assert_not_called()

    @override_settings(ASAAS_CHECKOUT_MODE="off")
    def test_production_webhook_and_worker_operate_with_checkout_off(self):
        payload = {"id": "evt_other_production", "event": "PAYMENT_RECEIVED", "payment": {"id": "pay_other"}}
        url = reverse("asaas_webhook")
        self.assertEqual(self.client.post(url, payload, content_type="application/json", secure=True).status_code, 401)
        response = self.client.post(url, payload, content_type="application/json",
                                    secure=True, HTTP_ASAAS_ACCESS_TOKEN=TOKEN)
        self.assertEqual(response.status_code, 200)
        receipt = WebhookEvent.objects.get(connection=self.connection)
        call_command("process_asaas_events")
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, WebhookEvent.Status.PROCESSED)
        self.assertFalse(HostedCheckout.objects.exists())

    @patch("sales.asaas_connections.client_for_connection")
    def test_provision_checks_current_wallet_before_production_write(self, client):
        AsaasConnection.objects.update(webhook_id="", webhook_token_encrypted="", webhook_configured_at=None)
        api = client.return_value
        api.get_account_verification.return_value = AccountVerification("wrong-wallet", "Other", "APPROVED")
        with self.assertRaises(AsaasError) as refused:
            configure_asaas_webhook(environment="production")
        self.assertEqual(refused.exception.code, "account_mismatch")
        api.create_webhook.assert_not_called()
        api.get_account_verification.return_value = AccountVerification("approved-wallet", "Approved", "APPROVED")
        api.find_webhooks.return_value = []
        api.create_webhook.return_value = "production-webhook"
        self.assertEqual(configure_asaas_webhook(environment="production"), "production-webhook")
        self.assertEqual(api.create_webhook.call_args.args[0]["url"], f"https://{STUDENT_HOST}/webhooks/asaas/")
        self.assertEqual(api.create_webhook.call_args.args[0]["name"], "CETREMER Produção 1")

    def test_producer_preview_has_no_webhook(self):
        url = reverse("asaas_webhook")
        self.assertTrue(allows_path("student", url))
        self.assertFalse(allows_path("producer", url, preview=True))

    @patch("sales.webhook_views.current_asaas_connection", return_value=None)
    @override_settings(ASAAS_WEBHOOK_TOKEN=TOKEN)
    def test_public_installation_does_not_fall_back_to_legacy_token(self, connection):
        payload = {"id": "evt_legacy", "event": "PAYMENT_RECEIVED", "payment": {"id": "pay_other"}}
        response = self.client.post(reverse("asaas_webhook"), payload, content_type="application/json",
                                    secure=True, HTTP_ASAAS_ACCESS_TOKEN=TOKEN)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(WebhookEvent.objects.exists())

    @patch("sales.hosted_checkout.client_for_connection")
    def test_pilot_only_has_one_in_flight_checkout_across_browsers(self, client):
        client.return_value.config.environment = "production"
        client.return_value.create_checkout.return_value = CheckoutSnapshot(
            CHECKOUT_ID, f"https://asaas.com/checkoutSession/show/{CHECKOUT_ID}",
        )
        self.client.force_login(self.student)
        self.assertContains(self.client.get(self.url), "Pagar no Asaas")
        self.assertEqual(self.client.post(self.submit, self.data).status_code, 302)

        other_browser = Client()
        other_browser.force_login(self.student)
        self.assertContains(other_browser.get(self.url), "Pagar no Asaas")
        self.assertEqual(other_browser.post(self.submit, self.data).status_code, 400)
        self.assertEqual(HostedCheckout.objects.count(), 1)
        client.return_value.create_checkout.assert_called_once()

    @patch("sales.hosted_checkout.client_for_connection")
    def test_changed_method_never_reopens_the_previous_checkout(self, client):
        client.return_value.config.environment = "production"
        client.return_value.create_checkout.return_value = CheckoutSnapshot(
            CHECKOUT_ID, f"https://asaas.com/checkoutSession/show/{CHECKOUT_ID}",
        )
        self.client.force_login(self.student)
        with self.settings(ASAAS_CHECKOUT_METHODS=("CREDIT_CARD",)):
            self.client.get(self.url)
            self.assertEqual(self.client.post(self.submit, self.data).status_code, 302)
        purchase = HostedCheckout.objects.get()
        with self.settings(ASAAS_CHECKOUT_METHODS=("PIX",)):
            self.assertEqual(self.client.post(self.submit, self.data).status_code, 400)
            status = self.client.get(reverse("hosted_checkout_status", args=[purchase.pk]))
            self.assertNotContains(status, CHECKOUT_ID)
        client.return_value.create_checkout.assert_called_once()

    @patch("sales.hosted_checkout.client_for_connection")
    def test_paid_pilot_assigns_access_to_authenticated_buyer_after_email_change(self, client):
        api = client.return_value
        api.config.environment = "production"
        api.create_checkout.return_value = CheckoutSnapshot(
            CHECKOUT_ID, f"https://asaas.com/checkoutSession/show/{CHECKOUT_ID}",
        )
        self.client.force_login(self.student)
        self.client.get(self.url)
        self.assertEqual(self.client.post(self.submit, self.data).status_code, 302)
        purchase = HostedCheckout.objects.get()
        User.objects.filter(pk=self.student.pk).update(email="changed@example.test")
        api.find_checkout_payments.return_value = PaymentPage((PaymentSnapshot(
            "pay_pilot", "cus_pilot", purchase.amount, "CONFIRMED", "CREDIT_CARD",
            date(2026, 12, 10), str(purchase.pk),
        ),), False)
        receipt = self.client.post(reverse("asaas_webhook"), {
            "id": "evt_paid_pilot", "event": "CHECKOUT_PAID",
            "checkout": {"id": CHECKOUT_ID, "externalReference": str(purchase.pk)},
        }, content_type="application/json", secure=True, HTTP_ASAAS_ACCESS_TOKEN=TOKEN)
        self.assertEqual(receipt.status_code, 200)
        call_command("process_asaas_events")
        enrollment = Enrollment.objects.get(course=self.course)
        self.assertEqual(enrollment.student.user_id, self.student.pk)
        self.assertFalse(User.objects.filter(email=EMAIL).exists())
