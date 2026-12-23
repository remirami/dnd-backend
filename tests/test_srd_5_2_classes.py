"""Classes, subclasses and their combat features follow the SRD 5.2 for characters that use it."""
import random
from unittest import mock

from django.apps import apps
from django.contrib.auth.models import User
from rest_framework.test import APITestCase

from bestiary.models import Condition, Enemy, EnemyStats
from campaigns.class_features_data import (
    AVAILABLE_SUBCLASSES_2024,
    CLASS_FEATURES_2024,
    get_class_features,
    get_subclass_features,
)
from campaigns.srd_classes import grant_feature
from characters.models import Character, CharacterClass, CharacterRace, CharacterStats
from characters.rest_mechanics import execute_long_rest, execute_short_rest
from characters.srd_class_update import update_srd_classes
from combat.models import CombatParticipant, CombatSession


class ClassTestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('player', password='x')
        self.client.force_authenticate(self.user)
        self.race = CharacterRace.objects.create(name='Elf (2024)', size='M', source_ruleset='2024')

    def character(self, class_name, level, ruleset='2024', **fields):
        character_class, _ = CharacterClass.objects.get_or_create(name=class_name, defaults={'hit_dice': 'd8'})
        character = Character.objects.create(
            user=self.user, name='Hero', race=self.race, character_class=character_class, level=level,
            ruleset_version=ruleset, **fields)
        CharacterStats.objects.create(
            character=character, hit_points=60, max_hit_points=60, armor_class=14, wisdom=16, charisma=16)
        return character

    def names(self, character):
        return set(character.features.values_list('name', flat=True))


