"""The encounter calculator: SRD 5.2 XP budgets, suggestions and the fight that they set up."""
import random

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from bestiary.models import Enemy
from combat.models import CombatParticipant, CombatSession
from encounters.services import encounter_calculator as calculator
from encounters.services.monster_groups import GROUPS, NOT_SUGGESTED

PARTIES = [[1], [1] * 4, [3] * 4, [5], [5, 5, 5, 3], [10] * 5, [15] * 6, [20] * 4]


class RatingTests(TestCase):
    """The examples from the SRD."""

    def test_budgets(self):
        self.assertEqual(calculator.budgets([1] * 4)['low'], 200)
        self.assertEqual(calculator.budgets([3] * 5)['moderate'], 1125)
        self.assertEqual(calculator.budgets([15] * 6)['high'], 46800)
        self.assertEqual(calculator.budgets([5, 5, 5, 3])['high'], 3700)

    def test_every_budget_grows(self):
        for level in range(1, 21):
            low, moderate, high = calculator.XP_BUDGETS[level]
            self.assertTrue(low < moderate < high)
            if level > 1:
                self.assertTrue(all(a > b for a, b in zip(
                    calculator.XP_BUDGETS[level], calculator.XP_BUDGETS[level - 1], strict=True)))

    def test_difficulty(self):
        for ratings, difficulty in [
            (['1/8'], 'trivial'), (['1'], 'low'), (['1', '1/4'], 'moderate'), (['1', '1'], 'high'), (['3'], 'beyond_high'),
            ([], None), (['?'], None),
        ]:
            self.assertEqual(calculator.rate([1] * 4, ratings)['difficulty'], difficulty, ratings)

    def test_warnings(self):
        rating = calculator.rate([1, 1], ['2', '1/8', '1/8', '1/8', '1/8', 'homemade'])
        self.assertEqual(rating['above_level'], ['2'])
        self.assertTrue(rating['many_monsters'])
        self.assertEqual(rating['unrated'], 1)


class SuggestionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('import_srd_monsters', verbosity=0)
        cls.user = User.objects.create_user('planner', password='x')

    def setUp(self):
        random.seed(5)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_groups_name_real_monsters(self):
        names = set(Enemy.objects.values_list('name', flat=True))
        self.assertEqual({name for group in GROUPS for name in group} - names, set())
        self.assertEqual(NOT_SUGGESTED - names, set())

    def test_suggestions_have_the_difficulty_that_was_asked_for(self):
        for party in PARTIES:
            for difficulty in calculator.DIFFICULTIES:
                fights = calculator.suggest(party, difficulty)
                self.assertTrue(fights, (party, difficulty))
                self.assertEqual(len({str(f['monsters']) for f in fights}), len(fights))
                for fight in fights:
                    ratings = [m['challenge_rating'] for m in fight['monsters'] for _ in range(m['count'])]
                    rating = calculator.rate(party, ratings)
                    self.assertEqual(rating['difficulty'], difficulty, (party, fight))
                    self.assertEqual(rating['total_xp'], fight['total_xp'])
                    self.assertLessEqual(len(ratings), min(10, max(2, 2 * len(party))))
                    self.assertLessEqual(len(fight['monsters']), 3)

    def test_styles(self):
        party = [5] * 4
        for style, fewest, most in [('boss', 1, 1), ('boss_and_helpers', 2, 8), ('group', 2, 4), ('horde', 5, 8)]:
            fights = calculator.suggest(party, 'high', style)
            self.assertTrue(fights, style)
            for fight in fights:
                self.assertEqual(fight['style'], style)
                self.assertTrue(fewest <= sum(m['count'] for m in fight['monsters']) <= most, fight)
                if style == 'boss_and_helpers':
                    self.assertEqual(fight['monsters'][0]['count'], 1)

    def test_only_bosses_are_above_the_level_and_say_so(self):
        seen = False
        for _ in range(5):
            for fight in calculator.suggest([5] * 4, 'high'):
                above = [m for m in fight['monsters'] if m['above_level']]
                seen = seen or bool(above)
                self.assertEqual(above, [m for m in above if fight['style'] in ('boss', 'boss_and_helpers')])
                self.assertTrue(all(calculator.cr_value(m['challenge_rating']) <= 8 for m in above))
        self.assertTrue(seen)

    def test_creature_type(self):
        fights = calculator.suggest([5] * 4, 'moderate', creature_type='undead')
        self.assertTrue(fights)
        self.assertEqual({m['creature_type'] for f in fights for m in f['monsters']}, {'undead'})

    def test_no_match_is_an_empty_list(self):
        self.assertEqual(calculator.suggest([1] * 4, 'high', 'boss', 'ooze'), [])

    def test_dangerous_spells(self):
        self.assertTrue(calculator.has_dangerous_spells(Enemy.objects.get(name='Mage')))
        self.assertFalse(calculator.has_dangerous_spells(Enemy.objects.get(name='Ogre')))

    def test_endpoints(self):
        response = self.client.post('/api/encounters/suggest/', {'party': [3, 3, 3, 3], 'difficulty': 'high'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['budgets'], {'low': 600, 'moderate': 900, 'high': 1600})
        self.assertEqual(len(response.data['suggestions']), 5)
        response = self.client.post('/api/encounters/rate/', {'party': [3] * 4, 'challenge_ratings': ['2', '2']}, format='json')
        self.assertEqual(response.data['difficulty'], 'moderate')
        for bad in [{}, {'party': []}, {'party': [21]}, {'party': [3], 'difficulty': 'deadly'}, {'party': [3], 'style': 'x'}]:
            self.assertEqual(self.client.post('/api/encounters/suggest/', bad, format='json').status_code, 400, bad)
        self.assertIn(APIClient().post('/api/encounters/suggest/', {'party': [3]}, format='json').status_code, (401, 403))


class SetEnemiesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('import_srd_monsters', verbosity=0)
        cls.user = User.objects.create_user('planner', password='x')
        cls.ogre, cls.goblin = (Enemy.objects.get(name=n) for n in ('Ogre', 'Goblin Warrior'))

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.pk = self.client.post('/api/combat/sessions/', {}, format='json').data['id']

    def set_enemies(self, enemies, client=None):
        return (client or self.client).post(
            f'/api/combat/sessions/{self.pk}/set_enemies/', {'enemies': enemies}, format='json')

    def names(self):
        return sorted(CombatParticipant.objects.filter(combat_session=self.pk).values_list('name', flat=True))

    def test_replaces_the_enemies(self):
        self.set_enemies([{'enemy_id': self.ogre.pk, 'count': 1}])
        response = self.set_enemies([{'enemy_id': self.ogre.pk}, {'enemy_id': self.goblin.pk, 'count': 2}])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.names(), ['Goblin Warrior 1', 'Goblin Warrior 2', 'Ogre'])
        ratings = {p['name']: p['challenge_rating'] for p in response.data['session']['participants']}
        self.assertEqual(ratings, {'Goblin Warrior 1': '1/4', 'Goblin Warrior 2': '1/4', 'Ogre': '2'})

    def test_refuses_nonsense_and_changes_nothing(self):
        self.set_enemies([{'enemy_id': self.ogre.pk}])
        for bad, code in [
            (None, 400), ([{'count': 1}], 400), ([{'enemy_id': self.ogre.pk, 'count': 11}], 400), (['x'], 400),
            ([{'enemy_id': self.ogre.pk, 'count': 6}, {'enemy_id': self.goblin.pk, 'count': 5}], 400),
            ([{'enemy_id': 999999}], 404),
        ]:
            self.assertEqual(self.set_enemies(bad).status_code, code, bad)
            self.assertEqual(self.names(), ['Ogre'])

    def test_only_before_the_fight_and_only_your_own(self):
        stranger = APIClient()
        stranger.force_authenticate(User.objects.create_user('stranger', password='x'))
        self.assertEqual(self.set_enemies([{'enemy_id': self.ogre.pk}], stranger).status_code, 404)
        CombatSession.objects.filter(pk=self.pk).update(status='active')
        self.assertEqual(self.set_enemies([{'enemy_id': self.ogre.pk}]).status_code, 400)
