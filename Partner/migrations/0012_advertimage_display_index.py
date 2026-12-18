from django.db import migrations, models


def assign_existing_advert_indexes(apps, schema_editor):
    AdvertImage = apps.get_model("Partner", "AdvertImage")
    rows = AdvertImage.objects.order_by("-date_created", "-pk")
    for display_index, row in enumerate(rows.iterator(), start=1):
        if row.display_index != display_index:
            AdvertImage.objects.filter(pk=row.pk).update(display_index=display_index)


class Migration(migrations.Migration):

    dependencies = [
        ("Partner", "0011_advertreferencefile_cache_seconds"),
    ]

    operations = [
        migrations.AddField(
            model_name="advertimage",
            name="display_index",
            field=models.PositiveIntegerField(default=1000),
        ),
        migrations.RunPython(assign_existing_advert_indexes, migrations.RunPython.noop),
    ]
