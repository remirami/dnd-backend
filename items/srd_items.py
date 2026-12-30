"""
The official SRD 5.2.1 equipment and magic items, and the code that puts them in the database.

The items are in data/srd_5_2_items.json. See ATTRIBUTION.md for their source. A magic item that
can be more than one weapon or armor, such as a Flame Tongue, is there once with its "bases", and
becomes one item for each of them.
"""
import json
from functools import lru_cache
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / 'data' / 'srd_5_2_items.json'

# Items that have another name in SRD 5.2.1 than in older data
RENAMED_ITEMS = {
    'Arrow': 'Arrows',
    'Crossbow Bolt': 'Bolts',
    'Crossbow Bolts': 'Bolts',
    'Sling Bullet': 'Sling Bullets',
    'Blowgun Needle': 'Needles',
    'Half Plate': 'Half Plate Armor',
    'Crossbow, hand': 'Hand Crossbow',
    'Crossbow, heavy': 'Heavy Crossbow',
    'Crossbow, light': 'Light Crossbow',
    'Healing Potion': 'Potion of Healing',
    'Rations (1 day)': 'Rations',
    'Studded Leather': 'Studded Leather Armor',
}

CATEGORIES = {
    'Weapon': 'Items used for combat',
    'Armor': 'Protective equipment',
    'Consumable': 'Items that are used up',
    'Tool': 'Utility items',
    'Adventuring Gear': 'General equipment',
    'Magic Item': 'Items with magical properties',
}
PROPERTIES = {
    'ammunition': ('Ammunition', 'Requires ammunition to use'),
    'finesse': ('Finesse', 'Can use DEX instead of STR for attack and damage'),
    'heavy': ('Heavy', 'Disadvantage with a STR (melee) or DEX (ranged) score below 13'),
    'light': ('Light', 'Light weapon, can be dual-wielded'),
    'loading': ('Loading', 'Can only fire once per action'),
    'reach': ('Reach', 'Extended reach (10 feet)'),
    'thrown': ('Thrown', 'Can be thrown as a ranged weapon'),
    'two-handed': ('Two-Handed', 'Requires two hands to use'),
    'versatile': ('Versatile', 'Can be used one-handed or two-handed'),
}
GEAR_THAT_IS_USED_UP = {
    'Acid': 'other', "Alchemist's Fire": 'other', 'Antitoxin': 'other', 'Basic Poison': 'other',
    'Holy Water': 'other', 'Oil': 'other', 'Rations': 'food',
}

# Magic Item Rarities and Values. An artifact is priceless.
VALUE_IN_GP = {'common': 100, 'uncommon': 400, 'rare': 4000, 'very_rare': 40000, 'legendary': 200000}
# Twice what it costs to scribe a scroll of each level
SCROLL_VALUE_IN_GP = [30, 50, 200, 300, 2000, 3000, 20000, 25000, 30000, 100000]


@lru_cache(maxsize=1)
def _data():
    with DATA_FILE.open(encoding='utf-8') as data:
        return json.load(data)


def _weapon(weapon):
    properties = weapon.get('properties', [])
    normal, long = weapon.get('range', [0, 0])
    return {
        'weapon_type': weapon['type'],
        'damage_dice': weapon['damage'],
        'damage_type': weapon['damage_type'],
        'versatile_damage': weapon.get('versatile', ''),
        'range_normal': normal,
        'range_long': long,
        'mastery_property': weapon['mastery'],
        **{name.replace('-', '_'): name in properties for name in PROPERTIES if name != 'versatile'},
    }, properties


def _armor(armor):
    return {
        'armor_type': armor['type'],
        'base_ac': armor['base_ac'],
        'max_dex_bonus': armor.get('max_dex'),
        'min_strength': armor.get('strength', 0),
        'stealth_disadvantage': armor.get('stealth_disadvantage', False),
    }


def _entry(name, category, item_type, weight=0, cost_cp=None, description='', **fields):
    return {
        'item': {
            'name': name, 'item_type': item_type, 'family': name, 'base_item': '', 'weight': weight,
            'cost_cp': cost_cp, 'value': (cost_cp or 0) // 100, 'rarity': 'common', 'is_magical': False,
            'requires_attunement': False, 'attunement_by': '', 'description': description, **fields,
        },
        'category': category, 'properties': [], 'weapon': None, 'armor': None, 'consumable': None, 'magic': None,
    }


