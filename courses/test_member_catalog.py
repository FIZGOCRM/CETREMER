from cryptography.fernet import Fernet
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.crypto import encrypt
from sales.gateway_models import AsaasConnection
from sales.models import Offer
from users.models import SiteSettings, User

from .models import Course, Enrollment, HomeFeature


@override_settings(
    ASAAS_ENVIRONMENT="sandbox",
    ASAAS_API_ENABLED=True,
    ASAAS_WEBHOOK_ENABLED=True,
    ASAAS_CHECKOUT_MODE="public",
    ASAAS_CHECKOUT_METHODS=("PIX", "CREDIT_CARD"),
    ASAAS_CHECKOUT_ORIGIN="https://catalog.example.test",
)
class MemberCatalogTests(TestCase):
    def setUp(self):
        self.enterContext(self.settings(FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode()))
        now = timezone.now()
        AsaasConnection.objects.create(
            environment="sandbox", wallet_id="catalog-wallet", display_name="Catálogo QA",
            approval_status="APPROVED", api_key_encrypted=encrypt("sandbox-catalog-test"), verified_at=now,
            webhook_id="catalog-webhook", webhook_token_encrypted=encrypt("offline-webhook-token-for-catalog-tests"),
            webhook_configured_at=now, webhook_verified_at=now,
        )
        self.creator = User.objects.create_user(username="catalog-creator", role=User.Role.CREATOR)
        self.student = User.objects.create_user(username="catalog-student")
        self.owned = self.make_course("Curso matriculado", "catalog-owned")
        self.main = self.make_course("Curso principal", "catalog-main")
        self.extra = self.make_course("Curso extra", "catalog-extra")
        self.hidden = self.make_course("Curso rascunho", "catalog-draft", published=False)
        self.unavailable = self.make_course("Curso sem oferta", "catalog-contact")
        for course in (self.owned, self.main, self.extra, self.hidden):
            Offer.objects.create(course=course, code="avulsa", name="Curso avulso", kind=Offer.Kind.ONE_OFF,
                                 amount="129.90", access_days=60, is_active=True)
        Enrollment.objects.create(course=self.owned, student=self.student.student_profile)
        HomeFeature.objects.create(course=self.owned, offer=self.extra)
        site = SiteSettings.load()
        site.whatsapp = "+55 (67) 99999-0000"
        site.save(update_fields=["whatsapp"])
        self.client.force_login(self.student)

    def make_course(self, title, slug, *, published=True):
        return Course.objects.create(title=title, slug=slug, is_published=published, creator=self.creator.creator_profile)

    def test_catalog_redirect_preserves_enrollments_and_keeps_other_offers_out_of_courses(self):
        response = self.client.get(reverse("course_catalog"), follow=True)
        self.assertEqual(response.redirect_chain, [(reverse("my_courses"), 302)])
        self.assertContains(response, self.owned.title)
        for other in (self.main, self.extra, self.hidden, self.unavailable):
            self.assertNotContains(response, other.title)
            self.assertNotContains(response, reverse("checkout", args=[other.slug]))
        # Public purchase links remain usable outside the member's course library.
        for course in (self.main, self.extra):
            self.assertContains(self.client.get(reverse("checkout", args=[course.slug])), course.title)

    def test_courses_available_from_active_home_account_and_home_without_enrollment(self):
        courses = reverse("my_courses")
        for name in ("dashboard", "settings"):
            self.assertContains(self.client.get(reverse(name)), f'href="{courses}"')
        Enrollment.objects.filter(student=self.student.student_profile).delete()
        response = self.client.get(reverse("dashboard"), follow=True)
        self.assertEqual(response.redirect_chain, [(courses, 302)])
        self.assertContains(response, "Você ainda não tem cursos")
        self.assertNotContains(response, self.main.title)

    def test_catalog_requires_student_login_and_off_mode_keeps_my_courses(self):
        catalog = reverse("course_catalog")
        with self.settings(ASAAS_CHECKOUT_MODE="off"):
            self.assertRedirects(self.client.get(catalog), reverse("my_courses"))
        self.client.logout()
        self.assertRedirects(self.client.get(catalog), f'{reverse("login")}?next={catalog}')
        self.client.force_login(self.creator)
        self.assertRedirects(self.client.get(catalog), reverse("painel:dashboard"), fetch_redirect_response=False)
