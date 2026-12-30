"""The planner page: saved plans, and starting a fight from one."""
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from bestiary.models import Enemy
from characters.models import Character, CharacterClass, CharacterClassLevel, CharacterRace, CharacterStats
from combat.models import CombatSession
from encounters.models import EncounterPlan
from encounters.plan_views import MAX_PLANS_PER_USER

URL = '/api/encounter-plans/'


class EncounterPlanTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('import_srd_monsters', verbosity=0)
        cls.user = User.objects.create_user('planner', password='x')
        cls.other = User.objects.create_user('other', password='x', is_staff=True)
        cls.fighter = CharacterClass.objects.create(name='fighter', hit_dice='d10', primary_ability='STR')
        cls.wizard = CharacterClass.objects.create(name='wizard', hit_dice='d6', primary_ability='INT')
        cls.race = CharacterRace.objects.create(name='human', size='M', speed=30)
        cls.hero = cls._hero(cls.user, 'Ada', 5)
        cls.ogre = Enemy.objects.get(name='Ogre')
        cls.goblin = Enemy.objects.get(name='Goblin Warrior')

    @classmethod
    def _hero(cls, user, name, level):
        hero = Character.objects.create(
            user=user, name=name, level=level, character_class=cls.fighter, race=cls.race)
        CharacterStats.objects.create(character=hero, hit_points=30, max_hit_points=40, armor_class=16)
        return hero

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def plan(self, **changes):
        return {
            'name': 'Bridge ambush', 'notes': 'At dusk', 'heroes': [self.hero.pk], 'extra_levels': [5, 3],
            'monsters': [{'enemy_id': self.ogre.pk, 'count': 2}, {'enemy_id': self.goblin.pk, 'count': 3}],
            **changes,
        }

    def save(self, **changes):
        response = self.client.post(URL, self.plan(**changes), format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def test_save_open_change_and_delete(self):
        saved = self.save()
        self.assertEqual(saved['party'], [5, 5, 3])
        self.assertEqual([(m['name'], m['count'], m['challenge_rating']) for m in saved['monsters']],
                         [('Ogre', 2, '2'), ('Goblin Warrior', 3, '1/4')])
        self.assertEqual(saved['difficulty'], 'low')
        self.assertEqual(self.client.get(URL).data, [saved])

        url = f"{URL}{saved['id']}/"
        changed = self.client.put(url, self.plan(
            name='Troll bridge', extra_levels=[], monsters=[{'enemy_id': self.ogre.pk, 'count': 4}]), format='json')
        self.assertEqual(changed.status_code, 200, changed.data)
        self.assertEqual(changed.data['name'], 'Troll bridge')
        self.assertEqual(changed.data['party'], [5])
        self.assertEqual(changed.data['difficulty'], 'beyond_high')
        self.assertEqual(self.client.get(url).data, changed.data)

        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.client.get(URL).data, [])

    def test_a_plan_may_be_unfinished(self):
        saved = self.save(heroes=[], extra_levels=[], monsters=[])
        self.assertIsNone(saved['difficulty'])

    def test_all_levels_of_a_multiclass_hero_count(self):
        for character_class, level in [(self.fighter, 5), (self.wizard, 2)]:
            CharacterClassLevel.objects.create(character=self.hero, character_class=character_class, level=level)
        self.assertEqual(self.save()['party'], [7, 5, 3])

    def test_nobody_else_reaches_a_plan(self):
        url = f"{URL}{self.save()['id']}/"
        client = APIClient()
        self.assertEqual(client.get(URL).status_code, 401)
        client.force_authenticate(self.other)
        self.assertEqual(client.get(URL).data, [])
        for call in (client.get, client.delete):
            self.assertEqual(call(url).status_code, 404)
        self.assertEqual(client.patch(url, {'name': 'Mine'}, format='json').status_code, 404)

    def test_only_own_characters(self):
        stranger = self._hero(self.other, 'Stranger', 3)
        for url in (URL, f'{URL}start/'):
            response = self.client.post(url, self.plan(heroes=[stranger.pk]), format='json')
            self.assertEqual(response.status_code, 400)
        self.assertFalse(EncounterPlan.objects.exists() or CombatSession.objects.exists())

    def test_limits(self):
        for changes in [
            {'name': ''}, {'extra_levels': [5] * 6}, {'extra_levels': [21]},
            {'monsters': [{'enemy_id': self.ogre.pk, 'count': 0}]}, {'monsters': [{'enemy_id': 0, 'count': 1}]},
            {'monsters': [{'enemy_id': self.ogre.pk, 'count': 6}, {'enemy_id': self.ogre.pk, 'count': 5}]},
        ]:
            self.assertEqual(self.client.post(URL, self.plan(**changes), format='json').status_code, 400, changes)
        saved = self.save(heroes=[], extra_levels=[1] * 6)
        response = self.client.patch(f"{URL}{saved['id']}/", {'heroes': [self.hero.pk]}, format='json')
        self.assertEqual(response.status_code, 400)

        EncounterPlan.objects.bulk_create(
            EncounterPlan(user=self.user, name=f'Plan {n}') for n in range(MAX_PLANS_PER_USER - 1))
        response = self.client.post(URL, self.plan(), format='json')
        self.assertEqual((response.status_code, response.data['code']), (400, 'PLAN_LIMIT_REACHED'))

    def test_the_list_takes_few_queries(self):
        for _ in range(5):
            self.save()
        with self.assertNumQueries(3):
            self.client.get(URL)

    def test_a_deleted_hero_leaves_the_plan(self):
        saved = self.save()
        self.hero.delete()
        self.assertEqual(self.client.get(f"{URL}{saved['id']}/").data['party'], [5, 3])

    def test_start_a_fight(self):
        response = self.client.post(f'{URL}start/', self.plan(), format='json')
        self.assertEqual(response.status_code, 201, response.data)
        session = CombatSession.objects.get(pk=response.data['session_id'])
        self.assertEqual((session.created_by, session.status, session.is_practice), (self.user, 'preparing', True))
        self.assertEqual(
            [(p.get_name(), p.current_hp, p.max_hp) for p in session.participants.order_by('pk')],
            [('Ada', 30, 40), ('Ogre 1', 68, 68), ('Ogre 2', 68, 68),
             *((f'Goblin Warrior {n}', 10, 10) for n in (1, 2, 3))])
        # The website shows a stat block for each of them
        shown = self.client.get(f'/api/combat/sessions/{session.pk}/').data['participants']
        names = {p['name']: Enemy.objects.get(pk=p['enemy_id']).name for p in shown if p['participant_type'] == 'enemy'}
        self.assertEqual((names['Ogre 2'], names['Goblin Warrior 3']), ('Ogre', 'Goblin Warrior'))
        self.assertTrue(all('enemy_id' not in p for p in shown if p['participant_type'] == 'character'))
        self.assertEqual(self.client.post(f'/api/combat/sessions/{session.pk}/start/').status_code, 200)

    def test_a_fight_needs_monsters(self):
        response = self.client.post(f'{URL}start/', self.plan(monsters=[]), format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CombatSession.objects.exists())

    def test_start_keeps_to_the_fight_limit(self):
        for _ in range(2):
            self.client.post(f'{URL}start/', self.plan(), format='json')
        response = self.client.post(f'{URL}start/', self.plan(), format='json')
        self.assertEqual((response.status_code, response.data['code']), (400, 'ACTIVE_LIMIT_REACHED'))
        response = self.client.post(f'{URL}start/', self.plan(auto_delete_oldest=True), format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(CombatSession.objects.count(), 2)
