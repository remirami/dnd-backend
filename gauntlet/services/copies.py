"""
The copies of the players' characters that fight in a Gauntlet run.

A copy has everything that the character can do, but none of their items. It starts with basic equipment, and
the rest comes from loot. So nothing that is found, spent or lost in a run reaches the player's own character.
Character.objects leaves copies out, so that they don't show up anywhere else.
"""
import copy

from characters.inventory_management import apply_item_effects, equip_item
from characters.models import (
    Character,
    CharacterClassLevel,
    CharacterFeat,
    CharacterFeature,
    CharacterItem,
    CharacterProficiency,
    CharacterResistance,
    CharacterSpell,
)
from items.models import Item

ONGOING = ('preparing', 'active', 'respite', 'ready_for_wave')

# Ordinary armor by the level from which it is handed out
HEAVY = {1: 'Chain Mail', 5: 'Splint Armor', 9: 'Plate Armor'}
MEDIUM = {1: 'Scale Mail', 5: 'Half Plate Armor'}
LIGHT = {1: 'Leather Armor', 4: 'Studded Leather Armor'}
# By class: armor, what's in the main hand and the off hand, and a spare weapon
BASIC_GEAR = {
    'barbarian': (None, 'Greataxe', None, 'Javelin'),
    'bard': (LIGHT, 'Rapier', None, 'Shortbow'),
    'cleric': (MEDIUM, 'Mace', 'Shield', 'Light Crossbow'),
    'druid': (LIGHT, 'Quarterstaff', 'Shield', None),
    'fighter': (HEAVY, 'Longsword', 'Shield', 'Light Crossbow'),
    'monk': (None, 'Quarterstaff', None, 'Dagger'),
    'paladin': (HEAVY, 'Longsword', 'Shield', 'Javelin'),
    'ranger': (MEDIUM, 'Longbow', None, 'Shortsword'),
    'rogue': (LIGHT, 'Shortsword', 'Dagger', 'Shortbow'),
    'sorcerer': (None, 'Dagger', None, 'Light Crossbow'),
    'warlock': (LIGHT, 'Dagger', None, 'Light Crossbow'),
    'wizard': (None, 'Quarterstaff', None, 'Light Crossbow'),
}
# For those who rely on Dexterity where their class usually doesn't, and the other way around
NIMBLE = {
    'barbarian': (None, 'Rapier', 'Shield', 'Shortbow'),
    'fighter': (LIGHT, 'Rapier', 'Shield', 'Longbow'),
    'paladin': (LIGHT, 'Rapier', 'Shield', 'Longbow'),
}
STRONG = {'ranger': (MEDIUM, 'Longsword', 'Shield', 'Javelin')}


def _by_level(table, level):
    return table[max(start for start in table if start <= level)]


def class_of(character):
    return character.character_class.name.lower() if character.character_class else 'fighter'


def is_nimble(character):
    """Whether they fight better with Dexterity than with Strength."""
    stats = character.stats
    return stats.dexterity_modifier > stats.strength_modifier


def mastered_weapons(character):
    """The kinds of weapon that the character has chosen for Weapon Mastery."""
    return {str(weapon).lower() for feature in character.features.all() if feature.name.startswith('Weapon Mastery')
            for weapon in (feature.selection or [])}


def _own_weapon(character, usual):
    """A weapon they have mastered that they can use as well as the usual one, or the usual one."""
    from gauntlet.services.loot import fights_well_with
    mastered = mastered_weapons(character)
    if not mastered or usual.lower() in mastered:
        return usual
    weapons = Item.objects.filter(is_magical=False, weapon__isnull=False).select_related('weapon').order_by('name')
    is_ranged = usual.endswith('bow')
    fitting = [item for item in weapons if item.name.lower() in mastered and fights_well_with(character, item.weapon)
               and ('ranged' in item.weapon.weapon_type) == is_ranged]
    return fitting[0].name if fitting else usual


def basic_gear(character):
    """(armor, main hand, off hand, spare weapon) by name, each None if there is none."""
    name, nimble = class_of(character), is_nimble(character)
    armor, main, off, spare = (NIMBLE if nimble else STRONG).get(name) or BASIC_GEAR.get(name, BASIC_GEAR['fighter'])
    stats = character.stats
    if name == 'barbarian' and stats.dexterity_modifier + stats.constitution_modifier < 4:
        armor = MEDIUM  # better than bare skin
    return armor and _by_level(armor, character.level or 1), _own_weapon(character, main), off, spare


def _equip_basics(character):
    armor, main, off, spare = basic_gear(character)
    found = {item.name: item for item in Item.objects.filter(
        name__in=[n for n in (armor, main, off, spare) if n], is_magical=False).select_related('weapon', 'armor')}
    weapon = getattr(found.get(main), 'weapon', None)
    if weapon and weapon.two_handed or off == 'Dagger' and weapon and not weapon.light:
        off = None
    for name, slot in ((armor, 'armor'), (main, 'main_hand'), (off, 'off_hand')):
        if name in found:
            CharacterItem.objects.create(character=character, item=found[name])
            equip_item(character, found[name], slot)
    if spare in found and spare != main:
        CharacterItem.objects.create(character=character, item=found[spare])


def copy_for_run(original):
    """A rested copy of the character, with basic equipment."""
    twin = copy.copy(Character.objects.select_related('character_class').get(pk=original.pk))
    twin.pk, twin.is_run_copy, twin._state = None, True, copy.copy(twin._state)
    twin._state.adding = True
    # All at once, because saving one by one would set off what happens to new characters
    Character.all_objects.bulk_create([twin])

    for model in (CharacterClassLevel, CharacterProficiency, CharacterFeature, CharacterSpell, CharacterResistance,
                  CharacterFeat):
        rows = list(model.objects.filter(character_id=original.pk))
        for row in rows:
            row.pk, row.character_id = None, twin.pk
            row._state.adding = True
        model.objects.bulk_create(rows)

    twin = Character.all_objects.select_related('character_class').get(pk=twin.pk)
    stats = getattr(original, 'stats', None)
    if stats:
        stats = type(stats).objects.get(pk=stats.pk)
        stats.pk, stats.character = None, twin
        stats._state.adding = True
        stats.hit_points, stats.hit_dice_used = stats.max_hit_points, 0
        stats.expended_spell_slots, stats.created_spell_slots = {}, {}
        stats.ki_points_used = stats.sorcery_points_used = stats.exhaustion_level = 0
        type(stats).objects.bulk_create([stats])
        twin = Character.all_objects.select_related('character_class', 'stats').get(pk=twin.pk)
        _equip_basics(twin)
        apply_item_effects(twin)
    return twin


def clean_up(user):
    """Delete the copies of this player's finished runs, unless one of their fights is still there to look at."""
    Character.all_objects.filter(user=user, is_run_copy=True, combat_participations__isnull=True).exclude(
        gauntlet_snapshots__run__status__in=ONGOING).delete()
