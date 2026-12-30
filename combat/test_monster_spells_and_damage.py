"""Monsters keep to their daily spell uses, and each damage type of a hit is resisted on its own."""
from unittest.mock import patch

from bestiary.models import DamageType, EnemyResistance
from characters.models import CharacterResistance
from combat.combat_ai import (
    _get_enemy_attacks,
    _execute_attack,
    _parse_damage_parts,
    _split_half,
    execute_ai_legendary_action,
    resolve_enemy_turn,
)
from combat.models import CombatAction
from combat.test_srd_5_2_monsters import MonsterFightCase
from encounters.models import Encounter, EncounterEnemy


class DailySpellTests(MonsterFightCase):
    def test_many_rounds_never_exceed_the_limit(self):
        mage = self.monster('Mage')
        for number in range(1, 16):
            self.session.current_round = number
            self.session.save()
            self.hero.current_hp = self.hero.max_hp
            self.hero.is_active = True
            self.hero.save()
            mage.refresh_from_db()
            resolve_enemy_turn(self.session, mage)
        cast = list(CombatAction.objects.filter(actor=mage).values_list('attack_name', flat=True))
        self.assertLessEqual(cast.count('Fireball'), 2)
        self.assertLessEqual(cast.count('Cone of Cold'), 1)
        self.assertGreater(cast.count('Fireball') + cast.count('Cone of Cold'), 0)

    def test_cast_spell_endpoint_uses_the_same_limit_in_practice_fights(self):
        dragon = self.monster('Adult Red Dragon')
        self.assertTrue(dragon.can_cast_enemy_spell('Fireball'))
        dragon.use_enemy_spell('Fireball')
        self.assertFalse(dragon.can_cast_enemy_spell('Fireball'))
        self.assertTrue(dragon.can_cast_enemy_spell('Scorching Ray'))


