from unittest.mock import patch

from cryptography.fernet import Fernet
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from courses.models import Course
from sales.integrations.asaas.client import AsaasClient
from sales.integrations.asaas.errors import AsaasError
from users.models import User


TEST_ONLY_KEY = "$aact_prod_test-only-painel"
PAYMENTS_PAGE = "/painel/configuracoes/?aba=pagamentos"


@override_settings(ASAAS_API_ENABLED=True, ASAAS_ENVIRONMENT="production", FIELD_ENCRYPTION_KEY=Fernet.generate_key().decode())
class AsaasPanelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(username="painel-asaas-admin", role=User.Role.ADMIN)
        cls.creator = User.objects.create_user(username="painel-asaas-creator", role=User.Role.CREATOR)
        cls.student = User.objects.create_user(username="painel-asaas-aluno", role=User.Role.STUDENT)
        cls.course = Course.objects.create(
            title="Curso de teste", slug="curso-asaas-qa", creator=cls.creator.creator_profile, is_published=True,
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_get_renders_the_payments_tab_for_admin_and_masks_credentials(self):
        response = self.client.get(PAYMENTS_PAGE)
        self.assertContains(response, "Definir chave")
        self.assertContains(response, "Testar conexão")
        self.assertContains(response, "Produção")
        self.assertContains(response, "Não conectada")
        self.assertContains(response, 'type="password"')
        self.assertNotContains(response, "Usar ambiente de testes")

    def test_other_roles_cannot_render_or_change_the_tab(self):
        for user in (self.creator, self.student):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                self.assertEqual(self.client.get(PAYMENTS_PAGE).status_code, 403)
                self.assertEqual(
                    self.client.post(PAYMENTS_PAGE, {"action": "connect", "asaas_api_key": TEST_ONLY_KEY}).status_code,
                    403,
                )
        self.client.force_login(self.creator)
        ordinary = self.client.get("/painel/configuracoes/")
        self.assertEqual(ordinary.status_code, 200)
        self.assertNotContains(ordinary, "aba=pagamentos")

    def test_rejects_post_without_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        response = client.post(PAYMENTS_PAGE, {"action": "connect", "asaas_api_key": TEST_ONLY_KEY})
        self.assertEqual(response.status_code, 403)

    def test_connect_and_test_leave_checkout_disabled(self):
        def account(path):
            return {
                "/wallets/": {"data": [{"id": "wallet-painel"}], "hasMore": False},
                "/myAccount/status/": {"general": "APPROVED"},
                "/myAccount/commercialInfo/": {"companyName": "CETREMER Teste"},
            }[path]

        with patch.object(AsaasClient, "_get", side_effect=account) as provider:
            response = self.client.post(
                PAYMENTS_PAGE, {"action": "connect", "asaas_api_key": TEST_ONLY_KEY, "environment": "sandbox"},
                follow=True,
            )
            self.assertContains(response, "Conta aprovada")
            self.assertContains(response, "CETREMER Teste")
            self.assertNotContains(response, TEST_ONLY_KEY)
            self.assertEqual(provider.call_count, 3)
            blank = self.client.post(PAYMENTS_PAGE, {"action": "connect", "asaas_api_key": ""}, follow=True)
            self.assertContains(blank, "CETREMER Teste")
            self.assertEqual(provider.call_count, 3)
            verified = self.client.post(PAYMENTS_PAGE, {"action": "test_connection"}, follow=True)
            self.assertContains(verified, "Conexão com o Asaas confirmada")
            self.assertEqual(provider.call_count, 6)

        checkout = Client().post(reverse("process_checkout", kwargs={"course_slug": self.course.slug}))
        self.assertEqual(checkout.status_code, 503)
        self.assertEqual(checkout.json()["code"], "checkout_unavailable")

    def test_provider_error_does_not_echo_key_or_provider_payload(self):
        with patch.object(AsaasClient, "get_account_verification", side_effect=AsaasError("authentication_failed")):
            response = self.client.post(PAYMENTS_PAGE, {"action": "connect", "asaas_api_key": TEST_ONLY_KEY}, follow=True)
        self.assertContains(response, "Asaas recusou a chave", status_code=400)
        self.assertNotContains(response, TEST_ONLY_KEY, status_code=400)

    def test_order_filters_keep_their_template_context(self):
        response = self.client.get(reverse('painel:orders'), {'status': 'PENDING'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['status'], 'PENDING')
