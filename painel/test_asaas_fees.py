from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings

from sales.integrations.asaas.client import AsaasClient
from users.models import User


PAYMENTS_PAGE = "/painel/configuracoes/?aba=pagamentos"


@override_settings(ASAAS_ENVIRONMENT="sandbox", ASAAS_API_ENABLED=False, ASAAS_CHECKOUT_MODE="off")
class AsaasSalesFeesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(username="tarifas-admin", role=User.Role.ADMIN)
        cls.creator = User.objects.create_user(username="tarifas-produtor", role=User.Role.CREATOR)

    def setUp(self):
        self.client.force_login(self.admin)
        self.values = {
            "action": "save_sales_fees",
            "pix_fee": "2.15",
            "boleto_fee": "1.65",
            "card_fixed_fee": "0.49",
            "card_rate_single": "2.99",
            "card_rate_two_to_six": "3.49",
            "card_rate_seven_to_twelve": "3.99",
            "pix_discount": "45.00",
            "boleto_discount": "50.00",
        }

    def test_defaults_show_standard_provisional_fees(self):
        response = self.client.get(PAYMENTS_PAGE)
        self.assertContains(response, "Tarifas de venda")
        form = response.context["fees_form"]
        self.assertEqual(form["pix_fee"].value(), Decimal("1.59"))
        self.assertEqual(form["boleto_fee"].value(), Decimal("1.59"))
        self.assertEqual(form["card_fixed_fee"].value(), Decimal("0.49"))
        self.assertEqual(form["card_rate_single"].value(), Decimal("2.99"))
        self.assertEqual(form["card_rate_two_to_six"].value(), Decimal("3.49"))
        self.assertEqual(form["card_rate_seven_to_twelve"].value(), Decimal("3.99"))
        self.assertEqual(form["pix_discount"].value(), Decimal("50.00"))
        self.assertEqual(form["boleto_discount"].value(), Decimal("50.00"))

    def test_admin_edits_fees_without_calling_asaas_and_by_environment(self):
        with patch.object(AsaasClient, "_request") as provider:
            response = self.client.post(PAYMENTS_PAGE, self.values, follow=True)
        provider.assert_not_called()
        self.assertContains(response, "Tarifas de venda salvas.")
        form = response.context["fees_form"]
        self.assertEqual(form["pix_fee"].value(), Decimal("2.15"))
        self.assertEqual(form["boleto_fee"].value(), Decimal("1.65"))
        self.assertEqual(form["pix_discount"].value(), Decimal("45.00"))
        self.assertEqual(form["boleto_discount"].value(), Decimal("50.00"))
        with override_settings(ASAAS_ENVIRONMENT="production"):
            other = self.client.get(PAYMENTS_PAGE).context["fees_form"]
        self.assertEqual(other["pix_fee"].value(), Decimal("1.59"))
        self.assertEqual(other["boleto_fee"].value(), Decimal("1.59"))
        self.assertEqual(other["pix_discount"].value(), Decimal("50.00"))
        self.assertEqual(other["boleto_discount"].value(), Decimal("50.00"))

    def test_invalid_fee_does_not_save_a_partial_update(self):
        response = self.client.post(PAYMENTS_PAGE, {**self.values, "pix_fee": "-0.01", "boleto_discount": "-0.01"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("pix_fee", response.context["fees_form"].errors)
        self.assertIn("boleto_discount", response.context["fees_form"].errors)
        form = self.client.get(PAYMENTS_PAGE).context["fees_form"]
        self.assertEqual(form["boleto_fee"].value(), Decimal("1.59"))

    def test_only_admin_can_save_fees(self):
        self.client.force_login(self.creator)
        self.assertEqual(self.client.post(PAYMENTS_PAGE, self.values).status_code, 403)
