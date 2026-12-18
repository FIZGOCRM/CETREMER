from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

from cryptography.fernet import Fernet
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.crypto import encrypt
from courses.models import Enrollment
from sales.catalog_checkout import apply_catalog_event
from sales.integrations.asaas.dto import PaymentSnapshot
from sales.models import AsaasConnection, HostedCheckout
from users.models import EmailLog, SiteSettings, User


@override_settings(
    ASAAS_IN_PERSON_CHECKOUT_ENABLED=True, ASAAS_CATALOG_CHECKOUT_ENABLED=False,
    ASAAS_CHECKOUT_MODE="pilot", ASAAS_API_ENABLED=True, ASAAS_WEBHOOK_ENABLED=True,
    ASAAS_ENVIRONMENT="sandbox", ASAAS_CHECKOUT_METHODS=("CREDIT_CARD",),
    ASAAS_IN_PERSON_CHECKOUT_METHODS=("PIX", "BOLETO", "CREDIT_CARD"),
    ASAAS_CHECKOUT_ORIGIN="https://aluno.example.test", ASAAS_WEBHOOK_EMAIL="equipe@example.test",
    FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class InPersonCheckoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.connection = AsaasConnection.objects.create(
            environment="sandbox", wallet_id="wallet-presencial", display_name="Sandbox",
            approval_status="APPROVED", api_key_encrypted=encrypt("$aact_hmlg_test-only"),
            verified_at=timezone.now(), webhook_id="sandbox-webhook",
            webhook_token_encrypted=encrypt("qa-presencial-token-with-minimum-size"),
            webhook_verified_at=timezone.now(),
        )
        cls.admin = User.objects.create_user(username="presencial-admin", role=User.Role.ADMIN)

    def add_class(self, *, program="acls", amount="600.00", active=True, start_offset=10):
        self.client.force_login(self.admin)
        starts_on = timezone.localdate() + timedelta(days=start_offset)
        response = self.client.post("/painel/turmas-presenciais/nova/", {
            "program": program, "amount": amount, "is_active": "on" if active else "",
            "starts_on": starts_on.isoformat(), "ends_on": (starts_on + timedelta(days=1)).isoformat(),
            "location": "Três Lagoas, MS",
        })
        self.assertEqual(response.status_code, 302)
        self.client.logout()
        return response["Location"].rstrip("/").rsplit("/", 1)[-1]

    def payment_data(self, class_id, method="PIX", program="acls"):
        response = self.client.get(f"/inscricoes/{program}/?turma={class_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(str(response.context["form"].initial["class_id"]), str(class_id))
        choice = next(key for key, _ in response.context["form"].fields["payment"].choices if key.startswith(method))
        return {
            "name": "Pessoa de teste", "email": "inscricao@example.test", "cpf": "11144477735",
            "class_id": class_id, "payment": choice,
        }

    def test_checkout_displays_the_full_installment_count_and_total(self):
        class_id = self.add_class(amount="2200.00")
        response = self.client.get(f"/inscricoes/acls/?turma={class_id}")
        self.assertContains(response, "3 parcelas · total R$ 2.200,00")
        self.assertContains(response, "2 de R$ 733,33 e última de R$ 733,34")
        self.assertContains(response, "data-registration-payment")
        self.assertContains(response, "in-person-checkout.js")

    @patch("sales.in_person_checkout.open_catalog_checkout")
    def test_another_browser_resumes_the_original_order_through_its_email(self, gateway):
        class_id = self.add_class()
        data = self.payment_data(class_id)
        site = SiteSettings.load()
        site.email_host = "smtp.example.test"
        site.save(update_fields=["email_host"])
        first = self.client.post("/inscricoes/acls/", data)
        self.assertEqual(first.status_code, 302)
        original = HostedCheckout.objects.get()
        second_browser = Client()
        self.assertEqual(second_browser.get(first["Location"]).status_code, 404)

        self.assertContains(second_browser.post("/inscricoes/acls/", data), "Confira seu e-mail")
        self.assertContains(second_browser.post("/inscricoes/acls/", data), "Confira seu e-mail")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [original.email])
        link = urlparse(next(line for line in mail.outbox[0].body.splitlines() if line.startswith("https://")))
        self.assertEqual(link.netloc, "aluno.example.test")
        self.assertContains(second_browser.get(link.path), "Continuar pagamento")
        self.assertEqual(second_browser.get(first["Location"]).status_code, 404)
        self.assertRedirects(second_browser.post(link.path), first["Location"])
        self.assertEqual(self.client.get(first["Location"]).status_code, 200)
        self.assertEqual(Client().post(link.path).status_code, 404)
        self.assertEqual(HostedCheckout.objects.count(), 1)
        gateway.assert_called_once()

    @override_settings(SALES_FUNNEL_ENABLED=True, SALES_FUNNEL_LANDING_ORIGINS=("https://cetremer.com.br",))
    @patch("sales.in_person_checkout.open_catalog_checkout")
    def test_checkout_attaches_consented_journey_only_to_a_new_order(self, gateway):
        class_id = self.add_class()
        endpoint = reverse("sales_funnel_event")
        created = self.client.post(
            endpoint, {"action": "start", "source": "instagram"},
            content_type="application/json", headers={"Origin": "https://cetremer.com.br"},
        )
        token = created.json()["token"]
        response = self.client.post(
            endpoint, {"action": "event", "token": token, "stage": "checkout_view", "program": "acls"},
            content_type="application/json", headers={"Origin": "http://testserver"},
        )
        self.assertEqual(response.status_code, 204)
        data = {**self.payment_data(class_id), "funnel_token": token}
        response = self.client.post("/inscricoes/acls/", data)
        self.assertEqual(response.status_code, 302)
        purchase = HostedCheckout.objects.get()
        self.assertEqual(purchase.funnel_journey.source, "instagram")
        self.assertEqual(purchase.status, HostedCheckout.Status.PENDING)
        self.assertEqual(gateway.call_count, 1)

        data["funnel_token"] = "invalid"
        self.assertEqual(self.client.post("/inscricoes/acls/", data).status_code, 302)
        purchase.refresh_from_db()
        self.assertEqual(purchase.funnel_journey.source, "instagram")
        self.assertEqual(gateway.call_count, 1)

    @override_settings(SALES_FUNNEL_ENABLED=True)
    @patch("sales.in_person_checkout.open_catalog_checkout")
    def test_partner_events_follow_saved_registration_then_confirmed_invoice(self, gateway):
        class_id = self.add_class()
        data = {**self.payment_data(class_id), "partner_opt_in": "yes"}
        response = self.client.post("/inscricoes/acls/", data)
        url = response["Location"]
        order = HostedCheckout.objects.get()
        first = self.client.get(url)
        self.assertEqual(first.context["tracking_result"], {
            "order_id": str(order.pk), "value": float(order.amount), "payment_type": order.billing_types[0],
            "details_saved": True, "payment_created": False,
        })
        self.assertIsNone(self.client.get(url).context["tracking_result"])
        HostedCheckout.objects.filter(pk=order.pk).update(payment_id="pay_mock", hosted_url="https://sandbox.asaas.com/i/mock")
        later = self.client.get(url).context["tracking_result"]
        self.assertFalse(later["details_saved"])
        self.assertTrue(later["payment_created"])
        self.assertIsNone(self.client.get(url).context["tracking_result"])
        self.assertEqual(Client().get(url).status_code, 404)

    @override_settings(SALES_FUNNEL_ENABLED=True)
    @patch("sales.in_person_checkout.open_catalog_checkout")
    def test_partner_events_require_opt_in_and_valid_form(self, gateway):
        class_id = self.add_class(program="pals")
        path = "/inscricoes/pals/"
        self.assertContains(self.client.get(path), "gomut-tracking.js")
        data = self.payment_data(class_id, program="pals")
        self.assertEqual(self.client.post(path, {**data, "cpf": "", "partner_opt_in": "yes"}).status_code, 400)
        self.assertFalse(HostedCheckout.objects.exists())
        status_url = self.client.post(path, data)["Location"]
        self.assertNotContains(self.client.get(status_url), "gomut-tracking-result")

    @patch("sales.catalog_checkout.client_for_connection")
    def test_payment_confirms_one_registration_without_creating_an_online_account(self, gateway):
        class_id = self.add_class()
        client = gateway.return_value
        client.config.environment = "sandbox"
        client.create_catalog_customer.return_value = "cus_presencial"
        client.create_catalog_payment.return_value = SimpleNamespace(
            payment_id="pay_presencial", installment_id=None, url="https://sandbox.asaas.com/i/presencial",
        )
        site = SiteSettings.load()
        site.email_host = "smtp.example.test"
        site.save(update_fields=["email_host"])
        response = self.client.post("/inscricoes/acls/", self.payment_data(class_id, "BOLETO"))
        purchase = HostedCheckout.objects.get()
        self.assertRedirects(response, reverse("hosted_checkout_status", args=[purchase.pk]))
        self.assertEqual(purchase.amount, Decimal("550.00"))
        self.assertIsNone(purchase.course_id)
        self.assertContains(self.client.get(response["Location"]), "Três Lagoas")
        event = SimpleNamespace(event_type="PAYMENT_CONFIRMED", resource_id="pay_presencial",
                                connection=self.connection, connection_id=self.connection.pk, environment="sandbox",
                                payload={"payment": {"externalReference": str(purchase.pk)}})
        client.get_payment.return_value = PaymentSnapshot(
            "pay_presencial", "cus_presencial", purchase.amount, "CONFIRMED", "BOLETO",
            timezone.localdate(), str(purchase.pk),
        )
        apply_catalog_event(event)
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.PENDING)

        event.event_type = "PAYMENT_RECEIVED"
        client.get_payment.return_value = PaymentSnapshot(
            "pay_presencial", "cus_presencial", purchase.amount, "RECEIVED", "BOLETO",
            timezone.localdate(), str(purchase.pk),
        )
        with self.captureOnCommitCallbacks(execute=True):
            apply_catalog_event(event)
            apply_catalog_event(event)
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.PAID)
        self.assertIsNotNone(purchase.confirmed_at)
        confirmed_at = purchase.confirmed_at
        self.assertFalse(Enrollment.objects.exists())
        self.assertFalse(User.objects.filter(email=purchase.email).exists())
        self.assertEqual(EmailLog.objects.filter(reference=str(purchase.pk)).count(), 1)
        initiated, confirmed = mail.outbox
        self.assertIn("Compra iniciada", initiated.subject)
        self.assertIn("Emergensimples", initiated.alternatives[0].content)
        self.assertEqual(confirmed.to, ["inscricao@example.test"])
        self.assertIn("Três Lagoas", confirmed.body)
        self.assertNotIn("/senha/", confirmed.body)
        self.assertNotContains(self.client.get(response["Location"]), "Acessar meu curso")
        self.assertEqual(self.client.post("/inscricoes/acls/", self.payment_data(class_id)).status_code, 400)
        self.assertEqual(HostedCheckout.objects.count(), 1)

        event.event_type = "PAYMENT_REFUNDED"
        client.get_payment.return_value = PaymentSnapshot(
            "pay_presencial", "cus_presencial", purchase.amount, "REFUNDED", "BOLETO",
            timezone.localdate(), str(purchase.pk),
        )
        apply_catalog_event(event)
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.REFUNDED)
        self.assertEqual(purchase.confirmed_at, confirmed_at)

    def test_only_active_future_dates_for_the_requested_program_can_be_purchased(self):
        good = self.add_class()
        wrong_program = self.add_class(program="pals")
        canceled = self.add_class(active=False)
        old = self.add_class(start_offset=-4)
        data = self.payment_data(good)
        for class_id in (wrong_program, canceled, old):
            with self.subTest(class_id=class_id):
                response = self.client.post("/inscricoes/acls/", {**data, "class_id": class_id})
                self.assertEqual(response.status_code, 400)
        self.assertFalse(HostedCheckout.objects.exists())

    @override_settings(ASAAS_IN_PERSON_PILOT_EMAIL="piloto@example.test", ASAAS_IN_PERSON_CHECKOUT_ENABLED=False)
    @patch("sales.catalog_checkout.client_for_connection")
    def test_private_pilot_restricts_the_test_pix_to_the_configured_student(self, gateway):
        pilot = self.add_class(program="demo", amount="60.00")
        client = gateway.return_value
        client.config.environment = "sandbox"
        client.create_catalog_customer.return_value = "cus_pilot"
        client.create_catalog_payment.return_value = SimpleNamespace(
            payment_id="pay_pilot", installment_id=None, url="https://sandbox.asaas.com/i/piloto",
        )
        path = "/inscricoes/piloto/"
        self.assertRedirects(self.client.get(path), "/login/?next=/inscricoes/piloto/")
        other = User.objects.create_user(username="outro-piloto", email="outro@example.test", role=User.Role.STUDENT)
        self.client.force_login(other)
        self.assertEqual(self.client.get(path).status_code, 404)
        tester = User.objects.create_user(username="piloto", email="piloto@example.test", role=User.Role.STUDENT)
        self.client.force_login(tester)
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "R$ 60,00")
        values = list(response.context["form"].fields["payment"].choices)
        self.assertEqual(len(values), 1)
        self.assertIn("R$ 10,00", values[0][1])
        data = {"name": "Pessoa do piloto", "email": "outro@example.test", "cpf": "11144477735",
                "class_id": pilot, "payment": values[0][0]}
        self.assertEqual(self.client.post("/inscricoes/acls/", data).status_code, 503)
        response = self.client.post(path, data)
        checkout = HostedCheckout.objects.get(in_person_class_id=pilot)
        self.assertRedirects(response, reverse("hosted_checkout_status", args=[checkout.pk]))
        self.assertEqual((checkout.amount, checkout.discount), (Decimal("10.00"), Decimal("50.00")))
        self.assertEqual(checkout.email, "piloto@example.test")
        self.assertEqual(checkout.billing_types, ["PIX"])
        self.client.post(path, data)
        self.assertEqual(HostedCheckout.objects.count(), 1)

    def test_presential_quotes_match_the_advertised_price_and_cash_discount(self):
        cases = [
            ("acls", "2200.00", "R$ 2.150,00", "4x de R$ 550,00", "R$ 2.291,94"),
            ("pals", "2450.00", "R$ 2.400,00", "4x de R$ 612,50", "R$ 2.552,33"),
        ]
        for program, price, cash, four_installments, twelve_total in cases:
            with self.subTest(program=program):
                class_id = self.add_class(program=program, amount=price)
                response = self.client.get(f"/inscricoes/{program}/?turma={class_id}")
                choices = {
                    ":".join(value.split(":")[:2]): label
                    for value, label in response.context["form"].fields["payment"].choices
                }
                self.assertIn(cash, choices["PIX:1"])
                self.assertIn(cash, choices["BOLETO:1"])
                self.assertIn(four_installments, choices["CREDIT_CARD:4"])
                self.assertIn(twelve_total, choices["CREDIT_CARD:12"])
                self.assertContains(response, 'href="https://cetremer.com.br/cursos/"')
                self.assertContains(response, 'href="https://cetremer.com.br/cursos/politica-cancelamento.html"')

    def test_price_change_rejects_a_stale_choice_and_disabled_checkout_cannot_charge(self):
        class_id = self.add_class()
        data = self.payment_data(class_id)
        self.client.force_login(self.admin)
        starts_on = timezone.localdate() + timedelta(days=10)
        response = self.client.post(f"/painel/turmas-presenciais/{class_id}/", {
            "program": "acls", "amount": "650.00", "is_active": "on",
            "starts_on": starts_on.isoformat(), "ends_on": (starts_on + timedelta(days=1)).isoformat(),
            "location": "Três Lagoas, MS",
        })
        self.assertEqual(response.status_code, 302)
        self.client.logout()
        response = self.client.post("/inscricoes/acls/", data)
        self.assertEqual(response.status_code, 400)
        with self.settings(ASAAS_IN_PERSON_CHECKOUT_ENABLED=False):
            self.assertEqual(self.client.post("/inscricoes/acls/", data).status_code, 503)
        self.assertFalse(HostedCheckout.objects.exists())