class ClassFeatureListTests(ClassTestCase):
    def test_every_srd_class_has_its_features(self):
        self.assertEqual(len(CLASS_FEATURES_2024), 12)
        self.assertEqual({c: len(s) for c, s in AVAILABLE_SUBCLASSES_2024.items()}, dict.fromkeys(CLASS_FEATURES_2024, 1))
        for class_name, levels in CLASS_FEATURES_2024.items():
            with self.subTest(class_name):
                self.assertIn(f'{class_name} Subclass', [f['name'] for f in levels[3]])
                self.assertIn('Epic Boon', [f['name'] for f in levels[19]])
                for features in levels.values():
                    for feature in features:
                        self.assertTrue(feature['description'].strip())
                        self.assertNotRegex(feature['description'], r'\{\{|\*\*|\]\(')
                        self.assertLessEqual(len(feature['name']), 100)

    def test_old_features_do_not_fill_the_gaps(self):
        self.assertEqual(get_class_features('Bard', 6, '2024'), [])
        self.assertEqual([f['name'] for f in get_class_features('monk', 2, '2024')],
                         ["Monk's Focus", 'Unarmored Movement', 'Uncanny Metabolism'])
        self.assertIn('Ki', [f['name'] for f in get_class_features('Monk', 2)])
        self.assertEqual(get_subclass_features('School of Evocation', 14, '2024'), get_subclass_features('Evoker', 14, '2024'))

    def test_changing_the_level_gives_srd_5_2_features(self):
        cleric = self.character('cleric', 1)
        response = self.client.patch(f'/api/characters/{cleric.pk}/', {'level': 7}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        cleric.refresh_from_db()
        self.assertTrue({'Channel Divinity', 'Sear Undead', 'Blessed Strikes', 'Cleric Subclass'} <= self.names(cleric))
        self.assertFalse([n for n in self.names(cleric) if 'Destroy Undead' in n])
        self.assertTrue(cleric.pending_subclass_selection)

        self.client.post(f'/api/characters/{cleric.pk}/choose_subclass/', {'subclass': 'Life Domain'}, format='json')
        self.assertIn('Life Domain Spells', self.names(cleric))
        self.assertEqual(cleric.features.get(name='Cleric Subclass').selection, ['Life Domain'])

    def test_levelling_up_adds_choices(self):
        fighter = self.character('fighter', 1)
        for feature in get_class_features('fighter', 1, '2024'):
            grant_feature(fighter, feature, 'Fighter Level 1')
        self.client.patch(f'/api/characters/{fighter.pk}/', {'level': 3}, format='json')
        mastery = fighter.features.get(name='Weapon Mastery')
        self.assertEqual(mastery.choice_limit, 3)
        mastery.selection = mastery.options[:3]
        mastery.save()
        response = self.client.patch(f'/api/characters/{fighter.pk}/', {'level': 6}, format='json')
        self.assertEqual(response.data['pending_asi_levels'], [4, 6])
        mastery.refresh_from_db()
        self.assertEqual((mastery.choice_limit, mastery.selection), (4, mastery.options[:3]))
        self.assertEqual(fighter.features.filter(name='Weapon Mastery').count(), 1)

    def test_favored_enemy_has_no_creature_type_choice(self):
        ranger = self.character('ranger', 1)
        ranger.features.create(name='Favored Enemy', feature_type='class', description='')
        feature = self.client.get(f'/api/characters/{ranger.pk}/').data['features'][0]
        self.assertFalse(feature['options'])


class ClassUpdateTests(ClassTestCase):
    def test_existing_characters_are_updated_without_losing_anything(self):
        monk = self.character('monk', 5, subclass='Warrior of the Open Hand')
        monk.features.create(name="Monk's Discipline", feature_type='class', description='old')
        monk.features.create(name='Monastic Tradition', feature_type='class', description='old',
                             selection=['Warrior of the Open Hand'])
        monk.features.create(name='Homebrew Kick', feature_type='class', description='mine')
        wizard = self.character('wizard', 3, subclass='School of Evocation')
        wizard.features.create(name='Arcane Tradition', feature_type='class', description='', selection=['School of Evocation'])
        old = self.character('monk', 5, ruleset='2014')
        old.features.create(name='Ki', feature_type='class', description='old')

        for _ in range(2):  # Running it again changes nothing
            update_srd_classes(apps.get_model)
        self.assertTrue({"Monk's Focus", 'Monk Subclass', 'Homebrew Kick', 'Stunning Strike'} <= self.names(monk))
        self.assertFalse({"Monk's Discipline", 'Monastic Tradition'} & self.names(monk))
        self.assertEqual(monk.features.count(), len(self.names(monk)))
        self.assertNotEqual(monk.features.get(name="Monk's Focus").description, 'old')
        self.assertEqual(monk.features.get(name='Homebrew Kick').description, 'mine')
        self.assertEqual(monk.features.get(name='Monk Subclass').selection, ['Warrior of the Open Hand'])
        wizard.refresh_from_db()
        self.assertEqual(wizard.subclass, 'Evoker')
        self.assertEqual(wizard.features.get(name='Wizard Subclass').selection, ['Evoker'])
        self.assertIn('Potent Cantrip', self.names(wizard))
        self.assertEqual(self.names(old), {'Ki'})


class ClassCombatTests(ClassTestCase):
    def setUp(self):
        super().setUp()
        self.session = CombatSession.objects.create(created_by=self.user, status='active', current_round=1)
        enemy = Enemy.objects.create(name='Test Skeleton', hp=200, ac=10, challenge_rating='1/4', creature_type='undead')
        EnemyStats.objects.create(
            enemy=enemy, strength=10, dexterity=10, constitution=10, intelligence=10, wisdom=10, charisma=10,
            hit_points=200, armor_class=10)
        self.enemy = CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', name='Test Skeleton', current_hp=200, max_hp=200,
            armor_class=10, initiative=5)

    def join(self, character):
        self.hero = CombatParticipant.objects.create(
            combat_session=self.session, participant_type='character', character=character, current_hp=60, max_hp=60,
            armor_class=14, initiative=20)
        return self.hero

    def use(self, feature, status=200, **data):
        response = self.client.post(
            f'/api/combat/sessions/{self.session.pk}/use_feature/',
            {'participant_id': self.hero.pk, 'feature_name': feature, **data}, format='json')
        self.assertEqual(response.status_code, status, response.data)
        self.hero.refresh_from_db()
        self.enemy.refresh_from_db()
        return response.data

    def new_turn(self):
        self.hero.reset_turn()
        self.hero.refresh_from_db()
        self.enemy.refresh_from_db()

    def conditions(self, participant):
        return {name.lower() for name in participant.conditions.values_list('name', flat=True)}

    def test_feature_names_only_match_whole_words(self):
        paladin = self.character('paladin', 6)
        paladin.features.create(name='Aura of Courage', feature_type='class', description='')
        paladin.features.create(name='Class Skills', feature_type='class', description='')
        hero = self.join(paladin)
        self.assertFalse(hero.is_barbarian())
        self.assertFalse(hero.is_monk())
        self.assertTrue(hero.is_paladin())

    def test_uses_and_rests(self):
        for class_name, level, method, key, uses, uses_2014 in (
            ('barbarian', 20, 'get_max_rage_uses', 'rage_uses_remaining', 6, 999),
            ('cleric', 2, 'get_channel_divinity_max_uses', 'channel_divinity_uses_remaining', 2, 1),
            ('paladin', 11, 'get_channel_divinity_max_uses', 'channel_divinity_uses_remaining', 3, 1),
            ('fighter', 4, 'get_second_wind_max_uses', 'second_wind_uses_remaining', 3, 1),
            ('druid', 6, 'get_wild_shape_max_uses', 'wild_shape_uses_remaining', 3, 2),
        ):
            with self.subTest(class_name):
                old = self.join(self.character(class_name, level, ruleset='2014'))
                self.assertEqual(getattr(old, method)(), uses_2014)
                character = self.character(class_name, level)
                hero = self.join(character)
                self.assertEqual(getattr(hero, method)(), uses)
                hero.feature_uses = {key: 0}
                hero.save()
                execute_short_rest(character)
                hero.refresh_from_db()
                self.assertEqual(hero.feature_uses[key], 1)
                execute_long_rest(character)
                hero.refresh_from_db()
                self.assertEqual(hero.feature_uses[key], uses)

    def test_second_wind_can_be_used_twice(self):
        self.join(self.character('fighter', 1))
        self.use('Second Wind')
        self.new_turn()
        self.use('Second Wind')
        self.new_turn()
        self.use('Second Wind', status=400)

    def test_wild_shape_keeps_hit_points(self):
        self.join(self.character('druid', 4))
        self.use('Wild Shape', beast_name='Brown Bear', status=400)
        self.use('Wild Shape', beast_name='Wolf')
        hero = self.hero
        self.assertEqual((hero.current_hp, hero.max_hp, hero.temporary_hp, hero.armor_class), (60, 60, 4, 13))
        self.assertTrue(hero.bonus_action_used)
        self.assertFalse(hero.action_used)
        hero.take_damage(24)
        hero.refresh_from_db()
        self.assertEqual(hero.current_hp, 40)
        self.new_turn()
        self.use('Wild Shape', revert=True)
        self.assertEqual((self.hero.current_hp, self.hero.max_hp, self.hero.armor_class), (40, 60, 14))

    def test_sear_undead(self):
        self.join(self.character('cleric', 5))
        with mock.patch.object(random, 'randint', return_value=1):
            self.use('Turn Undead')
        self.assertEqual(self.enemy.current_hp, 197)  # 3d8 of 1, and not destroyed
        self.assertEqual(self.conditions(self.enemy), {'frightened', 'incapacitated'})
        self.enemy.take_damage(1)
        self.assertEqual(self.conditions(self.enemy), set())

    def test_monk_bonus_actions(self):
        monk = self.join(self.character('monk', 10))
        self.assertEqual(monk.get_martial_arts_die(), '1d8')
        self.use('Patient Defense', use_focus=False)
        self.assertTrue(self.hero.feature_uses['disengaged'])
        self.assertFalse(self.hero.feature_uses.get('dodge_active'))
        self.assertEqual(self.hero.get_ki_pool_remaining(), 10)
        self.new_turn()
        self.use('Patient Defense')
        self.assertTrue(self.hero.feature_uses['dodge_active'])
        self.assertGreaterEqual(self.hero.temporary_hp, 2)
        self.assertEqual(self.hero.get_ki_pool_remaining(), 9)
        self.new_turn()
        self.use('Step of the Wind', use_focus=False)
        self.assertEqual(self.hero.get_ki_pool_remaining(), 9)

    def test_stunning_strike(self):
        self.join(self.character('monk', 5))
        with mock.patch.object(random, 'randint', return_value=1):
            self.use('Stunning Strike', target_id=self.enemy.pk)
        self.assertEqual(self.conditions(self.enemy), {'stunned'})
        self.use('Stunning Strike', target_id=self.enemy.pk, status=400)
        self.new_turn()
        self.assertEqual(self.conditions(self.enemy), set())
        with mock.patch.object(random, 'randint', return_value=20):
            self.use('Stunning Strike', target_id=self.enemy.pk)
        self.assertEqual(self.conditions(self.enemy), set())
        self.assertEqual(self.enemy.feature_uses['slowed_speed_reduction'], 15)
        self.assertTrue(self.enemy.feature_uses['staggered'])
        self.new_turn()
        self.assertNotIn('slowed_speed_reduction', self.enemy.feature_uses)
        self.assertNotIn('staggered', self.enemy.feature_uses)

    def test_a_stun_from_something_else_stays(self):
        self.join(self.character('monk', 5))
        stunned, _ = Condition.objects.get_or_create(name='stunned')
        self.enemy.conditions.add(stunned)
        with mock.patch.object(random, 'randint', return_value=1):
            self.use('Stunning Strike', target_id=self.enemy.pk)
        self.new_turn()
        self.assertEqual(self.conditions(self.enemy), {'stunned'})

    def test_only_chosen_metamagic_works(self):
        from combat.sorcery import can_use_metamagic
        sorcerer = self.character('sorcerer', 2)
        hero = self.join(sorcerer)
        feature = sorcerer.features.create(name='Metamagic', feature_type='class', description='')
        self.assertTrue(can_use_metamagic(hero, 'subtle', 1)[0])
        self.assertEqual(can_use_metamagic(hero, 'twinned', 2)[1], 1)
        feature.selection = ['Twinned Spell', 'Careful Spell']
        feature.save()
        self.assertFalse(can_use_metamagic(hero, 'subtle', 1)[0])

    def test_chosen_invocations_count(self):
        from combat.feats_and_invocations import has_eldritch_invocation
        warlock = self.character('warlock', 2)
        hero = self.join(warlock)
        feature = warlock.features.create(name='Eldritch Invocations', feature_type='class', description='')
        self.assertFalse(has_eldritch_invocation(hero, 'agonizing blast'))
        feature.selection = ['Agonizing Blast']
        feature.save()
        self.assertTrue(has_eldritch_invocation(hero, 'agonizing blast'))

    def test_draconic_resistance_is_permanent(self):
        sorcerer = self.character('sorcerer', 6, subclass='Draconic Sorcery')
        sorcerer.features.create(name='Elemental Affinity', feature_type='class', description='', selection=['Cold'])
        hero = self.join(sorcerer)
        hero.take_damage(20, damage_type='cold')
        self.assertEqual(hero.current_hp, 50)
        hero.take_damage(20, damage_type='fire')
        self.assertEqual(hero.current_hp, 30)

    def test_sorcerous_restoration_once_per_long_rest(self):
        sorcerer = self.character('sorcerer', 6)
        stats = sorcerer.stats
        for used, left in ((6, 3), (3, 3)):
            stats.sorcery_points_used = used
            stats.save()
            execute_short_rest(sorcerer)
            stats.refresh_from_db()
            self.assertEqual(stats.sorcery_points_used, left)
        execute_long_rest(sorcerer)
        stats.refresh_from_db()
        self.assertFalse(stats.sorcerous_restoration_used)
