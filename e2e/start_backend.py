"""Fill a throwaway database with the monsters and some hard-to-kill heroes, then serve the API on port 8000."""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ['DJANGO_SETTINGS_MODULE'] = 'e2e.settings'
for old in HERE.glob('.fights.sqlite3*'):
    old.unlink()

import django  # noqa: E402

django.setup()

from django.contrib.auth.models import User  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db.backends.sqlite3.base import DatabaseWrapper  # noqa: E402
from rest_framework_simplejwt.tokens import RefreshToken  # noqa: E402

from bestiary.models import Enemy  # noqa: E402
from campaigns.class_features_data import get_all_features_up_to_level  # noqa: E402
from campaigns.srd_classes import grant_feature  # noqa: E402
from characters.models import (  # noqa: E402
    Character,
    CharacterBackground,
    CharacterClass,
    CharacterItem,
    CharacterRace,
    CharacterSpell,
    CharacterStats,
)
from gauntlet.models import GauntletRun  # noqa: E402
from gauntlet.services.wave_generator import WaveGenerator  # noqa: E402
from items.models import Item, Weapon  # noqa: E402
from spells.models import Spell  # noqa: E402

# Fights save at the same time. SQLite refuses a transaction that reads first and then has to wait to write,
# so have each one wait from the start. The live site's PostgreSQL has no such problem.
DatabaseWrapper._start_transaction_under_autocommit = lambda self: self.cursor().execute('BEGIN IMMEDIATE')

HEROES = 8  # one for each fight, so that the fights can't affect each other

call_command('migrate', verbosity=0)
call_command('import_srd_monsters')
call_command('import_srd_spells')
call_command('import_srd_items')

user = User.objects.create_user('tester', password='browser-fights-only')
fighter, _ = CharacterClass.objects.get_or_create(name='fighter', defaults={'hit_dice': 'd10'})
human, _ = CharacterRace.objects.get_or_create(name='human')
# What can be picked for a new character, next to what no longer can
for name, ruleset in (('Orc (2024)', '2024'), ('Aasimar (2024)', '2024'), ('half-orc', '2014')):
    CharacterRace.objects.create(name=name, size='M', source_ruleset=ruleset)
for name in ('Sage', 'Farmer'):
    CharacterBackground.objects.create(name=name, source_ruleset='2024')
heroes = []
for number in range(1, HEROES + 1):
    hero = Character.objects.create(
        user=user, name=f'Tough Tilda {number}', level=5, character_class=fighter, race=human)
    # Easy to hit and bad at saving throws, but with too many hit points to die
    CharacterStats.objects.create(
        character=hero, strength=20, dexterity=1, constitution=1, wisdom=1,
        hit_points=5000, max_hit_points=5000, armor_class=1)
    heroes.append(hero.pk)

wizard, _ = CharacterClass.objects.get_or_create(name='wizard', defaults={'hit_dice': 'd6'})
caster = Character.objects.create(user=user, name='Tough Wanda', level=5, character_class=wizard, race=human)
CharacterStats.objects.create(
    character=caster, intelligence=18, hit_points=5000, max_hit_points=5000, armor_class=10,
    spell_slots={'1': 4, '2': 3, '3': 2})
for name, level in (('Poison Spray', 0), ('Fire Bolt', 0), ('Chromatic Orb', 1), ('Hex', 1)):
    CharacterSpell.objects.create(
        character=caster, spell=Spell.objects.get(name=name), name=name, level=level, is_prepared=True)



def concentrating_caster(name, spells):
    """With this Constitution, a monster's hits never break their concentration."""
    hero = Character.objects.create(user=user, name=name, level=5, character_class=wizard, race=human)
    CharacterStats.objects.create(
        character=hero, intelligence=18, constitution=30, hit_points=5000, max_hit_points=5000, armor_class=10,
        spell_slots={'1': 4, '2': 3, '3': 2, '4': 2, '5': 1})
    for spell, level in spells:
        CharacterSpell.objects.create(
            character=hero, spell=Spell.objects.get(name=spell), name=spell, level=level, is_prepared=True)
    return hero


moon_caster = concentrating_caster('Tough Selene', [('Moonbeam', 2)])
metal_caster = concentrating_caster('Tough Petra', [('Heat Metal', 2), ('Bestow Curse', 3)])
object_caster = concentrating_caster('Tough Olga', [('Wall of Fire', 4), ('Animate Objects', 5)])


