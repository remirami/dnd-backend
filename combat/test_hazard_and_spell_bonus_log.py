"""Regression tests: hazard saving throws, and caster damage bonuses in the combat log."""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from characters.models import Character, CharacterClass, CharacterRace, CharacterSpell, CharacterStats
from combat.models import CombatParticipant, CombatSession, ParticipantPosition


class HazardAndSpellBonusTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='caster', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.session = CombatSession.objects.create(created_by=self.user, status='active')
        character = Character.objects.create(
            user=self.user, name='Hexa', level=1,
            character_class=CharacterClass.objects.create(name='warlock', hit_dice='d8'),
            race=CharacterRace.objects.create(name='human'),
        )
        CharacterStats.objects.create(
            character=character, dexterity=10, charisma=16, hit_points=40, max_hit_points=40, armor_class=12,
        )
        self.hero = CombatParticipant.objects.create(
            combat_session=self.session, participant_type='character', character=character,
            initiative=20, current_hp=40, max_hp=40, armor_class=12, position_x=10, position_y=10,
            feature_uses={'has_agonizing_blast': True},
        )
        self.enemy = CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', name='Orc',
            initiative=5, current_hp=30, max_hp=30, armor_class=5, position_x=25, position_y=10,
        )

    def _apply_acid(self, d20):
        ParticipantPosition.objects.create(participant=self.hero, x=10, y=10, current_hazards=['acid'])
        with patch('combat.views.participant_views.roll_d20', return_value=(d20, None)), \
                patch('combat.views.participant_views.calculate_damage', return_value=(20, '')):
            return self.client.post(f'/api/combat/participants/{self.hero.id}/apply_hazard_damage/')

    def test_hazard_with_failed_save_deals_full_damage(self):
        response = self._apply_acid(d20=2)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['hazards_applied'][0]['save_success'])
        self.assertEqual(response.data['current_hp'], 20)

    def test_hazard_with_successful_save_deals_half_damage(self):
        response = self._apply_acid(d20=19)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['hazards_applied'][0]['save_success'])
        self.assertEqual(response.data['current_hp'], 30)

    @patch('combat.spell_attacks.roll_d20', return_value=(15, ''))
    def test_agonizing_blast_bonus_is_shown_in_the_log(self, _roll):
        CharacterSpell.objects.create(character=self.hero.character, name='Eldritch Blast', level=0)
        response = self.client.post(f'/api/combat/sessions/{self.session.id}/cast_spell/', {
            'caster_id': self.hero.id, 'target_id': self.enemy.id,
            'spell_name': 'Eldritch Blast', 'spell_level': 0, 'damage_string': '1d10',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        descriptions = ' '.join(self.session.actions.values_list('description', flat=True))
        self.assertIn('Agonizing Blast', descriptions)
