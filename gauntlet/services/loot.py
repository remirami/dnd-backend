"""
The items that heroes find in a Gauntlet run.

After every cleared wave each hero is offered a few items and keeps one. Later waves have better ones, and so
do the hardest waves. Only official items that do something in a fight are found.
"""
import random
from functools import lru_cache

from django.db.models import Q, prefetch_related_objects

from characters.inventory_management import apply_item_effects, equip_item, unequip_item
from characters.models import CharacterItem
from combat import magic_gear, spell_scrolls, supplies
from combat.spell_rules import SPELL_RULES
from gauntlet.services.copies import class_of, is_nimble, mastered_weapons
from items.catalog import in_fights
from items.models import Item
from items.srd_items import srd_item_entries

CHOICES = 3
RARITIES = ('common', 'uncommon', 'rare', 'very_rare', 'legendary')
# How often each rarity comes up, in percent, from this wave on
CHANCES = {
    1: (45, 50, 5, 0, 0),
    4: (20, 55, 25, 0, 0),
    7: (10, 25, 45, 18, 2),
    10: (0, 0, 45, 40, 15),
}
PEAKS = {3: (0, 70, 30, 0, 0), 6: (0, 30, 55, 15, 0), 9: (0, 15, 50, 30, 5)}
BEST_BY_LEVEL = {1: 'rare', 5: 'very_rare', 11: 'legendary'}
# Cursed, of little use in a fight, or harmful to who uses them
NOT_FOUND = {
    'Armor of Vulnerability', 'Berserker Axe', 'Demon Armor', 'Shield of Missile Attraction', 'Potion of Poison',
    'Potion of Animal Friendship', 'Ring of Animal Influence', 'Trident of Fish Command', 'Staff of the Python',
    'Rod of Resurrection', 'Antitoxin', 'Oil',
}
SEVERAL = {'Potion of Healing': 2, 'Acid': 3, "Alchemist's Fire": 3, 'Holy Water': 3, 'Basic Poison': 3, 'Net': 2}

CASTERS = {'bard', 'cleric', 'druid', 'paladin', 'ranger', 'sorcerer', 'warlock', 'wizard'}
SKILLED_WARRIORS = {'barbarian', 'fighter', 'paladin', 'ranger'}
FIGHTS_WITH_WEAPONS = SKILLED_WARRIORS | {'bard', 'cleric', 'druid', 'monk', 'rogue'}
ARMOR_TRAINING = {
    'barbarian': {'light', 'medium', 'shield'}, 'bard': {'light'}, 'cleric': {'light', 'medium', 'shield'},
    'druid': {'light', 'shield'}, 'fighter': {'light', 'medium', 'heavy', 'shield'}, 'monk': set(),
    'paladin': {'light', 'medium', 'heavy', 'shield'}, 'ranger': {'light', 'medium', 'shield'}, 'rogue': {'light'},
    'sorcerer': set(), 'warlock': {'light'}, 'wizard': set(),
}


class LootError(ValueError):
    """Something that a player can't do with an item. The message is for them."""


# ---------------------------------------------------------------------------
# What suits a hero
# ---------------------------------------------------------------------------

def fights_well_with(character, weapon):
    """Whether the hero is trained with this weapon, and has the ability for it."""
    name, kind = class_of(character), weapon.weapon_type
    if name not in FIGHTS_WITH_WEAPONS:
        return False
    if 'martial' in kind and name not in SKILLED_WARRIORS:
        if name == 'rogue' and not (weapon.finesse or weapon.light):
            return False
        if name == 'monk' and not (weapon.light and 'melee' in kind):
            return False
        if name in ('bard', 'cleric', 'druid') and not (name == 'bard' and weapon.finesse):
            return False
    if name == 'monk':
        return 'melee' in kind and not weapon.heavy and not weapon.two_handed
    if name == 'rogue':
        return weapon.finesse or 'ranged' in kind  # or there is no Sneak Attack
    if is_nimble(character):
        return weapon.finesse or 'ranged' in kind
    return 'melee' in kind


def can_attune(character, item):
    """Whether the item's rules let this hero attune to it."""
    who = item.attunement_by.lower()
    if not who:
        return True
    return class_of(character) in who or 'spellcaster' in who and class_of(character) in CASTERS


def _armor_class(character, armor):
    """The Armor Class that this armor gives the hero, without its magic."""
    dexterity = character.stats.dexterity_modifier
    return armor.base_ac + {'light': dexterity, 'medium': min(2, dexterity), 'heavy': 0}.get(armor.armor_type, 0)


