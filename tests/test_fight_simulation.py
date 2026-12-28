"""The planner's simulation: who wins, who does what, and why."""
import random

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from bestiary.models import Enemy
from characters.models import (
    Character,
    CharacterClass,
    CharacterClassLevel,
    CharacterItem,
    CharacterRace,
    CharacterSpell,
    CharacterStats,
)
from encounters.services.combatants import CLASSES, HEALING, MARKS, SUSTAINED, monster, saved_hero, typical_hero
from encounters.services.fight_report import simulate
from encounters.services.fight_simulator import Combatant, Option, Simulation
from items.models import ItemCategory, Weapon

URL = '/api/encounter-plans/'


def fighter(name='Hero', hp=40, damage=(1, 8, 4, 'slashing'), is_hero=True, **more):
    attack = Option('Sword', [damage], to_hit=7, is_weapon=True, melee=True)
    return Combatant(name, hp, 15, is_hero, routines=[[attack]], **more)


def play(heroes, monsters, fights=60):
    for side in (heroes, monsters):
        for row, combatant in enumerate(side):
            combatant.row = row
    return Simulation(heroes, monsters, random.Random(1)).run(fights, max_seconds=60)


class SimulatorTests(TestCase):
    """The rules, with made-up combatants."""

    def test_the_stronger_side_wins(self):
        self.assertEqual(play([fighter(hp=200)], [fighter(hp=10, is_hero=False)]).wins, 60)
        self.assertEqual(play([fighter(hp=5)], [fighter(hp=300, is_hero=False)]).losses, 60)

    def test_equal_sides_win_about_as_often(self):
        result = play([fighter()], [fighter(is_hero=False)], 600)
        self.assertAlmostEqual(result.wins / 600, 0.5, delta=0.1)
        self.assertLessEqual(result.margin, 5)

    def test_immune_monsters_are_never_hurt(self):
        result = play([fighter()], [fighter(hp=5, is_hero=False, damage=(0, 0, 0, 'fire'),
                                            resists={'slashing': 'immunity'})], 20)
        self.assertEqual((result.wins, result.losses, result.hero_tally[0].dealt), (0, 0, [0]))

    def test_resistance_halves_and_vulnerability_doubles(self):
        def dealt(**resists):
            monster = fighter(hp=100000, is_hero=False, damage=(0, 0, 0, 'fire'), resists=resists)
            tally = play([fighter()], [monster], 40).hero_tally[0]
            return sum(tally.dealt) / tally.turns
        normal = dealt()
        self.assertAlmostEqual(dealt(slashing='resistance') / normal, 0.47, delta=0.06)
        self.assertAlmostEqual(dealt(slashing='vulnerability') / normal, 2, delta=0.2)

    def test_what_is_dealt_is_what_is_taken(self):
        result = play([fighter(), fighter(hp=20)], [fighter(is_hero=False), fighter(is_hero=False)])
        self.assertEqual(sum(sum(t.dealt) for t in result.hero_tally), sum(t.taken for t in result.monster_tally))
        self.assertEqual(sum(sum(t.dealt) for t in result.monster_tally), sum(t.taken for t in result.hero_tally))

    def test_big_spells_share_a_cooldown(self):
        used = []

        class Watched(Simulation):
            def use(self, option, attacker, foes, turn):
                if option.big:
                    used.append(round_of[0])
                super().use(option, attacker, foes, turn)

            def monster_turn(self, monster, round_number):
                round_of[0] = round_number
                super().monster_turn(monster, round_number)

        round_of = [0]
        mage = fighter('Mage', hp=100000, is_hero=False)
        mage.specials = [Option(n, [(8, 6, 0, 'fire')], dc=15, half=True, big=True, uses=2) for n in ('A', 'B')]
        Watched([fighter(hp=100000)], [mage], random.Random(1)).run(1)
        self.assertEqual(used, [1, 4, 7, 10])


class RealCombatantTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('import_srd_monsters', verbosity=0)
        cls.user = User.objects.create_user('planner', password='x')
        cls.race = CharacterRace.objects.create(name='human', size='M', speed=30)

    def enemy(self, name):
        return Enemy.objects.get(name=name)

    def report(self, extra, *monsters, heroes=(), fights=60):
        return simulate(list(heroes), extra, [(self.enemy(n), c) for n, c in monsters], fights, random.Random(2))

    def saved(self, class_name, level, **stats):
        character_class, _ = CharacterClass.objects.get_or_create(
            name=class_name, defaults={'hit_dice': 'd8', 'primary_ability': 'STR'})
        hero = Character.objects.create(user=self.user, name='Ada', level=level, character_class=character_class,
                                        race=self.race, ruleset_version='2024')
        CharacterClassLevel.objects.get_or_create(
            character=hero, character_class=character_class, defaults={'level': level})
        CharacterStats.objects.create(**{
            'character': hero, 'hit_points': 3, 'max_hit_points': 44, 'armor_class': 17, **stats})
        return hero

    def test_every_monster_can_fight(self):
        hero = [typical_hero('fighter', 10)]
        harmless = []
        for enemy in Enemy.objects.select_related('stats'):
            foe = monster(enemy)
            Simulation(hero, [foe], random.Random(1)).run(1)
            if not foe.routines and not foe.specials:
                harmless.append(enemy.name)
        self.assertEqual(sorted(harmless), ['Seahorse', 'Shrieker Fungus'])

    def test_every_class_can_fight_at_every_level(self):
        zombie = monster(self.enemy('Zombie'))
        for class_name in CLASSES:
            previous = 0
            for level in range(1, 21):
                hero = typical_hero(class_name, level)
                self.assertGreater(hero.max_hp, previous)
                previous = hero.max_hp
                result = Simulation([hero], [zombie], random.Random(1)).run(3)
                self.assertGreater(result.hero_tally[0].tries, 0, (class_name, level))

    def test_spell_names_exist(self):
        from combat.spell_rules import SPELL_RULES
        for name in (*SUSTAINED, *HEALING, *MARKS):
            self.assertTrue((SPELL_RULES.get(name) or {}).get('srd'), name)

    def test_easy_and_hopeless_fights(self):
        party = [('fighter', 5), ('cleric', 5), ('rogue', 5), ('wizard', 5)]
        self.assertGreaterEqual(self.report(party, ('Goblin Warrior', 2))['win_rate'], 98)
        self.assertLessEqual(self.report(party, ('Ancient Red Dragon', 1))['win_rate'], 2)

    def test_the_report_adds_up(self):
        report = self.report([('cleric', 3), ('fighter', 3), ('fighter', 3)], ('Ogre', 2), ('Goblin Warrior', 2))
        self.assertEqual([h['name'] for h in report['heroes']], ['Cleric', 'Fighter 1', 'Fighter 2'])
        self.assertEqual([(m['name'], m['count']) for m in report['monsters']], [('Ogre', 2), ('Goblin Warrior', 2)])
        self.assertEqual(report['fights'], 60)
        for hero in report['heroes']:
            self.assertEqual(len(hero['damage_to']), 2)
            self.assertGreater(hero['damage'], 0)
            self.assertTrue(0 <= hero['drops'] <= 100 and 0 <= hero['hit_chance'] <= 100)
        self.assertEqual(len(report['monsters'][0]['damage_to']), 3)

    def test_a_saved_hero_brings_their_own_numbers(self):
        hero = self.saved('fighter', 5, strength=18, dexterity=12, constitution=14)
        weapon = Weapon.objects.create(
            name='Longsword', damage_dice='1d8', weapon_type='martial_melee', weight=3, value=15,
            category=ItemCategory.objects.create(name='Weapons'),
            damage_type=self.enemy('Ogre').actions.first().damage_rolls.first().damage_type)
        CharacterItem.objects.create(character=hero, item=weapon, is_equipped=True, equipment_slot='main_hand')
        ready = saved_hero(hero)
        self.assertEqual((ready.name, ready.max_hp, ready.ac), ('Ada', 44, 17))
        sword = ready.routines[0][0]
        self.assertEqual((sword.name, sword.to_hit, sword.count, sword.parts[0][:3]), ('Longsword', 7, 2, (1, 8, 4)))

    def test_a_saved_wizard_casts_their_prepared_spells(self):
        hero = self.saved('wizard', 5, intelligence=18, spell_slots={'1': 4, '2': 3, '3': 2})
        for name, level, prepared in (('Fire Bolt', 0, False), ('Fireball', 3, True), ('Lightning Bolt', 3, False)):
            CharacterSpell.objects.create(character=hero, name=name, level=level, is_prepared=prepared)
        ready = saved_hero(hero)
        self.assertEqual({s.name for s in ready.spells}, {'Fireball'})
        self.assertEqual((ready.spells[0].dc, ready.spells[0].parts), (15, [(8, 6, 0, 'fire')]))
        self.assertIn(('Fire Bolt', [(2, 10, 0, 'fire')]), [(r[0].name, r[0].parts) for r in ready.routines])
        self.assertEqual(ready.slots, {1: 4, 2: 3, 3: 2})

    def test_remarks_explain_the_fight(self):
        def remarks(extra, *monsters):
            return ' '.join(self.report(extra, *monsters, fights=30)['remarks'])
        text = remarks([('cleric', 3)], ('Skeleton', 3))
        self.assertIn("The 3 Skeletons are vulnerable to Cleric's Mace.", text)
        hero = self.saved('wizard', 1, intelligence=16, spell_slots={'1': 2})
        punches = 'Ada has no weapon equipped and no attack spells ready, so they only punch.'
        self.assertIn(punches, simulate([hero], [], [(self.enemy('Zombie'), 1)], 20)['remarks'])
        CharacterSpell.objects.create(character=hero, name='Fire Bolt', level=0)
        text = simulate([hero], [], [(self.enemy('Fire Elemental'), 1)], 20)['remarks']
        self.assertIn("The Fire Elemental is immune to Ada's Fire Bolt.", text)
        self.assertNotIn(punches, text)
        self.assertIn('paralyze heroes', remarks([('fighter', 2)], ('Ghoul', 2)))
        self.assertIn('regains 15 hit points every turn, unless it takes acid or fire damage',
                      remarks([('fighter', 5)], ('Troll', 1)))

    def test_monster_details(self):
        troll = monster(self.enemy('Troll'))
        self.assertEqual((troll.regeneration, set(troll.regeneration_stops)), (15, {'acid', 'fire'}))
        dragon = monster(self.enemy('Adult Red Dragon'))
        self.assertEqual(dragon.legendary_resistances, 3)
        self.assertTrue(any(o.recharge == 5 and o.targets > 1 for o in dragon.specials))
        self.assertTrue(dragon.legendary)
        mage = monster(self.enemy('Mage'))
        self.assertTrue({'Cone of Cold', 'Fireball'} <= {o.name for o in mage.specials if o.big and o.uses})
        # The vampire has to grapple before it can bite
        spawn = monster(self.enemy('Vampire Spawn'))
        self.assertEqual([o.name for o in max(spawn.routines, key=len)], ['Claw', 'Bite'])
        self.assertNotIn(['Bite'], [[o.name for o in r] for r in spawn.routines])


class SimulateEndpointTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('import_srd_monsters', verbosity=0)
        cls.user = User.objects.create_user('planner', password='x')
        cls.ogre = Enemy.objects.get(name='Ogre')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def post(self, **changes):
        return self.client.post(f'{URL}simulate/', {
            'extra_levels': [5, 5], 'extra_classes': ['cleric', 'wizard'],
            'monsters': [{'enemy_id': self.ogre.pk, 'count': 2}], **changes}, format='json')

    def test_simulate(self):
        response = self.post()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([(h['class'], h['level'], h['typical']) for h in response.data['heroes']],
                         [('cleric', 5, True), ('wizard', 5, True)])
        self.assertTrue(0 <= response.data['win_rate'] <= 100)

    def test_heroes_without_a_class_are_fighters(self):
        self.assertEqual([h['class'] for h in self.post(extra_classes=['bard']).data['heroes']], ['bard', 'fighter'])

    def test_what_is_refused(self):
        for changes in ({'extra_levels': []}, {'monsters': []}, {'extra_classes': ['pirate', 'cook']},
                        {'extra_levels': [5] * 7}, {'heroes': [999]}):
            self.assertEqual(self.post(**changes).status_code, 400, changes)
        self.client.force_authenticate(None)
        self.assertEqual(self.post().status_code, 401)

    def test_plans_keep_the_classes(self):
        plan = {'name': 'Bridge', 'extra_levels': [5, 3], 'extra_classes': ['cleric', 'rogue']}
        saved = self.client.post(URL, plan, format='json').data
        self.assertEqual(saved['extra_classes'], ['cleric', 'rogue'])
        # The website as it was before heroes had a class only sends levels
        changed = self.client.patch(f"{URL}{saved['id']}/", {'extra_levels': [5, 3, 2]}, format='json').data
        self.assertEqual(changed['extra_classes'], ['cleric', 'rogue', 'fighter'])
