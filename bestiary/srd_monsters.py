"""
The official SRD 5.2.1 monsters, and the code that puts them in the database.

The stat blocks are in data/srd_5_2_monsters.json. See ATTRIBUTION.md for their source.
"""
import json
import re
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / 'data' / 'srd_5_2_monsters.json'

# Monsters that have another name in SRD 5.2.1 than in SRD 5.1
RENAMED_MONSTERS = {
    'Acolyte': 'Priest Acolyte',
    'Androsphinx': 'Sphinx of Valor',
    'Azer': 'Azer Sentinel',
    'Bugbear': 'Bugbear Warrior',
    'Centaur': 'Centaur Trooper',
    'Cult Fanatic': 'Cultist Fanatic',
    'Flying Sword': 'Animated Flying Sword',
    'Giant Poisonous Snake': 'Giant Venomous Snake',
    'Giant Sea Horse': 'Giant Seahorse',
    'Gnoll': 'Gnoll Warrior',
    'Goblin': 'Goblin Warrior',
    'Gynosphinx': 'Sphinx of Lore',
    'Half-Red Dragon Veteran': 'Half-Dragon',
    'Hobgoblin': 'Hobgoblin Warrior',
    'Kobold': 'Kobold Warrior',
    'Merfolk': 'Merfolk Skirmisher',
    'Minotaur': 'Minotaur of Baphomet',
    'Poisonous Snake': 'Venomous Snake',
    'Quipper': 'Piranha',
    'Rug of Smothering': 'Animated Rug of Smothering',
    'Sahuagin': 'Sahuagin Warrior',
    'Sea Horse': 'Seahorse',
    'Shrieker': 'Shrieker Fungus',
    'Succubus/Incubus': 'Succubus',
    'Swarm of Poisonous Snakes': 'Swarm of Venomous Snakes',
    'Swarm of Quippers': 'Swarm of Piranhas',
    'Thug': 'Tough',
    'Tribal Warrior': 'Warrior Infantry',
    'Veteran': 'Warrior Veteran',
}


def name_key(name):
    """Compare names without regard to case, spaces or punctuation."""
    return re.sub(r'[^a-z]', '', name.lower())


_NEW_NAMES = {name_key(old): new for old, new in RENAMED_MONSTERS.items()}


def current_name(name):
    """The SRD 5.2.1 name of a monster given by its older name, or None if it wasn't renamed."""
    return _NEW_NAMES.get(name_key(name))


def load_srd_monsters():
    with DATA_FILE.open(encoding='utf-8') as data:
        return json.load(data)


def _ids_by_name(model, names, using):
    """Ids of the rows with these names, whatever their case. Creates the missing ones."""
    ids = {}
    for pk, name in model.objects.using(using).order_by('-pk').values_list('pk', 'name'):
        ids[name.lower()] = pk
    for name in names:
        if name.lower() not in ids:
            ids[name.lower()] = model.objects.using(using).create(name=name).pk
    return ids


def _damage_text(action):
    parts = []
    for count, sides, bonus, damage_type in action.get('damage', []):
        parts.append(f"{count}d{sides}{f'{bonus:+d}' if bonus else ''} {damage_type}")
    return ' + '.join(parts)


