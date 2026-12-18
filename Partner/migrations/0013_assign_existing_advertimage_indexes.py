from django.db import migrations


def assign_existing_advert_indexes(apps, schema_editor):
    AdvertImage = apps.get_model("Partner", "AdvertImage")
    for display_index, row in enumerate(
        AdvertImage.objects.order_by("-date_created", "-pk").iterator(),
        start=1,
    ):
        AdvertImage.objects.filter(pk=row.pk).update(display_index=display_index)


class Migration(migrations.Migration):

    dependencies = [
        ("Partner", "0012_advertimage_display_index"),
    ]

    operations = [
        migrations.RunPython(assign_existing_advert_indexes, migrations.RunPython.noop),
    ]
