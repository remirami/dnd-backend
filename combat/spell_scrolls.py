"""
Spell Scrolls (SRD 5.2.1).

The rules have a scroll for each spell. Here a scroll has a level, and its owner chooses the spell that's on
it outside of fights: CharacterItem.scroll_spells has one name for each scroll of a stack, as far as chosen.
Only someone with the spell on their class's list can read it. The level of the scroll decides the save DC
and the attack bonus, and a spell of a higher level than the reader can cast needs an ability check.

item_spells.py offers scrolls next to the spells of wands and staffs, with `ScrollSpell` in place of `ItemSpell`.
"""
import re

from combat import lasting_spells
from combat.utils import roll_d20
from spells.srd_spells import load_srd_spells, srd_spell

FAMILY = 'Spell Scroll'
EFFECT = "Cast the spell on it without a spell slot. Choose the spell, from your class's list, in the inventory"
# By the level of the spell
DC = (13, 13, 13, 15, 15, 17, 17, 18, 18, 19)
ATTACK_BONUS = (5, 5, 5, 7, 7, 9, 9, 10, 10, 11)


def level_of(item):
    """The level of the spells that fit on this scroll. A cantrip is 0."""
    digits = re.search(r'\d+', item.name)
    return int(digits.group()) if digits else 0


def spells_on(row):
    """The spells on a stack of scrolls, one name for each that has one."""
    return list(row.scroll_spells or [])[:row.quantity]


def _classes(character):
    """The character's classes and their levels."""
    from characters.multiclassing import _get_class_levels
    levels = {entry.character_class.name.lower(): entry.level for entry in _get_class_levels(character)}
    if not levels and character.character_class:
        levels[character.character_class.name.lower()] = character.level or 1
    return levels


def all_spells(level):
    """The names of all spells of this level."""
    return [spell['name'] for spell in load_srd_spells() if spell['level'] == level]


def readable_spells(character, level):
    """The names of the spells of this level that the character can read from a scroll."""
    own = set(_classes(character))
    return sorted(spell['name'] for spell in load_srd_spells()
                  if spell['level'] == level and own & {name.lower() for name in spell['classes']})


def _highest_level(character):
    """The highest level of spell that the character has slots for."""
    from campaigns.utils import calculate_spell_slots
    stats = getattr(character, 'stats', None)
    slots = stats.spell_slots if stats and isinstance(stats.spell_slots, dict) else {}
    levels = [int(level) for level, count in slots.items() if str(level).isdigit() and int(count or 0) > 0]
    if not levels:
        levels = [int(level) for name, own in _classes(character).items()
                  for level, count in calculate_spell_slots(name, own).items() if count]
    return max(levels, default=0)


def check_dc(creature, level):
    """The DC of the ability check to cast a spell that's too difficult for the reader, or None."""
    return 10 + level if level > _highest_level(creature.character) else None


def _casting_modifier(creature, spell_name):
    """The best spellcasting modifier among the reader's classes that have the spell."""
    from characters.multiclassing import SPELLCASTING_CLASSES
    spell = srd_spell(spell_name)
    having = {name.lower() for name in spell['classes']} if spell else set()
    return max((creature.get_ability_modifier(SPELLCASTING_CLASSES[name.title()][:3].upper())
                for name in _classes(creature.character)
                if name in having and name.title() in SPELLCASTING_CLASSES), default=0)


