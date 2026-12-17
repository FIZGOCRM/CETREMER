from django.test import TestCase
from django.urls import reverse

from users.models import EmailLog, User


class CommercialHomeTests(TestCase):
    def test_home_opens_commercial_dashboard_without_showing_old_email_backlog(self):
        admin = User.objects.create_user(username="painel-vendas", role=User.Role.ADMIN)
        student = User.objects.create_user(username="destinatario", email="aluno@example.test")
        EmailLog.objects.create(
            user=student, kind="general_notice", reference="qa-old-notice", subject="Aviso histórico acumulado",
        )
        EmailLog.objects.create(
            user=student, kind="first_access", reference="qa-sent", status="sent", subject="Histórico entregue",
        )
        self.client.force_login(admin)

        home = self.client.get(reverse("painel:dashboard"))
        self.assertContains(home, "Pagamentos recentes")
        self.assertContains(home, "Ver financeiro")
        self.assertContains(home, reverse("painel:commercial_dashboard"))
        self.assertNotContains(home, "Valor bruto confirmado")
        rendered = home.content.decode()
        self.assertLess(rendered.index('aria-label="Indicadores"'), rendered.index("Pagamentos recentes"))
        self.assertIn("no-store", home["Cache-Control"])
        self.assertNotContains(home, "aguarda envio")
        self.assertNotContains(self.client.get(reverse("painel:expirations")), "aguardando envio")
        delivery = self.client.get(reverse("painel:settings"), {"aba": "avisos"})
        self.assertNotContains(delivery, "Aviso histórico acumulado")
        self.assertContains(delivery, "Histórico entregue")
