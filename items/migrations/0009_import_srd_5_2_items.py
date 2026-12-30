from django.db import migrations

from items.srd_items import update_srd_items


def import_items(apps, schema_editor):
    using = schema_editor.connection.alias
    # A new database gets its items from `manage.py import_srd_items`
    if apps.get_model('items', 'Weapon').objects.using(using).exists():
        update_srd_items(apps.get_model, using=using)


class Migration(migrations.Migration):

    dependencies = [
        ('items', '0008_official_items'),
        ('bestiary', '0011_update_monsters_to_srd_5_2'),
    ]

    operations = [
        # The old names and numbers can't be brought back from here: that takes a backup
        migrations.RunPython(import_items, migrations.RunPython.noop),
    ]
