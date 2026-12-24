"""Spells whose effects go on after they are cast."""
from unittest import mock

from django.contrib.auth.models import User
from rest_framework.test import APITestCase

from bestiary.models import Condition
from characters.models import Character, CharacterClass, CharacterRace, CharacterSpell, CharacterStats
from combat import lasting_spells
from combat.models import CombatAction, CombatParticipant, CombatSession
from spells.srd_spells import load_srd_spells

SPELLS = {s['name']: s for s in load_srd_spells()}


def saves(result):
    """Make every later saving throw against a lasting spell succeed or fail."""
    return mock.patch('combat.lasting_spells.roll_save', return_value=(result, 'made the save' if result else 'failed the save'))


def dice(value):
    return mock.patch('combat.utils.random.randint', side_effect=lambda low, high: min(value, high))


class LastingSpellCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('player', password='x')
        self.client.force_authenticate(self.user)
        for name in ('incapacitated', 'unconscious', 'blinded', 'poisoned', 'charmed', 'frightened', 'prone',
                     'restrained', 'paralyzed', 'petrified', 'invisible'):
            Condition.objects.get_or_create(name=name)
        self.hero = Character.objects.create(
            user=self.user, name='Hero', race=CharacterRace.objects.create(name='Human', size='M'), level=1,
            ruleset_version='2024', character_class=CharacterClass.objects.create(name='wizard', hit_dice='d6'))
        self.stats = CharacterStats.objects.create(
            character=self.hero, hit_points=500, max_hit_points=500, armor_class=10, intelligence=16,
            spell_save_dc=99, spell_slots={str(level): 4 for level in range(1, 10)})
        self.session = CombatSession.objects.create(created_by=self.user, status='active', current_round=1)
        self.caster = self.fighter('character', 20, character=self.hero, position_x=0, position_y=0)
        self.target = self.fighter('enemy', 10, position_x=20)
        self.other = self.fighter('enemy', 5, position_x=45, position_y=35)

    def fighter(self, kind, initiative, position_y=10, **fields):
        return CombatParticipant.objects.create(
            combat_session=self.session, participant_type=kind, initiative=initiative, current_hp=1000, max_hp=1000,
            armor_class=1, is_active=True, position_y=position_y, attacks_remaining=1, **fields)

    def refresh(self):
        self.session.refresh_from_db()
        for one in (self.caster, self.target, self.other):
            one.refresh_from_db()

    def cast(self, name, level=None, targets=None, **extra):
        data = SPELLS[name]
        CharacterSpell.objects.get_or_create(
            character=self.hero, name=name, defaults={'level': data['level'], 'is_prepared': True})
        CombatParticipant.objects.filter(pk=self.caster.pk).update(
            action_used=False, bonus_action_used=False, attacks_remaining=1)
        response = self.client.post(f'/api/combat/sessions/{self.session.pk}/cast_spell/', {
            'caster_id': self.caster.pk, 'spell_name': name, 'spell_level': data['level'] if level is None else level,
            'target_ids': [t.pk for t in ([self.target] if targets is None else targets)], **extra}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.refresh()
        return response

    def stand_next_to_target(self):
        """Smites follow a hit from close by."""
        CombatAction.objects.create(
            combat_session=self.session, actor=self.caster, target=self.target, action_type='attack', hit=True,
            round_number=self.session.current_round, turn_number=self.session.current_turn_index)
        CombatParticipant.objects.filter(pk=self.caster.pk).update(position_x=15, position_y=10)

    def next_turn(self, times=1):
        for _ in range(times):
            self.session.next_turn()
        self.refresh()

    def has(self, name, who=None):
        return (who or self.target).has_condition(name)

    def slots_used(self, level):
        self.stats.refresh_from_db()
        return (self.stats.expended_spell_slots or {}).get(str(level), 0)


class LastingSpellTests(LastingSpellCase):
    def test_hold_person_ends_with_a_save_at_the_end_of_the_turn(self):
        self.cast('Hold Person')
        with saves(False):
            self.next_turn(4)  # through the target's turn, and into the next round
        self.assertTrue(self.has('paralyzed'))
        with saves(True):
            self.next_turn()
        self.assertFalse(self.has('paralyzed'))
        self.assertEqual(lasting_spells.effects_on(self.target), [])
        self.assertTrue(self.session.actions.filter(description__contains='the spell ends on it').exists())

    def test_ending_concentration_ends_the_condition(self):
        self.cast('Hold Person')
        response = self.client.post(f'/api/combat/participants/{self.caster.pk}/end_concentration/')
        self.assertEqual(response.status_code, 200)
        self.refresh()
        self.assertFalse(self.has('paralyzed'))

    def test_another_concentration_spell_ends_the_first(self):
        self.cast('Hold Person')
        self.cast('Web', targets=[])
        self.assertFalse(self.has('paralyzed'))
        self.cast('Moonbeam', targets=[])
        self.assertEqual(self.session.environmental_effects.filter(is_active=True).count(), 1)

    def test_knocking_out_the_caster_ends_the_condition(self):
        self.cast('Hold Person')
        self.caster.take_damage(5000)
        self.refresh()
        self.assertFalse(self.has('paralyzed'))

    def test_casting_the_same_spell_again_frees_the_first_target(self):
        self.cast('Hold Person')
        self.cast('Hold Person', targets=[self.other], level=2, dm_override=True)
        self.assertFalse(self.has('paralyzed'))
        self.assertTrue(self.has('paralyzed', self.other))

    def test_two_spells_with_the_same_condition(self):
        self.cast('Blindness/Deafness')
        self.cast('Sunbeam')
        self.next_turn(3)
        # Sunbeam's blindness is over at the start of the caster's turn, but the other spell goes on
        self.assertFalse(lasting_spells.affected_by(self.target, 'sunbeam'))
        self.assertTrue(self.has('blinded'))

    def test_searing_smite_burns_until_a_save(self):
        self.stand_next_to_target()
        with dice(4):
            self.cast('Searing Smite', 2)
        before = self.target.current_hp
        with dice(4), saves(False):
            self.next_turn()
        self.assertEqual(before - self.target.current_hp, 8)
        with dice(4), saves(True):
            self.next_turn(3)
        self.assertEqual(before - self.target.current_hp, 16)
        with dice(4):
            self.next_turn(3)
        self.assertEqual(before - self.target.current_hp, 16)

    def test_burning_can_kill_and_the_turn_passes_on(self):
        self.stand_next_to_target()
        self.cast('Searing Smite')
        CombatParticipant.objects.filter(pk=self.target.pk).update(current_hp=1)
        self.next_turn()
        self.assertEqual(self.target.current_hp, 0)
        self.assertEqual(self.session.get_current_participant(), self.other)

    def test_acid_arrow_hurts_again_once(self):
        with dice(2):
            self.cast('Acid Arrow', 3)
            before = self.target.current_hp
            self.next_turn(2)
            self.assertEqual(before - self.target.current_hp, 6)
            self.next_turn(3)
        self.assertEqual(before - self.target.current_hp, 6)

    def test_acid_arrow_that_misses_has_no_later_damage(self):
        CombatParticipant.objects.filter(pk=self.target.pk).update(armor_class=60)
        with dice(2):
            self.cast('Acid Arrow')
        self.assertEqual(lasting_spells.effects_on(self.target), [])

    def test_damage_ends_a_charm_but_not_a_paralysis(self):
        self.cast('Charm Person')
        self.next_turn(4)
        self.assertTrue(self.has('charmed'))  # it lasts an hour
        self.target.take_damage(1)
        self.assertFalse(self.has('charmed'))
        self.next_turn(2)
        self.cast('Hypnotic Pattern')
        self.assertTrue(self.has('incapacitated'))
        self.target.take_damage(1)
        self.assertFalse(self.has('incapacitated'))
        self.cast('Hold Person')
        self.target.take_damage(1)
        self.assertTrue(self.has('paralyzed'))

    def test_flesh_to_stone_takes_three_failures(self):
        self.cast('Flesh to Stone')
        with saves(False):
            self.next_turn(8)
        self.assertTrue(self.has('petrified'))
        self.assertFalse(self.has('restrained'))
        self.client.post(f'/api/combat/participants/{self.caster.pk}/end_concentration/')
        self.refresh()
        self.assertFalse(self.has('petrified'))

    def test_a_minute_is_ten_rounds(self):
        self.cast('Blindness/Deafness')
        with saves(False):
            self.next_turn(30)
            self.assertTrue(self.has('blinded'))
            self.next_turn(3)
        self.assertFalse(self.has('blinded'))

    def test_bane_faerie_fire_and_slow(self):
        from combat.condition_effects import evaluate_attack_roll_conditions
        speed, armor_class = self.target.speed, self.target.calculate_effective_ac()
        self.cast('Bane')
        self.assertTrue(self.target.has_buff('bane'))
        self.cast('Faerie Fire')
        self.assertFalse(self.target.has_buff('bane'))
        self.assertTrue(evaluate_attack_roll_conditions(self.caster, self.target)[0])
        self.cast('Slow')
        self.assertEqual(self.target.speed, speed // 2)
        self.assertEqual(self.target.calculate_effective_ac(), armor_class - 2)
        self.assertFalse(self.target.can_use_reaction())

    def test_dispel_magic_ends_effects(self):
        self.cast('Blindness/Deafness')
        self.cast('Dispel Magic')
        self.assertFalse(self.has('blinded'))

    def test_moonbeam_hurts_at_the_end_of_the_turn_and_can_be_moved(self):
        with dice(5):
            self.cast('Moonbeam', area_x=20, area_y=10)
            before = self.target.current_hp
            with saves(False):
                self.next_turn()
                self.assertEqual(self.target.current_hp, before)
                self.next_turn()
        self.assertEqual(before - self.target.current_hp, 10)
        with saves(False):
            self.next_turn()
        self.assertEqual(self.slots_used(2), 1)
        self.cast('Moonbeam', targets=[self.other], area_x=45, area_y=35)
        self.assertEqual(self.slots_used(2), 1)
        area = self.session.environmental_effects.get(is_active=True)
        self.assertEqual((area.hazard_area_x, area.hazard_area_y), (45, 35))
        self.cast('Moonbeam', 3, targets=[self.other])  # a higher slot casts it anew
        self.assertEqual(self.slots_used(3), 1)

    def test_web_waits_for_the_creature_and_catches_it(self):
        self.cast('Web')
        self.assertFalse(self.has('restrained'))
        with saves(False):
            self.next_turn()
        self.assertTrue(self.has('restrained'))

    def walk(self, who, x, y):
        return self.client.post(f'/api/combat/sessions/{self.session.pk}/move/', {
            'participant_id': who.pk, 'target_x': x, 'target_y': y}, format='json')

    def test_walking_into_an_area(self):
        self.cast('Grease', targets=[], area_x=30, area_y=20)
        self.next_turn()
        with mock.patch('combat.battlefield.is_tile_solid', return_value=False), saves(False):
            response = self.walk(self.target, 30, 15)
        self.assertEqual(response.status_code, 200, response.data)
        self.refresh()
        self.assertTrue(self.has('prone'))
        self.assertEqual(self.session.actions.filter(description__contains='enters Grease').count(), 1)

    def test_a_web_stops_whoever_walks_into_it(self):
        self.cast('Web', targets=[], area_x=35, area_y=10)
        with saves(False):
            lasting_spells.after_move(self.session, self.target, [(20, 10), (25, 10), (30, 10)])
        self.refresh()
        self.assertEqual(self.target.position_x, 25)
        self.assertTrue(self.has('restrained'))

    def test_spike_growth_hurts_for_every_step(self):
        self.cast('Spike Growth', targets=[], area_x=20, area_y=10)
        with dice(1):
            lasting_spells.after_move(self.session, self.target, [(20, 10), (25, 10), (30, 10)])
        self.refresh()
        self.assertEqual(self.target.current_hp, 996)

    def test_spirit_guardians_go_with_the_caster_and_spare_friends(self):
        friend = self.fighter('character', 1, position_x=5)
        self.cast('Spirit Guardians', targets=[])
        self.caster.position_x = 10
        self.caster.save()
        with saves(False), dice(3):
            lasting_spells.after_move(self.session, self.caster, [(0, 0), (5, 0), (10, 0)])
            self.refresh()
            self.assertEqual(self.target.current_hp, 991)
            self.assertTrue(lasting_spells.halves_speed(self.target))
            lasting_spells.end_turn(self.session, friend)
        friend.refresh_from_db()
        self.assertEqual(friend.current_hp, 1000)

    def test_cloudkill_drifts_away(self):
        self.cast('Cloudkill', area_x=20, area_y=0)
        self.next_turn(3)
        self.assertEqual(self.session.environmental_effects.get(is_active=True).hazard_area_x, 30)

    def test_stinking_cloud_takes_the_action_for_one_turn(self):
        self.cast('Stinking Cloud')
        with saves(False):
            self.next_turn()
        self.assertTrue(self.has('poisoned'))
        self.assertTrue(self.target.action_used)
        from combat.combat_ai import resolve_enemy_turn
        self.assertIn('retches', resolve_enemy_turn(self.session, self.target)[0]['message'])
        self.next_turn()
        self.assertFalse(self.has('poisoned'))

    def test_the_website_sees_effects_without_a_condition(self):
        self.stand_next_to_target()
        self.cast('Searing Smite')
        response = self.client.get(f'/api/combat/sessions/{self.session.pk}/')
        shown = next(p for p in response.data['participants'] if p['id'] == self.target.pk)
        self.assertIn(('Searing Smite', False), [(c['name'], c.get('is_buff')) for c in shown['conditions']])

    def test_immunity_to_the_condition_keeps_the_spell_away(self):
        with mock.patch('combat.condition_effects.is_condition_immune', return_value=True):
            self.cast('Hold Person')
        self.assertEqual(lasting_spells.effects_on(self.target), [])

    def test_every_spell_with_a_lasting_effect_is_official(self):
        official = {name.lower() for name in SPELLS} | {'blindness'}
        for table in (lasting_spells.EFFECTS, lasting_spells.AREAS):
            self.assertEqual(set(table) - official, set())
        self.assertEqual(set(lasting_spells.REPEATABLE) - official, set())
        for name, effect in lasting_spells.EFFECTS.items():
            if effect.get('save') and name != 'blindness':
                self.assertTrue(effect.get('ability') or lasting_spells._rule(name).get('save_type'), name)
