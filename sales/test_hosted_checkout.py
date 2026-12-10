import json
from cryptography.fernet import Fernet
from core.crypto import encrypt
from django.core.management import call_command
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from courses.access import access_decision
from courses.models import AccessPeriod, Course, Enrollment
from users.models import FirstAccessCode, SiteSettings, User

from .integrations.asaas.dto import CheckoutSnapshot, PaymentPage, PaymentSnapshot
from .integrations.asaas.errors import AsaasError
from .models import HostedCheckout, Offer, Order, OrderBump, WebhookEvent
from .gateway_models import AsaasConnection


ORIGIN = "https://homologacao.example.com"
TOKEN = "offline-test-webhook-token-at-least-32-chars"
CHECKOUT_ID = "532bde98-3eaa-4a16-bbff-d4aa1be6150a"
CHECKOUT_URL = f"https://sandbox.asaas.com/000/checkoutSession/show/{CHECKOUT_ID}"
BUYER = "comprador@example.test"


@override_settings(
    ASAAS_ENVIRONMENT="sandbox", ASAAS_API_ENABLED=True, ASAAS_WEBHOOK_ENABLED=True,
    ASAAS_CHECKOUT_MODE="public", ASAAS_CHECKOUT_METHODS=("PIX", "CREDIT_CARD"), ASAAS_CHECKOUT_ORIGIN=ORIGIN,
)
class HostedCheckoutTests(TestCase):
    def setUp(self):
        self.enterContext(self.settings(FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode()))
        self.connection = AsaasConnection.objects.create(
            environment="sandbox", wallet_id="wallet-test", display_name="QA", approval_status="APPROVED",
            api_key_encrypted=encrypt("sandbox-qa-api"), verified_at=timezone.now(),
            webhook_id="webhook-test", webhook_token_encrypted=encrypt(TOKEN),
            webhook_configured_at=timezone.now(), webhook_verified_at=timezone.now(),
        )
        operator = User.objects.create_user(username="qa-admin", email="operator@example.test", role=User.Role.CREATOR)
        self.course = Course.objects.create(title="Curso QA", slug="curso-qa", price=91,
                                            is_published=True, creator=operator.creator_profile)
        self.bump = Course.objects.create(title="Adicional QA", slug="adicional-qa",
                                          is_published=True, creator=operator.creator_profile)
        Offer.objects.create(course=self.course, code="avulsa", name="Oferta QA", kind=Offer.Kind.ONE_OFF,
                             amount=49, access_days=30, is_active=True)
        Offer.objects.create(course=self.bump, code="avulsa", name="Oferta adicional QA", kind=Offer.Kind.ONE_OFF,
                             amount=17, access_days=7, is_active=True)
        self.extra = OrderBump.objects.create(parent_course=self.course, bump_course=self.bump, discount_price="9.50")
        site = SiteSettings.load()
        site.email_host = "smtp.example.test"
        site.save(update_fields=["email_host"])
        factory = patch("sales.hosted_checkout.client_for_connection")
        self.api = factory.start().return_value
        self.addCleanup(factory.stop)
        self.api.config.environment = "sandbox"
        self.api.create_checkout.return_value = CheckoutSnapshot(CHECKOUT_ID, CHECKOUT_URL)

    def start(self, *, extra=False):
        self.assertContains(self.client.get(reverse("checkout", args=[self.course.slug])), "Pagar no Asaas")
        self.data = {"email": BUYER, "name": "Pessoa QA", "amount": "0.01"}
        if extra:
            self.data["bumps"] = [str(self.extra.pk)]
        response = self.client.post(reverse("process_checkout", args=[self.course.slug]), self.data)
        return response, HostedCheckout.objects.get()

    def webhook(self, purchase, event, event_id, *, token=TOKEN):
        info = {"id": CHECKOUT_ID, "externalReference": str(purchase.pk),
                "customer": {"email": "never-store@example.test"}}
        return self.client.post(reverse("asaas_webhook"),
                                json.dumps({"event": event, "id": event_id, "checkout": info}),
                                content_type="application/json", HTTP_ASAAS_ACCESS_TOKEN=token, secure=True)

    def provider_paid(self, purchase, *, method="PIX", amount=None):
        return PaymentSnapshot("pay_test789", "cus_test456", amount or purchase.amount, "RECEIVED",
                               method, date(2026, 11, 26), str(purchase.pk))

    def test_checkout_prices_are_snapshotted_and_retry_reuses_the_provider_session(self):
        response, purchase = self.start(extra=True)
        self.assertRedirects(response, CHECKOUT_URL, fetch_redirect_response=False)
        self.assertEqual(purchase.amount, Decimal("58.50"))
        self.assertEqual(purchase.items.count(), 2)
        self.assertEqual(self.api.create_checkout.call_args.args[2],
                         ORIGIN + reverse("hosted_checkout_status", args=[purchase.pk]))
        response = self.client.post(reverse("process_checkout", args=[self.course.slug]), self.data)
        self.assertRedirects(response, CHECKOUT_URL, fetch_redirect_response=False)
        self.api.create_checkout.assert_called_once()
        status = reverse("hosted_checkout_status", args=[purchase.pk])
        self.assertContains(self.client.get(status), "Aguardando pagamento")
        self.assertEqual(Client().get(status).status_code, 404)
        self.assertFalse(User.objects.filter(email=BUYER).exists())
        self.assertFalse(Order.objects.exists())

    def test_paid_pix_releases_both_courses_once_and_sends_one_first_access_email(self):
        _, purchase = self.start(extra=True)
        self.api.find_checkout_payments.return_value = PaymentPage((self.provider_paid(purchase),), False)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.webhook(purchase, "CHECKOUT_PAID", "evt_pix_paid")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(self.webhook(purchase, "CHECKOUT_PAID", "evt_pix_paid").json()["duplicate"])
            self.assertFalse(Order.objects.exists())
            call_command("process_asaas_events")
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.PAID)
        buyer = User.objects.get(email=BUYER)
        self.assertFalse(buyer.has_usable_password())
        self.assertEqual(Order.objects.filter(student=buyer.student_profile, status=Order.Status.COMPLETED,
                                              payment_method="PIX", transaction_id="pay_test789").count(), 2)
        for course, days in [("curso-qa", 30), ("adicional-qa", 7)]:
            enrollment = Enrollment.objects.get(student=buyer.student_profile, course__slug=course)
            period = enrollment.access_periods.get()
            self.assertEqual((period.ends_on - period.starts_on).days, days)
            self.assertTrue(access_decision(enrollment).allowed)
        self.assertEqual(FirstAccessCode.objects.filter(user=buyer).count(), 1)
        self.assertEqual([message.to for message in mail.outbox], [[BUYER]])
        self.assertIn(ORIGIN + reverse("first_access"), mail.outbox[0].body)
        self.assertNotIn("never-store", str(WebhookEvent.objects.get(event_id="evt_pix_paid").payload))
        self.assertEqual(self.webhook(purchase, "CHECKOUT_EXPIRED", "evt_late_expiry").status_code, 200)
        call_command("process_asaas_events")
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.PAID)

    def test_card_refund_ends_only_the_purchased_period(self):
        _, purchase = self.start()
        payment = self.provider_paid(purchase, method="CREDIT_CARD")
        self.api.find_checkout_payments.return_value = PaymentPage((payment,), False)
        self.assertEqual(self.webhook(purchase, "CHECKOUT_PAID", "evt_card_paid").status_code, 200)
        call_command("process_asaas_events")
        order = Order.objects.get()
        self.assertEqual(order.payment_method, "CREDIT_CARD")
        enrollment = Enrollment.objects.get()
        today = timezone.localdate()
        other = AccessPeriod.objects.create(enrollment=enrollment, starts_on=today, ends_on=today+timedelta(days=10),
                                            source=AccessPeriod.Source.MANUAL, reference="independent")
        self.api.get_payment.return_value = PaymentSnapshot(
            payment.gateway_id, payment.customer_id, payment.amount, "REFUNDED", payment.billing_type,
            payment.due_on, payment.external_reference,
        )
        response = self.client.post(reverse("asaas_webhook"), json.dumps({
            "id": "evt_card_refund", "event": "PAYMENT_REFUNDED", "payment": {"id": payment.gateway_id},
        }), content_type="application/json", HTTP_ASAAS_ACCESS_TOKEN=TOKEN, secure=True)
        self.assertEqual(response.status_code, 200)
        with self.settings(ASAAS_CHECKOUT_MODE="off"):
            self.assertEqual(self.client.post(reverse("process_checkout", args=[self.course.slug])).status_code, 503)
            call_command("process_asaas_events")
        order.refresh_from_db()
        purchase.refresh_from_db()
        self.assertEqual((purchase.status, order.status), (HostedCheckout.Status.REFUNDED, Order.Status.REFUNDED))
        self.assertTrue(enrollment.access_periods.get(reference=str(purchase.pk)).ended_early)
        other.refresh_from_db()
        self.assertFalse(other.ended_early)
        self.assertTrue(access_decision(enrollment).allowed)

    def test_authentication_and_amount_disagreement_do_not_release_access(self):
        _, purchase = self.start()
        self.assertEqual(self.webhook(purchase, "CHECKOUT_PAID", "unauthorized", token="wrong").status_code, 401)
        self.api.find_checkout_payments.assert_not_called()
        self.api.find_checkout_payments.return_value = PaymentPage((
            self.provider_paid(purchase, amount=Decimal("0.01")),
        ), False)
        self.assertEqual(self.webhook(purchase, "CHECKOUT_PAID", "wrong_value").status_code, 200)
        call_command("process_asaas_events")
        self.assertEqual(WebhookEvent.objects.get(event_id="wrong_value").status, "review")
        self.assertFalse(Enrollment.objects.exists())
        self.assertFalse(Order.objects.exists())
        self.assertTrue(WebhookEvent.objects.filter(event_id="wrong_value").exists())

    def test_retry_after_uncertain_creation_can_recover_from_gateway_event(self):
        self.api.create_checkout.side_effect = AsaasError("network_error")
        response, purchase = self.start()
        status = reverse("hosted_checkout_status", args=[purchase.pk])
        self.assertRedirects(response, status)
        self.assertRedirects(self.client.post(reverse("process_checkout", args=[self.course.slug]), self.data), status)
        self.api.create_checkout.assert_called_once()
        self.assertEqual(self.webhook(purchase, "CHECKOUT_CREATED", "evt_created_after_timeout").status_code, 200)
        call_command("process_asaas_events")
        purchase.refresh_from_db()
        self.assertEqual(purchase.provider_id, CHECKOUT_ID)
        self.assertIn(CHECKOUT_ID, purchase.hosted_url)
        self.assertEqual(self.webhook(purchase, "CHECKOUT_CANCELED", "evt_cancel").status_code, 200)
        call_command("process_asaas_events")
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.CANCELED)
        self.assertFalse(Enrollment.objects.exists())

    def test_card_only_is_sent_to_provider(self):
        with self.settings(ASAAS_CHECKOUT_METHODS=("CREDIT_CARD",)):
            self.start()
        self.assertEqual(self.api.create_checkout.call_args.kwargs["billing_types"], ("CREDIT_CARD",))

    def test_pilot_requires_the_configured_student_and_course(self):
        url = reverse("process_checkout", args=[self.course.slug])
        buyer = User.objects.create_user(username="buyer-pilot", email=BUYER, role=User.Role.STUDENT)
        AsaasConnection.objects.update(webhook_verified_at=None)
        with self.settings(ASAAS_CHECKOUT_MODE="pilot", ASAAS_PILOT_COURSE=self.course.slug, ASAAS_PILOT_EMAIL=BUYER):
            self.assertEqual(self.client.post(url).status_code, 503)
            self.client.force_login(buyer)
            self.start()
        self.assertEqual(HostedCheckout.objects.count(), 1)

    def test_production_keeps_checkout_off_with_valid_sandbox_flags(self):
        with self.settings(ASAAS_ENVIRONMENT="production", ASAAS_CHECKOUT_MODE="public"):
            self.assertEqual(self.client.post(reverse("process_checkout", args=[self.course.slug])).status_code, 503)
        self.api.create_checkout.assert_not_called()

    def test_expired_pending_checkout_does_not_grant_access(self):
        _, purchase = self.start()
        self.assertEqual(self.webhook(purchase, "CHECKOUT_EXPIRED", "evt_expired").status_code, 200)
        call_command("process_asaas_events")
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.EXPIRED)
        self.assertFalse(Enrollment.objects.exists())
        self.assertFalse(Order.objects.exists())

    def test_partial_refund_goes_to_review_without_ending_access(self):
        _, purchase = self.start()
        payment = self.provider_paid(purchase, method="CREDIT_CARD")
        self.api.find_checkout_payments.return_value = PaymentPage((payment,), False)
        self.assertEqual(self.webhook(purchase, "CHECKOUT_PAID", "evt_paid").status_code, 200)
        call_command("process_asaas_events")
        response = self.client.post(reverse("asaas_webhook"), {
            "id": "evt_partial", "event": "PAYMENT_PARTIALLY_REFUNDED",
            "payment": {"id": payment.gateway_id},
        }, content_type="application/json", HTTP_ASAAS_ACCESS_TOKEN=TOKEN, secure=True)
        self.assertEqual(response.status_code, 200)
        call_command("process_asaas_events")
        self.assertEqual(WebhookEvent.objects.get(event_id="evt_partial").status, "review")
        self.assertEqual(Order.objects.get().status, Order.Status.COMPLETED)
        self.assertTrue(access_decision(Enrollment.objects.get()).allowed)

    def test_wrong_provider_reference_goes_to_review(self):
        _, purchase = self.start()
        payment = self.provider_paid(purchase)
        self.api.find_checkout_payments.return_value = PaymentPage((
            PaymentSnapshot(payment.gateway_id, payment.customer_id, payment.amount, payment.status,
                            payment.billing_type, payment.due_on, "reference-for-another-checkout"),
        ), False)
        self.assertEqual(self.webhook(purchase, "CHECKOUT_PAID", "evt_bad_reference").status_code, 200)
        call_command("process_asaas_events")
        self.assertEqual(WebhookEvent.objects.get(event_id="evt_bad_reference").status, "review")
        self.assertFalse(Order.objects.exists())

    def test_payment_before_checkout_link_is_reconciled_after_link_arrives(self):
        self.api.create_checkout.side_effect = AsaasError("network_error")
        _, purchase = self.start()
        payment = self.provider_paid(purchase)
        self.api.find_checkout_payments.return_value = PaymentPage((payment,), False)
        response = self.client.post(reverse("asaas_webhook"), {
            "id": "evt_before_link", "event": "PAYMENT_RECEIVED",
            "payment": {"id": payment.gateway_id, "checkoutSession": CHECKOUT_ID},
        }, content_type="application/json", HTTP_ASAAS_ACCESS_TOKEN=TOKEN, secure=True)
        self.assertEqual(response.status_code, 200)
        call_command("process_asaas_events")
        self.assertFalse(Order.objects.exists())

        self.assertEqual(self.webhook(purchase, "CHECKOUT_CREATED", "evt_link_after_payment").status_code, 200)
        call_command("process_asaas_events")
        call_command("process_asaas_events")
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.PAID)
        self.assertEqual(Order.objects.count(), 1)
