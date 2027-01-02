"""The items to browse: each one once, with its versions, and whether it works in fights."""
from combat import magic_gear, spell_scrolls, supplies
from combat.potions import EFFECTS, IN_PART
from core.srd_content import srd_items

from .models import Item

KINDS = {
    'weapon': 'weapon', 'armor': 'armor', 'ammunition': 'ammunition', 'potion': 'potion', 'scroll': 'scroll',
    'ring': 'ring', 'rod': 'rod', 'staff': 'staff', 'wand': 'wand', 'wondrous item': 'wondrous',
}
# Items made by hand have no type, only a category
KINDS_BY_CATEGORY = {'Weapon': 'weapon', 'Armor': 'armor', 'Tool': 'tool', 'Magic Item': 'wondrous'}

# Magic items that do everything they say in a fight. Others with a bonus do part of it.
WORKING_FAMILIES = {
    'Weapon', 'Armor', 'Shield', 'Mithral Armor', 'Cloak of Protection', 'Ring of Protection', 'Bracers of Defense',
    'Belt of Giant Strength', 'Amulet of Health', 'Gauntlets of Ogre Power',
    'Headband of Intellect', 'Glamoured Studded Leather', 'Elven Chain', 'Dwarven Plate',
}
WORKING_ITEMS = {f'Ioun Stone ({stone})' for stone in (
    'Agility', 'Fortitude', 'Insight', 'Intellect', 'Leadership', 'Protection', 'Strength')}
PARTLY_WORKING_ITEMS = {'Belt of Dwarvenkind'}


def in_fights(name, family, is_magical, is_equipment, has_bonus):
    """
    Whether an item's effects work in fights: 'all', 'part' or 'none' of them.

    None for ordinary items, which have nothing to explain.
    """
    if name in EFFECTS:
        return 'part' if name in IN_PART else 'all'
    if not is_magical:
        if name in supplies.SUPPLIES:
            return 'part' if name in supplies.IN_PART else 'all'
        return None
    if family == spell_scrolls.FAMILY:
        return 'all'
    if family in magic_gear.EFFECTS:
        return 'part' if family in magic_gear.IN_PART else 'all'
    if family in WORKING_FAMILIES or name in WORKING_ITEMS:
        return 'all'
    return 'part' if is_equipment or has_bonus or name in PARTLY_WORKING_ITEMS else 'none'


def price(cost_cp, value, is_magical):
    """What an item costs, such as '5 SP', or None if that isn't known."""
    if cost_cp is None:
        if value:
            return f'{value:,} GP'
        return 'Priceless' if is_magical else None
    if cost_cp >= 10000:
        cost_cp -= cost_cp % 100  # a few silver pieces don't matter then
    for coin, worth in (('GP', 100), ('SP', 10), ('CP', 1)):
        if cost_cp and cost_cp % worth == 0:
            return f'{cost_cp // worth:,} {coin}'
    return 'Free'


def _group_name(item):
    """The name for all versions of an item: 'Weapon +1' for a Longsword +1."""
    family, base = item['family'] or item['name'], item['base_item']
    if base and item['name'].startswith(f'{base} +'):
        return family + item['name'][len(base):]
    return family


def catalog():
    """Every item on offer, one entry for all versions with the same rarity."""
    items = srd_items(Item.objects.all()).order_by('name').values(
        'id', 'name', 'family', 'base_item', 'item_type', 'is_magical', 'rarity', 'requires_attunement', 'cost_cp',
        'value', 'category__name', 'weapon__damage_dice', 'weapon__damage_type__name', 'armor__base_ac',
        'armor__armor_type', 'magicitem__bonus_to_hit', 'magicitem__bonus_to_damage', 'magicitem__bonus_to_ac',
        'magicitem__bonus_to_saves')
    groups = {}
    for item in items:
        name = _group_name(item)
        rarity = item['rarity'] if item['is_magical'] else 'ordinary'
        group = groups.get((name, rarity))
        if not group:
            category = item['category__name']
            group = groups[(name, rarity)] = {
                'name': name,
                'kind': KINDS.get(item['item_type']) or KINDS_BY_CATEGORY.get(category, 'gear'),
                'rarity': rarity,
                'requires_attunement': item['requires_attunement'],
                'summary': _summary(item) if rarity == 'ordinary' else '',
                'in_fights': [],
                'versions': [],
            }
        works = in_fights(
            item['name'], item['family'], item['is_magical'],
            bool(item['weapon__damage_dice'] or item['armor__base_ac'] is not None),
            any(item[f'magicitem__bonus_to_{kind}'] for kind in ('hit', 'damage', 'ac', 'saves')))
        group['in_fights'].append(works)
        group['versions'].append({
            'id': item['id'], 'name': item['name'],
            'price': price(item['cost_cp'], item['value'], item['is_magical'])})
    for group in groups.values():
        works = set(group['in_fights'])
        group['in_fights'] = works.pop() if len(works) == 1 else 'part'
    return sorted(groups.values(), key=lambda group: group['name'].lower())


def _summary(item):
    if item['weapon__damage_dice']:
        return f"{item['weapon__damage_dice']} {(item['weapon__damage_type__name'] or '').lower()}".strip()
    if item['armor__base_ac'] is not None:
        return f"+{item['armor__base_ac']} AC" if item['armor__armor_type'] == 'shield' else f"AC {item['armor__base_ac']}"
    return ''
