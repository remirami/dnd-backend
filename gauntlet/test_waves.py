"""The waves, rests and rewards of the Gauntlet."""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from characters.models import Character, CharacterClass, CharacterRace, CharacterStats
from combat.spell_attacks import _advantage
from combat.test_srd_5_2_monsters import update
from encounters.services.encounter_calculator import budgets, xp_of
from gauntlet.models import GauntletRun
from gauntlet.services.wave_generator import THEME_PREFERENCES, WaveGenerator


class WaveBudgetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        update()

    def test_waves_fit_the_budget_and_the_theme(self):
        generator = WaveGenerator()
        for levels in ([1] * 4, [5] * 4, [5], [3, 8], [17] * 4, [20] * 6):
            for theme, types in THEME_PREFERENCES.items():
                for wave in range(1, 13):
                    enemies = generator.pick_enemies_for_wave(theme, levels, wave)
                    budget = generator.budget_for(levels, wave)
                    with self.subTest(levels=levels, theme=theme, wave=wave):
                        self.assertTrue(enemies)
                        self.assertLessEqual({e.creature_type for e in enemies}, set(types))
                        cost = sum(xp_of(e.challenge_rating) for e in enemies)
                        self.assertTrue(cost <= budget or len(enemies) == 1, f'{cost} of {budget}')

    def test_budgets_rise_and_dip_after_a_rest(self):
        generator = WaveGenerator()
        spent = [generator.budget_for([5] * 4, wave) / budgets([5] * 4)['moderate'] for wave in range(1, 14)]
        for peak in (2, 5, 9):
            self.assertEqual(max(spent[:peak + 1]), spent[peak])
        self.assertLess(spent[3], spent[2])
        self.assertLess(spent[6], spent[5])
        self.assertEqual(spent[10:], sorted(spent[10:]))
        self.assertEqual(generator.budget_for([5], 1) * 4, generator.budget_for([5, 5], 1))

    def test_high_levels_get_a_smaller_part_of_their_budget(self):
        generator = WaveGenerator()
        self.assertAlmostEqual(generator.budget_for([17] * 4, 10) / budgets([17] * 4)['moderate'], 1.2 * 1.21 * 0.8)


