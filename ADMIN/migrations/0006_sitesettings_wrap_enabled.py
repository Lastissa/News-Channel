from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ADMIN", "0005_account_action_log"),
    ]

    operations = [
        migrations.AddField(
            model_name="sitesettings",
            name="wrap_enabled",
            field=models.BooleanField(
                default=False,
                help_text="Show the annual reader and author wrap across the public site.",
            ),
        ),
    ]
