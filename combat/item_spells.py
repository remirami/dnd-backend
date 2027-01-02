"""
Spells cast from wands, staffs and other magic items (SRD 5.2.1).

They cost charges, or work once per day, in place of a spell slot, and their caster doesn't need to
know them. Otherwise they work like any spell: the same action, range and concentration.
SpellCast in spell_casting.py asks `find` for the spell and calls `pay` once it's cast.
"""
from combat import item_charges, magic_gear, spell_scrolls


class Spell:
    """One spell of an item. Each level above the first costs one more charge, up to `highest`."""

    def __init__(self, name, level, cost, highest=None, size=None, reach=None):
        self.name, self.level, self.cost, self.highest = name, level, cost, highest or level
        self.size, self.reach = size, reach  # in feet, where the item's differ from the spell's

    def costs(self):
        return {level: self.cost + level - self.level for level in range(self.level, self.highest + 1)}


ONCE_A_DAY = 'once a day'

# By the family of the item: its save DC (None for the caster's own) and its spells
SPELLS = {
    'Circlet of Blasting': (None, [Spell('Scorching Ray', 2, ONCE_A_DAY)]),
    'Cube of Force': (17, [Spell('Mage Armor', 1, 1), Spell('Resilient Sphere', 4, 4), Spell('Wall of Force', 5, 5)]),
    'Eyes of Charming': (13, [Spell('Charm Person', 1, 1, highest=3)]),
    'Necklace of Fireballs': (15, [Spell('Fireball', 3, 1, highest=7, reach=60)]),
    'Ring of Animal Influence': (13, [Spell('Animal Friendship', 1, 1)]),
    'Ring of Telekinesis': (None, [Spell('Telekinesis', 5, 0)]),
    'Rod of Resurrection': (None, [Spell('Heal', 6, 1)]),
    'Staff of Charming': (None, [Spell('Charm Person', 1, 1), Spell('Command', 1, 1)]),
    'Staff of Fire': (None, [Spell('Burning Hands', 1, 1), Spell('Fireball', 3, 3), Spell('Wall of Fire', 4, 4)]),
    'Staff of Frost': (None, [
        Spell('Cone of Cold', 5, 5), Spell('Fog Cloud', 1, 1), Spell('Ice Storm', 4, 4), Spell('Wall of Ice', 6, 4)]),
    'Staff of Healing': (None, [
        Spell('Cure Wounds', 1, 1, highest=4), Spell('Lesser Restoration', 2, 2), Spell('Mass Cure Wounds', 5, 5)]),
    'Staff of Power': (None, [
        Spell('Cone of Cold', 5, 5), Spell('Fireball', 5, 5), Spell('Globe of Invulnerability', 6, 6),
        Spell('Hold Monster', 5, 5), Spell('Levitate', 2, 2), Spell('Lightning Bolt', 5, 5),
        Spell('Magic Missile', 1, 1), Spell('Ray of Enfeeblement', 2, 1), Spell('Wall of Force', 5, 5)]),
    'Staff of Swarming Insects': (None, [Spell('Giant Insect', 4, 4), Spell('Insect Plague', 5, 5)]),
    'Staff of the Magi': (None, [
        Spell('Conjure Elemental', 5, 7), Spell('Dispel Magic', 3, 3), Spell('Enlarge/Reduce', 2, 0),
        Spell('Fireball', 7, 7), Spell('Flaming Sphere', 2, 2), Spell('Ice Storm', 4, 4), Spell('Invisibility', 2, 2),
        Spell('Lightning Bolt', 7, 7), Spell('Protection from Evil and Good', 1, 0), Spell('Telekinesis', 5, 5),
        Spell('Wall of Fire', 4, 4), Spell('Web', 2, 2)]),
    'Staff of the Woodlands': (None, [
        Spell('Animal Friendship', 1, 1), Spell('Barkskin', 2, 2), Spell('Wall of Thorns', 6, 6)]),
    'Trident of Fish Command': (15, [Spell('Dominate Beast', 4, 1)]),
    'Wand of Binding': (17, [Spell('Hold Monster', 5, 5), Spell('Hold Person', 2, 2)]),
    'Wand of Fear': (15, [Spell('Command', 1, 1), Spell('Fear', 3, 3, size=60)]),
    'Wand of Fireballs': (15, [Spell('Fireball', 3, 1, highest=5)]),
    'Wand of Lightning Bolts': (15, [Spell('Lightning Bolt', 3, 1, highest=5)]),
    'Wand of Magic Missiles': (None, [Spell('Magic Missile', 1, 1, highest=3)]),
    'Wand of Polymorph': (15, [Spell('Polymorph', 4, 1)]),
    'Wand of Web': (13, [Spell('Web', 2, 1)]),
}
# The bonus to hit of items that don't use the caster's own
ATTACK_BONUS = {'Circlet of Blasting': 5}


