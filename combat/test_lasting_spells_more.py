"""The lasting spells that work in their own way."""
from unittest import mock

from combat import lasting_spells
from combat.models import CombatParticipant
from combat.test_lasting_spells import LastingSpellCase, dice, saves


def rolls(value):
    return mock.patch('combat.lasting_spells.random.randint', side_effect=lambda low, high: max(low, min(value, high)))


class MoreLastingSpellTests(LastingSpellCase):
    def lost(self, who=None):
        who = who or self.target
        who.refresh_from_db()
        return who.max_hp - who.current_hp

    def hit_with(self, attacker, target, **fields):
        from combat.condition_effects import evaluate_attack_roll_conditions
        return evaluate_attack_roll_conditions(attacker, target, **fields)

    def to_caster(self):
        """Go on to the caster's next turn."""
        self.next_turn(3)

    def logged(self, text):
        return self.session.actions.filter(description__contains=text).exists()

    def test_heat_metal_burns_again_as_a_bonus_action(self):
        with dice(1):
            self.cast('Heat Metal')
        self.assertEqual(self.lost(), 2)
        self.assertTrue(self.hit_with(self.target, self.caster, is_melee=True)[1])
        self.to_caster()
        self.assertFalse(self.hit_with(self.target, self.caster, is_melee=True)[1])
        with self.assertRaisesMessage(AssertionError, 'already'):
            self.cast('Heat Metal', targets=[self.other])
        with dice(1):
            response = self.cast('Heat Metal')
        self.assertTrue(response.data['is_bonus_action'])
        self.assertFalse(self.caster.action_used)
        self.assertEqual((self.lost(), self.slots_used(2)), (4, 1))

    def test_heat_metal_needs_metal(self):
        with mock.patch.object(CombatParticipant, 'get_creature_type', return_value='beast'), \
                self.assertRaisesMessage(AssertionError, 'metal'):
            self.cast('Heat Metal')
        self.assertEqual(self.slots_used(2), 0)

    def test_confusion_decides_the_turn(self):
        for roll, text, acts in ((4, 'does nothing', False), (10, 'keeps its wits', True)):
            self.cast('Confusion')
            self.assertTrue(lasting_spells.affected_by(self.target, 'confusion'))
            with rolls(roll), saves(False):
                self.next_turn()
            self.assertTrue(self.logged(text))
            self.assertEqual(self.target.action_used, not acts)
            self.assertTrue(self.target.bonus_action_used and self.target.reaction_used)
            with saves(True):
                self.next_turn()
            self.assertFalse(lasting_spells.affected_by(self.target, 'confusion'))
            self.next_turn()

    def test_a_confused_creature_wanders_or_attacks_whoever_is_near(self):
        CombatParticipant.objects.filter(pk=self.other.pk).update(position_x=25, position_y=10)
        self.cast('Confusion')
        with rolls(7), saves(False), mock.patch('combat.combat_ai._execute_attack') as attack, \
                mock.patch('combat.combat_ai._get_enemy_attacks', return_value=[{'name': 'Claw'}]):
            self.next_turn()
        self.assertEqual(attack.call_args.args[2].pk, self.other.pk)
        with rolls(1), saves(False), mock.patch('combat.lasting_spells.random.choice', return_value=(-5, 0)):
            self.next_turn(3)
        self.assertEqual((self.target.position_x, self.target.position_y), (0, 10))

    def test_bestow_curse_does_what_was_chosen(self):
        self.stand_next_to_target()
        self.cast('Bestow Curse', spell_choice='attacks')
        self.assertTrue(self.hit_with(self.target, self.caster, is_melee=True)[1])
        self.assertFalse(self.hit_with(self.target, self.other, is_melee=True)[1])
        self.cast('Bestow Curse', spell_choice='WIS')
        self.assertTrue(lasting_spells.save_hindered(self.target, 'WIS'))
        self.assertFalse(lasting_spells.save_hindered(self.target, 'STR'))
        self.assertFalse(self.hit_with(self.target, self.caster, is_melee=True)[1])
        self.cast('Bestow Curse')
        self.assertEqual([name for _, _, name in lasting_spells.damage_added(self.caster, self.target, False)],
                         ['Bestow Curse'])
        self.cast('Bestow Curse', spell_choice='turns')
        with saves(False):
            self.next_turn()
        self.assertTrue(self.target.action_used and self.target.feature_uses['dodge_active'])

    def test_a_strong_bestow_curse_needs_no_concentration(self):
        self.stand_next_to_target()
        self.cast('Bestow Curse', level=5)
        self.assertFalse(self.caster.is_concentrating)
        self.cast('Hold Person', targets=[self.other])
        self.assertTrue(lasting_spells.affected_by(self.target, 'bestow curse'))

    def test_ray_of_enfeeblement(self):
        self.cast('Ray of Enfeeblement')
        self.assertTrue(lasting_spells.save_hindered(self.target, 'STR'))
        self.assertTrue(self.hit_with(self.target, self.caster, is_melee=True)[1])
        self.assertGreater(lasting_spells.damage_lost(self.target), 0)
        with saves(True):
            self.next_turn(2)
        self.assertEqual(lasting_spells.damage_lost(self.target), 0)

    def test_a_resisted_ray_weakens_one_attack(self):
        with mock.patch('combat.spell_casting.roll_d20', return_value=(20, '')):
            self.stats.spell_save_dc = 1
            self.stats.save()
            self.cast('Ray of Enfeeblement')
        self.assertTrue(self.hit_with(self.target, self.caster, is_melee=True)[1])
        self.assertFalse(self.hit_with(self.target, self.caster, is_melee=True)[1])

    def test_phantasmal_force_torments_each_turn(self):
        self.cast('Phantasmal Force')
        self.assertEqual(self.lost(), 0)
        with saves(False), dice(1):
            self.to_caster()
        self.assertEqual(self.lost(), 2)

    def test_telekinesis_holds_one_creature_until_the_next_turn_ends(self):
        self.cast('Telekinesis')
        self.assertTrue(self.has('restrained'))
        self.to_caster()
        self.assertTrue(self.has('restrained'))
        self.cast('Telekinesis', targets=[self.other])
        self.assertFalse(self.has('restrained'))
        self.assertTrue(self.has('restrained', self.other))
        self.assertEqual(self.slots_used(5), 1)
        self.next_turn(4)
        self.assertFalse(self.has('restrained', self.other))

    def test_flame_blade_strikes_in_the_same_turn(self):
        self.stand_next_to_target()
        response = self.cast('Flame Blade')
        self.assertTrue(response.data['is_bonus_action'])
        self.assertEqual(self.lost(), 0)
        with dice(1), mock.patch('combat.spell_attacks.roll_d20', return_value=(15, '')):
            response = self.cast('Flame Blade')
        self.assertFalse(response.data['is_bonus_action'])
        self.assertEqual((self.lost(), self.slots_used(2)), (6, 1))  # 3d6 and the Intelligence modifier

    def test_conjure_fey_attacks_and_frightens(self):
        with dice(1), mock.patch('combat.spell_attacks.roll_d20', return_value=(15, '')):
            self.cast('Conjure Fey')
        self.assertEqual(self.lost(), 6)
        self.assertTrue(self.has('frightened'))
        self.to_caster()
        self.assertFalse(self.has('frightened'))
        with mock.patch('combat.spell_attacks.roll_d20', return_value=(15, '')):
            self.assertTrue(self.cast('Conjure Fey').data['is_bonus_action'])
        self.assertEqual(self.slots_used(6), 1)

    def test_blade_barrier_cuts_whoever_stays(self):
        with dice(1):
            self.cast('Blade Barrier', area_x=20, area_y=10)
            before = self.lost()
            with saves(False):
                self.next_turn(2)
        self.assertEqual(self.lost() - before, 6)

    def test_conjured_animals_move_and_strike_foes_only(self):
        self.cast('Conjure Animals', targets=[], area_x=45, area_y=0)
        self.assertEqual(self.lost(), 0)
        with saves(False):
            self.to_caster()
        with saves(False), dice(1):
            self.cast('Conjure Animals', targets=[], area_x=20, area_y=10)
        self.assertEqual((self.lost(), self.lost(self.caster), self.slots_used(3)), (3, 0, 1))
        data = {'caster_id': self.caster.pk, 'spell_name': 'Conjure Animals', 'spell_level': 3, 'target_ids': [],
                'area_x': 0, 'area_y': 0}
        response = self.client.post(f'/api/combat/sessions/{self.session.pk}/cast_spell/', data, format='json')
        self.assertEqual(response.status_code, 400)  # it moves once a turn

    def test_conjure_celestial_heals_friends_and_sears_foes(self):
        CombatParticipant.objects.filter(pk=self.caster.pk).update(position_x=15, position_y=10, current_hp=900)
        with saves(False), dice(1):
            self.cast('Conjure Celestial', targets=[], area_x=20, area_y=10)
        self.assertEqual(self.lost(), 6)
        self.assertEqual(self.caster.current_hp, 907)  # 4d12 and the Intelligence modifier

    def test_conjure_elemental_holds_and_hurts_with_the_chosen_element(self):
        self.cast('Conjure Elemental', targets=[], area_x=20, area_y=10, damage_type_name='cold')
        with saves(False), dice(1), mock.patch.object(
                CombatParticipant, '_resist_damage', side_effect=lambda amount, kind: (amount, None)) as taken:
            self.next_turn()
            self.assertEqual({call.args[1] for call in taken.call_args_list}, {'cold'})
        self.assertEqual(self.lost(), 8)
        self.assertTrue(self.has('restrained'))
        with saves(False), dice(1):
            self.next_turn(3)
        self.assertEqual(self.lost(), 12)
        with saves(True):
            self.next_turn(3)
        self.assertFalse(self.has('restrained'))

    def test_minor_elementals_add_damage_near_the_caster(self):
        CombatParticipant.objects.filter(pk=self.caster.pk).update(position_x=10, position_y=10)
        self.cast('Conjure Minor Elementals', targets=[])
        self.assertEqual(len(lasting_spells.damage_added(self.caster, self.target, False)), 1)
        self.assertEqual(lasting_spells.damage_added(self.caster, self.other, False), [])
        self.assertTrue(lasting_spells.halves_speed(self.target))

    def test_guardian_of_faith_vanishes_after_60_damage(self):
        self.cast('Guardian of Faith', targets=[], area_x=20, area_y=10)
        self.assertFalse(self.caster.is_concentrating)
        with saves(False):
            self.next_turn(12)
        self.assertEqual(self.lost(), 60)
        self.assertFalse(self.session.environmental_effects.filter(is_active=True).exists())

    def test_nobody_casts_in_silence(self):
        self.cast('Silence', targets=[], area_x=0, area_y=0)
        self.assertTrue(lasting_spells.is_silenced(self.caster))
        self.assertFalse(lasting_spells.is_silenced(self.other))
        with self.assertRaisesMessage(AssertionError, 'Silence'):
            self.cast('Fire Bolt')
        self.caster.take_damage(20, damage_type='thunder')
        self.assertEqual(self.lost(self.caster), 0)

    def test_earthquake_knocks_down_again_when_the_casters_turn_ends(self):
        self.cast('Earthquake', targets=[], area_x=20, area_y=10)
        self.assertFalse(self.has('prone'))
        with saves(False):
            self.next_turn()
        self.assertTrue(self.has('prone'))

    def test_storm_of_vengeance_changes_every_turn(self):
        self.cast('Storm of Vengeance', targets=[], area_x=20, area_y=10)
        with saves(False), dice(1):
            for total in (4, 14, 16, 17):  # acid, lightning, hail, freezing rain
                self.to_caster()
                self.assertEqual(self.lost(), total)
        self.assertEqual(self.lost(self.caster), 0)

    def test_holy_aura_protects_the_casters_side(self):
        self.cast('Holy Aura', targets=[self.caster])
        self.assertTrue(lasting_spells.save_helped(self.caster, 'WIS'))
        self.assertFalse(lasting_spells.save_helped(self.target, 'WIS'))
        self.assertTrue(self.hit_with(self.target, self.caster, is_melee=True)[1])
        with saves(False), mock.patch.object(CombatParticipant, 'is_undead', return_value=True):
            note = lasting_spells.holy_aura_blinds(self.session, self.target, self.caster, True)
        self.assertIn('blinded', note)
        self.assertTrue(self.has('blinded'))
