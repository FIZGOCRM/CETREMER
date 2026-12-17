from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace
from uuid import uuid4

from django.apps import apps
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from sales.models import AsaasConnection, HostedCheckout, InPersonClass
from users.models import EmailLog


class CheckoutConfirmationDatesTests(TestCase):
    def test_backfill_uses_existing_receipt_and_preserves_unknown_dates(self):
        connection_record = AsaasConnection.objects.create(environment="sandbox", verified_at=timezone.now())
        starts_on = timezone.localdate() + timedelta(days=7)
        turma = InPersonClass.objects.create(
            program="pals", starts_on=starts_on, ends_on=starts_on, location="Três Lagoas", amount="2450",
        )
        recorded = HostedCheckout.objects.create(
            connection=connection_record, environment="sandbox", in_person_class=turma, is_catalog=True,
            billing_types=["PIX"], browser_id=uuid4(),
            status=HostedCheckout.Status.PAID, amount="2450", email="com-recibo@example.test",
        )
        unknown = HostedCheckout.objects.create(
            connection=connection_record, environment="sandbox", in_person_class=turma, is_catalog=True,
            billing_types=["PIX"], browser_id=uuid4(),
            status=HostedCheckout.Status.PAID, amount="2450", email="sem-recibo@example.test",
        )
        receipt = EmailLog.objects.create(
            kind="purchase_confirmation", reference=str(recorded.pk), subject="Confirmação",
        )
        confirmed_at = timezone.now() - timedelta(hours=3)
        EmailLog.objects.filter(pk=receipt.pk).update(created_at=confirmed_at)

        migration = import_module("sales.migrations.0017_checkout_confirmed_at")
        migration.restore_confirmation_dates(apps, SimpleNamespace(connection=connection))

        recorded.refresh_from_db()
        unknown.refresh_from_db()
        self.assertEqual(recorded.confirmed_at, confirmed_at)
        self.assertIsNone(unknown.confirmed_at)
