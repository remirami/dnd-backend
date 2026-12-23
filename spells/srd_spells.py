"""
The official SRD 5.2.1 spells, and the code that puts them in the database.

The spells are in data/srd_5_2_spells.json. See ATTRIBUTION.md for their source. Their
"mechanics" (dice, saves, areas) aren't stored in the database: combat reads them from here.
"""
import json
from functools import lru_cache
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / 'data' / 'srd_5_2_spells.json'

# Spells that have another name in SRD 5.2.1 than in SRD 5.1
RENAMED_SPELLS = {
    'Branding Smite': 'Shining Smite',
    'Feeblemind': 'Befuddlement',
}

FIELDS = (
    'slug', 'level', 'school', 'casting_time', 'range', 'components', 'material', 'duration',
    'concentration', 'ritual', 'description', 'higher_level',
)


@lru_cache(maxsize=1)
def _spells():
    with DATA_FILE.open(encoding='utf-8') as data:
        return {spell['name'].lower(): spell for spell in json.load(data)}


def load_srd_spells():
    return list(_spells().values())


def srd_spell(name):
    """The SRD 5.2.1 spell with this name, whatever its case, or None."""
    return _spells().get((name or '').strip().lower())


def _rename(spell_model, known_model, using):
    """Give renamed spells their new name, in the library and on the characters that know them."""
    spells = spell_model.objects.using(using)
    known = known_model.objects.using(using)
    for old, new in RENAMED_SPELLS.items():
        old_spell = spells.filter(name__iexact=old).first()
        new_spell = spells.filter(name__iexact=new).first()
        if old_spell and not new_spell:
            old_spell.name = new
            old_spell.save(update_fields=['name'])
        elif old_spell:
            known.filter(spell=old_spell).update(spell=new_spell)
        has_new = set(known.filter(name__iexact=new).values_list('character_id', flat=True))
        known.filter(name__iexact=old).exclude(character_id__in=has_new).update(name=new)


def update_srd_spells(get_model, using='default'):
    """
    Add the SRD 5.2.1 spells, and give those already there their SRD 5.2.1 text.

    get_model takes an "app.Model" name, so that migrations can pass their own version of the
    models. Nothing is deleted. Returns how many spells were updated and added.
    """
    spell_model = get_model('spells.Spell')
    known_model = get_model('characters.CharacterSpell')
    class_model = get_model('characters.CharacterClass')
    _rename(spell_model, known_model, using)

    classes = {c.name.lower(): c for c in class_model.objects.using(using).all()}
    existing = {s.name.lower(): s for s in spell_model.objects.using(using).all()}
    slugs = {s.slug: s.pk for s in existing.values()}
    updated = added = 0
    for data in load_srd_spells():
        spell = existing.get(data['name'].lower())
        old = (spell.description, spell.school) if spell else None
        if spell:
            updated += 1
        else:
            spell = spell_model()
            added += 1
        spell.name = data['name']
        for field in FIELDS:
            if field == 'slug' and slugs.get(data['slug'], spell.pk) != spell.pk:
                spell.slug = spell.slug or f"{data['slug']}-srd-5-2"
                continue
            setattr(spell, field, data[field])
        spell.source = 'SRD 5.2'
        spell.source_ruleset = '2024'
        spell.page = ''
        spell.save(using=using)
        spell.classes.set([classes[name] for name in data['classes'] if name in classes])

        # Characters keep their own copy of a spell. Leave texts that a player wrote as they are
        copies = known_model.objects.using(using).filter(name__iexact=data['name'])
        copies.filter(spell__isnull=True).update(spell=spell)
        copies.update(level=data['level'], is_ritual=data['ritual'])
        if old:
            copies.filter(description=old[0]).update(description=data['description'])
            copies.filter(school__iexact=old[1]).update(school=data['school'])
    return updated, added