def srd_hero(name, class_name, level=5, **stats):
    """A hero with every SRD 5.2 feature of their class."""
    character_class, _ = CharacterClass.objects.get_or_create(name=class_name, defaults={'hit_dice': 'd8'})
    hero = Character.objects.create(
        user=user, name=name, level=level, character_class=character_class, race=human, ruleset_version='2024')
    CharacterStats.objects.create(character=hero, hit_points=5000, max_hit_points=5000, armor_class=10, **stats)
    for features in get_all_features_up_to_level(class_name, level, '2024').values():
        for feature in features:
            grant_feature(hero, feature, class_name.title())
    return hero


druid = srd_hero('Tough Dara', 'druid', wisdom=16)
rogue = srd_hero('Tough Rowan', 'rogue', dexterity=16)
monk = srd_hero('Tough Mika', 'monk', level=17, dexterity=20, wisdom=16)
grant_feature(monk, {'name': 'Quivering Palm', 'description': '-'}, 'Monk')  # from the Open Hand subclass
drinker = srd_hero('Tough Vera', 'fighter', strength=10)
for name in ('Potion of Giant Strength (Storm)', 'Potion of Gaseous Form', 'Potion of Healing', 'Potion of Climbing'):
    CharacterItem.objects.create(character=drinker, item=Item.objects.get(name=name))
swordsman = srd_hero('Tough Flora', 'fighter', strength=20)
for name, slot in (('Flame Tongue Longsword', 'main_hand'), ('Ring of Resistance', 'ring')):
    item = Item.objects.get(name=name)
    CharacterItem.objects.create(
        character=swordsman, item=item, is_equipped=True, is_attuned=item.requires_attunement, equipment_slot=slot)
wand_bearer = srd_hero('Tough Wanda', 'fighter', strength=10)
for name, slot in (('Wand of Fireballs', 'main_hand'), ('Wand of Paralysis', 'off_hand')):
    CharacterItem.objects.create(
        character=wand_bearer, item=Item.objects.get(name=name), is_equipped=True, is_attuned=True, equipment_slot=slot)
alchemist = srd_hero('Tough Alma', 'wizard', intelligence=16)
for name, more in (('Spell Scroll (Level 3)', {'scroll_spells': ['Fireball'] * 9}), ("Alchemist's Fire", {}), ('Net', {})):
    CharacterItem.objects.create(character=alchemist, item=Item.objects.get(name=name), quantity=9, **more)
shortsword = Weapon.objects.get(name='Shortsword')
CharacterItem.objects.create(character=rogue, item=shortsword, is_equipped=True, equipment_slot='main_hand')

# Has no other fights, which could reach the limit when a plan becomes a fight
planner = User.objects.create_user('planner', password='planner-password')
planned_hero = Character.objects.create(user=planner, name='Valeros', level=5, character_class=wizard, race=human)
CharacterStats.objects.create(character=planned_hero, hit_points=30, max_hit_points=30, armor_class=12)

# A Gauntlet whose third wave has just been won, by one hero who is nearly dead and one who fell
champion = User.objects.create_user('champion', password='champion-password')
trial = GauntletRun.objects.create(user=champion, name='Trial of Three', theme='crypt', current_wave=3)
for name in ('Gwen', 'Gil'):
    hero = Character.objects.create(user=champion, name=name, level=5, character_class=wizard, race=human)
    CharacterStats.objects.create(
        character=hero, intelligence=18, hit_points=30, max_hit_points=30, armor_class=12,
        spell_slots={'1': 4, '2': 3, '3': 2}, expended_spell_slots={'3': 2})
    trial.add_hero(hero)
wave = WaveGenerator().spawn_wave_session(trial, 3)
trial.current_combat_session, trial.status = wave, 'active'
trial.save()
wave.participants.update(current_hp=0)
wave.participants.filter(character__name='Gwen').update(current_hp=2)

(HERE / '.data.json').write_text(json.dumps({
    'plannerToken': str(RefreshToken.for_user(planner).access_token),
    'token': str(RefreshToken.for_user(user).access_token),
    'championToken': str(RefreshToken.for_user(champion).access_token),
    'gauntlet': {'run': trial.pk, 'session': wave.pk},
    'heroes': heroes,
    'caster': caster.pk,
    'moonCaster': moon_caster.pk,
    'metalCaster': metal_caster.pk,
    'objectCaster': object_caster.pk,
    'druid': druid.pk,
    'rogue': rogue.pk,
    'drinker': drinker.pk,
    'swordsman': swordsman.pk,
    'wandBearer': wand_bearer.pk,
    'alchemist': alchemist.pk,
    'monk': monk.pk,
    'monsters': dict(Enemy.objects.values_list('name', 'pk')),
}))

call_command('runserver', '127.0.0.1:8000', '--noreload')
