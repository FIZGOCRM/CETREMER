from datetime import date
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from django.core import mail
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from courses.models import Course, Enrollment
from users.models import EmailLog, FirstAccessCode, SiteSettings, User
from users.notifications import retry_pending_emails

from .gateway_models import AsaasConnection
from .models import HostedCheckout, HostedCheckoutItem, InPersonClass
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

        self.client = Client(enforce_csrf_checks=True)
        redirect = self.client.get(activation, secure=True)
        self.assertEqual(redirect.status_code, 302)
        self.assertEqual(redirect.headers["Referrer-Policy"], "no-referrer")
        self.assertNotEqual(activation, redirect.url)
        form = self.client.get(redirect.url, secure=True)
        self.assertEqual(form.headers["Referrer-Policy"], "same-origin")
        response = self.client.post(redirect.url, {
            "csrfmiddlewaretoken": form.context["csrf_token"],
            "new_password1": "A strong password #981", "new_password2": "A strong password #981",
        }, secure=True, HTTP_ORIGIN="https://testserver")
        self.assertRedirects(response, reverse("password_reset_complete"), fetch_redirect_response=False)
        self.assertTrue(self.client.login(username=self.user.email, password="A strong password #981"))
        page = self.client.get(reverse("member_course", args=[self.course.slug]), follow=True)
        self.assertEqual(page.redirect_chain, [(f"{reverse('dashboard')}?detalhe={self.course.slug}", 302)])
        self.assertContains(page, f'id="detalhe-{self.course.slug}" open')
        self.client.logout()
        self.assertContains(self.client.get(activation), "Link indisponível")

    def test_mentorship_receipt_opens_first_access_once_and_logs_into_course(self):
        self.checkout.mentorship_term_months = 12
        self.checkout.confirmed_at = timezone.now()
        self.checkout.buyer = self.user
        self.checkout.save()
        self.record(billing_type="PIX", installments=1)
        self.record(billing_type="PIX", installments=1)
        approval, message = mail.outbox
        self.assertEqual(approval.subject, "Compra autorizada · Plantão Sem GPT")
        self.assertIn("R$ 1.250,50", approval.body)
        self.assertNotIn("/primeiro-acesso/", approval.body)
        self.assertEqual(message.subject, "Seu acesso ao Plantão Sem GPT")
        self.assertEqual(message.from_email, approval.from_email)
        self.assertIn("Emergensimples", approval.alternatives[0].content)
        self.assertNotIn("Total pago", message.alternatives[0].content)
        self.assertNotIn("R$ ", message.body)
        self.assertIn("Criar minha senha</a>", message.alternatives[0].content)
        link = next(line for line in message.body.splitlines() if "/mentoria/primeiro-acesso/" in line)
        path = urlsplit(link).path
        self.assertEqual(Client().get(path, follow=True).status_code, 200)
        self.client = Client(enforce_csrf_checks=True)
        response = self.client.get(path, secure=True, follow=True)
        self.assertContains(response, self.user.email)
        self.assertContains(response, 'type="password"', count=2)
        self.assertEqual(response.headers["Referrer-Policy"], "same-origin")
        form_path = response.redirect_chain[-1][0]
        result = self.client.post(form_path, {"new_password1": "Long strong password #981",
                                              "new_password2": "Long strong password #981",
                                              "csrfmiddlewaretoken": response.context["csrf_token"]},
                                  secure=True, HTTP_ORIGIN="https://testserver")
        self.assertRedirects(result, reverse("dashboard"), fetch_redirect_response=False)
        home = self.client.get(result.url)
        self.assertContains(home, 'id="course-welcome"')
        self.assertContains(home, self.course.title)
        self.assertNotContains(self.client.get(result.url), 'id="course-welcome"')
        self.assertContains(self.client.get(result.url, {"boas-vindas": self.course.slug}), 'id="course-welcome"')
        self.assertNotContains(self.client.get(result.url, {"boas-vindas": "other"}), 'id="course-welcome"')
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)
        self.assertContains(Client().get(path), "Link indisponível")

    def test_mentorship_return_can_resend_to_the_buyer_after_cooldown(self):
        from datetime import timedelta
        from sales.hosted_checkout import BROWSER_SESSION

        self.checkout.buyer = self.user
        self.checkout.confirmed_at = timezone.now()
        self.checkout.mentorship_term_months = 12
        self.checkout.save()
        self.record(billing_type="PIX", installments=1)
        session = self.client.session
        session[BROWSER_SESSION] = str(self.checkout.browser_id)
        session.save()
        path = reverse("hosted_checkout_status", args=[self.checkout.pk]) + "?retorno=asaas"
        response = self.client.get(path)
        self.assertContains(response, "Pagamento confirmado")
        self.assertNotContains(response, reverse("password_reset"))
        self.client.post(path)
        self.assertEqual(len(mail.outbox), 2)
        EmailLog.objects.update(delivery_claimed_at=timezone.now() - timedelta(minutes=3))
        Client().post(path)
        self.assertEqual(len(mail.outbox), 2)
        self.client.post(path, {"email": "other@example.test"})
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual(mail.outbox[-1].to, [self.user.email])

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

    def in_person_order(self, program):
        turma = InPersonClass.objects.create(
            program=program, starts_on=date(2027, 4, 10), ends_on=date(2027, 4, 11),
            location="Três Lagoas, MS", amount=Decimal("2450.00"),
        )
        return HostedCheckout.objects.create(
            connection=self.checkout.connection, environment="sandbox", billing_types=["PIX"],
            browser_id=uuid4(), in_person_class=turma, email="presencial@example.test",
            name="Aluna <de teste>", amount=Decimal("2400.00"), status=HostedCheckout.Status.PAID,
            is_catalog=True, class_label=turma.registration_label,
        )

    def test_presential_confirmation_sends_one_branded_email_with_the_purchased_class(self):
        checkout = self.in_person_order(InPersonClass.Program.PALS)
        with self.captureOnCommitCallbacks(execute=True):
            record_purchase_confirmation(None, checkout, billing_type="PIX", installments=1)
            record_purchase_confirmation(None, checkout, billing_type="PIX", installments=1)

        message, = mail.outbox
        self.assertEqual(message.to, [checkout.email])
        self.assertEqual(message.subject, "Inscrição confirmada na CETREMER")
        html, media_type = message.alternatives[0]
        self.assertEqual(media_type, "text/html")
        for body in (message.body, html):
            self.assertIn("PALS", body)
            self.assertIn("10/04/2027", body)
            self.assertIn("11/04/2027", body)
            self.assertIn("Três Lagoas, MS", body)
            self.assertIn("20 horas", body)
            self.assertIn("R$ 2.400,00", body)
            self.assertIn("https://cetremer.com.br/cursos/#pals", body)
            self.assertIn("https://cetremer.com.br/cursos/politica-cancelamento.html", body)
            self.assertIn("https://wa.me/556799885581", body)
            self.assertIn(str(checkout.pk), body)
            self.assertNotIn("/senha/nova/", body)
            self.assertNotIn("16 horas", body)
        self.assertIn("Aluna &lt;de teste&gt;", html)
        self.assertNotIn("Aluna <de teste>", html)
        self.assertEqual(EmailLog.objects.get(reference=str(checkout.pk)).status, "sent")

    def test_retry_of_a_refunded_presential_order_reports_the_estorno_in_both_parts(self):
        checkout = self.in_person_order(InPersonClass.Program.ACLS)
        record_purchase_confirmation(None, checkout, billing_type="PIX", installments=1)
        checkout.status = HostedCheckout.Status.REFUNDED
        checkout.save(update_fields=["status"])
        self.assertEqual(retry_purchase_confirmations(), 1)
        message, = mail.outbox
        self.assertEqual(message.subject, "Pagamento estornado na CETREMER")
        self.assertIn("foi estornado", message.body)
        self.assertIn("foi estornado", message.alternatives[0].content)
        self.assertNotIn("sua inscrição está confirmada", message.body.lower())

    def test_presential_pilot_stays_identified_as_a_test_without_course_claims(self):
        checkout = self.in_person_order(InPersonClass.Program.PILOT)
        with self.captureOnCommitCallbacks(execute=True):
            record_purchase_confirmation(None, checkout, billing_type="PIX", installments=1)
        message, = mail.outbox
        for body in (message.body, message.alternatives[0].content):
            self.assertIn("Piloto presencial CETREMER", body)
            self.assertNotIn("eCard", body)
            self.assertNotIn("https://cetremer.com.br/cursos/#", body)