class MixedDamageTests(MonsterFightCase):
    def resist(self, name, kind='resistance'):
        damage_type, _ = DamageType.objects.get_or_create(name=name)
        CharacterResistance.objects.create(
            character=self.hero.character, damage_type=damage_type, resistance_type=kind, source='Test')

    def lost(self, *args, **kwargs):
        before = self.hero.current_hp
        self.hero.take_damage(*args, **kwargs)
        return before - self.hero.current_hp

    def setUp(self):
        super().setUp()
        self.hero.max_hp = self.hero.current_hp = 500
        self.hero.save()

    def test_only_the_matching_part_is_resisted(self):
        self.resist('poison', 'immunity')
        parts = [(7, 'piercing'), (8, 'poison')]
        self.assertEqual(self.lost(15, damage_type='piercing', damage_parts=parts), 7)
        self.assertEqual(self.hero.last_resistance_info['damage_type'], 'poison')
        self.assertEqual(self.lost(18, damage_type='piercing', damage_parts=parts), 10)  # 3 added on top
        self.assertEqual(self.lost(15, damage_type='poison'), 0)

    def test_two_resisted_parts_are_summed_up(self):
        self.resist('fire')
        self.resist('cold')
        self.assertEqual(self.lost(20, damage_parts=[(10, 'fire'), (10, 'cold')]), 10)
        info = self.hero.last_resistance_info
        self.assertEqual((info['damage_type'], info['original_damage'], info['actual_damage']), ('fire and cold', 20, 10))

    def test_spider_bite_against_poison_immunity(self):
        self.resist('poison', 'immunity')
        spider = self.monster('Giant Spider')
        bite = next(a for a in _get_enemy_attacks(spider, spider.resolve_enemy()) if a['name'] == 'Bite')
        with patch('combat.combat_ai.roll_d20', return_value=(19, '')), \
                patch('combat.combat_ai.random.randint', return_value=4):
            result = _execute_attack(self.session, spider, self.hero, bite)
        self.assertEqual((result['damage'], result['damage_type']), (15, 'piercing and poison'))
        self.assertEqual(self.hero.current_hp, 500 - 7)

    def test_attack_endpoint_splits_types_too(self):
        self.resist('poison', 'immunity')
        spider = self.monster('Giant Spider', initiative=20)
        with patch('combat.weapon_attacks.random.randint', return_value=4), \
                patch('combat.weapon_attacks.roll_d20', return_value=(19, '19')):
            response = self.client.post(f'/api/combat/sessions/{self.session.pk}/attack/', {
                'attacker_id': spider.pk, 'target_id': self.hero.pk, 'attack_name': 'Bite'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.hero.refresh_from_db()
        self.assertEqual(self.hero.current_hp, 500 - 7)

    def test_legendary_attack_splits_types(self):
        dragon = self.monster('Adult Red Dragon', legendary_actions_max=3, legendary_actions_remaining=3)
        self.resist('fire', 'immunity')
        with patch('combat.monster_spells.plan_spell', return_value=None), \
                patch('combat.combat_ai.roll_d20', return_value=(19, '')), \
                patch('combat.combat_ai.random.randint', return_value=1):
            result = execute_ai_legendary_action(self.session, dragon)
        self.hero.refresh_from_db()
        fire = sum(
            d.dice_count for d in self.act(dragon, result['action_name']).damage_rolls.all() if d.damage_type.name.lower() == 'fire')
        self.assertGreater(fire, 0)
        self.assertEqual(self.hero.current_hp, 500 - (result['damage'] - fire))

    def test_encounter_monster_resists_each_type(self):
        spider = self.monster('Giant Spider')
        enemy = spider.resolve_enemy()
        encounter = Encounter.objects.create(name='Nest')
        spider.encounter_enemy = EncounterEnemy.objects.create(
            encounter=encounter, enemy=enemy, name='Giant Spider', current_hp=26)
        fire, _ = DamageType.objects.get_or_create(name='fire')
        EnemyResistance.objects.create(enemy=enemy, damage_type=fire, resistance_type='vulnerability')
        spider.take_damage(10, damage_parts=[(5, 'fire'), (5, 'cold')])
        self.assertEqual(spider.current_hp, 300 - 15)

    def test_rolling_and_halving_parts(self):
        self.assertEqual([t for _, t in _parse_damage_parts('2d8 bludgeoning + 4d6 cold')], ['bludgeoning', 'cold'])
        self.assertEqual(_parse_damage_parts('5'), [(5, 'untyped')])
        self.assertEqual(sum(a for a, _ in _split_half([(5, 'fire'), (5, 'cold'), (5, 'acid')])), 7)


class PackTacticsTests(MonsterFightCase):
    def advantage(self, **helper):
        """Why a Wolf attacks the hero with advantage while another Wolf is somewhere on the battlefield."""
        self.hero.position_x = self.hero.position_y = 10
        self.hero.save()
        wolf = self.monster('Wolf', initiative=30, position_x=15, position_y=10)
        other = self.monster('Wolf', position_y=10, **helper)
        with patch('combat.weapon_attacks.roll_d20', return_value=(2, '2')):
            response = self.client.post(f'/api/combat/sessions/{self.session.pk}/attack/', {
                'attacker_id': wolf.pk, 'target_id': self.hero.pk, 'attack_name': 'Bite'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        other.delete()
        wolf.delete()
        self.assertEqual(response.data['is_advantage'], bool(response.data['advantage_reasons']))
        return response.data['advantage_reasons']

    def test_an_ally_only_helps_within_5_feet_of_the_target(self):
        self.assertIn('Pack Tactics', self.advantage(position_x=5))
        self.assertEqual(self.advantage(position_x=20), [])
        self.assertEqual(self.advantage(position_x=100), [])

    def test_an_incapacitated_ally_does_not_help(self):
        with patch('combat.models.CombatParticipant.is_incapacitated', lambda p: p.position_x == 5):
            self.assertEqual(self.advantage(position_x=5), [])
