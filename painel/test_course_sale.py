from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from courses.models import Course
from sales.hosted_checkout import checkout_offer
from sales.integrations.asaas.client import AsaasClient
from sales.models import AsaasSalesFees, Offer
from users.models import User


@override_settings(ASAAS_CHECKOUT_MODE="off", ASAAS_ENVIRONMENT="production")
class CourseSalePanelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(username="catalog-admin", role=User.Role.ADMIN)
        cls.creator = User.objects.create_user(username="catalog-creator", role=User.Role.CREATOR)
        cls.course = Course.objects.create(
            title="Curso teste de catálogo", creator=cls.creator.creator_profile, is_published=True,
        )

    def setUp(self):
        self.client.force_login(self.admin)
        self.path = f"/painel/cursos/{self.course.pk}/venda/"
        self.values = {"amount": "600.00", "access_days": "90", "is_active": "on"}

    def test_admin_organizes_sale_from_manually_created_course(self):
        created = self.client.post(reverse("painel:course_new"), {"title": "Curso manual"}, follow=True)
        course = Course.objects.get(title="Curso manual")
        url = f"/painel/cursos/{course.pk}/venda/"
        self.assertContains(created, url)
        self.assertContains(self.client.get(url), "Venda avulsa")
        self.assertFalse(course.offers.exists())

        with patch.object(AsaasClient, "_request") as provider:
            saved = self.client.post(url, self.values, follow=True)
        provider.assert_not_called()
        self.assertContains(saved, "Venda avulsa salva.")
        offer = checkout_offer(course)
        self.assertEqual(offer.amount, Decimal("600.00"))
        self.assertEqual(offer.access_days, 90)
        course.refresh_from_db()
        self.assertEqual(course.price, Decimal("600.00"))
        self.assertFalse(course.is_published)
        self.assertFalse(course.enrollments.exists())

    def test_edits_and_pauses_existing_offer_without_duplicating_or_affecting_monthly(self):
        existing = Offer.objects.create(
            course=self.course, code="avulsa-anterior", name="Oferta avulsa",
            kind=Offer.Kind.ONE_OFF, amount="650.00", access_days=30, is_active=True,
        )
        monthly = Offer.objects.create(
            course=self.course, code="mensal", name="Mensalidade",
            kind=Offer.Kind.MONTHLY, amount="120.00", term_type=Offer.TermType.CONTINUOUS,
            is_active=True,
        )
        self.assertRedirects(self.client.post(self.path, self.values), self.path)
        self.assertEqual(checkout_offer(self.course).pk, existing.pk)
        self.assertEqual(self.course.offers.count(), 2)

        response = self.client.post(self.path, {"amount": "700.00", "access_days": "120"})
        self.assertRedirects(response, self.path)
        self.assertIsNone(checkout_offer(self.course))
        existing.refresh_from_db()
        monthly.refresh_from_db()
        self.assertEqual(existing.amount, Decimal("700.00"))
        self.assertEqual(existing.access_days, 120)
        self.assertTrue(monthly.is_active)
        self.assertEqual(monthly.amount, Decimal("120.00"))

    def test_defaults_apply_confirmed_pix_and_boleto_totals(self):
        self.client.post(self.path, self.values)
        response = self.client.get(self.path)
        self.assertContains(response, "R$ 551,99", count=2)

    def test_displays_saved_fees_and_discount_by_method(self):
        AsaasSalesFees.objects.create(environment="production", pix_fee="2.15", boleto_fee="1.65")
        self.client.post(self.path, self.values)
        response = self.client.get(self.path)
        self.assertContains(response, "R$ 552,15")
        self.assertContains(response, "R$ 551,65")
        self.assertContains(response, "R$ 619,00")
        self.assertContains(response, "R$ 622,21")
        self.assertContains(response, "R$ 625,45")
        self.assertContains(response, "12x")

    def test_rejects_invalid_terms_and_users_without_permission(self):
        response = self.client.post(self.path, {"amount": "0", "access_days": "0", "is_active": "on"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.course.offers.exists())
        self.client.force_login(self.creator)
        self.assertEqual(self.client.get(self.path).status_code, 403)
        self.assertEqual(self.client.post(self.path, self.values).status_code, 403)

    def test_pilot_course_keeps_its_authorized_offer(self):
        offer = Offer.objects.create(
            course=self.course, code="pilot", name="Piloto",
            kind=Offer.Kind.ONE_OFF, amount="1.00", access_days=30, is_active=True,
        )
        with self.settings(ASAAS_CHECKOUT_MODE="pilot", ASAAS_PILOT_COURSE=self.course.slug):
            self.assertContains(self.client.get(self.path), "Curso reservado para o piloto")
            self.assertEqual(self.client.post(self.path, self.values).status_code, 409)
        offer.refresh_from_db()
        self.assertEqual(offer.amount, Decimal("1.00"))

    def test_duplicate_active_offers_are_never_rewritten(self):
        for code in ("origem-1", "origem-2"):
            Offer.objects.create(
                course=self.course, code=code, name=code,
                kind=Offer.Kind.ONE_OFF, amount="500.00", access_days=90, is_active=True,
            )
        self.assertEqual(self.client.post(self.path, self.values).status_code, 409)
        self.assertEqual(self.course.offers.filter(amount="500.00", is_active=True).count(), 2)
