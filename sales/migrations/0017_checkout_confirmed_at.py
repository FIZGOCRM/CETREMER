from django.db import migrations, models


def restore_confirmation_dates(apps, schema_editor):
    Checkout = apps.get_model("sales", "HostedCheckout")
    Item = apps.get_model("sales", "HostedCheckoutItem")
    EmailLog = apps.get_model("users", "EmailLog")
    database = schema_editor.connection.alias
    checkouts = Checkout.objects.using(database).filter(status__in=("PAID", "REFUNDED"), confirmed_at__isnull=True)
    for checkout_id in list(checkouts.values_list("pk", flat=True)):
        confirmed = EmailLog.objects.using(database).filter(
            kind="purchase_confirmation", reference=str(checkout_id),
        ).values_list("created_at", flat=True).first()
        if confirmed is None:
            confirmed = Item.objects.using(database).filter(checkout_id=checkout_id, order__isnull=False).aggregate(
                earliest=models.Min("order__created_at"),
            )["earliest"]
        if confirmed is not None:
            checkouts.filter(pk=checkout_id).update(confirmed_at=confirmed)


class Migration(migrations.Migration):
    dependencies = [
        ("sales", "0016_sales_funnel"),
        ("users", "0017_in_person_registration"),
    ]

    operations = [
        migrations.AddField(
            model_name="hostedcheckout",
            name="confirmed_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.RunPython(restore_confirmation_dates, migrations.RunPython.noop),
    ]
