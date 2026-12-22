"""Regression tests: saving throw proficiency, and waking up without affecting other creatures."""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from bestiary.models import Condition, Enemy, EnemyAction, EnemyConditionImmunity
from characters.models import Character, CharacterClass, CharacterProficiency, CharacterRace, CharacterStats
from combat.models import CombatParticipant, CombatSession


class SaveAndConditionTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='player', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.session = CombatSession.objects.create(created_by=self.user, status='active')
        self.fighter = CharacterClass.objects.create(
            name='fighter', hit_dice='d10', saving_throw_proficiencies='STR, CON',
        )
        self.race = CharacterRace.objects.create(name='human')
        self.hero = self._hero('Hero')

    def _hero(self, name, session=None):
        character = Character.objects.create(
            user=self.user, name=name, level=5, character_class=self.fighter, race=self.race,
        )
        CharacterStats.objects.create(
            character=character, strength=14, dexterity=14, constitution=14,
            hit_points=40, max_hit_points=40, armor_class=12,
        )
        return CombatParticipant.objects.create(
            combat_session=session or self.session, participant_type='character', character=character,
            initiative=10, current_hp=40, max_hp=40, armor_class=12,
        )


class SavingThrowProficiencyTests(SaveAndConditionTestCase):
    def test_modifier_includes_proficiency_only_for_class_saves(self):
        self.assertEqual(self.hero.get_save_modifier('STR'), 5)  # +2 STR, +3 proficiency at level 5
        self.assertEqual(self.hero.get_save_modifier('CON'), 5)
        self.assertEqual(self.hero.get_save_modifier('DEX'), 2)

    def test_recorded_save_proficiency_counts(self):
        CharacterProficiency.objects.create(
            character=self.hero.character, proficiency_type='saving_throw', ability_score='DEX',
        )
        self.assertEqual(self.hero.get_save_modifier('DEX'), 5)

    def test_monsters_have_no_class_saves(self):
        orc = CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', name='Orc',
            initiative=5, current_hp=15, max_hp=15, armor_class=13,
        )
        self.assertFalse(orc.is_proficient_in_save('STR'))

    def test_saving_throw_endpoint_adds_proficiency(self):
        with patch('combat.views.combat_action_views.roll_d20', return_value=(10, '10')):
            totals = {
                save: self.client.post(f'/api/combat/sessions/{self.session.id}/saving_throw/', {
                    'participant_id': self.hero.id, 'save_type': save, 'save_dc': 15,
                }, format='json').data['save_total']
                for save in ('CON', 'DEX')
            }
        self.assertEqual(totals, {'CON': 15, 'DEX': 12})

    def test_concentration_check_adds_proficiency(self):
        self.hero.is_concentrating = True
        self.hero.concentration_spell = 'Bless'
        self.hero.save()
        with patch('combat.utils.roll_d20', return_value=(5, '5')):
            broken, total, _dc, _message = self.hero.check_concentration(damage_amount=10)
        self.assertEqual(total, 10)
        self.assertFalse(broken)

    def test_monster_breath_weapon_save_adds_proficiency(self):
        from combat.combat_ai import _execute_special_action
        enemy = Enemy.objects.create(name='Drake', hp=50, ac=14, challenge_rating='3')
        breath = EnemyAction.objects.create(
            enemy=enemy, name='Breath', attack_type='saving_throw',
            saving_throw_dc=15, saving_throw_ability='CON', half_damage_on_save=True,
        )
        drake = CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', name='Drake',
            initiative=5, current_hp=50, max_hp=50, armor_class=14,
        )
        # 10 + 2 CON + 3 proficiency meets DC 15; without proficiency it would fail and deal 20
        with patch('combat.combat_ai.roll_d20', return_value=(10, '10')), \
                patch('combat.combat_ai.random.randint', return_value=20):
            _execute_special_action(self.session, drake, [self.hero], breath)
        self.hero.refresh_from_db()
        self.assertEqual(self.hero.current_hp, 30)


class RegainConsciousnessTests(SaveAndConditionTestCase):
    def setUp(self):
        super().setUp()
        self.condition = Condition.objects.create(name='Unconscious')
        other_session = CombatSession.objects.create(created_by=self.user, status='active')
        self.bystander = self._hero('Bystander', session=other_session)
        self.immunity = EnemyConditionImmunity.objects.create(
            enemy=Enemy.objects.create(name='Construct', hp=10, ac=10, challenge_rating='1'),
            condition=self.condition,
        )
        for participant in (self.hero, self.bystander):
            participant.current_hp = 0
            participant.is_active = False
            participant.save()
            participant.conditions.add(self.condition)

    def assert_only_hero_woke(self):
        self.assertFalse(self.hero.conditions.filter(name='Unconscious').exists())
        self.assertTrue(self.bystander.conditions.filter(name='Unconscious').exists())
        self.assertTrue(EnemyConditionImmunity.objects.filter(pk=self.immunity.pk).exists())

    def test_healing_wakes_only_the_healed_character(self):
        self.hero.heal(5)
        self.assert_only_hero_woke()

    def test_natural_20_death_save_wakes_only_the_roller(self):
        self.hero.make_death_save(roll=20)
        self.assert_only_hero_woke()
