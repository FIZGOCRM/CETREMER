from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.crypto import encrypt
from courses.models import Course, Enrollment
from sales.integrations.asaas.dto import PaymentSnapshot
from sales.models import AsaasConnection, HostedCheckout, Offer
from users.models import User


@override_settings(
    ASAAS_API_ENABLED=True, ASAAS_WEBHOOK_ENABLED=True, ASAAS_ENVIRONMENT="sandbox",
    ASAAS_CATALOG_CHECKOUT_ENABLED=True, ASAAS_CHECKOUT_MODE="public",
    ASAAS_CHECKOUT_METHODS=("PIX", "BOLETO", "CREDIT_CARD"),
    ASAAS_CHECKOUT_ORIGIN="https://aluno.example.test",
    ASAAS_WEBHOOK_EMAIL="equipe@example.test",
    FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode(),
)
class CatalogCheckoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        creator = User.objects.create_user(username="catalogo-produtor", role=User.Role.CREATOR)
        cls.course = Course.objects.create(
            title="Curso do catálogo", slug="catalogo", creator=creator.creator_profile,
            is_published=True, price=600,
        )
        Offer.objects.create(course=cls.course, name="Venda avulsa", code="avulsa",
                             kind=Offer.Kind.ONE_OFF, amount=600, access_days=90, is_active=True)
        cls.connection = AsaasConnection.objects.create(
            environment="sandbox", wallet_id="wallet-catalogo", display_name="Sandbox",
            approval_status="APPROVED", api_key_encrypted=encrypt("$aact_hmlg_test-only"),
            verified_at=timezone.now(), webhook_id="sandbox-webhook",
            webhook_token_encrypted=encrypt("qa-catalogo-token-with-minimum-size"),
            webhook_verified_at=timezone.now(),
        )

    def setUp(self):
        self.path = reverse("checkout", args=[self.course.slug])
        self.submit = reverse("process_checkout", args=[self.course.slug])
        self.buyer = {"name": "Compradora QA", "email": "buyer-catalogo@example.test", "cpf": "11144477735"}

    def begin(self, method):
        form = self.client.get(self.path).context["form"]
        choice = next(key for key, label in form.fields["payment"].choices if key.startswith(method))
        return self.client.post(self.submit, {**self.buyer, "payment": choice})

    @patch("sales.catalog_checkout.client_for_connection")
    def test_guest_boleto_waits_for_receipt_and_releases_after_confirmation(self, gateway):
        client = gateway.return_value
        client.config.environment = "sandbox"
        client.create_catalog_customer.return_value = "cus_test"
        client.create_catalog_payment.return_value = SimpleNamespace(
            payment_id="pay_test", installment_id=None, url="https://sandbox.asaas.com/i/testing",
        )
        response = self.begin("BOLETO:1:")
        purchase = HostedCheckout.objects.get()
        self.assertRedirects(response, reverse("hosted_checkout_status", args=[purchase.pk]))
        self.assertContains(self.client.get(response["Location"]), "https://sandbox.asaas.com/i/testing")
        self.assertEqual(purchase.amount, Decimal("551.99"))
        self.assertFalse(User.objects.filter(email=self.buyer["email"]).exists())
        self.assertNotIn(self.buyer["cpf"], repr(purchase.__dict__))
        from sales.catalog_checkout import apply_catalog_event
        event = SimpleNamespace(event_type="PAYMENT_CONFIRMED", resource_id="pay_test", connection=self.connection,
                                connection_id=self.connection.pk, environment="sandbox",
                                payload={"payment": {"externalReference": str(purchase.pk)}})
        snapshot = PaymentSnapshot("pay_test", "cus_test", purchase.amount, "CONFIRMED", "BOLETO",
                                   timezone.localdate(), str(purchase.pk))
        client.get_payment.return_value = snapshot
        apply_catalog_event(event)
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.PENDING)
        event.event_type = "PAYMENT_RECEIVED"
        client.get_payment.return_value = PaymentSnapshot(
            "pay_test", "cus_test", purchase.amount, "RECEIVED", "BOLETO", timezone.localdate(), str(purchase.pk),
        )
        apply_catalog_event(event)
        apply_catalog_event(event)
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.PAID)
        student = User.objects.get(email=self.buyer["email"])
        self.assertEqual(Enrollment.objects.get(student=student.student_profile, course=self.course).access_periods.count(), 1)

    def test_invalid_document_and_tampered_total_are_rejected_before_gateway(self):
        response = self.client.get(self.path)
        form = response.context["form"]
        choice = next(key for key, label in form.fields["payment"].choices if key.startswith("PIX:1:"))
        self.assertEqual(self.client.post(self.submit, {**self.buyer, "cpf": "00000000000", "payment": choice}).status_code, 400)
        self.assertEqual(self.client.post(self.submit, {**self.buyer, "payment": "PIX:1:1.00"}).status_code, 400)
        self.assertEqual(HostedCheckout.objects.count(), 0)

    @patch("sales.catalog_checkout.client_for_connection")
    def test_known_student_buys_another_course_once_with_existing_account(self, gateway):
        student = User.objects.create_user(
            username="aluna-existente", email="aluna-original@example.test", role=User.Role.STUDENT,
            password="OnlyForCatalogTest-2026!",
        )
        other = Course.objects.create(
            title="Curso pago por fora", slug="curso-pago-fora",
            creator=self.course.creator, is_published=True,
        )
        Enrollment.objects.create(student=student.student_profile, course=other)
        self.client.force_login(student)
        client = gateway.return_value
        client.config.environment = "sandbox"
        client.create_catalog_customer.return_value = "cus_existing"
        client.create_catalog_payment.return_value = SimpleNamespace(
            payment_id="pay_existing", installment_id=None, url="https://sandbox.asaas.com/i/existing",
        )
        self.begin("PIX:1:")
        purchase = HostedCheckout.objects.get()
        self.assertEqual(purchase.email, student.email)
        self.assertEqual(purchase.amount, Decimal("551.99"))
        self.assertEqual(purchase.buyer_id, student.pk)
        client.get_payment.return_value = PaymentSnapshot(
            "pay_existing", "cus_existing", purchase.amount, "RECEIVED", "PIX",
            timezone.localdate(), str(purchase.pk),
        )
        from sales.catalog_checkout import apply_catalog_event
        event = SimpleNamespace(
            event_type="PAYMENT_RECEIVED", resource_id="pay_existing", connection=self.connection,
            connection_id=self.connection.pk, environment="sandbox",
            payload={"payment": {"externalReference": str(purchase.pk)}},
        )
        self.assertTrue(apply_catalog_event(event))
        self.assertTrue(apply_catalog_event(event))
        from users.models import EmailLog
        self.assertEqual(
            EmailLog.objects.filter(user=student, reference=str(purchase.pk)).count(), 1,
        )
        self.assertEqual(student.student_profile.enrollments.count(), 2)
        student.refresh_from_db()
        self.assertTrue(student.check_password("OnlyForCatalogTest-2026!"))
        page = self.client.get(self.path, follow=True)
        self.assertEqual(page.redirect_chain, [
            (reverse("course_home", args=[self.course.slug]), 302),
            (reverse("dashboard"), 302),
        ])
        self.assertTemplateUsed(page, "area_aluno/inicio.html")
        self.assertEqual(self.client.session["active_course_slug"], self.course.slug)

    @patch("sales.catalog_checkout.client_for_connection")
    def test_accepts_card_only_after_confirming_exact_installment_group(self, gateway):
        from dataclasses import replace
        from sales.catalog_checkout import apply_catalog_event
        from sales.integrations.asaas.errors import AsaasError
        client = gateway.return_value
        client.config.environment = "sandbox"
        client.create_catalog_customer.return_value = "cus_card"
        client.create_catalog_payment.return_value = SimpleNamespace(
            payment_id="pay_card_1", installment_id="group-card", url="https://sandbox.asaas.com/i/card",
        )
        self.begin("CREDIT_CARD:12:")
        purchase = HostedCheckout.objects.get()
        self.assertEqual(purchase.amount, Decimal("625.45"))
        self.assertEqual(client.create_catalog_payment.call_args.kwargs["count"], 12)
        group = tuple(
            PaymentSnapshot(
                f"pay_card_{i}", "cus_card", Decimal("52.12" if i < 12 else "52.13"),
                "CONFIRMED" if i == 1 else "PENDING", "CREDIT_CARD", timezone.localdate(),
                str(purchase.pk), installment_id="group-card", installment_number=i,
            ) for i in range(1, 13)
        )
        client.get_payment.return_value = group[0]
        client.list_installment_payments.return_value = group
        event = SimpleNamespace(
            event_type="PAYMENT_CONFIRMED", resource_id="pay_card_1", connection=self.connection,
            connection_id=self.connection.pk, environment="sandbox",
            payload={"payment": {"externalReference": str(purchase.pk)}},
        )
        with self.assertRaisesRegex(AsaasError, "checkout_payment_unverified"):
            apply_catalog_event(event)
        self.assertFalse(User.objects.filter(email=self.buyer["email"]).exists())
        client.list_installment_payments.return_value = tuple(replace(p, status="CONFIRMED") for p in group)
        self.assertTrue(apply_catalog_event(event))
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.PAID)

    @patch("sales.catalog_checkout.client_for_connection")
    def test_checkout_preserves_the_published_class_selected_from_the_lp(self, gateway):
        from landing.models import LandingRevision, LandingSite

        date = (timezone.localdate() + timezone.timedelta(days=5)).isoformat()
        content = {"sections": [{"key": "family:acls", "visible": True, "data": {"turmas": [{
            "course_id": self.course.pk, "code": "turma-teste", "start": date,
            "date_confirmed": True, "manual_status": "auto",
        }]}}]}
        revision = LandingRevision.objects.create(content=content, source=content)
        LandingSite.objects.create(pk=1, draft=content, published_revision=revision)
        gateway.return_value.config.environment = "sandbox"
        gateway.return_value.create_catalog_customer.return_value = "cus_class"
        gateway.return_value.create_catalog_payment.return_value = SimpleNamespace(
            payment_id="pay_class", installment_id=None, url="https://sandbox.asaas.com/i/class",
        )
        form = self.client.get(self.path + "?turma=turma-teste").context["form"]
        self.assertEqual(form["class_code"].value(), "turma-teste")
        choice = next(key for key, _ in form.fields["payment"].choices if key.startswith("PIX:1:"))
        data = {**self.buyer, "payment": choice}
        self.assertEqual(self.client.post(self.submit, {**data, "class_code": "oculta"}).status_code, 400)
        self.assertEqual(self.client.post(self.submit, {**data, "class_code": "turma-teste"}).status_code, 302)
        purchase = HostedCheckout.objects.get()
        self.assertEqual(purchase.class_code, "turma-teste")
        self.assertEqual(purchase.class_label, form.classes["turma-teste"])

    @patch("sales.catalog_checkout.client_for_connection")
    def test_recovers_invoice_after_network_error_without_creating_another_payment(self, gateway):
        from sales.integrations.asaas.dto import InvoiceSnapshot, PaymentPage
        from sales.integrations.asaas.errors import AsaasError

        client = gateway.return_value
        client.config.environment = "sandbox"
        client.create_catalog_customer.return_value = "cus_recover"
        client.create_catalog_payment.side_effect = AsaasError("network_error")
        status_url = self.begin("PIX:1:")["Location"]
        purchase = HostedCheckout.objects.get()
        HostedCheckout.objects.filter(pk=purchase.pk).update(created_at=timezone.now() - timezone.timedelta(seconds=20))
        client.find_payments.return_value = PaymentPage((PaymentSnapshot(
            "pay_r", "cus_recover", purchase.amount, "PENDING", "PIX", timezone.localdate(), str(purchase.pk),
        ),), False)
        client.get_catalog_invoice.return_value = InvoiceSnapshot("pay_r", None, "https://sandbox.asaas.com/i/recovered")
        self.assertContains(self.client.get(status_url), "https://sandbox.asaas.com/i/recovered")
        client.create_catalog_payment.assert_called_once()
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, HostedCheckout.Status.PENDING)
        self.assertEqual(purchase.payment_id, "pay_r")
