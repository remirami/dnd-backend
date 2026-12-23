"""
Bring existing SRD 5.2 characters up to date with campaigns/data/srd_5_2_classes.json.

Features get their official name and text, and missing ones are added. Choices that were made
stay, and features that aren't in the SRD 5.2 are left alone. 2014 characters aren't touched.
"""
from campaigns.class_features_data import (
    get_all_features_up_to_level,
    get_all_subclass_features_up_to_level,
)
from campaigns.srd_classes import DATA, RENAMED_SUBCLASSES, grant_feature

RENAMED_FEATURES = {
    'Monk': {"Monk's Discipline": "Monk's Focus", 'Monastic Tradition': 'Monk Subclass'},
    'Barbarian': {'Primal Path': 'Barbarian Subclass'},
    'Bard': {'Bard College': 'Bard Subclass'},
    'Cleric': {'Divine Domain': 'Cleric Subclass'},
    'Druid': {'Druid Circle': 'Druid Subclass', 'Circle Spells': 'Circle of the Land Spells'},
    'Fighter': {'Martial Archetype': 'Fighter Subclass'},
    'Paladin': {'Sacred Oath': 'Paladin Subclass'},
    'Ranger': {'Ranger Archetype': 'Ranger Subclass', 'Multiattack': "Superior Hunter's Prey"},
    'Rogue': {'Roguish Archetype': 'Rogue Subclass'},
    'Sorcerer': {'Sorcerous Origin': 'Sorcerer Subclass'},
    'Warlock': {'Otherworldly Patron': 'Warlock Subclass'},
    'Wizard': {'Arcane Tradition': 'Wizard Subclass'},
}


def _classes(character):
    """[(class name, level, subclass)] of a character."""
    rows = list(character.class_levels.select_related('character_class'))
    if len(rows) > 1:
        return [(row.character_class.name.title(), row.level, row.subclass) for row in rows]
    if not character.character_class:
        return []
    subclass = character.subclass or (rows[0].subclass if rows else None)
    return [(character.character_class.name.title(), character.level, subclass)]


def update_character(character):
    if character.subclass in RENAMED_SUBCLASSES:
        character.subclass = RENAMED_SUBCLASSES[character.subclass]
        character.save(update_fields=['subclass'])
    for row in character.class_levels.filter(subclass__in=RENAMED_SUBCLASSES):
        row.subclass = RENAMED_SUBCLASSES[row.subclass]
        row.save(update_fields=['subclass'])

    features = character.features.filter(feature_type='class')
    for class_name, level, subclass in _classes(character):
        for old, new in RENAMED_FEATURES.get(class_name, {}).items():
            if not features.filter(name=new).exists():
                features.filter(name=old).update(name=new)
        gained = [(class_name, get_all_features_up_to_level(class_name, level, '2024'))]
        if subclass:
            gained.append((subclass, get_all_subclass_features_up_to_level(subclass, level, '2024')))
        for source, by_level in gained:
            for gained_at, entries in by_level.items():
                for entry in entries:
                    feature = grant_feature(character, entry, f'{source} Level {gained_at}')
                    changed = {'description': entry['description']}
                    if feature.options and not entry.get('options'):
                        changed.update(options=[])  # The SRD 5.2 has no choice here
                    features.filter(pk=feature.pk).update(**changed)
        for selector in features.filter(name=f'{class_name} Subclass'):
            selection = [RENAMED_SUBCLASSES.get(chosen, chosen) for chosen in selector.selection or []]
            if selection != (selector.selection or []):
                selector.selection = selection
                selector.save(update_fields=['selection'])


def update_srd_classes(get_model, using='default'):
    for character in get_model('characters', 'Character').objects.using(using).filter(ruleset_version='2024'):
        update_character(character)
    feats = get_model('characters', 'Feat').objects.using(using)
    for name, text in DATA['feats'].items():
        feats.filter(name=name).update(description=text)
    # Characters with the 2014 rules still need level 20: see boon_level()
    feats.filter(name__in=[name for name in DATA['feats'] if name.startswith('Boon of')]).update(minimum_level=19)