def _magic_value(magic, base):
    """The item's value in copper pieces, or None when it's priceless."""
    if magic.get('cost_cp'):
        return magic['cost_cp']
    if magic['type'] == 'scroll':
        return SCROLL_VALUE_IN_GP[magic.get('spell_level', 0)] * 100
    if magic['rarity'] not in VALUE_IN_GP:
        return None
    value = VALUE_IN_GP[magic['rarity']] * 100
    if magic['type'] in ('potion', 'ammunition'):
        value //= 2
    if magic['type'] == 'ammunition':
        value //= 10  # ten pieces are worth as much as a potion
    return value + ((base or {}).get('cost_cp') or 0)


def _magic_entry(magic, base=None):
    name = magic['name'].replace('{base}', base['name'] if base else '')
    consumable = magic['type'] in ('potion', 'scroll')
    entry = _entry(
        name, 'Consumable' if consumable else 'Magic Item', magic['type'],
        weight=magic.get('weight') or (base or {}).get('weight', 0), cost_cp=_magic_value(magic, base),
        description=magic['description'], family=magic['family'], base_item=base['name'] if base else '',
        rarity=magic['rarity'], is_magical=True, requires_attunement=magic.get('attunement', False),
        attunement_by=magic.get('attunement_by', ''))
    if consumable:
        entry['consumable'] = {'consumable_type': magic['type'], 'effect': magic['description']}
        return entry
    entry['magic'] = {
        'attunement_required': magic.get('attunement', False),
        'charges': magic.get('charges'),
        'recharge': magic.get('recharge', ''),
        **{f'bonus_{kind}': magic.get('bonuses', {}).get(kind, 0)
           for kind in ('to_hit', 'to_damage', 'to_ac', 'to_saves')},
    }
    if base and 'damage' in base:
        added = magic.get('adds', [])
        removed = ['ammunition'] if magic.get('no_ammunition') else []
        entry['weapon'], entry['properties'] = _weapon({
            **base,
            'damage_type': magic.get('damage_type', base['damage_type']),
            'range': magic.get('range', base.get('range')),
            'properties': [p for p in base.get('properties', []) if p not in added + removed] + added,
        })
    elif base and 'base_ac' in base:
        entry['armor'] = _armor(base)
        if magic.get('no_drawbacks'):
            entry['armor'].update(min_strength=0, stealth_disadvantage=False)
    return entry


@lru_cache(maxsize=1)
def srd_item_entries():
    """Every official item, with the fields for each table that it needs a row in."""
    data = _data()
    entries = []
    for weapon in data['weapons']:
        entry = _entry(weapon['name'], 'Weapon', 'weapon', weapon.get('weight', 0), weapon['cost_cp'])
        entry['weapon'], entry['properties'] = _weapon(weapon)
        entries.append(entry)
    for armor in data['armor']:
        entry = _entry(armor['name'], 'Armor', 'armor', armor['weight'], armor['cost_cp'])
        entry['armor'] = _armor(armor)
        entries.append(entry)
    for gear in data['gear']:
        used_up = GEAR_THAT_IS_USED_UP.get(gear['name'])
        entry = _entry(gear['name'], 'Consumable' if used_up else 'Adventuring Gear', gear['type'].replace('-', ' '),
                       gear.get('weight', 0), gear['cost_cp'], gear['description'])
        if used_up:
            entry['consumable'] = {'consumable_type': used_up, 'effect': gear['description']}
        entries.append(entry)
    for tool in data['tools']:
        entries.append(_entry(tool['name'], 'Tool', tool['type'].replace('-', ' '),
                              tool.get('weight', 0), tool['cost_cp'], tool['description']))

    bases = {x['name']: x for kind in ('weapons', 'armor', 'gear') for x in data[kind]}
    for magic in data['magic_items']:
        for base in magic.get('bases') or [None]:
            entries.append(_magic_entry(magic, bases[base] if base else None))
    return entries