def update_srd_monsters(get_model, using='default', monsters=None):
    """
    Give every SRD monster its SRD 5.2.1 stat block and name, and add the missing ones.

    Monsters are changed in place, so encounters keep pointing at them. Monsters that aren't in
    SRD 5.2.1 are left alone. Safe to repeat. `get_model` takes a model name of this app, so that
    a migration can pass its own versions of the models. Returns (updated, added).
    """
    monsters = load_srd_monsters() if monsters is None else monsters
    Enemy = get_model('Enemy')
    existing = {}
    for enemy in Enemy.objects.using(using).order_by('-pk'):
        existing[name_key(enemy.name)] = enemy
    # An older name only counts where the monster isn't there by its new name already
    for old, new in RENAMED_MONSTERS.items():
        if name_key(new) not in existing and name_key(old) in existing:
            existing[name_key(new)] = existing[name_key(old)]

    changed, added = [], []
    for data in monsters:
        enemy = existing.get(name_key(data['name']))
        (changed if enemy else added).append(enemy or Enemy())
        enemy = (changed if enemy else added)[-1]
        enemy.name = data['name']
        enemy.hp = data['stats']['hit_points']
        enemy.ac = data['stats']['armor_class']
        for field in ('challenge_rating', 'size', 'creature_type', 'alignment'):
            setattr(enemy, field, data[field])
    Enemy.objects.using(using).bulk_update(
        changed, ['name', 'hp', 'ac', 'challenge_rating', 'size', 'creature_type', 'alignment'], batch_size=100,
    )
    Enemy.objects.using(using).bulk_create(added)
    ids = {enemy.name: enemy.pk for enemy in changed + added}

    # The rest of the stat block is replaced as a whole
    for name in (
        'EnemyStats', 'EnemyResistance', 'EnemyConditionImmunity', 'EnemyLanguage', 'EnemyLegendaryAction',
        'EnemyAttack', 'EnemyAbility', 'EnemySpell', 'EnemyAction', 'EnemyMultiattack', 'EnemyTrait',
    ):
        get_model(name).objects.using(using).filter(enemy_id__in=[enemy.pk for enemy in changed]).delete()

    def all_of(key):
        return [value for data in monsters for value in data.get(key, [])]

    actions = all_of('actions')
    damage_types = _ids_by_name(get_model('DamageType'), sorted(
        {name for name, _ in all_of('resistances')} | {d[3] for a in actions for d in a.get('damage', [])}
    ), using)
    conditions = _ids_by_name(get_model('Condition'), sorted(
        set(all_of('condition_immunities')) | {name for a in actions for name in a.get('conditions', [])}
    ), using)
    languages = _ids_by_name(get_model('Language'), sorted(set(all_of('languages'))), using)

    rows = {}

    def add(model, **values):
        row = get_model(model)(**values)
        rows.setdefault(model, []).append(row)
        return row

    action_rows, spell_rows = [], []
    for data in monsters:
        pk = ids[data['name']]
        add('EnemyStats', enemy_id=pk, **data['stats'])
        for name, kind in data.get('resistances', []):
            add('EnemyResistance', enemy_id=pk, damage_type_id=damage_types[name], resistance_type=kind)
        for name in data.get('condition_immunities', []):
            add('EnemyConditionImmunity', enemy_id=pk, condition_id=conditions[name])
        for name in data.get('languages', []):
            add('EnemyLanguage', enemy_id=pk, language_id=languages[name.lower()])
        for trait in data.get('traits', []):
            add('EnemyTrait', enemy_id=pk, **trait)
            add('EnemyAbility', enemy_id=pk, name=trait['name'], description=trait['description'])
        if 'multiattack' in data:
            add('EnemyMultiattack', enemy_id=pk, **data['multiattack'])
            add('EnemyAbility', enemy_id=pk, name='Multiattack', description=data['multiattack']['description'])
        for name, level, uses in data.get('spells', []):
            row = add('EnemySpell', enemy_id=pk, name=name, save_dc=data['stats'].get('spell_save_dc'))
            if uses:  # no slot means at will
                spell_rows.append((row, level, uses))
        for action in data.get('actions', []):
            fields = {key: value for key, value in action.items() if key not in ('damage', 'conditions')}
            action_rows.append((add('EnemyAction', enemy_id=pk, **fields), action))
            if action['action_type'] == 'legendary_action':
                add('EnemyLegendaryAction', enemy_id=pk, name=action['name'], description=action['description'])
        # Opportunity attacks use the first of these, so melee attacks go first
        attacks = [a for a in data.get('actions', []) if a['action_type'] == 'action' and 'attack_bonus' in a]
        for action in sorted(attacks, key=lambda a: a['attack_type'] != 'melee_weapon'):
            if action.get('damage'):
                add('EnemyAttack', enemy_id=pk, name=action['name'], bonus=action['attack_bonus'],
                    damage=_damage_text(action))
    for model, new in rows.items():
        get_model(model).objects.using(using).bulk_create(new, batch_size=500)

    get_model('EnemySpellSlot').objects.using(using).bulk_create([
        get_model('EnemySpellSlot')(spell_id=row.pk, level=level, uses=uses) for row, level, uses in spell_rows
    ])
    get_model('EnemyActionDamage').objects.using(using).bulk_create([
        get_model('EnemyActionDamage')(
            action_id=row.pk, dice_count=count, dice_sides=sides, damage_bonus=bonus,
            damage_type_id=damage_types[damage_type], is_secondary=index > 0,
        )
        for row, action in action_rows for index, (count, sides, bonus, damage_type) in enumerate(action.get('damage', []))
    ], batch_size=500)
    through = get_model('EnemyAction').conditions_inflicted.through
    through.objects.using(using).bulk_create([
        through(enemyaction_id=row.pk, condition_id=conditions[name])
        for row, action in action_rows for name in action.get('conditions', [])
    ], batch_size=500)
    return len(changed), len(added)
