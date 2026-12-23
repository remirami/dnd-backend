from django.db import migrations

from characters.srd_class_update import update_srd_classes


def update_classes(apps, schema_editor):
    update_srd_classes(apps.get_model, using=schema_editor.connection.alias)


class Migration(migrations.Migration):

    dependencies = [
        ('characters', '0037_characterstats_sorcerous_restoration_used'),
    ]

    operations = [
        # The earlier texts can't be brought back from here: that takes a backup
        migrations.RunPython(update_classes, migrations.RunPython.noop),
    ]
