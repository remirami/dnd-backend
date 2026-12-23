"""
The SRD 5.2 classes and subclasses: which features each level gives, and handing them out.

The texts come from data/srd_5_2_classes.json (SRD 5.2.1, see ATTRIBUTION.md). The choices
that go with a feature, and how many of them each level allows, are listed here.
"""
import json
from pathlib import Path

DATA = json.loads((Path(__file__).parent / 'data' / 'srd_5_2_classes.json').read_text(encoding='utf-8'))

FIGHTING_STYLES = ['Archery', 'Defense', 'Great Weapon Fighting', 'Two-Weapon Fighting']
METAMAGIC = [option['name'] for option in DATA['metamagic']]

# Names that changed since the SRD 5.1 (or that this game used before)
RENAMED_SUBCLASSES = {'School of Evocation': 'Evoker'}

# What an option does, for the ones that the feature's own text doesn't explain
OPTION_TEXTS = {
    **{option['name']: option['description'] for option in DATA['metamagic'] + DATA['invocations']},
    **{style: DATA['feats'][style] for style in FIGHTING_STYLES},
}

WEAPON_MASTERY_COUNTS = {
    'Fighter': {1: 3, 4: 4, 10: 5, 16: 6},
    'Barbarian': {1: 2, 4: 3, 10: 4},
    'Paladin': {1: 2}, 'Ranger': {1: 2}, 'Rogue': {1: 2},
}
INVOCATION_COUNTS = {1: 1, 2: 3, 5: 5, 7: 6, 9: 7, 12: 8, 15: 9, 18: 10}
METAMAGIC_COUNTS = {2: 2, 10: 4, 17: 6}

SINGLE_CHOICES = {
    'Fighting Style': FIGHTING_STYLES,
    'Additional Fighting Style': FIGHTING_STYLES,
    'Divine Order': ['Protector', 'Thaumaturge'],
    'Primal Order': ['Magician', 'Warden'],
    'Blessed Strikes': ['Divine Strike', 'Potent Spellcasting'],
    'Elemental Fury': ['Potent Spellcasting', 'Primal Strike'],
    "Hunter's Prey": ['Colossus Slayer', 'Horde Breaker'],
    'Defensive Tactics': ['Escape the Horde', 'Multiattack Defense'],
    'Elemental Affinity': ['Acid', 'Cold', 'Fire', 'Lightning', 'Poison'],
    'Circle of the Land Spells': ['Arid', 'Polar', 'Temperate', 'Tropical'],
}


def _with_choices(levels):
    """{level: features} with int levels, and the options of features that have one choice."""
    result = {}
    for level, features in levels.items():
        result[int(level)] = [
            {**feature, 'options': SINGLE_CHOICES[feature['name']], 'choice_limit': 1}
            if feature['name'] in SINGLE_CHOICES else dict(feature)
            for feature in features
        ]
    return result


def _add_growing_choice(levels, name, counts, options_at):
    """A feature whose number of choices grows is listed again at each of those levels."""
    text = next(f['description'] for features in levels.values() for f in features if f['name'] == name)
    for level, count in counts.items():
        features = levels.setdefault(level, [])
        features[:] = [f for f in features if f['name'] != name]
        features.append({'name': name, 'description': text, 'options': options_at(level), 'choice_limit': count})


def _warlock_spells(level):
    path = Path(__file__).parent.parent / 'spells' / 'data' / 'srd_5_2_spells.json'
    spells = json.loads(path.read_text(encoding='utf-8'))
    return sorted(s['name'] for s in spells if s['level'] == level and 'warlock' in s['classes'])


def build_class_features(weapons):
    classes = {name: _with_choices(levels) for name, levels in DATA['classes'].items()}
    for name, counts in WEAPON_MASTERY_COUNTS.items():
        _add_growing_choice(classes[name], 'Weapon Mastery', counts, lambda level: weapons)
    _add_growing_choice(classes['Sorcerer'], 'Metamagic', METAMAGIC_COUNTS, lambda level: METAMAGIC)
    _add_growing_choice(
        classes['Warlock'], 'Eldritch Invocations', INVOCATION_COUNTS,
        lambda level: [o['name'] for o in DATA['invocations'] if o['level'] <= level])

    warlock = classes['Warlock']
    text = next(f['description'] for f in warlock[11] if f['name'] == 'Mystic Arcanum')
    warlock[11] = [f for f in warlock[11] if f['name'] != 'Mystic Arcanum']
    for level, spell_level in {11: 6, 13: 7, 15: 8, 17: 9}.items():
        warlock.setdefault(level, []).append({
            'name': f'Mystic Arcanum ({spell_level}th)', 'description': text,
            'options': _warlock_spells(spell_level), 'choice_limit': 1})
    return {name: dict(sorted(levels.items())) for name, levels in classes.items()}


def build_subclass_features():
    return {name: _with_choices(subclass['levels']) for name, subclass in DATA['subclasses'].items()}


def available_subclasses():
    result = {}
    for name, subclass in DATA['subclasses'].items():
        result.setdefault(subclass['class'], []).append(name)
    return result


def subclass_description(name, ruleset):
    """The official text of an SRD 5.2 subclass, or None."""
    subclass = DATA['subclasses'].get(name) if ruleset == '2024' else None
    return subclass and subclass['description']


SUBCLASS_LEVELS_2014 = {'cleric': 1, 'sorcerer': 1, 'warlock': 1, 'druid': 2, 'wizard': 2}


def subclass_level(class_name, ruleset):
    """The class level at which the subclass is chosen."""
    return 3 if ruleset == '2024' else SUBCLASS_LEVELS_2014.get((class_name or '').lower(), 3)


def boon_level(ruleset):
    """The level that gives an Epic Boon."""
    return 19 if ruleset == '2024' else 20


def asi_levels(class_name, ruleset):
    """The class levels that give an Ability Score Improvement, another feat or an Epic Boon."""
    extra = {'fighter': [6, 14], 'rogue': [10]}.get((class_name or '').lower(), [])
    return sorted([4, 8, 12, 16, 19, *extra, *([] if ruleset == '2024' else [20])])


def grant_feature(character, feature, source):
    """
    Give a character a feature. One they already have isn't given twice, but the number of
    choices and the options it offers grow with it. Returns the CharacterFeature.
    """
    choices = {'options': feature.get('options', []), 'choice_limit': feature.get('choice_limit', 1)}
    current = character.features.filter(name=feature['name'], feature_type='class').first()
    if current is None:
        return character.features.create(
            name=feature['name'], feature_type='class', description=feature['description'],
            source=source[:100], **choices)
    if choices['options'] and choices['choice_limit'] >= current.choice_limit and (
            current.options != choices['options'] or current.choice_limit != choices['choice_limit']):
        # What was chosen before stays valid
        kept = [chosen for chosen in current.selection or [] if chosen not in choices['options']]
        current.options = choices['options'] + kept
        current.choice_limit = choices['choice_limit']
        current.save(update_fields=['options', 'choice_limit'])
    return current