def _rename(items):
    """Give items their new name, unless there already is one with that name."""
    for old, new in RENAMED_ITEMS.items():
        if not items.filter(name__iexact=new).exists():
            old_item = items.filter(name__iexact=old).order_by('pk').first()
            if old_item:
                old_item.name = new
                old_item.save(update_fields=['name'])


def _set_children(model, rows, using):
    """Add or update the rows, {item id: fields}, in the table of weapons, armor and so on."""
    table = model.objects.using(using)
    existing = set(table.filter(pk__in=rows).values_list('pk', flat=True))
    for pk in existing:
        table.filter(pk=pk).update(**rows[pk])
    # Only the child's own rows, all at once: the items themselves are there already, and
    # bulk_create can't do that for a table that extends another one
    new = [model(item_ptr_id=pk, **fields) for pk, fields in rows.items() if pk not in existing]
    for start in range(0, len(new), 50):
        table._insert(new[start:start + 50], fields=model._meta.local_concrete_fields, using=using)


def update_srd_items(get_model, using='default'):
    """
    Add the SRD 5.2.1 items, and give those already there their SRD 5.2.1 numbers and text.

    get_model takes an "app.Model" name, so that migrations can pass their own version of the
    models. Nothing is deleted, and characters keep what they have. Returns how many items were
    updated and added.
    """
    item_model = get_model('items.Item')
    children = {'weapon': 'Weapon', 'armor': 'Armor', 'consumable': 'Consumable', 'magic': 'MagicItem'}
    children = {kind: get_model(f'items.{name}') for kind, name in children.items()}
    damage_model = get_model('bestiary.DamageType')
    items = item_model.objects.using(using)
    entries = srd_item_entries()
    _rename(items)

    categories = {
        name: get_model('items.ItemCategory').objects.using(using).get_or_create(
            name=name, defaults={'description': text})[0]
        for name, text in CATEGORIES.items()
    }
    properties = {
        key: get_model('items.ItemProperty').objects.using(using).get_or_create(
            name=name, defaults={'description': text})[0]
        for key, (name, text) in PROPERTIES.items()
    }
    damage_types = {}
    for kind in {e['weapon']['damage_type'] for e in entries if e['weapon']}:
        found = damage_model.objects.using(using).filter(name__iexact=kind).order_by('pk').first()
        damage_types[kind] = found or damage_model.objects.using(using).create(name=kind.title())

    existing = {}
    for item in items.order_by('-pk'):
        existing[item.name.lower()] = item  # the oldest, if there are more
    new, old = [], []
    for entry in entries:
        item = existing.get(entry['item']['name'].lower())
        (old if item else new).append(item or item_model())
        entry_item = (old if item else new)[-1]
        for field, value in entry['item'].items():
            # The rules don't describe ordinary weapons and armor, so those keep their old text
            if field != 'description' or value or not item:
                setattr(entry_item, field, value)
        entry_item.category = categories[entry['category']]
    items.bulk_create(new, batch_size=200)
    for item in old:
        item.save(using=using)

    ids = dict(items.filter(name__in=[e['item']['name'] for e in entries]).order_by('-pk').values_list('name', 'pk'))
    links = []
    link_model = item_model.properties.through
    rows = {kind: {} for kind in children}
    for entry in entries:
        pk = ids[entry['item']['name']]
        for kind in children:
            if entry[kind]:
                rows[kind][pk] = dict(entry[kind])
        links += [link_model(item_id=pk, itemproperty_id=properties[p].pk) for p in entry['properties']]
    for fields in rows['weapon'].values():
        fields['damage_type_id'] = damage_types[fields.pop('damage_type')].pk
    # An ordinary item that had bonuses doesn't have them any more
    children['magic'].objects.using(using).filter(pk__in=set(ids.values()) - set(rows['magic'])).update(
        bonus_to_hit=0, bonus_to_damage=0, bonus_to_ac=0, bonus_to_saves=0)
    for kind, model in children.items():
        _set_children(model, rows[kind], using)
    link_model.objects.using(using).filter(item_id__in=[link.item_id for link in links]).delete()
    link_model.objects.using(using).bulk_create(links, batch_size=500)
    return len(old), len(new)
