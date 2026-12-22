from django.db import migrations

from bestiary.srd_monsters import update_srd_monsters


def update_monsters(apps, schema_editor):
    using = schema_editor.connection.alias
    # A new database gets its monsters from `manage.py import_srd_monsters`
    if apps.get_model('bestiary', 'Enemy').objects.using(using).exists():
        update_srd_monsters(lambda name: apps.get_model('bestiary', name), using=using)


class Migration(migrations.Migration):

    dependencies = [
        ('bestiary', '0010_enemyaction_condition_ends_next_turn'),
    ]

    operations = [
        # The SRD 5.1 stat blocks can't be brought back from here: that takes a backup
        migrations.RunPython(update_monsters, migrations.RunPython.noop),
    ]
