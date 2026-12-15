from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from django.core import mail
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from courses.models import Course, Enrollment
from users.models import EmailLog, FirstAccessCode, SiteSettings, User
from users.notifications import retry_pending_emails

from .gateway_models import AsaasConnection
from .models import HostedCheckout, HostedCheckoutItem
from .purchase_email import record_purchase_confirmation, retry_purchase_confirmations


@override_settings(ASAAS_CHECKOUT_ORIGIN="https://aluno.example.test", NOTIFICATION_EMAIL_ENABLED=False)
class PurchaseConfirmationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="buyer", email="comprador@example.test")
        creator = User.objects.create_user(username="creator", role=User.Role.CREATOR)
        self.course = Course.objects.create(
            creator=creator.creator_profile, title="Título atual", slug="curso", is_published=True,
        )
        Enrollment.objects.create(student=self.user.student_profile, course=self.course)
        connection = AsaasConnection.objects.create(
            environment="sandbox", wallet_id="sandbox-wallet", verified_at=timezone.now(),
        )
        self.checkout = HostedCheckout.objects.create(
            connection=connection, environment="sandbox", billing_types=["CREDIT_CARD", "PIX"],
            browser_id=uuid4(), course=self.course, email=self.user.email, name="Pessoa Compradora",
            amount=Decimal("1250.50"), status=HostedCheckout.Status.PAID, is_catalog=True,
        )
        HostedCheckoutItem.objects.create(
            checkout=self.checkout, course=self.course, name="Curso no ato da compra",
            amount=self.checkout.amount, access_days=90,
        )
        SiteSettings.objects.filter(pk=SiteSettings.load().pk).update(email_host="smtp.example.test")

    def record(self, *, billing_type="CREDIT_CARD", installments=3):
        with self.captureOnCommitCallbacks(execute=True):
            record_purchase_confirmation(
                self.user, self.checkout, billing_type=billing_type, installments=installments,
            )

    def activation_path(self):
        link = next(line for line in mail.outbox[-1].body.splitlines() if "/senha/nova/" in line)
        parts = urlsplit(link)
        self.assertEqual((parts.scheme, parts.netloc), ("https", "aluno.example.test"))
        return parts.path

    def test_new_buyer_can_set_password_once_and_login_from_receipt(self):
        self.record()
        self.record()

        message, = mail.outbox
        self.assertEqual(message.to, [self.user.email])
        self.assertIn("Curso no ato da compra", message.body)
        self.assertIn("R$ 1.250,50", message.body)
        self.assertIn("Cartão de crédito (3 parcelas)", message.body)
        self.assertIn(str(self.checkout.pk), message.body)
        self.assertFalse(FirstAccessCode.objects.filter(user=self.user).exists())
        activation = self.activation_path()
        receipt = EmailLog.objects.get(user=self.user)
        self.assertEqual(receipt.status, "sent")
        self.assertNotIn(activation, receipt.body)

        redirect = self.client.get(activation)
        self.assertEqual(redirect.status_code, 302)
        self.assertEqual(redirect.headers["Referrer-Policy"], "no-referrer")
        self.assertNotEqual(activation, redirect.url)
        response = self.client.post(redirect.url, {
            "new_password1": "A strong password #981", "new_password2": "A strong password #981",
        })
        self.assertRedirects(response, reverse("password_reset_complete"), fetch_redirect_response=False)
        self.assertTrue(self.client.login(username=self.user.email, password="A strong password #981"))
        self.assertEqual(self.client.get(reverse("member_course", args=[self.course.slug])).status_code, 200)
        self.client.logout()
        self.assertContains(self.client.get(activation), "Link indisponível")

    def test_existing_buyer_keeps_password_and_receives_course_link(self):
        self.user.set_password("Existing password !321")
        self.user.save(update_fields=["password"])
        profile = self.user.student_profile
        profile.email_new_lessons = profile.email_live_events = False
        profile.save(update_fields=["email_new_lessons", "email_live_events"])

        self.record(billing_type="PIX", installments=1)

        message, = mail.outbox
        self.assertIn("Pix", message.body)
        self.assertIn("https://aluno.example.test/dashboard/cursos/curso/", message.body)
        self.assertNotIn("/senha/nova/", message.body)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Existing password !321"))

    def test_boleto_receipt_identifies_method(self):
        self.record(billing_type="BOLETO", installments=1)

        message, = mail.outbox
        self.assertIn("Forma de pagamento: Boleto", message.body)

    def test_rolled_back_purchase_leaves_no_receipt_or_email(self):
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                record_purchase_confirmation(self.user, self.checkout, billing_type="PIX", installments=1)
                self.assertEqual(len(mail.outbox), 0)
                transaction.set_rollback(True)
        self.assertFalse(EmailLog.objects.filter(user=self.user).exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_smtp_failure_leaves_receipt_for_retry_without_storing_link(self):
        with patch("sales.purchase_email.send_mail", side_effect=OSError):
            self.record()
        receipt = EmailLog.objects.get(user=self.user)
        self.assertEqual(receipt.status, "failed")
        self.assertNotIn("/senha/nova/", receipt.body)
        with self.settings(NOTIFICATION_EMAIL_ENABLED=True):
            self.assertEqual(retry_pending_emails(), 0)
        self.assertEqual(len(mail.outbox), 0)

        self.assertEqual(retry_purchase_confirmations(limit=1), 1)
        self.assertEqual(retry_purchase_confirmations(limit=1), 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.client.get(self.activation_path()).status_code, 302)

    def test_expired_activation_can_be_reissued_without_a_manual_code(self):
        self.record()
        with self.settings(PASSWORD_RESET_TIMEOUT=-1):
            response = self.client.get(self.activation_path())
        self.assertContains(response, "Link indisponível")

        response = self.client.post(reverse("password_reset"), {"email": self.user.email}, secure=True)
        self.assertRedirects(response, reverse("password_reset_done"), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn("/senha/nova/", mail.outbox[-1].body)
        manual = User.objects.create_user(username="manual", email="manual@example.test")
        self.client.post(reverse("password_reset"), {"email": manual.email}, secure=True)
        self.assertEqual(len(mail.outbox), 2)
