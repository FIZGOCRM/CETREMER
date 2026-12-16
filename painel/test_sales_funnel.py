from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.test import TestCase, override_settings
from django.utils import timezone

from sales.models import AsaasConnection, HostedCheckout, InPersonClass
from users.models import User


@override_settings(ASAAS_ENVIRONMENT="production")
class SalesFunnelReportTests(TestCase):
    funnel_url = "/painel/relatorios/funil-de-vendas/"
    orders_url = "/painel/relatorios/funil-de-vendas/pedidos/"

    @classmethod
    def setUpTestData(cls):
        cls.producer = User.objects.create_user(username="funnel-producer", role="CREATOR")
        cls.student = User.objects.create_user(username="funnel-student", role="STUDENT")
        cls.connection = AsaasConnection.objects.create(environment="production", verified_at=timezone.now())
        cls.sandbox = AsaasConnection.objects.create(environment="sandbox", verified_at=timezone.now())
        date = timezone.localdate() + timedelta(days=30)
        cls.acls = InPersonClass.objects.create(
            program="acls", starts_on=date, ends_on=date, location="São Paulo", amount=500,
        )
        cls.pals = InPersonClass.objects.create(
            program="pals", starts_on=date, ends_on=date, location="São Paulo", amount=500,
        )
        cls.pilot = InPersonClass.objects.create(
            program="demo", starts_on=date, ends_on=date, location="São Paulo", amount=500,
        )

    def order(self, email, status, *, course=None, journey=None, environment="production"):
        connection = self.connection if environment == "production" else self.sandbox
        return HostedCheckout.objects.create(
            environment=environment,
            connection=connection,
            browser_id=uuid4(),
            in_person_class=course or self.acls,
            funnel_journey=journey,
            name="Comprador da turma",
            email=email,
            amount=Decimal("500.00"),
            installment_count=12,
            billing_types=["CREDIT_CARD"],
            is_catalog=True,
            status=status,
        )

    def test_contacts_stay_in_private_producer_report(self):
        self.assertEqual(self.client.get(self.orders_url).status_code, 302)
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(self.funnel_url).status_code, 403)
        self.assertEqual(self.client.get(self.orders_url).status_code, 403)
        self.client.force_login(self.producer)
        self.order("private-order@example.com", HostedCheckout.Status.PENDING)

        self.assertNotContains(self.client.get(self.funnel_url), "private-order@example.com")
        orders = self.client.get(self.orders_url)
        self.assertContains(orders, "private-order@example.com")
        self.assertIn("no-store", orders.headers["Cache-Control"])

    def test_counts_one_paid_order_and_deduplicates_journey_stages(self):
        from sales.models import SalesFunnelEvent, SalesJourney

        journey = SalesJourney.objects.create(origin="landing", source="instagram", campaign="marco")
        for stage, program, detail, class_number in (
            ("lp_view", "", "", 0),
            ("enroll_click", "acls", "curso", 0),
            ("enroll_click", "acls", "final", 0),
            ("checkout_view", "acls", "", 0),
            ("checkout_view", "acls", "", self.acls.pk),
        ):
            SalesFunnelEvent.objects.create(
                journey=journey, stage=stage, program=program, detail=detail, class_number=class_number,
            )
        self.order("attributed@example.com", HostedCheckout.Status.PAID, journey=journey)
        self.order("historical@example.com", HostedCheckout.Status.PAID)
        pending_journey = SalesJourney.objects.create(origin="checkout")
        SalesFunnelEvent.objects.create(journey=pending_journey, stage="checkout_view", program="acls")
        self.order("pending@example.com", HostedCheckout.Status.PENDING, journey=pending_journey)
        self.order("refunded@example.com", HostedCheckout.Status.REFUNDED)
        self.order("sandbox@example.com", HostedCheckout.Status.PAID, environment="sandbox")
        self.order("pilot@example.com", HostedCheckout.Status.PAID, course=self.pilot)
        self.client.force_login(self.producer)

        report = self.client.get(self.funnel_url).context["funnel"]
        self.assertEqual(report["stages"]["enroll_click"], 1)
        self.assertEqual(report["stages"]["checkout_view"], 2)
        self.assertEqual(report["tracked_sales"], 1)
        self.assertEqual(report["conversion"], 50)
        self.assertEqual(report["checkouts_without_sale"], 1)
        self.assertEqual(report["orders"]["count"], 4)
        self.assertEqual(report["orders"]["paid"], 2)
        self.assertEqual(report["orders"]["pending"], 1)
        self.assertEqual(report["orders"]["paid_amount"], Decimal("1000.00"))
        self.assertEqual(report["orders"]["refunded_amount"], Decimal("500.00"))
        self.assertEqual(report["campaigns"][0]["source"], "instagram")
        self.assertEqual([row["count"] for row in report["click_positions"]], [1, 1])
        self.assertEqual(report["payment_methods"][0]["paid"], 2)

    def test_filters_orders_by_course_class_campaign_and_window(self):
        from sales.models import SalesJourney

        journey = SalesJourney.objects.create(origin="landing", source="Instagram", campaign="marco")
        self.order("matching@example.com", HostedCheckout.Status.PAID, journey=journey)
        self.order("wrong-course@example.com", HostedCheckout.Status.PAID, course=self.pals, journey=journey)
        self.order("unattributed@example.com", HostedCheckout.Status.PAID)
        stale = self.order("old@example.com", HostedCheckout.Status.PAID, journey=journey)
        HostedCheckout.objects.filter(pk=stale.pk).update(created_at=timezone.now() - timedelta(days=40))
        self.client.force_login(self.producer)

        response = self.client.get(self.orders_url, {
            "periodo": 7, "curso": "acls", "turma": self.acls.pk,
            "origem": "instagram", "campanha": "marco", "situacao": "PAID",
        })
        self.assertEqual([row["order"].email for row in response.context["order_rows"]], ["matching@example.com"])
        self.assertContains(response, "matching@example.com")

    def test_empty_funnel_does_not_invent_a_conversion_rate(self):
        self.client.force_login(self.producer)
        response = self.client.get(self.funnel_url)
        self.assertContains(response, "Nenhuma jornada medida")
        self.assertIsNone(response.context["funnel"]["conversion"])
        self.assertContains(self.client.get(self.orders_url), "Nenhum pedido encontrado")

    def test_order_pagination_keeps_the_selected_payment_status_filter(self):
        for index in range(26):
            self.order(f"paid-{index}@example.com", HostedCheckout.Status.PAID)
        self.order("excluded@example.com", HostedCheckout.Status.PENDING)
        self.client.force_login(self.producer)

        page = self.client.get(self.orders_url, {"periodo": 30, "situacao": "PAID"})
        self.assertContains(page, "?periodo=30&amp;situacao=PAID&amp;pagina=2")
        last_page = self.client.get(self.orders_url, {"periodo": 30, "situacao": "PAID", "pagina": 2})
        self.assertEqual(last_page.context["orders"].paginator.count, 26)
        self.assertEqual(len(last_page.context["order_rows"]), 1)
        self.assertNotContains(last_page, "excluded@example.com")
