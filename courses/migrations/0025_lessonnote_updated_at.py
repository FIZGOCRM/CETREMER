from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("courses", "0024_enrollment_last_lesson")]

    operations = [
        migrations.AddField(
            model_name="lessonnote", name="updated_at",
            field=models.DateTimeField(auto_now=True, null=True),
        ),
    ]
