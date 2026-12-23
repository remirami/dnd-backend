from django.db import migrations

from spells.srd_spells import update_srd_spells


def update_spells(apps, schema_editor):
    using = schema_editor.connection.alias
    # A new database gets its spells from `manage.py import_srd_spells`
    if apps.get_model('spells', 'Spell').objects.using(using).exists():
        update_srd_spells(apps.get_model, using=using)


class Migration(migrations.Migration):

    dependencies = [
        ('spells', '0003_alter_spell_casting_time'),
        ('characters', '0036_characterstats_exhaustion_level'),
    ]

    operations = [
        # The SRD 5.1 texts can't be brought back from here: that takes a backup
        migrations.RunPython(update_spells, migrations.RunPython.noop),
    ]
