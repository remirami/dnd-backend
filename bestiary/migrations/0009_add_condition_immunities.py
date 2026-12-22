from django.db import migrations

from bestiary.condition_immunities import add_condition_immunities


def add_immunities(apps, schema_editor):
    using = schema_editor.connection.alias
    add_condition_immunities(
        apps.get_model('bestiary', 'Enemy').objects.using(using),
        apps.get_model('bestiary', 'Condition'),
        apps.get_model('bestiary', 'EnemyConditionImmunity'),
        using=using,
    )


class Migration(migrations.Migration):

    dependencies = [
        ('bestiary', '0008_enemyaction_enemyactiondamage_enemymultiattack_and_more'),
    ]

    operations = [
        # Immunities are never taken out again: they can't be told from ones entered by hand
        migrations.RunPython(add_immunities, migrations.RunPython.noop),
    ]
