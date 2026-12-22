"""
Condition immunities of the SRD 5.2.1 monsters, by monster.

Monsters that go by an older name here (such as Androsphinx) have the immunities of the
SRD 5.2.1 monster that replaced them (Sphinx of Valor). See ATTRIBUTION.md for the source.
"""
import re

CONDITION_IMMUNITIES = {
    'Adult Green Dragon': ('poisoned',),
    'Air Elemental': (
        'exhaustion', 'grappled', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'unconscious',
    ),
    'Ancient Green Dragon': ('poisoned',),
    'Androsphinx': ('charmed', 'frightened'),
    'Animated Armor': ('charmed', 'deafened', 'exhaustion', 'frightened', 'paralyzed', 'petrified', 'poisoned'),
    'Archmage': ('charmed',),
    'Azer': ('poisoned',),
    'Balor': ('charmed', 'frightened', 'poisoned'),
    'Barbed Devil': ('poisoned',),
    'Bearded Devil': ('frightened', 'poisoned'),
    'Black Pudding': ('charmed', 'deafened', 'exhaustion', 'frightened', 'grappled', 'prone', 'restrained'),
    'Bone Devil': ('poisoned',),
    'Chain Devil': ('poisoned',),
    'Chuul': ('poisoned',),
    'Clay Golem': ('charmed', 'exhaustion', 'frightened', 'paralyzed', 'petrified', 'poisoned'),
    'Cloaker': ('frightened',),
    'Cockatrice': ('petrified',),
    'Death Dog': ('blinded', 'charmed', 'deafened', 'frightened', 'stunned', 'unconscious'),
    'Deva': ('charmed', 'exhaustion', 'frightened'),
    'Doppelganger': ('charmed',),
    'Dretch': ('poisoned',),
    'Dust Mephit': ('exhaustion', 'poisoned'),
    'Earth Elemental': ('exhaustion', 'paralyzed', 'petrified', 'poisoned', 'unconscious'),
    'Erinyes': ('poisoned',),
    'Ettin': ('blinded', 'charmed', 'deafened', 'frightened', 'stunned', 'unconscious'),
    'Fire Elemental': (
        'exhaustion', 'grappled', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'unconscious',
    ),
    'Flesh Golem': ('charmed', 'exhaustion', 'frightened', 'paralyzed', 'petrified', 'poisoned'),
    'Flying Sword': ('charmed', 'deafened', 'exhaustion', 'frightened', 'paralyzed', 'petrified', 'poisoned'),
    'Gargoyle': ('exhaustion', 'petrified', 'poisoned'),
    'Gelatinous Cube': ('blinded', 'charmed', 'deafened', 'exhaustion', 'frightened', 'prone'),
    'Ghast': ('charmed', 'exhaustion', 'poisoned'),
    'Ghost': (
        'charmed', 'exhaustion', 'frightened', 'grappled', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained',
    ),
    'Ghoul': ('charmed', 'exhaustion', 'poisoned'),
    'Gibbering Mouther': ('prone',),
    'Glabrezu': ('poisoned',),
    'Gorgon': ('exhaustion', 'petrified'),
    'Gray Ooze': ('blinded', 'charmed', 'deafened', 'exhaustion', 'frightened', 'grappled', 'prone', 'restrained'),
    'Green Dragon Wyrmling': ('poisoned',),
    'Guardian Naga': ('charmed', 'paralyzed', 'poisoned', 'restrained'),
    'Gynosphinx': ('charmed', 'frightened'),
    'Hezrou': ('poisoned',),
    'Homunculus': ('charmed', 'poisoned'),
    'Horned Devil': ('poisoned',),
    'Hydra': ('blinded', 'charmed', 'deafened', 'frightened', 'stunned', 'unconscious'),
    'Ice Devil': ('poisoned',),
    'Ice Mephit': ('exhaustion', 'poisoned'),
    'Imp': ('poisoned',),
    'Invisible Stalker': (
        'exhaustion', 'grappled', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'unconscious',
    ),
    'Iron Golem': ('charmed', 'exhaustion', 'frightened', 'paralyzed', 'petrified', 'poisoned'),
    'Knight': ('frightened',),
    'Kraken': ('frightened', 'grappled', 'paralyzed', 'restrained'),
    'Lemure': ('charmed', 'frightened', 'poisoned'),
    'Lich': ('charmed', 'exhaustion', 'frightened', 'paralyzed', 'poisoned'),
    'Magma Mephit': ('exhaustion', 'poisoned'),
    'Marilith': ('poisoned',),
    'Mimic': ('prone',),
    'Minotaur Skeleton': ('exhaustion', 'poisoned'),
    'Mummy': ('charmed', 'exhaustion', 'frightened', 'paralyzed', 'poisoned'),
    'Mummy Lord': ('charmed', 'exhaustion', 'frightened', 'paralyzed', 'poisoned'),
    'Nalfeshnee': ('frightened', 'poisoned'),
    'Night Hag': ('charmed',),
    'Ochre Jelly': ('charmed', 'deafened', 'exhaustion', 'frightened', 'grappled', 'prone', 'restrained'),
    'Ogre Zombie': ('exhaustion', 'poisoned'),
    'Pit Fiend': ('poisoned',),
    'Planetar': ('charmed', 'exhaustion', 'frightened'),
    'Quasit': ('poisoned',),
    'Rakshasa': ('charmed', 'frightened'),
    'Rug of Smothering': ('charmed', 'deafened', 'exhaustion', 'frightened', 'paralyzed', 'petrified', 'poisoned'),
    'Shadow': (
        'exhaustion', 'frightened', 'grappled', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'unconscious',
    ),
    'Shambling Mound': ('deafened', 'exhaustion'),
    'Shield Guardian': ('charmed', 'exhaustion', 'frightened', 'paralyzed', 'petrified', 'poisoned'),
    'Shrieker': ('blinded', 'charmed', 'deafened', 'frightened'),
    'Skeleton': ('exhaustion', 'poisoned'),
    'Solar': ('charmed', 'exhaustion', 'frightened', 'poisoned'),
    'Specter': (
        'charmed', 'exhaustion', 'grappled', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'unconscious',
    ),
    'Spirit Naga': ('charmed', 'poisoned'),
    'Steam Mephit': ('exhaustion', 'poisoned'),
    'Stone Golem': ('charmed', 'exhaustion', 'frightened', 'paralyzed', 'petrified', 'poisoned'),
    'Swarm of Bats': (
        'charmed', 'frightened', 'grappled', 'paralyzed', 'petrified', 'prone', 'restrained', 'stunned',
    ),
    'Swarm of Crawling Claws': (
        'charmed', 'exhaustion', 'frightened', 'grappled', 'incapacitated', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'stunned',
    ),
    'Swarm of Insects': (
        'charmed', 'frightened', 'grappled', 'paralyzed', 'petrified', 'prone', 'restrained', 'stunned',
    ),
    'Swarm of Poisonous Snakes': (
        'charmed', 'frightened', 'grappled', 'paralyzed', 'petrified', 'prone', 'restrained', 'stunned',
    ),
    'Swarm of Quippers': (
        'charmed', 'frightened', 'grappled', 'paralyzed', 'petrified', 'prone', 'restrained', 'stunned',
    ),
    'Swarm of Rats': (
        'charmed', 'frightened', 'grappled', 'paralyzed', 'petrified', 'prone', 'restrained', 'stunned',
    ),
    'Swarm of Ravens': (
        'charmed', 'frightened', 'grappled', 'paralyzed', 'petrified', 'prone', 'restrained', 'stunned',
    ),
    'Tarrasque': ('charmed', 'deafened', 'frightened', 'paralyzed', 'poisoned'),
    'Unicorn': ('charmed', 'paralyzed', 'poisoned'),
    'Vampire Familiar': ('charmed',),
    'Violet Fungus': ('blinded', 'charmed', 'deafened', 'frightened'),
    'Vrock': ('poisoned',),
    'Warhorse Skeleton': ('exhaustion', 'poisoned'),
    'Water Elemental': (
        'exhaustion', 'grappled', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'unconscious',
    ),
    'Wight': ('exhaustion', 'poisoned'),
    "Will-o'-Wisp": (
        'exhaustion', 'grappled', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'unconscious',
    ),
    'Wraith': (
        'charmed', 'exhaustion', 'grappled', 'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'unconscious',
    ),
    'Xorn': ('paralyzed', 'petrified', 'poisoned'),
    'Young Green Dragon': ('poisoned',),
    'Zombie': ('exhaustion', 'poisoned'),
}