class ScrollSpell:
    """The spell on a scroll that a creature carries. `row` is None for one that was read before, and still goes on."""

    size = reach = None

    def __init__(self, creature, row, spell_name, level):
        self.creature, self.row, self.spell_name, self.level = creature, row, spell_name, level
        self.dc, self.attack_bonus = DC[level], ATTACK_BONUS[level]

    def problem(self):
        return None if self.row else f'{self.creature.get_name()} has no more scrolls of {self.spell_name}.'

    def misread(self):
        """The ability check for a difficult spell. Returns the words for the log if it fails, and the scroll is lost."""
        dc = check_dc(self.creature, self.level)
        if not dc:
            return None
        total = roll_d20()[0] + _casting_modifier(self.creature, self.spell_name)
        if total >= dc:
            lasting_spells._log(self.creature.combat_session, self.creature,
                                f'📜 {self.creature.get_name()} masters the scroll of {self.spell_name} ({total} vs DC {dc}).')
            return None
        self._crumble()
        return (f'📜 {self.creature.get_name()} fails to master the scroll of {self.spell_name} ({total} vs DC {dc}), '
                f'and the spell disappears from it.')

    def interrupt(self):
        """A Counterspell doesn't cost the scroll."""

    def pay(self):
        self._crumble()
        if self.spell_name.lower() in lasting_spells.REPEATABLE:
            self.creature.feature_uses = {**(self.creature.feature_uses or {}), 'read_scroll': {
                'item_id': self.row.item_id, 'item': self.row.item.name, 'spell': self.spell_name, 'level': self.level}}
            self.creature.save(update_fields=['feature_uses'])
        return None

    def _crumble(self):
        left = spells_on(self.row)
        left.remove(next(name for name in left if name.lower() == self.spell_name.lower()))
        if self.row.quantity <= 1:
            self.row.delete()
            return
        self.row.scroll_spells, self.row.quantity = left, self.row.quantity - 1
        self.row.save(update_fields=['scroll_spells', 'quantity'])


def _rows(creature):
    if not creature.character_id:
        return []
    owned = creature.character.character_items
    if 'character_items' in getattr(creature.character, '_prefetched_objects_cache', {}):
        return [row for row in owned.all() if row.item.family == FAMILY and spells_on(row)]
    return [row for row in owned.filter(item__family=FAMILY).select_related('item') if spells_on(row)]


def _still_going(creature):
    """The spell from a scroll that the creature can use again, such as Call Lightning. The scroll itself is gone."""
    read = (creature.feature_uses or {}).get('read_scroll') if isinstance(creature.feature_uses, dict) else None
    again = lasting_spells.repeatable_spell(creature) if read else None
    return read if again and again['spell'] == read['spell'].lower() else None


def find(creature, item_id, spell_name):
    """The spell on one of the creature's scrolls, or None."""
    wanted = spell_name.strip().lower()
    for row in _rows(creature):
        name = next((name for name in spells_on(row) if name.lower() == wanted), None)
        if row.item_id == item_id and name:
            return ScrollSpell(creature, row, name, level_of(row.item))
    read = _still_going(creature)
    if read and read['item_id'] == item_id and read['spell'].lower() == wanted:
        return ScrollSpell(creature, None, read['spell'], read['level'])
    return None


def available(creature):
    """The spells on the creature's scrolls, in the form of the spells of other items."""
    found = []
    for row in _rows(creature):
        names, level = spells_on(row), level_of(row.item)
        for name in sorted(set(names)):
            found.append(_shown(row.item_id, row.item.name, name, level, names.count(name), check_dc(creature, level)))
    read = _still_going(creature)
    if read and not any(one['item_id'] == read['item_id'] and one['name'] == read['spell'] for one in found):
        found.append(_shown(read['item_id'], read['item'], read['spell'], read['level'], 0, None))
    return found


def _shown(item_id, item, name, level, count, dc):
    return {
        'item_id': item_id, 'item': item, 'charges': 0, 'max_charges': 0, 'can_break': False, 'name': name,
        'level': level, 'costs': {level: 0}, 'once_a_day': False, 'used': not count, 'save_dc': DC[level],
        'attack_bonus': ATTACK_BONUS[level], 'area_size': None, 'reach': None, 'scrolls': count, 'check_dc': dc,
    }


def choose(character, row, spell_name):
    """Put a spell on a scroll of the stack that has none yet. Raises ValueError if that's not possible."""
    chosen = spells_on(row)
    if len(chosen) >= row.quantity:
        raise ValueError('There is a spell on each of these scrolls already')
    spell = next((name for name in readable_spells(character, level_of(row.item))
                  if name.lower() == str(spell_name or '').strip().lower()), None)
    if not spell:
        raise ValueError(f"{character.name} can't read that spell from this scroll")
    row.scroll_spells = [*chosen, spell]
    row.save(update_fields=['scroll_spells'])
    return spell
