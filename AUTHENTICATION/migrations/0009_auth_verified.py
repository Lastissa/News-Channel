from django.db import migrations, models


def reset_existing_verification(apps, schema_editor):
    Auth = apps.get_model('AUTHENTICATION', 'Auth')
    Auth.objects.update(verified=False)


class Migration(migrations.Migration):

    dependencies = [
        ('AUTHENTICATION', '0008_auth_deleted_at'),
    ]

    operations = [
        migrations.AddField(
            model_name='auth',
            name='verified',
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(reset_existing_verification, migrations.RunPython.noop),
    ]
