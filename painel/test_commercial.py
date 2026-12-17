from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from courses.models import Course, Enrollment
from sales.models import AsaasConnection, HostedCheckout, HostedCheckoutItem, InPersonClass, Order
from users.models import User


@override_settings(ASAAS_ENVIRONMENT="production")
class CommercialDashboardTests(TestCase):
    url = "/painel/vendas/"

    @classmethod
    def setUpTestData(cls):
        cls.producer = User.objects.create_user(username="commercial-producer", role=User.Role.CREATOR)
        cls.student = User.objects.create_user(
            username="commercial-student", email="aluno-comercial@example.test", role=User.Role.STUDENT,
        )
        cls.connection = AsaasConnection.objects.create(environment="production", verified_at=timezone.now())
        cls.sandbox = AsaasConnection.objects.create(environment="sandbox", verified_at=timezone.now())
        cls.course = Course.objects.create(
            title="Curso emergencial", slug="curso-emergencial", creator=cls.producer.creator_profile,
        )
        cls.addon = Course.objects.create(
            title="Módulo adicional", slug="modulo-adicional", creator=cls.producer.creator_profile,
        )
        date = timezone.localdate() + timedelta(days=30)
        cls.acls = InPersonClass.objects.create(
            program=InPersonClass.Program.ACLS, starts_on=date, ends_on=date, location="Cuiabá", amount=600,
        )
        cls.pals = InPersonClass.objects.create(
            program=InPersonClass.Program.PALS, starts_on=date, ends_on=date, location="Cuiabá", amount=700,
        )
        cls.pilot = InPersonClass.objects.create(
            program=InPersonClass.Program.PILOT, starts_on=date, ends_on=date, location="Cuiabá", amount=1,
        )

    def order(self, alias, status, *, course=None, turma=None, is_catalog=True,
              production=True, confirmed_at=None, amount=500, parcels=1):
        return HostedCheckout.objects.create(
            environment="production" if production else "sandbox",
            connection=self.connection if production else self.sandbox,
            course=course, in_person_class=turma, is_catalog=is_catalog, browser_id=uuid4(),
            name=f"Comprador {alias}", email=f"{alias}@example.test", status=status, confirmed_at=confirmed_at,
            amount=Decimal(amount), billing_types=["CREDIT_CARD"], installment_count=parcels,
        )

    def test_report_requires_producer_access_and_is_not_cached(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.producer)
        response = self.client.get(self.url)
        self.assertContains(response, '<h1 class="gp-title">Financeiro</h1>', html=True)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_paid_cart_counts_once_and_excludes_pilots_and_sandbox(self):
        now = timezone.now()
        approved = self.order("pals", "PAID", turma=self.pals, confirmed_at=now, amount=700)
        HostedCheckout.objects.filter(pk=approved.pk).update(created_at=now - timedelta(days=40))
        online = self.order("online", "PAID", course=self.course, confirmed_at=now, amount=550, parcels=12)
        for course, amount in ((self.course, 500), (self.addon, 50)):
            detail = Order.objects.create(
                student=self.student.student_profile, course=course, amount=amount,
                status=Order.Status.COMPLETED,
            )
            HostedCheckoutItem.objects.create(
                checkout=online, course=course, name=course.title, access_days=30, amount=amount, order=detail,
            )
        self.order("pendente", "PENDING", turma=self.acls, amount=600)
        self.order("estorno", "REFUNDED", turma=self.acls, confirmed_at=now, amount=600)
        self.order("sandbox", "PAID", turma=self.pals, confirmed_at=now, production=False)
        self.order("piloto", "PAID", turma=self.pilot, confirmed_at=now)
        self.order("legado", "PAID", course=self.course, confirmed_at=now, is_catalog=False)
        self.client.force_login(self.producer)

        response = self.client.get(self.url, {"periodo": "7"})
        totals = response.context["overview"]
        self.assertEqual(totals["confirmed_amount"], Decimal("1250"))
        self.assertEqual(totals["confirmed_count"], 2)
        self.assertEqual(totals["pending_count"], 1)
        self.assertEqual(totals["refunded_amount"], Decimal("600"))
        self.assertEqual(response.context["history"]["rows"][-1]["amount"], Decimal("1250"))
        self.assertEqual(response.context["history"]["rows"][-1]["sales"], 2)
        self.assertContains(response, "12 parcelas")
        for excluded in ("sandbox@example.test", "piloto@example.test", "legado@example.test"):
            self.assertNotContains(response, excluded)

    def test_only_known_confirmation_dates_are_used_for_recent_payments(self):
        unknown = self.order("sem-data", "PAID", turma=self.acls)
        now = timezone.now()
        confirmed = [
            self.order(f"confirmado-{age}", "PAID", turma=self.pals, confirmed_at=now - timedelta(hours=age))
            for age in range(4)
        ]
        self.client.force_login(self.producer)
        home = self.client.get(reverse("painel:dashboard"))
        self.assertEqual(home.context["recent_buyers"], confirmed[:3])
        self.assertContains(home, confirmed[0].name)
        self.assertNotContains(home, confirmed[3].name)
        response = self.client.get(self.url, {"periodo": "7"})
        self.assertEqual(response.context["overview"]["confirmed_count"], 4)
        self.assertEqual(response.context["overview"]["unknown_confirmation_count"], 1)
        self.assertContains(response, unknown.email)
        self.assertContains(response, "Data indisponível")

    def test_manual_enrollment_appears_without_becoming_revenue(self):
        Enrollment.objects.create(student=self.student.student_profile, course=self.course, source="manual")
        self.order("presencial-confirmado", "PAID", turma=self.pals, confirmed_at=timezone.now())
        self.order("presencial-pendente", "PENDING", turma=self.acls)
        self.client.force_login(self.producer)
        response = self.client.get(self.url, {"aba": "inscricoes"})
        self.assertContains(response, self.student.email)
        self.assertContains(response, "Liberado pelo admin")
        self.assertContains(response, "presencial-confirmado@example.test")
        self.assertNotContains(response, "presencial-pendente@example.test")
        self.assertEqual(response.context["online_enrollments"].paginator.count, 1)
        self.assertEqual(response.context["in_person_registrations"].paginator.count, 1)
        sales = self.client.get(self.url, {"origem": "online"})
        self.assertEqual(sales.context["overview"]["confirmed_amount"], Decimal("0"))
        self.assertNotContains(sales, self.student.email)

    def test_finance_distinguishes_an_overdue_charge_from_open_and_paid_orders(self):
        yesterday = timezone.localdate() - timedelta(days=1)
        overdue = self.order("vencida", "PENDING", turma=self.pals)
        fresh = self.order("em-dia", "PENDING", turma=self.pals)
        paid = self.order("paga", "PAID", turma=self.pals, confirmed_at=timezone.now())
        HostedCheckout.objects.filter(pk__in=[overdue.pk, paid.pk]).update(payment_due_on=yesterday)
        HostedCheckout.objects.filter(pk=fresh.pk).update(payment_due_on=timezone.localdate())
        self.client.force_login(self.producer)

        report = self.client.get(self.url)
        self.assertEqual(report.context["overview"]["pending_count"], 1)
        self.assertEqual(report.context["overview"]["overdue_count"], 1)
        self.assertEqual(report.context["overview"]["confirmed_count"], 1)
        overdue_only = self.client.get(self.url, {"situacao": "OVERDUE"})
        self.assertEqual([row["order"] for row in overdue_only.context["order_rows"]], [overdue])
        self.assertContains(overdue_only, "Vencido")

    def test_sales_filters_by_product_turma_status_and_search(self):
        now = timezone.now()
        self.order("busca-um", "PAID", turma=self.pals, confirmed_at=now)
        self.order("busca-dois", "PAID", turma=self.acls, confirmed_at=now)
        self.order("busca-tres", "PENDING", turma=self.pals)
        self.order("diferente", "PAID", turma=self.pals, confirmed_at=now)
        self.client.force_login(self.producer)
        response = self.client.get(self.url, {
            "origem": "pals", "turma": self.pals.pk, "situacao": "PAID", "busca": "busca",
        })
        self.assertEqual(response.context["orders"].paginator.count, 1)
        self.assertContains(response, "busca-um@example.test")
        self.assertNotContains(response, "busca-dois@example.test")
        self.assertNotContains(response, "busca-tres@example.test")
        self.assertNotContains(response, "diferente@example.test")
