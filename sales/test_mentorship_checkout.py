from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from courses.access import access_decision
from courses.models import Course, Enrollment
from sales.integrations.asaas.dto import PaymentSnapshot
from sales.models import AsaasConnection, HostedCheckout, HostedCheckoutItem, MentorshipInstallment, Offer
from users.models import SiteSettings, User


@override_settings(ASAAS_MENTORSHIP_CHECKOUT_ENABLED=True, ASAAS_CATALOG_CHECKOUT_ENABLED=False)
class MentorshipCheckoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        creator = User.objects.create_user(username="produtor-mentoria", role=User.Role.CREATOR)
        cls.course = Course.objects.create(
            title="Mentoria Plantão Sem GPT", slug="plantao-sem-gpt", creator=creator.creator_profile, is_published=True,
        )
        cls.connection = AsaasConnection.objects.create(environment="sandbox", verified_at=timezone.now())
        Offer.objects.create(
            course=cls.course, name="Mentoria · VSL", code="plantao-vsl", kind=Offer.Kind.ONE_OFF,
            amount=7200, access_days=365, is_active=True,
        )

    @patch("sales.mentorship_views.connected_checkout")
    def test_checkout_offers_only_pix_and_boleto_for_the_stated_total(self, connection):
        connection.return_value = self.connection
        response = self.client.get(reverse("mentorship_checkout"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "R$ 7.200,00")
        self.assertContains(response, "R$ 600,00")
        self.assertNotContains(response, "Cartão de crédito")
        form = response.context["form"]
        self.assertEqual(set(form.fields["method"].choices), {("PIX", "Pix"), ("BOLETO", "Boleto")})
        self.assertEqual(len(form.fields["installments"].choices), 12)

    @patch("sales.mentorship_views.open_catalog_checkout")
    @patch("sales.mentorship_views.connected_checkout")
    def test_twelve_installments_create_only_one_purchase_at_the_approved_price(self, connection, gateway):
        connection.return_value = self.connection
        path = reverse("mentorship_checkout")
        details = {"name": "Compradora QA", "email": "mentoria@example.test", "cpf": "11144477735",
                   "installments": 12, "method": "CREDIT_CARD", "total": "7200.00"}
        self.assertEqual(self.client.post(path, details).status_code, 400)
        self.assertEqual(HostedCheckout.objects.count(), 0)
        self.assertEqual(self.client.post(path, {**details, "method": "PIX"}).status_code, 400)
        self.assertFalse(HostedCheckout.objects.exists())
        response = self.client.post(path, {**details, "method": "BOLETO"})
        purchase = HostedCheckout.objects.get()
        self.assertRedirects(response, reverse("hosted_checkout_status", args=[purchase.pk]))
        self.assertEqual((purchase.amount, purchase.installment_count), (Decimal("7200.00"), 12))
        self.assertEqual(purchase.billing_types, ["BOLETO"])
        gateway.assert_called_once()
        self.assertFalse(User.objects.filter(email=purchase.email).exists())
        self.assertEqual(Client().get(response["Location"]).status_code, 404)

    @patch("sales.mentorship_views.open_catalog_checkout")
    @patch("sales.mentorship_views.connected_checkout")
    def test_submit_opens_asaas_invoice_and_retry_reuses_order(self, connection, gateway):
        connection.return_value = self.connection
        invoice = "https://sandbox.asaas.com/i/mentoria123"
        def link_invoice(purchase, **kwargs):
            HostedCheckout.objects.filter(pk=purchase.pk).update(hosted_url=invoice)
        gateway.side_effect = link_invoice
        for method, count in (("PIX", 1), ("BOLETO", 12)):
            details = {"name": "Compradora QA", "email": f"{method}@example.test", "cpf": "11144477735",
                       "method": method, "installments": count, "total": "7200.00"}
            for _ in range(2):
                response = self.client.post(reverse("mentorship_checkout"), details)
                self.assertRedirects(response, invoice, fetch_redirect_response=False)
        self.assertEqual(gateway.call_count, 2)
        self.assertEqual(HostedCheckout.objects.count(), 2)

    @patch("sales.mentorship_views.send_resume_link")
    @patch("sales.mentorship_views.client_for_connection")
    @patch("sales.mentorship_views.open_catalog_checkout")
    @patch("sales.mentorship_views.connected_checkout")
    def test_payment_switch_checks_gateway_and_remembers_returning_browser(self, connected, gateway, provider, mailer):
        connected.return_value = self.connection
        api = provider.return_value
        api.config.environment = "sandbox"
        def open_invoice(order, **kwargs):
            HostedCheckout.objects.filter(pk=order.pk).update(
                payment_id=f"pay_{order.pk}", hosted_url=f"https://sandbox.asaas.com/i/{order.pk}",
                gateway_customer_id="cus_demo",
            )
        gateway.side_effect = open_invoice
        path = reverse("mentorship_checkout")
        data = {"name": "Compradora QA", "email": "qa@example.test", "cpf": "11144477735",
                "method": "PIX", "total": "7200.00"}
        self.client.post(path, data)
        old = HostedCheckout.objects.get()
        self.client.cookies.pop("sessionid", None)
        api.get_payment.return_value = PaymentSnapshot(
            old.payment_id, old.gateway_customer_id, old.amount, "PENDING", "PIX",
            date(2027, 1, 10), str(old.pk),
        )
        changed = {**data, "method": "BOLETO", "installments": 12}
        # A browser without an order credential cannot cancel a third party's invoice.
        Client().post(path, changed)
        api.cancel_unpaid_invoice.assert_not_called()
        from sales.integrations.asaas.errors import AsaasError
        api.cancel_unpaid_invoice.side_effect = AsaasError("provider_unavailable")
        self.assertEqual(self.client.post(path, changed).status_code, 503)
        self.assertEqual(HostedCheckout.objects.count(), 1)
        api.cancel_unpaid_invoice.side_effect = None
        response = self.client.post(path, changed)
        old.refresh_from_db()
        self.assertEqual(old.status, HostedCheckout.Status.CANCELED)
        new = HostedCheckout.objects.get(status=HostedCheckout.Status.PENDING)
        self.assertEqual((new.billing_types, new.installment_count), (["BOLETO"], 12))
        self.assertRedirects(response, new.hosted_url, fetch_redirect_response=False)
        self.assertEqual(gateway.call_count, 2)

    @patch("sales.mentorship_views.client_for_connection")
    @patch("sales.mentorship_views.connected_checkout")
    def test_confirmed_pix_is_not_replaced_before_webhook(self, connected, provider):
        connected.return_value = self.connection
        browser = "b5124690-a558-473e-b707-d1fcd27c2569"
        from sales.hosted_checkout import BROWSER_SESSION
        session = self.client.session
        session[BROWSER_SESSION] = browser
        session.save()
        order = HostedCheckout.objects.create(
            course=self.course, connection=self.connection, environment="sandbox", browser_id=browser,
            email="paid@example.test", name="Aluno QA", amount=7200, billing_types=["PIX"],
            gateway_customer_id="cus_paid", payment_id="pay_paid", mentorship_term_months=12, is_catalog=True,
        )
        HostedCheckoutItem.objects.create(checkout=order, course=self.course, amount=7200, name=self.course.title, access_days=365)
        api = provider.return_value
        api.config.environment = "sandbox"
        api.get_payment.return_value = PaymentSnapshot("pay_paid", "cus_paid", Decimal("7200.00"),
            "RECEIVED", "PIX", date(2027, 1, 10), str(order.pk))
        response = self.client.post(reverse("mentorship_checkout"), {"name": order.name, "email": order.email,
            "cpf": "11144477735", "method": "BOLETO", "installments": 3, "total": "7200.00"})
        self.assertContains(response, "Pagamento identificado")
        api.cancel_unpaid_invoice.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.status, HostedCheckout.Status.PAID)
        self.assertEqual(HostedCheckout.objects.count(), 1)

    @patch("sales.mentorship_views.send_resume_link")
    @patch("sales.mentorship_views.open_catalog_checkout")
    @patch("sales.mentorship_views.connected_checkout")
    def test_private_live_test_offer_is_signed_single_use_and_price_isolated(self, connected, gateway, mailer):
        from uuid import uuid4
        from django.core import signing
        from sales.mentorship_views import TEST_SALT
        connected.return_value = self.connection
        checkout_id = uuid4()
        token = signing.dumps(str(checkout_id), salt=TEST_SALT)
        url = reverse("mentorship_test_checkout", args=[token])
        self.assertEqual(self.client.get(url.replace(token, "invalid")).status_code, 404)
        self.assertContains(self.client.get(url), "R$ 10,00")
        public = reverse("mentorship_checkout")
        self.assertContains(self.client.get(public), "R$ 7.200,00")
        data = {"name": "Teste", "cpf": "11144477735", "email": "teste@example.test",
                "method": "PIX", "total": "10.00"}
        self.assertEqual(self.client.post(public, data).status_code, 302)
        self.assertFalse(HostedCheckout.objects.exists())
        def link(order, **kwargs):
            HostedCheckout.objects.filter(pk=order.pk).update(hosted_url="https://sandbox.asaas.com/i/teste")
        gateway.side_effect = link
        self.assertRedirects(self.client.post(url, data), "https://sandbox.asaas.com/i/teste", fetch_redirect_response=False)
        order = HostedCheckout.objects.get(pk=checkout_id)
        self.assertEqual((order.course, order.amount, order.mentorship_term_months), (self.course, Decimal("10.00"), 12))
        self.assertEqual(Client().post(url, {**data, "email": "outro@example.test"}).status_code, 404)
        gateway.assert_called_once()

    def test_pix_without_installment_selector_and_boleto_rounding(self):
        from sales.mentorship_views import MentorshipForm

        data = {"name": "Teste", "email": "teste@example.test", "cpf": "11144477735",
                "total": "7200.00", "method": "PIX"}
        form = MentorshipForm(data, amount=Decimal("7200.00"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["installments"], 1)
        self.assertFalse(MentorshipForm({**data, "method": "BOLETO"}, amount=Decimal("7200")).is_valid())
        choices = dict(form.fields["installments"].choices)
        self.assertEqual(choices[7], "7x de R$ 1.028,57")
        self.assertEqual(choices[11], "11x de R$ 654,54")
        self.assertIn("654,60", form.installment_details[11])

    def test_first_payment_grants_access_grace_and_late_payment_restores_it(self):
        from sales.mentorship import sync_mentorship_payment

        checkout = HostedCheckout.objects.create(
            course=self.course, connection=self.connection, environment="sandbox",
            browser_id="4cf26ae4-a12e-4ee8-95f4-8aaa1995b93b", email="qa-mentoria@example.test", name="Aluno QA",
            amount=7200, billing_types=["BOLETO"], gateway_customer_id="cus_mentoria", is_catalog=True,
            installment_count=3, mentorship_term_months=12,
        )
        HostedCheckoutItem.objects.create(
            checkout=checkout, course=self.course, name=self.course.title, amount=7200, access_days=365,
        )
        def payment(number, status):
            return PaymentSnapshot(
                f"pay_mentoria{number}", "cus_mentoria", Decimal("2400.00"), status, "BOLETO",
                date(2027, number, 10), str(checkout.pk), installment_id="mentoria", installment_number=number,
            )
        first = [payment(1, "RECEIVED"), payment(2, "PENDING"), payment(3, "PENDING")]
        with patch("sales.mentorship.timezone.localdate", return_value=date(2027, 1, 10)):
            sync_mentorship_payment(checkout.pk, first, payment_id="pay_mentoria1", group="mentoria")
        enrollment = Enrollment.objects.get(course=self.course, student__user__email=checkout.email)
        self.assertTrue(access_decision(enrollment, on=date(2027, 2, 15)).allowed)
        self.assertFalse(access_decision(enrollment, on=date(2027, 2, 16)).allowed)
        second = [payment(1, "RECEIVED"), payment(2, "RECEIVED"), payment(3, "PENDING")]
        with patch("sales.mentorship.timezone.localdate", return_value=date(2027, 2, 17)):
            sync_mentorship_payment(checkout.pk, second, payment_id="pay_mentoria1", group="mentoria")
            sync_mentorship_payment(checkout.pk, second, payment_id="pay_mentoria1", group="mentoria")
        self.assertTrue(access_decision(enrollment, on=date(2027, 2, 17)).allowed)
        self.assertFalse(access_decision(enrollment, on=date(2027, 3, 16)).allowed)
        self.assertEqual(enrollment.access_periods.count(), 1)
        checkout.refresh_from_db()
        self.assertEqual(checkout.status, HostedCheckout.Status.PENDING)

    @override_settings(
        ASAAS_MENTORSHIP_NOTICES_ENABLED=True, ASAAS_CHECKOUT_ORIGIN="https://aluno.example.test",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    @patch("sales.mentorship_notices.client_for_connection")
    def test_reminder_checks_asaas_before_sending_and_deduplicates(self, client_for_connection):
        from sales.mentorship_notices import send_mentorship_notices

        buyer = User.objects.create_user(username="pagador-mentoria", email="mensalidade@example.test")
        checkout = HostedCheckout.objects.create(
            course=self.course, connection=self.connection, environment="sandbox", buyer=buyer,
            browser_id="695bd627-1f6b-4243-9174-ff033cfd5aec", email=buyer.email, name="Aluno QA",
            amount=7200, billing_types=["BOLETO"], gateway_customer_id="cus_mentoria", is_catalog=True,
            installment_count=12, mentorship_term_months=12,
        )
        due_on = date(2027, 2, 10)
        MentorshipInstallment.objects.create(
            checkout=checkout, number=2, gateway_id="pay_aviso", due_on=due_on, amount=600, status="PENDING",
        )
        site = SiteSettings.load()
        site.email_host = "smtp.example.test"
        site.save(update_fields=["email_host"])
        client = client_for_connection.return_value
        client.get_payment.return_value = PaymentSnapshot(
            "pay_aviso", "cus_mentoria", Decimal("600"), "CONFIRMED", "BOLETO", due_on, str(checkout.pk),
        )
        self.assertEqual(send_mentorship_notices(today=date(2027, 2, 11)), 0)
        client.get_payment.return_value = PaymentSnapshot(
            "pay_aviso", "cus_mentoria", Decimal("600"), "OVERDUE", "BOLETO", due_on, str(checkout.pk),
        )
        self.assertEqual(send_mentorship_notices(today=date(2027, 2, 15)), 1)
        self.assertEqual(send_mentorship_notices(today=date(2027, 2, 15)), 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("16/02/2027", mail.outbox[0].body)

    @override_settings(ASAAS_CHECKOUT_ORIGIN="https://aluno.example.test",
                       EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_mentorship_start_email_and_pending_return(self):
        from sales.hosted_checkout import BROWSER_SESSION
        from sales.registration_resume import send_resume_link

        purchase = HostedCheckout.objects.create(course=self.course, connection=self.connection,
            environment="sandbox", browser_id="99692472-f132-4e0e-8bc9-38e1dcd62691",
            email="qa@example.test", name="QA", amount=10, billing_types=["PIX"],
            is_catalog=True, mentorship_term_months=12, hosted_url="https://sandbox.asaas.com/i/teste")
        site = SiteSettings.load()
        site.email_host = "smtp.example.test"
        site.save(update_fields=["email_host"])
        self.assertTrue(send_resume_link(purchase))
        self.assertEqual(mail.outbox[0].subject, "Compra iniciada · Plantão Sem GPT")
        self.assertIn("teve dificuldade para pagar", mail.outbox[0].body)
        session = self.client.session
        session[BROWSER_SESSION] = str(purchase.browser_id)
        session.save()
        response = self.client.get(reverse("hosted_checkout_status", args=[purchase.pk]), {"retorno": "asaas"})
        self.assertContains(response, "Estamos confirmando seu pagamento")
        self.assertNotContains(response, "Abrir primeiro pagamento")
        purchase.refresh_from_db()
        self.assertIsNone(purchase.confirmed_at)
