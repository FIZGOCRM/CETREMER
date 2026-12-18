import json
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core import signing
from django.core.cache import cache
from django.core.management import call_command
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sales.models import HostedCheckout, InPersonClass


@override_settings(
    SALES_FUNNEL_ENABLED=True,
    SALES_FUNNEL_LANDING_ORIGINS=("https://cetremer.com.br",),
)
class SalesFunnelTests(TestCase):
    landing = "https://cetremer.com.br"
    checkout = "http://testserver"

    def setUp(self):
        cache.clear()
        self.path = reverse("sales_funnel_event")
        start = timezone.localdate() + timedelta(days=10)
        self.turma = InPersonClass.objects.create(
            program="acls", starts_on=start, ends_on=start, location="Três Lagoas",
            is_active=True, amount="2200.00",
        )

    def send(self, *, origin=None, **payload):
        return self.client.post(
            self.path, json.dumps(payload), content_type="application/json", headers={"Origin": origin or self.landing},
        )

    def start(self):
        response = self.send(
            action="start", source="instagram", medium="social", campaign="turmas_marco",
            content="clique", referrer="https://l.instagram.com/caminho?a=1",
        )
        self.assertEqual(response.status_code, 201)
        return response.json()["token"]

    def test_consent_handoff_and_repeated_events_count_one_stage(self):
        from sales.funnel import TOKEN_SALT
        from sales.models import SalesFunnelEvent, SalesJourney

        token = self.start()
        journey = SalesJourney.objects.get()
        self.assertEqual(journey.origin, "landing")
        self.assertEqual(journey.source, "instagram")
        self.assertEqual(journey.referrer, "l.instagram.com")
        self.assertEqual(str(journey.pk), signing.loads(token, salt=TOKEN_SALT))
        self.assertEqual(
            self.send(action="event", token=token, stage="enroll_click", program="acls", detail="turmas").status_code, 204,
        )
        for _ in range(2):
            response = self.send(
                origin=self.checkout, action="event", token=token, stage="checkout_view", program="acls",
                class_number=self.turma.pk,
            )
            self.assertEqual(response.status_code, 204)
        self.assertEqual(
            list(SalesFunnelEvent.objects.order_by("pk").values_list("stage", flat=True)),
            ["lp_view", "enroll_click", "checkout_view"],
        )

    @override_settings(ASAAS_ENVIRONMENT="production")
    def test_mentorship_journey_and_payment_outcomes(self):
        from decimal import Decimal
        from uuid import uuid4
        from courses.models import Course
        from users.models import User
        from painel.mentorship_reporting import mentorship_metrics
        from sales.funnel import attribute_order
        from sales.models import AsaasConnection, MentorshipInstallment

        token = self.send(action="start", program="psgt", campaign="plantao").json()["token"]
        for stage in ("video_play", "offer_view", "offer_view", "enroll_click", "checkout_view"):
            response = self.send(origin=self.checkout if stage == "checkout_view" else self.landing,
                                 action="event", token=token, program="psgt", stage=stage,
                                 detail="vsl" if stage == "enroll_click" else "")
            self.assertEqual(response.status_code, 204)
        creator = User.objects.create_user(username="teacher", role=User.Role.CREATOR)
        course = Course.objects.create(creator=creator.creator_profile, title="Plantão", slug="plantao-sem-gpt")
        checkout = HostedCheckout.objects.create(course=course, browser_id=uuid4(), environment="production",
            connection=AsaasConnection.objects.create(environment="production", verified_at=timezone.now()), billing_types=["BOLETO"],
            amount=7200, installment_count=12, mentorship_term_months=12, confirmed_at=timezone.now())
        attribute_order(checkout.pk, "psgt", token)
        MentorshipInstallment.objects.create(checkout=checkout, number=1, amount=600, gateway_id="one",
            due_on=timezone.localdate(), confirmed_at=timezone.now(), status="RECEIVED")
        result = mentorship_metrics(1)
        self.assertEqual(len(result["paths"]), 1)
        for stage, detail in (("checkout_exit", ""), ("payment_selected", "PIX"), ("payment_selected", "BOLETO")):
            self.assertEqual(self.send(origin=self.checkout, action="event", token=token, program="psgt",
                                       stage=stage, detail=detail).status_code, 204)
        revisit = mentorship_metrics(1)
        self.assertEqual(revisit["exits"], 1)
        self.assertEqual(revisit["methods"][0], ("Pix", 1, 0, 0, 0))
        self.assertEqual(revisit["methods"][1], ("Boleto", 1, 1, 1, 0))
        self.assertEqual(result["methods"][1], ("Boleto", 0, 1, 1, 0))
        self.assertEqual((result["without_order"], result["conversion"]), (0, 100))
        self.assertEqual([value for _, value, _ in result["steps"]], [1, 1, 1, 1, 1, 0, 0, 1])
        self.assertIn(("Pagos", 1), result["outcomes"])
        self.assertIn(("Pagos", 0), mentorship_metrics(1, "acls")["outcomes"])

    def test_acls_and_pals_keep_separate_activity_and_payments(self):
        from uuid import uuid4
        from painel.mentorship_reporting import mentorship_metrics
        from sales.models import AsaasConnection, SalesJourney

        token = self.start()
        for program, detail in (("acls", "curso"), ("pals", "final")):
            self.assertEqual(self.send(action="event", token=token, program=program, stage="enroll_click",
                                       detail=detail).status_code, 204)
            self.assertEqual(self.send(origin=self.checkout, action="event", token=token, program=program,
                                       stage="checkout_view").status_code, 204)
        pals_class = InPersonClass.objects.create(program="pals", starts_on=self.turma.starts_on,
            ends_on=self.turma.ends_on, location="Teste", amount=600)
        connection = AsaasConnection.objects.create(environment="sandbox", verified_at=timezone.now())
        for turma, method, paid in ((self.turma, "PIX", True), (pals_class, "BOLETO", False)):
            HostedCheckout.objects.create(environment="sandbox", is_catalog=True, browser_id=uuid4(),
                connection=connection, in_person_class=turma, amount=600, billing_types=[method],
                confirmed_at=timezone.now() if paid else None, status="PAID" if paid else "PENDING",
                funnel_journey=SalesJourney.objects.get())
        acls, pals = (mentorship_metrics(1, program) for program in ("acls", "pals"))
        self.assertEqual((acls["conversion"], pals["conversion"]), (100, 0))
        self.assertEqual(dict(acls["buttons"])["Final da página"], 0)
        self.assertEqual(dict(pals["buttons"])["Card do curso"], 0)
        self.assertEqual((dict(acls["outcomes"])["Pagos"], dict(pals["outcomes"])["Pagos"]), (1, 0))
        self.assertEqual((acls["methods"][0][2], pals["methods"][0][2]), (1, 0))
        self.assertEqual(pals["methods"][1][2], 1)
        self.assertNotIn("Primeiro pagamento confirmado", [label for _, label in pals["paths"][0]["timeline"]])

    def test_rejects_unapproved_origin_and_client_payment_events(self):
        from sales.models import SalesFunnelEvent, SalesJourney

        preflight = self.client.options(self.path, headers={
            "Origin": self.landing, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        })
        self.assertEqual(preflight.status_code, 204)
        self.assertEqual(preflight["Access-Control-Allow-Origin"], self.landing)
        self.assertNotIn("Access-Control-Allow-Credentials", preflight)
        invalid = self.send(origin="https://example.invalid", action="start")
        self.assertEqual(invalid.status_code, 403)
        self.assertNotIn("Access-Control-Allow-Origin", invalid)
        self.assertFalse(SalesJourney.objects.exists())
        token = self.start()
        fake_sale = self.send(origin=self.checkout, action="event", token=token, stage="purchase", program="acls")
        self.assertEqual(fake_sale.status_code, 400)
        wrong_class = self.send(
            origin=self.checkout, action="event", token=token, stage="class_selected",
            program="pals", class_number=self.turma.pk,
        )
        self.assertEqual(wrong_class.status_code, 400)
        self.assertEqual(SalesFunnelEvent.objects.count(), 1)

    def test_drops_personal_parameters_and_rejects_revoked_and_expired_tokens(self):
        from sales.funnel import TOKEN_MAX_AGE
        from sales.models import SalesFunnelEvent, SalesJourney

        response = self.send(action="start", source="teste@example.test", campaign="cpf-111.444.777-35", email="teste@example.test")
        self.assertEqual(response.status_code, 201)
        journey = SalesJourney.objects.get()
        self.assertEqual((journey.source, journey.campaign), ("", ""))
        token = response.json()["token"]
        with patch("django.core.signing.time.time", return_value=timezone.now().timestamp() + TOKEN_MAX_AGE + 5):
            expired = self.send(origin=self.checkout, action="event", token=token, stage="checkout_view", program="acls")
        self.assertEqual(expired.status_code, 404)
        self.assertEqual(self.send(action="revoke", token=token).status_code, 204)
        self.assertFalse(SalesJourney.objects.exists())
        self.assertFalse(SalesFunnelEvent.objects.exists())
        self.assertEqual(
            self.send(origin=self.checkout, action="event", token=token, stage="checkout_view", program="acls").status_code, 404,
        )

    @override_settings(SALES_FUNNEL_ENABLED=False)
    def test_disabled_collector_has_no_public_endpoint(self):
        self.assertEqual(self.send(action="start").status_code, 404)

    def test_expired_journey_is_purged_without_erasing_order(self):
        from sales.models import AsaasConnection, SalesJourney

        token = self.start()
        journey = SalesJourney.objects.get()
        SalesJourney.objects.filter(pk=journey.pk).update(started_at=timezone.now() - timedelta(days=95))
        connection = AsaasConnection.objects.create(environment="sandbox", verified_at=timezone.now())
        purchase = HostedCheckout.objects.create(
            environment="sandbox", connection=connection, in_person_class=self.turma, amount="2150.00",
            email="cliente@example.test", billing_types=["PIX"], is_catalog=True, funnel_journey=journey,
            browser_id=journey.pk,
        )
        call_command("purge_sales_funnel", stdout=StringIO())
        purchase.refresh_from_db()
        self.assertIsNone(purchase.funnel_journey)
        self.assertFalse(SalesJourney.objects.exists())
        self.assertEqual(self.send(action="revoke", token=token).status_code, 204)

    def test_attribution_database_error_does_not_change_purchase(self):
        from sales.funnel import attribute_order

        with self.assertLogs("sales.funnel", level="WARNING"), patch("sales.funnel._journey_id", side_effect=OperationalError):
            attribute_order(123, "acls", "signed-token")
        self.assertFalse(HostedCheckout.objects.exists())
