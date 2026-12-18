from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("courses", "0024_enrollment_last_lesson")]

    operations = [
        # Existing notes have no known edit timestamp. Add a nullable column
        # without letting auto_now synthesize a timestamp during the migration.
        migrations.AddField(
            model_name="lessonnote",
            name="updated_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.SeparateDatabaseAndState(state_operations=[
            migrations.AlterField(
                model_name="lessonnote",
                name="updated_at",
                field=models.DateTimeField(auto_now=True, null=True),
            ),
        ]),
    ]
