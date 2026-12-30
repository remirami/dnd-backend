"""
Which species, backgrounds, feats and items new choices are limited to: the ones in SRD 5.2.

Other content stays in the database, because existing characters keep what they have. It just
isn't offered any more.
"""
import re

from django.db.models import Q

from items.srd_items import RENAMED_ITEMS

SPECIES = ['Dragonborn', 'Dwarf', 'Elf', 'Gnome', 'Goliath', 'Halfling', 'Human', 'Orc', 'Tiefling']
BACKGROUNDS = ['Acolyte', 'Criminal', 'Sage', 'Soldier']
FEATS = [
    'Ability Score Improvement', 'Alert', 'Archery', 'Boon of Combat Prowess', 'Boon of Dimensional Travel',
    'Boon of Fate', 'Boon of Irresistible Offense', 'Boon of Spell Recall', 'Boon of the Night Spirit',
    'Boon of Truesight', 'Defense', 'Grappler', 'Great Weapon Fighting', 'Magic Initiate', 'Savage Attacker',
    'Skilled', 'Two-Weapon Fighting', 'Two Weapon Fighting',
]
# Items are the other way around: these are known not to be in SRD 5.2. Gear made by hand, such as
# a campaign's own magic item, isn't affected.
NON_SRD_ITEMS = [
    'Axespear', 'Barge Pole', 'Bladed Scarf', 'Blunderbuss', 'Bolas', 'Chain Hook', 'Chakram', 'Climbing Adze',
    'Clockwork Crossbow', 'Club Shield', 'Double Axe', 'Dwarven Arquebus', 'Dwarven Axe',
    'Dwarven Revolving Musket', 'Elven Dueling Blade', 'Granite Fist', 'Hand Trebuchet', 'Joining Dirks',
    'Khopesh', 'Light Pick', 'Pneumatic War Pick', 'Shashka', 'Shotel', 'Stone Rake', 'Temple Sword', 'Whipsaw',
    'Wormsilk Net', 'Wormsilk Whip', 'Wrist Knife',
    # Older names, for where the item under its official name was there already
    *RENAMED_ITEMS,
]


def _named(names):
    """Match any of the names, also as "Elf (2024)"."""
    return Q(name__iregex=rf"^({'|'.join(re.escape(name) for name in names)})( \(2024\))?$")


def srd_species(queryset):
    return queryset.filter(_named(SPECIES), source_ruleset__in=['2024', 'all'])


def srd_backgrounds(queryset):
    return queryset.filter(_named(BACKGROUNDS), source_ruleset__in=['2024', 'all'])


def srd_feats(queryset):
    return queryset.filter(_named(FEATS))


# Starting equipment uses names from the 2014 rules
STARTING_GEAR = {
    'leather': 'Leather Armor',
    'plate': 'Plate Armor',
    'hand axe': 'Handaxe',
    'arrow': 'Arrows',
    'crossbow bolt': 'Bolts',
    'sling bullet': 'Sling Bullets',
    'blowgun needle': 'Needles',
    'arcane focus': 'Arcane Focus (Crystal)',
    'druidic focus': 'Druidic Focus (Sprig of Mistletoe)',
    'holy symbol': 'Holy Symbol (Amulet)',
}


def find_starting_gear(name):
    """The ordinary item that a new character gets for this name, or None."""
    from items.models import Item
    ordinary = Item.objects.filter(is_magical=False)
    names = [STARTING_GEAR.get(name.lower()), name]
    return next((item for n in names if n and (item := ordinary.filter(name__iexact=n).first())), None)


def srd_items(queryset):
    return queryset.exclude(_named(NON_SRD_ITEMS))
