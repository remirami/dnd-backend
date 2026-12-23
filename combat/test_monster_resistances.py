"""Monsters in fights without an encounter (practice fights and the gauntlet) are looked up by name."""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from bestiary.models import DamageType, Enemy, EnemyResistance, EnemyStats
from characters.models import Character, CharacterClass, CharacterRace, CharacterSpell, CharacterStats
from combat.condition_effects import evaluate_attack_roll_conditions
from combat.models import CombatParticipant, CombatSession
from combat.spell_rules import can_heal_target


class PracticeMonsterResistanceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('tester', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.session = CombatSession.objects.create(created_by=self.user, status='active', current_round=1)
        wizard = CharacterClass.objects.create(name='wizard', hit_dice='d6')
        character = Character.objects.create(
            name='Wanda', user=self.user, level=5, character_class=wizard,
            race=CharacterRace.objects.create(name='human', size='M'))
        CharacterStats.objects.create(
            character=character, hit_points=30, max_hit_points=30, armor_class=10, intelligence=18, strength=16,
            spell_slots={'1': 4, '3': 2})
        for name, level in (('Fire Bolt', 0), ('Vampiric Touch', 3)):
            CharacterSpell.objects.create(character=character, name=name, level=level, is_prepared=True)
        self.hero = CombatParticipant.objects.create(
            combat_session=self.session, participant_type='character', character=character,
            current_hp=10, max_hp=30, armor_class=10, initiative=20)

    def monster(self, name, hp=100, speed='30 ft.', creature_type='elemental', token=None, **resistances):
        enemy = Enemy.objects.create(name=name, hp=hp, ac=1, challenge_rating='5', creature_type=creature_type, size='H')
        EnemyStats.objects.create(enemy=enemy, hit_points=hp, armor_class=1, speed=speed)
        for damage_type, kind in resistances.items():
            EnemyResistance.objects.create(
                enemy=enemy, damage_type=DamageType.objects.get_or_create(name=damage_type)[0], resistance_type=kind)
        return CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', name=token or name,
            current_hp=hp, max_hp=hp, armor_class=1, initiative=1, position_x=5)

    def cast(self, spell, target, **data):
        return self.client.post(f'/api/combat/sessions/{self.session.pk}/cast_spell/', {
            'caster_id': self.hero.pk, 'target_id': target.pk, 'spell_name': spell, **data}, format='json')

    def test_immunity_resistance_and_vulnerability(self):
        monster = self.monster(
            'Fire Elemental', fire='immunity', slashing='resistance', cold='vulnerability', token='Fire Elemental 2')
        for damage_type, hp in (('fire', 100), ('slashing', 95), ('cold', 75), ('acid', 65)):
            monster.take_damage(10, damage_type=damage_type)
            self.assertEqual(monster.current_hp, hp, damage_type)

    def test_a_spell_reports_the_damage_really_taken(self):
        monster = self.monster('Fire Elemental', fire='immunity')
        with patch('random.randint', return_value=15):
            response = self.cast('Fire Bolt', monster)
        self.assertEqual(response.status_code, 200, response.data)
        monster.refresh_from_db()
        self.assertEqual(monster.current_hp, 100)
        self.assertEqual(response.data['target_results'][0]['damage'], 0)
        action = self.session.actions.last()
        self.assertIn('IMMUNE to fire!', action.description)
        self.assertEqual(action.damage_amount, 0)

    def test_draining_heals_by_the_damage_really_taken(self):
        monster = self.monster('Wraith', necrotic='immunity', creature_type='undead')
        with patch('random.randint', return_value=6):
            response = self.cast('Vampiric Touch', monster, spell_level=3)
        self.assertEqual(response.status_code, 200, response.data)
        self.hero.refresh_from_db()
        self.assertEqual(self.hero.current_hp, 10)

    def test_a_hex_is_not_resisted_with_the_weapon(self):
        monster = self.monster('Fire Elemental', bludgeoning='resistance')
        self.hero.add_buff('Hex', caster_id=self.hero.pk)
        self.hero.feature_uses['hex_target_id'] = monster.pk
        self.hero.save()
        with patch('combat.views.combat_action_views._is_quarry', side_effect=lambda a, t, spell: spell == 'hex'), \
                patch('random.randint', return_value=6):
            response = self.client.post(f'/api/combat/sessions/{self.session.pk}/attack/', {
                'attacker_id': self.hero.pk, 'target_id': monster.pk, 'attack_name': 'Unarmed Strike'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        monster.refresh_from_db()
        info = response.data['resistance_info']
        self.assertEqual(info['damage_type'], 'bludgeoning')
        # All 6 necrotic damage, and half of the strike's
        self.assertEqual(100 - monster.current_hp, 6 + info['original_damage'] // 2)
        self.assertEqual(response.data['damage'], 100 - monster.current_hp)
        self.assertIn('RESISTED bludgeoning', self.session.actions.last().description)

    def test_other_facts_come_from_the_monster_too(self):
        monster = self.monster('Zombie', speed='20 ft.', creature_type='undead', token='Zombie 3')
        self.assertEqual(monster.speed, 20)
        self.assertTrue(monster.is_undead())
        self.assertEqual(monster.get_challenge_rating_value(), 5)
        with patch('combat.spell_rules.get_spell_rule', return_value={'no_undead_or_construct': True}):
            self.assertFalse(can_heal_target(monster, 'Heal'))
        self.hero.add_buff('Protection from Evil and Good', caster_id=self.hero.pk)
        self.assertIn('undead', str(evaluate_attack_roll_conditions(monster, self.hero)))