class RunTests(TestCase):
    def setUp(self):
        update('Commoner', 'Goblin Warrior', 'Ogre', 'Wolf')
        self.user = User.objects.create_user('ann', password='x')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.run_ = GauntletRun.objects.create(user=self.user, name='Trial', theme='colosseum')
        self.wizard, self.fighter = self.hero('Ada', 'wizard', 'd6'), self.hero('Bo', 'fighter', 'd10')
        self.run_.start_run()

    def hero(self, name, class_name, die):
        character_class, _ = CharacterClass.objects.get_or_create(
            name=class_name, defaults={'hit_dice': die, 'primary_ability': 'INT', 'saving_throw_proficiencies': 'INT,WIS'})
        race, _ = CharacterRace.objects.get_or_create(name='human')
        character = Character.objects.create(
            user=self.user, name=name, character_class=character_class, race=race, level=6)
        CharacterStats.objects.create(
            character=character, strength=10, dexterity=10, constitution=14, intelligence=16, wisdom=10, charisma=10,
            hit_points=40, max_hit_points=40, armor_class=12, speed=30, spell_slots={'1': 4, '2': 3, '3': 3})
        return self.run_.add_hero(character)

    def clear_wave(self, **hit_points):
        """Win the current wave, with these hit points left by hero name."""
        session = self.run_.current_combat_session
        session.participants.filter(participant_type='enemy').update(current_hp=0)
        for hero in (self.wizard, self.fighter):
            session.participants.filter(character=hero.character).update(current_hp=hit_points.get(hero.name, 40))
        response = self.client.post(f'/api/gauntlet/{self.run_.pk}/sync_wave/')
        self.refresh()
        return response.json()

    def refresh(self):
        self.run_ = GauntletRun.objects.get(pk=self.run_.pk)
        self.wizard.refresh_from_db()
        self.fighter.refresh_from_db()

    def choose(self, choice, **details):
        response = self.client.post(
            f'/api/gauntlet/{self.run_.pk}/respite/', {'choice_type': choice, 'details': details}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.refresh()
        return response.json()['result']

    def spend_slots(self, **slots):
        stats = self.wizard.character.stats
        stats.expended_spell_slots = {level.strip('_'): count for level, count in slots.items()}
        stats.save()
        return stats

    def next_wave(self):
        response = self.client.post(f'/api/gauntlet/{self.run_.pk}/next_wave/')
        self.assertEqual(response.status_code, 200, response.content)
        self.refresh()
        return self.run_.current_combat_session.participants

    def test_breather_spends_a_third_of_the_hit_dice_and_gets_the_fallen_up(self):
        reply = self.clear_wave(Ada=0, Bo=10)
        self.assertFalse(reply['full_rest'])
        self.assertFalse(self.wizard.is_alive)
        with patch('gauntlet.services.recovery.random.randint', return_value=3):
            result = self.choose('breather')
        # Ada gets up with 40 / 4 and both roll two of their six dice: 3 + 2 each
        self.assertEqual((self.wizard.is_alive, self.wizard.current_hp, self.wizard.hit_dice_remaining), (True, 20, 4))
        self.assertEqual((self.fighter.current_hp, self.fighter.hit_dice_remaining), (20, 4))
        self.assertEqual(result['returned'], ['Ada'])
        self.assertEqual(self.next_wave().filter(participant_type='character').count(), 2)

    def test_other_rewards_leave_the_fallen_out(self):
        self.clear_wave(Ada=0, Bo=10)
        self.choose('supply_drop')
        self.assertFalse(self.wizard.is_alive)
        self.assertEqual(self.next_wave().filter(participant_type='character').count(), 1)

    def test_full_rest_after_every_third_wave_but_not_after_the_last(self):
        for wave, rests in ((2, False), (3, True), (6, True), (9, True), (10, False)):
            with self.subTest(wave=wave):
                GauntletRun.objects.filter(pk=self.run_.pk).update(current_wave=wave, status='active')
                self.wizard.hit_dice_remaining = 1
                self.wizard.save()
                stats = self.spend_slots(_1=4, _3=2)
                reply = self.clear_wave(Ada=0, Bo=5)
                stats.refresh_from_db()
                self.assertEqual(reply['full_rest'], rests)
                self.assertEqual(reply['run']['full_rest'], rests)
                self.assertEqual((self.wizard.current_hp, self.fighter.current_hp), (40, 40) if rests else (0, 5))
                self.assertEqual(self.wizard.hit_dice_remaining, 6 if rests else 1)
                self.assertEqual(stats.expended_spell_slots, {} if rests else {'1': 4, '3': 2})
        self.assertEqual(self.wizard.character.stats.hit_points, 40)

    def test_arcane_surge_restores_the_highest_spent_slot(self):
        stats = self.spend_slots(_1=4, _3=2)
        self.clear_wave()
        self.assertEqual(self.choose('arcane_surge')['restored_slots'], 1)
        stats.refresh_from_db()
        self.assertEqual(stats.expended_spell_slots, {'1': 4, '3': 1})

    def test_arcane_surge_without_spent_slots(self):
        self.clear_wave()
        self.assertEqual(self.choose('arcane_surge')['restored_slots'], 0)

    def test_opening_the_page_again_does_not_undo_the_reward(self):
        self.clear_wave(Ada=0, Bo=10)
        self.choose('breather')
        healed, score = self.wizard.current_hp, self.run_.score
        self.client.post(f'/api/gauntlet/{self.run_.pk}/sync_wave/')
        self.refresh()
        self.assertEqual((self.wizard.current_hp, self.run_.score, self.run_.status), (healed, score, 'ready_for_wave'))

    def test_speed_and_armor_boons_last_for_one_wave(self):
        for kind, read, bonus in (('speed_boost', 'get_speed', 10), ('ac_boost', 'calculate_effective_ac', 2)):
            with self.subTest(kind=kind):
                usual = getattr(self.run_.current_combat_session.participants.get(character__name='Bo'), read)()
                self.clear_wave()
                self.choose('tactical_boon', boon_kind=kind)
                self.assertEqual(getattr(self.next_wave().get(character__name='Bo'), read)(), usual + bonus)
                self.clear_wave()
                self.choose('supply_drop')
                self.assertEqual(getattr(self.next_wave().get(character__name='Bo'), read)(), usual)

    def test_ambush_instincts_help_only_the_first_attack(self):
        self.clear_wave()
        self.choose('tactical_boon', boon_kind='advantage_first_strike')
        participants = self.next_wave()
        session, enemy = self.run_.current_combat_session, participants.filter(participant_type='enemy').first()
        for hero in (participants.get(character__name='Ada'), participants.get(character__name='Bo')):
            self.assertIn('Ambush Instincts', _advantage(session, hero, enemy, True, False)[0])
            hero.refresh_from_db()
            self.assertNotIn('Ambush Instincts', _advantage(session, hero, enemy, True, False)[0])

    def test_ambush_instincts_help_a_weapon_attack(self):
        self.clear_wave()
        self.choose('tactical_boon', boon_kind='advantage_first_strike')
        participants = self.next_wave()
        session, enemy = self.run_.current_combat_session, participants.filter(participant_type='enemy').first()
        enemy.current_hp = enemy.max_hp = 500
        enemy.save()
        order = list(session.participants.order_by('-initiative', 'pk'))
        fighter = participants.get(character__name='Bo')
        session.current_turn_index = next(i for i, p in enumerate(order) if p.pk == fighter.pk)
        session.save()
        session.participants.filter(pk=fighter.pk).update(attacks_remaining=2)
        for first in (True, False):
            reply = self.client.post(f'/api/combat/sessions/{session.pk}/attack/', {
                'attacker_id': fighter.pk, 'target_id': enemy.pk, 'attack_name': 'Unarmed Strike'}, format='json')
            self.assertEqual(reply.status_code, 200, reply.content)
            self.assertEqual('Ambush Instincts' in reply.json()['advantage_reasons'], first)