def _key(name):
    """Compare names without regard to case, spaces or punctuation."""
    return re.sub(r'[^a-z]', '', name.lower())


def add_condition_immunities(enemies, condition_model, immunity_model, using='default'):
    """
    Give the monsters in `enemies` their official condition immunities. Only adds missing ones,
    so it is safe to repeat and keeps immunities entered by hand. Returns how many were added.
    The models are arguments so that a migration can pass its own versions of them.
    """
    wanted = {_key(name): conditions for name, conditions in CONDITION_IMMUNITIES.items()}
    matches = [(pk, wanted[_key(name)]) for pk, name in enemies.values_list('pk', 'name') if _key(name) in wanted]
    if not matches:
        return 0

    condition_ids = {}
    for pk, name in condition_model.objects.using(using).order_by('-pk').values_list('pk', 'name'):
        condition_ids[name.lower()] = pk
    for name in {name for _, names in matches for name in names} - condition_ids.keys():
        condition_ids[name] = condition_model.objects.using(using).create(name=name).pk

    existing = {
        (enemy_id, name.lower())
        for enemy_id, name in immunity_model.objects.using(using)
        .filter(enemy_id__in=[pk for pk, _ in matches])
        .values_list('enemy_id', 'condition__name')
    }
    new = [
        immunity_model(enemy_id=pk, condition_id=condition_ids[name])
        for pk, names in matches for name in names if (pk, name) not in existing
    ]
    immunity_model.objects.using(using).bulk_create(new)
    return len(new)
