from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("AUTHENTICATION", "0009_auth_verified"),
    ]

    operations = [
        migrations.AddField(
            model_name="auth",
            name="wrap_notifications_enabled",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="auth",
            name="wrap_match_opt_in",
            field=models.BooleanField(default=False),
        ),
    ]