def suits(character, item):
    """Whether the hero can make good use of the item."""
    name, family, weapon, armor = class_of(character), item.family, _part(item, 'weapon'), _part(item, 'armor')
    if item.requires_attunement and not can_attune(character, item):
        return False
    if family == spell_scrolls.FAMILY:
        level = spell_scrolls.level_of(item)
        return level <= spell_scrolls._highest_level(character) and bool(_scroll_spells(character, level))
    if item.item_type == 'staff':
        return name in CASTERS and name not in ('paladin', 'ranger')
    if weapon:
        return fights_well_with(character, weapon)
    if armor:
        if armor.armor_type not in ARMOR_TRAINING.get(name, ()) or name == 'barbarian' and armor.armor_type != 'shield':
            return False
        if armor.armor_type == 'shield':
            return True
        if character.stats.strength < (armor.min_strength or 0):
            return False
        worn = [_part(row.item, 'armor') for row in character.character_items.all()
                if row.is_equipped and row.equipment_slot == 'armor']
        return not worn or not worn[0] or _armor_class(character, armor) >= _armor_class(character, worn[0])
    if family in ('Belt of Giant Strength', 'Gauntlets of Ogre Power', 'Potion of Giant Strength'):
        return name in FIGHTS_WITH_WEAPONS - {'monk', 'rogue', 'bard', 'druid'} and not is_nimble(character)
    if family == 'Headband of Intellect':
        return name == 'wizard'
    if family == 'Bracers of Defense':
        return not ARMOR_TRAINING.get(name)
    if item.name == 'Basic Poison':
        return name in FIGHTS_WITH_WEAPONS
    return True


def _part(item, kind):
    """The weapon or armor that the item is, or None."""
    return getattr(item, kind, None)


def _scroll_spells(character, level):
    """The spells for a scroll of this level that the hero can read and that do something in a fight."""
    return [name for name in spell_scrolls.readable_spells(character, level) if name.lower() in SPELL_RULES]


# ---------------------------------------------------------------------------
# What is found
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _official_names():
    return {entry['item']['name'] for entry in srd_item_entries()}


def _group_of(item):
    """The same for all versions of an item, so that each kind is found as often as any other."""
    plus = item.name[-2:] if item.name[-2:] in ('+1', '+2', '+3') else ''
    return f'{item.family}{plus}'


def _works(item):
    magic = _part(item, 'magicitem')
    bonus = magic and any((magic.bonus_to_hit, magic.bonus_to_damage, magic.bonus_to_ac, magic.bonus_to_saves))
    return in_fights(item.name, item.family, item.is_magical, bool(_part(item, 'weapon') or _part(item, 'armor')),
                     bool(bonus)) in ('all', 'part')


class Hoard:
    """Everything that can be found, grouped by rarity and kind. Each rarity is read from the database once."""

    def __init__(self):
        self._groups = {}

    def groups(self, rarity):
        if rarity not in self._groups:
            kinds = Q(is_magical=True, rarity=rarity)
            if rarity == 'common':
                kinds |= Q(name__in=supplies.SUPPLIES, is_magical=False)
            groups = self._groups[rarity] = {}
            for item in Item.objects.filter(kinds).select_related('weapon', 'armor', 'magicitem').defer('description'):
                if item.name in _official_names() and not {item.name, item.family} & NOT_FOUND and _works(item):
                    groups.setdefault(_group_of(item), []).append(item)
        return self._groups[rarity]


def chances(wave, level):
    """{rarity: percent} for a wave, as far as heroes of this level find such items."""
    table = PEAKS.get(wave) or CHANCES[max(start for start in CHANCES if start <= wave)]
    best = RARITIES.index(BEST_BY_LEVEL[max(start for start in BEST_BY_LEVEL if start <= level)])
    return {rarity: chance for i, (rarity, chance) in enumerate(zip(RARITIES, table)) if chance and i <= best}


def _version(character, versions):
    """One version of an item, rather a kind of weapon that the hero knows well."""
    known = mastered_weapons(character) | {
        row.item.base_item.lower() or row.item.name.lower() for row in character.character_items.all()
        if _part(row.item, 'weapon')}
    return random.choice([item for item in versions if item.base_item.lower() in known] or versions)


def find(character, wave, hoard, for_anyone=False, taken=()):
    """One item for this hero that isn't among the kinds already taken, or None."""
    odds = chances(wave, character.level or 1)
    owned = {row.item_id for row in character.character_items.all()}
    while odds:
        rarity = random.choices(list(odds), list(odds.values()))[0]
        fitting = {}
        for group, items in hoard.groups(rarity).items():
            usable = [item for item in items if item.item_type in ('potion', 'scroll', 'other') or item.pk not in owned]
            usable = usable if for_anyone else [item for item in usable if suits(character, item)]
            if usable and group not in taken:
                fitting[group] = usable
        if fitting:
            group = random.choice(sorted(fitting))
            return group, _version(character, fitting[group])
        del odds[rarity]
    return None


