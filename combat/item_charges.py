"""
The charges of wands, staffs and other magic items (SRD 5.2.1).

What an item has spent is kept in CharacterItem.spent: 'charges' for its charges, and the key of each
power that works once per day. Items regain charges at dawn. Here that's after a long rest and after
a fight, which is also when spell slots come back.
"""
import random
import re

from django.db import IntegrityError, transaction

# What becomes of an item when a 1 is rolled after its last charge: a plain item, or nothing (None)
FRAGILE = {
    'Rod of Resurrection': None,
    'Staff of Charming': None,
    'Staff of Fire': None,
    'Staff of Frost': None,
    'Staff of Healing': None,
    'Staff of Power': 'Quarterstaff +2',
    'Staff of Striking': 'Quarterstaff',
    'Staff of Swarming Insects': None,
    'Staff of the Woodlands': 'Quarterstaff',
    'Wand of Binding': None,
    'Wand of Fear': None,
    'Wand of Fireballs': None,
    'Wand of Lightning Bolts': None,
    'Wand of Magic Missiles': None,
    'Wand of Paralysis': None,
    'Wand of Polymorph': None,
    'Wand of Web': None,
}
# What a 20 gives back then
LUCKY = {'Staff of Power': '1d8 + 2', 'Staff of the Magi': '1d12 + 1'}


def _roll(formula):
    """Roll dice written as in the rules, such as '1d6 + 1' or just '3'."""
    dice = re.fullmatch(r'(?:(\d+)d(\d+))?\s*\+?\s*(\d+)?', formula.strip())
    count, sides, more = (int(part or 0) for part in dice.groups())
    return sum(random.randint(1, sides) for _ in range(count)) + more


def _spent(row):
    return row.spent if isinstance(row.spent, dict) else {}


def maximum(row):
    """How many charges the item has when it's full."""
    return getattr(getattr(row.item, 'magicitem', None), 'charges', None) or 0


def left(row):
    return max(0, maximum(row) - int(_spent(row).get('charges', 0)))


def is_used(row, power):
    """Whether a power that works once per day was used since dawn."""
    return bool(_spent(row).get(power))


def use_up(row, power):
    row.spent = {**_spent(row), power: 1}
    row.save(update_fields=['spent'])


def spend(row, cost):
    """Spend charges. Returns what happens to the item if they were its last ones, or None."""
    if not cost:
        return None
    row.spent = {**_spent(row), 'charges': int(_spent(row).get('charges', 0)) + cost}
    row.save(update_fields=['spent'])
    item, family = row.item.name, row.item.family
    if left(row) or (family not in FRAGILE and family not in LUCKY):
        return None
    roll = random.randint(1, 20)
    if roll == 20 and family in LUCKY:
        regained = min(_roll(LUCKY[family]), maximum(row))
        row.spent = {**_spent(row), 'charges': maximum(row) - regained}
        row.save(update_fields=['spent'])
        return f'{item} spent its last charge, but regains {regained} (rolled a 20).'
    if roll > 1 or family not in FRAGILE:
        return f'{item} spent its last charge (rolled {roll}: it holds).'
    remains = _break(row, FRAGILE[family])
    return f"💥 {item} spent its last charge and {f'becomes a {remains}' if remains else 'is destroyed'} (rolled a 1)."


def _break(row, remains):
    """Destroy one item, or turn it into a plain one. Returns the name of what's left."""
    from items.models import Item
    plain = Item.objects.filter(name=remains).first() if remains else None
    if plain and row.quantity == 1:
        try:
            with transaction.atomic():
                row.item, row.is_attuned, row.spent = plain, False, {}
                row.save(update_fields=['item', 'is_attuned', 'spent'])
            return plain.name
        except IntegrityError:  # the owner has a plain one in the same place already
            row.refresh_from_db()
    if row.quantity > 1:
        row.quantity, row.spent = row.quantity - 1, {}
        row.save(update_fields=['quantity', 'spent'])
    else:
        row.delete()
    return None


def dawn(character):
    """A new day: the character's items regain charges, and their once-a-day powers."""
    for row in character.character_items.exclude(spent={}).select_related('item__magicitem'):
        magic = getattr(row.item, 'magicitem', None)
        spent = int(_spent(row).get('charges', 0))
        if spent and magic and magic.recharge:
            spent = max(0, spent - _roll(magic.recharge))
        row.spent = {'charges': spent} if spent else {}
        row.save(update_fields=['spent'])
