from datetime import timedelta
from uuid import uuid4

from django.core import mail
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from courses.models import Course
from users.models import EmailLog, User
from users.notifications import PURCHASE_CONFIRMATION_KIND
from .models import AsaasConnection, HostedCheckout, OperationsEmail
from .operations_email import enroll_checkout_student, deliver_operations_emails


@override_settings(OPERATIONS_EMAIL_RECIPIENTS=("controle@example.test", "direcao@example.test"),
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class OperationsEmailTests(TestCase):
    def test_commercial_events_have_separate_safe_deliveries(self):
        creator = User.objects.create_user(username="creator", role=User.Role.CREATOR)
        course = Course.objects.create(creator=creator.creator_profile, title="Mentoria", slug="mentoria")
        student = enroll_checkout_student(course=course, email="student@example.test")
        connection = AsaasConnection.objects.create(environment="production", verified_at=timezone.now())
        purchase = HostedCheckout.objects.create(connection=connection, environment="production", course=course,
            email=student.email, name="Aluno", browser_id=uuid4(), billing_types=["PIX"], amount=10, mentorship_term_months=12)
        EmailLog.objects.create(reference=str(purchase.pk), kind=PURCHASE_CONFIRMATION_KIND, user=student, status="sent")
        purchase.status = HostedCheckout.Status.PAID
        for _ in range(2):
            purchase.save(update_fields=["status"])
        self.assertEqual(deliver_operations_emails(), 4)
        self.assertEqual(deliver_operations_emails(), 0)
        for recipient in ("controle@example.test", "direcao@example.test"):
            messages = [m for m in mail.outbox if m.to == [recipient]]
            self.assertEqual([m.subject for m in messages], ["Controle · Compra iniciada · Mentoria", "Controle · Pagamento confirmado · Mentoria"])
            self.assertIn("Matrícula: Ativa", messages[1].body)
            self.assertIn("E-mail de acesso: Enviado", messages[1].body)
            for message in messages:
                self.assertIn(student.email, message.body)
                self.assertFalse(message.cc or message.bcc)
                self.assertNotIn("https://", message.body)
                self.assertNotIn("href=", message.alternatives[0].content)

    def test_rollback_and_independent_retry(self):
        with transaction.atomic():
            User.objects.create_user(username="discard")
            transaction.set_rollback(True)
        self.assertFalse(OperationsEmail.objects.exists())
        User.objects.create_user(username="persist")
        row = OperationsEmail.objects.first()
        row.next_attempt_at = timezone.now() + timedelta(minutes=5)
        row.save(update_fields=["next_attempt_at"])
        self.assertEqual(deliver_operations_emails(), 1)
        row.next_attempt_at = timezone.now()
        row.save(update_fields=["next_attempt_at"])
        self.assertEqual(deliver_operations_emails(), 1)
        self.assertEqual(len({m.to[0] for m in mail.outbox}), 2)