class ItemSpell:
    """A spell at one level from an item that a creature holds."""

    def __init__(self, row, spell, level):
        self.row, self.spell, self.level = row, spell, level
        self.daily = spell.cost == ONCE_A_DAY
        self.cost = 0 if self.daily else spell.costs()[level]
        self.dc = SPELLS[row.item.family][0]
        self.attack_bonus = ATTACK_BONUS.get(row.item.family)
        self.size, self.reach = spell.size, spell.reach

    def problem(self):
        """Why the item can't cast it now, or None."""
        name = self.row.item.name
        if self.daily and item_charges.is_used(self.row, self.spell.name):
            return f'{name} can cast {self.spell.name} again after a long rest.'
        charges = item_charges.left(self.row)
        if self.cost > charges:
            return f"{name} has {charges} charge{'' if charges == 1 else 's'} left, and this takes {self.cost}."
        return None

    def misread(self):
        """Only scrolls can be too difficult."""

    def interrupt(self):
        """A Counterspell costs the charges all the same."""
        return self.pay()

    def pay(self):
        """Returns what happens to the item if that was its last charge, or None."""
        if self.daily:
            item_charges.use_up(self.row, self.spell.name)
            return None
        return item_charges.spend(self.row, self.cost)


def find(creature, item_id, spell_name, level):
    """The spell from an item that the creature holds, or None if the item doesn't have it."""
    for row in magic_gear.worn(creature):
        if row.item_id != item_id or row.item.family not in SPELLS:
            continue
        for spell in SPELLS[row.item.family][1]:
            wanted = level or spell.level
            if spell.name.lower() == spell_name.strip().lower() and spell.level <= wanted <= spell.highest:
                return ItemSpell(row, spell, wanted)
    return spell_scrolls.find(creature, item_id, spell_name)


def available(creature):
    """The spells of the items that a creature holds, for the website."""
    rows = [row for row in magic_gear.worn(creature) if row.item.family in SPELLS]
    scrolls = spell_scrolls.available(creature)
    if not rows and not scrolls:
        return []
    from spells.models import Spell as LibrarySpell
    from spells.serializers import SpellSerializer
    names = {spell.name for row in rows for spell in SPELLS[row.item.family][1]} | {spell['name'] for spell in scrolls}
    library = {spell.name: SpellSerializer(spell).data for spell in LibrarySpell.objects.filter(name__in=names)}
    found = []
    for row in rows:
        dc, spells = SPELLS[row.item.family]
        for spell in spells:
            daily = spell.cost == ONCE_A_DAY
            found.append({
                'item_id': row.item_id,
                'item': row.item.name,
                'charges': item_charges.left(row),
                'max_charges': item_charges.maximum(row),
                'can_break': row.item.family in item_charges.FRAGILE,
                'name': spell.name,
                'level': spell.level,
                'costs': {spell.level: 0} if daily else spell.costs(),
                'once_a_day': daily,
                'used': daily and item_charges.is_used(row, spell.name),
                'save_dc': dc or creature.get_spell_save_dc() or 13,
                'attack_bonus': ATTACK_BONUS.get(row.item.family),
                'area_size': spell.size,
                'reach': spell.reach,
                'scrolls': None,
                'check_dc': None,
                'spell_details': library.get(spell.name),
            })
    return found + [{**spell, 'spell_details': library.get(spell['name'])} for spell in scrolls]