def _describe(character, item):
    """What is kept of an offered item until the hero has chosen."""
    offered = {'item_id': item.pk, 'name': item.name, 'rarity': item.rarity if item.is_magical else 'ordinary',
               'quantity': SEVERAL.get(item.name, 1), 'suits': suits(character, item)}
    if item.family == spell_scrolls.FAMILY:
        level = spell_scrolls.level_of(item)
        spells = _scroll_spells(character, level) or sorted(
            name for name in spell_scrolls.all_spells(level) if name.lower() in SPELL_RULES)
        offered['spell'] = random.choice(spells)
    if item.family in magic_gear.CHOICES:
        offered['damage_type'] = random.choice(magic_gear.CHOICES[item.family])
    return offered


def _load(heroes):
    """Read what suits() looks at from the database in one go."""
    prefetch_related_objects(
        [hero.character for hero in heroes], 'stats', 'character_class', 'features', 'class_levels__character_class',
        'character_items__item__weapon', 'character_items__item__armor')


def offer(run):
    """Let every hero choose one of a few items. All but one suit them; the last may be for a friend."""
    hoard, heroes = Hoard(), [hero for hero in run.snapshot_heroes.all() if is_copy(hero)]
    _load(heroes)
    for hero in heroes:
        found = {}
        for number in range(CHOICES):
            for_anyone = len(heroes) > 1 and number == CHOICES - 1
            lucky = find(hero.character, run.current_wave, hoard, for_anyone, found)
            if lucky:
                found[lucky[0]] = _describe(hero.character, lucky[1])
        hero.loot = list(found.values())
        hero.save(update_fields=['loot'])


# ---------------------------------------------------------------------------
# What heroes do with their items
# ---------------------------------------------------------------------------

def is_copy(hero):
    """False for heroes of runs from before heroes had run-only equipment."""
    return bool(hero.character and hero.character.is_run_copy and getattr(hero.character, 'stats', None))


def _refresh(hero):
    """Items can change the hero's Armor Class and hit points."""
    apply_item_effects(hero.character)
    most = hero.character.stats.effective_max_hit_points
    if most != hero.max_hp:
        hero.current_hp = max(1, hero.current_hp + most - hero.max_hp) if hero.current_hp > 0 else 0
        hero.max_hp = most
    hero.current_hp = min(hero.current_hp, hero.max_hp)
    hero.save()


def _add(character, item, quantity=1, spells=(), damage_type='', spent=None):
    """Put an item with the hero's other things."""
    row = character.character_items.filter(item=item, equipment_slot='inventory').first()
    if row:
        row.quantity += quantity
        row.scroll_spells = [*(row.scroll_spells or []), *spells]
        row.save(update_fields=['quantity', 'scroll_spells'])
        return row
    return CharacterItem.objects.create(
        character=character, item=item, quantity=quantity, scroll_spells=list(spells), chosen_type=damage_type,
        spent=spent or {})


def choose(hero, number):
    """Keep one of the offered items. It's put on at once if nothing magical has to make way for it."""
    if not 0 <= number < len(hero.loot):
        raise LootError('That item is no longer there to choose.')
    chosen = hero.loot[number]
    item = Item.objects.select_related('weapon', 'armor', 'magicitem').filter(pk=chosen['item_id']).first()
    hero.loot = []
    hero.save(update_fields=['loot'])
    if not item:
        raise LootError('That item no longer exists.')
    row = _add(hero.character, item, chosen['quantity'], [chosen['spell']] if chosen.get('spell') else (),
               chosen.get('damage_type', ''))
    message = f"{hero.name} takes {describe_name(chosen)}"
    if chosen['suits'] and can_wear(item) and not _replaces_magic(hero.character, item):
        try:
            put_on(hero, row)
            return f'{message} and puts it on.'
        except LootError:
            pass
    return f'{message}.'


def describe_name(offered):
    many = f"{offered['quantity']} x " if offered.get('quantity', 1) > 1 else ''
    extra = offered.get('spell') or offered.get('damage_type')
    return f"{many}{offered['name']}{f' ({extra})' if extra else ''}"


def can_wear(item):
    return item.item_type not in ('potion', 'scroll', 'other', 'food', 'ammunition') and item.name not in supplies.SUPPLIES


def _slot_for(character, item):
    """The slot for an item, or 'main_hand' where equip_item works out the slot of what is worn."""
    from characters.inventory_management import accessory_slot
    held = {row.equipment_slot: row.item for row in character.character_items.filter(
        is_equipped=True, equipment_slot__in=('main_hand', 'off_hand')).select_related('item__weapon')}
    main, weapon = held.get('main_hand'), _part(item, 'weapon')
    if _part(item, 'armor') or not weapon and accessory_slot(item):
        return None
    main_weapon = main and _part(main, 'weapon')
    if weapon:
        pair = main_weapon and main_weapon.light and weapon.light and 'off_hand' not in held
        return 'off_hand' if pair else 'main_hand'
    # A wand goes in the free hand
    return 'off_hand' if main and 'off_hand' not in held and not (main_weapon and main_weapon.two_handed) else 'main_hand'


def _places(character, item):
    """The slots that have to be free for this item."""
    from characters.inventory_management import accessory_slot
    armor, weapon = _part(item, 'armor'), _part(item, 'weapon')
    if armor:
        return ['off_hand' if armor.armor_type == 'shield' else 'armor']
    slot = _slot_for(character, item)
    if slot:
        return ['main_hand', 'off_hand'] if weapon and weapon.two_handed else [slot]
    worn = accessory_slot(item)
    return ['ring_2'] if worn == 'ring' else [] if worn == 'other' else [worn]


def _replaces_magic(character, item):
    return character.character_items.filter(
        is_equipped=True, equipment_slot__in=_places(character, item), item__is_magical=True).exists()


def put_on(hero, row):
    """Equip an item, and attune to it if it asks for that."""
    character, item = hero.character, row.item
    if not can_wear(item):
        raise LootError(f'{item.name} is used up in a fight, not worn.')
    slot = _slot_for(character, item)
    if slot == 'main_hand':
        # equip_item would put a second weapon in the other hand
        for held in character.character_items.filter(is_equipped=True, equipment_slot='main_hand').exclude(pk=row.pk):
            unequip_item(character, held)
    success, message, worn = equip_item(character, item, slot or 'main_hand')
    if not success:
        raise LootError(message)
    if item.requires_attunement and not worn.is_attuned and can_attune(character, item) and \
            character.character_items.filter(is_attuned=True).count() < 3:
        worn.is_attuned = True
        worn.save(update_fields=['is_attuned'])
    _refresh(hero)
    needs = item.requires_attunement and not worn.is_attuned
    why = '' if not needs else (
        f", but can't attune to it: that takes {item.attunement_by}" if not can_attune(character, item)
        else ', but is attuned to three items already')
    return f'{hero.name} puts on {item.name}{why}.'


def take_off(hero, row):
    """Put an item away, which also ends the attunement to it."""
    if row.is_attuned:
        row.is_attuned = False
        row.save(update_fields=['is_attuned'])
    success, message = unequip_item(hero.character, row)
    if not success:
        raise LootError(message)
    _refresh(hero)
    return f'{hero.name} puts away {row.item.name}.'


def give(hero, row, other):
    """Hand one of an item to another hero."""
    if other.pk == hero.pk or other.run_id != hero.run_id or not is_copy(other):
        raise LootError('Choose another hero of this run.')
    item = row.item
    if item.is_magical and can_wear(item) and other.character.character_items.filter(item=item).exists():
        raise LootError(f'{other.name} already has {item.name}.')
    if row.is_equipped:
        take_off(hero, row)
        row = hero.character.character_items.filter(item=item, equipment_slot='inventory').select_related('item').first()
    spells = list(row.scroll_spells or [])[:1]
    _add(other.character, item, 1, spells, row.chosen_type, row.spent)
    if row.quantity > 1:
        row.quantity, row.scroll_spells = row.quantity - 1, list(row.scroll_spells or [])[1:]
        row.save(update_fields=['quantity', 'scroll_spells'])
    else:
        row.delete()
    return f'{hero.name} gives {item.name} to {other.name}.'


def belongings(hero):
    """What the hero carries, for the website."""
    if not is_copy(hero):
        return []
    _load([hero])
    rows = sorted(hero.character.character_items.all(), key=lambda row: (not row.is_equipped, row.item.name, row.pk))
    return [{
        'id': row.pk,
        'item_id': row.item_id,
        'name': row.item.name,
        'rarity': row.item.rarity if row.item.is_magical else 'ordinary',
        'quantity': row.quantity,
        'is_equipped': row.is_equipped,
        'is_attuned': row.is_attuned,
        'needs_attunement': row.item.requires_attunement,
        'can_wear': can_wear(row.item),
        'suits': not can_wear(row.item) or not row.item.is_magical or suits(hero.character, row.item),
        'note': ', '.join(spell_scrolls.spells_on(row)) or row.chosen_type,
    } for row in rows]
