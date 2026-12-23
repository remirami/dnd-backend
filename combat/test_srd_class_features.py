"""SRD 5.2 class features that add something to attacks, spells, defences and turns."""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from bestiary.models import Condition, Enemy, EnemyStats
from characters.models import (
    Character, CharacterClass, CharacterFeature, CharacterRace, CharacterSpell, CharacterStats,
)
from combat import srd_class_features as class_features
from combat.class_resources import restore_after_rest
from combat.combat_ai import _execute_attack
from combat.condition_effects import is_condition_immune
from combat.models import CombatParticipant, CombatSession
from spells.models import Spell


class FeatureTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('tester', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.session = CombatSession.objects.create(created_by=self.user, status='active', current_round=1)
        for name in ('poisoned', 'prone', 'blinded', 'unconscious', 'frightened', 'charmed', 'invisible'):
            Condition.objects.get_or_create(name=name)

    def hero(self, class_name, level, *features, ruleset='2024', chosen=None, **stats):
        character = Character.objects.create(
            name=f'Hero {Character.objects.count()}', user=self.user, level=level, ruleset_version=ruleset,
            character_class=CharacterClass.objects.get_or_create(name=class_name, defaults={'hit_dice': 'd8'})[0],
            race=CharacterRace.objects.get_or_create(name='human', defaults={'size': 'M'})[0])
        CharacterStats.objects.create(character=character, **{
            'hit_points': 100, 'max_hit_points': 100, 'armor_class': 10, 'strength': 16, 'dexterity': 16,
            'constitution': 10, 'intelligence': 16, 'wisdom': 16, 'charisma': 16,
            'spell_slots': {'1': 4, '2': 3, '3': 3}, **stats})
        for name in features:
            CharacterFeature.objects.create(
                character=character, name=name, feature_type='class', description='-',
                selection=[(chosen or {})[name]] if name in (chosen or {}) else [])
        return CombatParticipant.objects.create(
            combat_session=self.session, participant_type='character', character=character, current_hp=100,
            max_hp=100, armor_class=10, initiative=20 - self.session.participants.count(), attacks_remaining=1)

    def monster(self, name='Ogre', size='L', hp=200, x=5, y=0):
        enemy = Enemy.objects.create(name=name, hp=hp, ac=10, challenge_rating='2', creature_type='giant', size=size)
        EnemyStats.objects.create(enemy=enemy, hit_points=hp, armor_class=10, speed='40 ft.')
        return CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', name=name, current_hp=hp, max_hp=hp,
            armor_class=10, initiative=1, position_x=x, position_y=y)

    def post(self, action, roll=None, **data):
        url = f'/api/combat/sessions/{self.session.pk}/{action}/'
        if roll is None:
            return self.client.post(url, data, format='json')
        # Every die shows `roll`, or its highest number if it hasn't got that many sides
        with patch('random.randint', side_effect=lambda low, high: max(low, min(high, roll))):
            return self.client.post(url, data, format='json')

    def attack(self, attacker, target, roll=15, **data):
        attacker.attacks_remaining = 3
        attacker.save(update_fields=['attacks_remaining'])
        response = self.post('attack', roll, attacker_id=attacker.pk, target_id=target.pk, attack_name='Strike', **data)
        attacker.refresh_from_db()
        target.refresh_from_db()
        return response

    def use(self, actor, name, target=None, roll=10, **data):
        response = self.post('use_feature', roll, participant_id=actor.pk, target_id=(target or actor).pk,
                             feature_name=name, **data)
        actor.refresh_from_db()
        if target:
            target.refresh_from_db()
        return response

    def cast(self, caster, spell, target, level, roll=10, school='evocation', **data):
        Spell.objects.get_or_create(name=spell, defaults={
            'level': level, 'school': school, 'description': '-', 'slug': spell.lower().replace(' ', '-')})
        CharacterSpell.objects.get_or_create(
            character=caster.character, name=spell, defaults={'level': level, 'is_prepared': True})
        caster.action_used, caster.attacks_remaining = False, 1
        caster.save(update_fields=['action_used', 'attacks_remaining'])
        response = self.post('cast_spell', roll, caster_id=caster.pk, target_id=target.pk, spell_name=spell,
                             spell_level=level, **data)
        caster.refresh_from_db()
        target.refresh_from_db()
        return response

    def assertHas(self, participant, condition, expected=True):
        self.assertEqual(participant.conditions.filter(name=condition).exists(), expected, condition)

    def assertOk(self, response):
        self.assertEqual(response.status_code, 200, response.data)
        return response


class RogueTests(FeatureTestCase):
    def rogue(self, level=5, *features, **more):
        return self.hero('rogue', level, 'Sneak Attack', 'Cunning Strike', *features, **more)

    def sneak(self, rogue, target, roll=12, **data):
        rogue.feature_uses = {'steady_aim': True}  # a Sneak Attack needs advantage
        rogue.save(update_fields=['feature_uses'])
        return self.attack(rogue, target, roll, use_sneak_attack=True, **data)

    def test_a_cunning_strike_costs_sneak_attack_dice(self):
        rogue, ogre = self.rogue(), self.monster()
        self.assertOk(self.sneak(rogue, ogre))
        full = 200 - ogre.current_hp
        other = self.monster('Troll')
        response = self.assertOk(self.sneak(rogue, other, cunning_strike=['Trip']))
        self.assertEqual(200 - other.current_hp, full - 6)
        self.assertIn('Trip', str(response.data))

    def test_failed_saves_poison_and_trip(self):
        for effect, condition in (('Poison', 'poisoned'), ('Trip', 'prone')):
            rogue, ogre = self.rogue(), self.monster(effect)
            self.session.current_turn_index = 0
            CombatParticipant.objects.exclude(pk__in=[rogue.pk, ogre.pk]).delete()
            with patch.object(class_features, 'roll_save', return_value=(False, 'failed')):
                self.assertOk(self.sneak(rogue, ogre, cunning_strike=effect))
            self.assertHas(ogre, condition)
        self.assertNotIn('prone', ogre.feature_uses.get('save_ends', {}))

    def test_poison_allows_a_save_each_turn(self):
        rogue, ogre = self.rogue(), self.monster()
        with patch.object(class_features, 'roll_save', return_value=(False, 'failed')):
            self.sneak(rogue, ogre, cunning_strike='poison')
        self.assertEqual(ogre.feature_uses['save_ends']['poisoned']['dc'], 8 + 3 + 3)

    def test_a_huge_creature_cannot_be_tripped(self):
        rogue, giant = self.rogue(), self.monster(size='H')
        with patch.object(class_features, 'roll_save', return_value=(False, 'failed')):
            self.assertOk(self.sneak(rogue, giant, cunning_strike='trip'))
        self.assertHas(giant, 'prone', False)

    def test_what_a_rogue_has_not_learned_is_refused(self):
        rogue, ogre = self.rogue(), self.monster()
        for effects in (['Knock Out'], ['Trip', 'Poison'], ['Nonsense']):
            self.assertEqual(self.sneak(rogue, ogre, cunning_strike=effects).status_code, 400, effects)
        self.assertEqual(ogre.current_hp, 200)
        old = self.rogue(ruleset='2014')
        CombatParticipant.objects.filter(pk=rogue.pk).delete()
        self.assertEqual(self.sneak(old, ogre, cunning_strike='Trip').status_code, 400)

    def test_withdraw_moves_without_opportunity_attacks(self):
        rogue, ogre = self.rogue(), self.monster()
        self.assertOk(self.sneak(rogue, ogre, cunning_strike='withdraw'))
        rogue.movement_used = 30
        rogue.save()
        response = self.assertOk(self.post('move', 19, participant_id=rogue.pk, target_x=0, target_y=15))
        self.assertEqual(response.data['opportunity_attacks'], [])
        self.assertEqual(self.post('move', participant_id=rogue.pk, target_x=0, target_y=20).status_code, 400)

    def test_knock_out_lasts_until_damage(self):
        rogue, ogre = self.rogue(14, 'Improved Cunning Strike', 'Devious Strikes'), self.monster()
        with patch.object(class_features, 'roll_save', return_value=(False, 'failed')):
            self.assertOk(self.sneak(rogue, ogre, cunning_strike='knock out'))
        self.assertHas(ogre, 'unconscious')
        ogre.take_damage(1)
        self.assertHas(ogre, 'unconscious', False)
        self.assertEqual(ogre.feature_uses['save_ends'], {})

    def test_a_dazed_monster_moves_or_acts(self):
        rogue, ogre = self.rogue(14, 'Devious Strikes'), self.monster(x=30)
        ogre.feature_uses = {'dazed': True}
        ogre.save()
        self.session.current_turn_index = 1
        self.session.save()
        from combat.combat_ai import resolve_enemy_turn
        resolve_enemy_turn(self.session, ogre)
        ogre.refresh_from_db()
        self.assertLess(ogre.position_x, 30)
        rogue.refresh_from_db()
        self.assertEqual(rogue.current_hp, 100)
        self.session.next_turn()
        ogre.refresh_from_db()
        self.assertNotIn('dazed', ogre.feature_uses)

    def test_steady_aim(self):
        rogue, ogre = self.hero('rogue', 3, 'Steady Aim'), self.monster()
        self.assertOk(self.use(rogue, 'Steady Aim'))
        self.assertEqual(rogue.speed, 0)
        self.assertTrue(rogue.bonus_action_used)
        response = self.assertOk(self.attack(rogue, ogre))
        self.assertIn('Steady Aim', str(response.data))
        self.assertNotIn('steady_aim', rogue.feature_uses)
        rogue.reset_turn()
        self.assertEqual(rogue.speed, 30)
        rogue.movement_used = 5
        rogue.save()
        self.assertEqual(self.use(rogue, 'Steady Aim').status_code, 400)

    def test_uncanny_dodge_halves_one_hit_a_round(self):
        rogue, ogre = self.rogue(5, 'Uncanny Dodge'), self.monster()
        club = {'name': 'Club', 'bonus': 5, 'damage': '2d8+2 bludgeoning'}
        with patch('random.randint', return_value=8), patch('combat.combat_ai.roll_d20', return_value=(15, '')):
            first = _execute_attack(self.session, ogre, rogue, club)
            second = _execute_attack(self.session, ogre, rogue, club)
        self.assertEqual((first['damage'], second['damage']), (9, 18))
        self.assertEqual(rogue.current_hp, 100 - 27)
        self.assertIn('Uncanny Dodge', self.session.actions.first().description + self.session.actions.last().description)

    def test_elusive_and_slippery_mind(self):
        rogue, ogre = self.rogue(18, 'Elusive', 'Slippery Mind'), self.monster()
        result = _execute_attack(
            self.session, ogre, rogue, {'name': 'Club', 'bonus': 5, 'damage': '1d4 bludgeoning'}, advantage=True)
        self.assertFalse(result['is_advantage'])
        self.assertTrue(rogue.is_proficient_in_save('WIS') and rogue.is_proficient_in_save('CHA'))
        self.assertFalse(rogue.is_proficient_in_save('STR'))

    def test_evasion(self):
        rogue = self.hero('rogue', 7, 'Evasion')
        share = class_features.damage_share
        self.assertEqual((share(rogue, 'DEX', True, True), share(rogue, 'DEX', False, True)), (0, 0.5))
        self.assertEqual((share(rogue, 'CON', True, True), share(rogue, 'CON', False, True)), (0.5, 1))


class BarbarianTests(FeatureTestCase):
    def barbarian(self, level=9, *features, **more):
        hero = self.hero('barbarian', level, 'Brutal Strike', *features, **more)
        hero.feature_uses = {'reckless_attack_active': True}
        hero.save()
        return hero

    def test_brutal_strike_trades_advantage_for_damage(self):
        hero, ogre = self.barbarian(), self.monster()
        response = self.assertOk(self.attack(hero, ogre, brutal_strike='Hamstring Blow'))
        self.assertIn('Brutal Strike (+10)', str(response.data))
        self.assertEqual(ogre.speed, 40 - 15)
        self.assertFalse(self.session.actions.last().is_advantage)
        # Once a turn
        self.assertEqual(self.attack(hero, ogre, brutal_strike='Hamstring Blow').status_code, 400)
        hero.reset_turn()
        ogre.refresh_from_db()
        self.assertEqual(ogre.speed, 40)

    def test_it_needs_reckless_attack(self):
        hero, ogre = self.barbarian(), self.monster()
        hero.feature_uses = {}
        hero.save()
        self.assertEqual(self.attack(hero, ogre, brutal_strike='Hamstring Blow').status_code, 400)

    def test_forceful_blow_pushes(self):
        hero, ogre = self.barbarian(), self.monster(size='M')
        self.assertOk(self.attack(hero, ogre, brutal_strike='forceful blow'))
        self.assertEqual(ogre.position_x, 20)
        self.assertEqual(hero.feature_uses['free_movement'], 15)

    def test_sundering_blow_helps_someone_else(self):
        hero, ogre = self.barbarian(13, 'Improved Brutal Strike'), self.monster()
        ally = self.hero('fighter', 5)
        self.assertOk(self.attack(hero, ogre, brutal_strike='sundering blow'))
        self.assertEqual(class_features.sundering_bonus(hero, ogre), 0)
        self.assertEqual(class_features.sundering_bonus(ally, ogre), 5)
        self.assertEqual(class_features.sundering_bonus(ally, ogre), 0)

    def test_staggering_blow_hinders_the_next_save(self):
        hero, ogre = self.barbarian(13, 'Improved Brutal Strike'), self.monster()
        self.assertOk(self.attack(hero, ogre, brutal_strike='staggering blow'))
        self.assertTrue(ogre.feature_uses['no_opportunity_attacks'])
        self.assertTrue(class_features.takes_staggered(ogre))
        self.assertFalse(class_features.takes_staggered(ogre))

    def test_two_effects_from_level_17(self):
        for level, status in ((13, 400), (17, 200)):
            hero, ogre = self.barbarian(level, 'Improved Brutal Strike'), self.monster(str(level))
            CombatParticipant.objects.exclude(pk__in=[hero.pk, ogre.pk]).delete()
            response = self.attack(hero, ogre, brutal_strike=['hamstring blow', 'sundering blow'])
            self.assertEqual(response.status_code, status, level)

    def test_frenzy_once_a_turn(self):
        hero, ogre = self.barbarian(9, 'Frenzy'), self.monster()
        hero.feature_uses['is_raging'] = True
        hero.save()
        self.assertIn('Frenzy (+18)', str(self.assertOk(self.attack(hero, ogre)).data))
        self.assertNotIn('Frenzy', str(self.assertOk(self.attack(hero, ogre)).data['action']))

    def test_mindless_rage(self):
        hero = self.hero('barbarian', 6, 'Rage', 'Mindless Rage')
        hero.conditions.add(Condition.objects.get(name='frightened'))
        self.assertFalse(is_condition_immune(hero, 'charmed'))
        self.assertOk(self.use(hero, 'Rage'))
        self.assertHas(hero, 'frightened', False)
        self.assertTrue(is_condition_immune(hero, 'charmed'))

    def test_intimidating_presence(self):
        hero, ogre, far = self.hero('barbarian', 14, 'Intimidating Presence'), self.monster(), self.monster('Far', x=45)
        self.assertOk(self.use(hero, 'Intimidating Presence', roll=1))
        self.assertHas(ogre, 'frightened')
        self.assertHas(far, 'frightened', False)
        hero.bonus_action_used = False
        hero.feature_uses['rage_uses_remaining'] = 1
        hero.save()
        self.assertOk(self.use(hero, 'Intimidating Presence', roll=1))
        self.assertEqual(hero.get_rage_uses_remaining(), 0)
        hero.bonus_action_used = False
        hero.save()
        self.assertEqual(self.use(hero, 'Intimidating Presence', roll=1).status_code, 400)


class PriestTests(FeatureTestCase):
    def test_divine_spark(self):
        cleric, ogre = self.hero('cleric', 7, 'Channel Divinity'), self.monster()
        ally = self.hero('fighter', 5)
        ally.current_hp = 10
        ally.save()
        response = self.assertOk(self.use(cleric, 'Divine Spark', ally, roll=5))
        self.assertEqual((ally.current_hp, response.data['actual_healed']), (10 + 13, 13))
        self.assertTrue(cleric.action_used)
        cleric.action_used, cleric.attacks_remaining = False, 1
        cleric.save()
        self.assertOk(self.use(cleric, 'Divine Spark', ogre, roll=5))  # fails with a 5
        self.assertEqual(ogre.current_hp, 200 - 13)
        cleric.action_used, cleric.attacks_remaining = False, 1
        cleric.feature_uses['channel_divinity_uses_remaining'] = 0
        cleric.save()
        self.assertEqual(self.use(cleric, 'Divine Spark', ogre).status_code, 400)

    def test_divine_strike_once_a_turn(self):
        cleric, ogre = self.hero(
            'cleric', 7, 'Blessed Strikes', chosen={'Blessed Strikes': 'Divine Strike'}), self.monster()
        self.assertIn('Divine Strike (+8)', str(self.assertOk(self.attack(cleric, ogre)).data))
        self.assertNotIn('Divine Strike', str(self.assertOk(self.attack(cleric, ogre)).data['action']))

    def test_potent_spellcasting(self):
        cleric, ogre = self.hero(
            'cleric', 14, 'Blessed Strikes', 'Improved Blessed Strikes',
            chosen={'Blessed Strikes': 'Potent Spellcasting'}), self.monster()
        response = self.assertOk(self.cast(cleric, 'Sacred Flame', ogre, 0, roll=4))
        self.assertIn('Potent Spellcasting: +3', response.data['message'])
        self.assertEqual(ogre.current_hp, 200 - (3 * 4 + 3))
        self.assertEqual(cleric.temporary_hp, 6)

    def test_life_domain_healing(self):
        cleric, ally = self.hero('cleric', 17, 'Blessed Healer', 'Supreme Healing'), self.hero('fighter', 5)
        for one in (cleric, ally):
            one.current_hp = 10
            one.save()
        self.assertOk(self.cast(cleric, 'Cure Wounds', ally, 1, roll=1))
        self.assertEqual(ally.current_hp, 10 + 16 + 3)
        self.assertEqual(cleric.current_hp, 13)

    def test_primal_strike(self):
        druid, ogre = self.hero(
            'druid', 7, 'Elemental Fury', chosen={'Elemental Fury': 'Primal Strike'}), self.monster()
        self.assertIn('Primal Strike (+8)', str(self.assertOk(self.attack(druid, ogre)).data))

    def test_radiant_strikes_on_every_melee_hit(self):
        paladin, ogre = self.hero('paladin', 11, 'Radiant Strikes'), self.monster()
        for _ in range(2):
            self.assertIn('Radiant Strikes (+8)', str(self.assertOk(self.attack(paladin, ogre)).data))

    def test_abjure_foes_ends_with_damage(self):
        paladin, ogre = self.hero('paladin', 9, 'Channel Divinity', 'Abjure Foes'), self.monster()
        self.assertOk(self.use(paladin, 'Abjure Foes', roll=1))
        ogre.refresh_from_db()
        self.assertHas(ogre, 'frightened')
        self.assertTrue(class_features.is_limited(ogre))
        ogre.take_damage(3)
        self.assertHas(ogre, 'frightened', False)
        self.assertFalse(class_features.is_limited(ogre))

    def test_aura_of_devotion(self):
        self.hero('paladin', 7, 'Aura of Devotion')
        ally = self.hero('fighter', 5)
        self.assertTrue(is_condition_immune(ally, 'charmed'))
        ally.position_x = 40
        self.assertFalse(is_condition_immune(ally, 'charmed'))


class CasterTests(FeatureTestCase):
    def test_innate_sorcery(self):
        sorcerer, ogre = self.hero('sorcerer', 3, 'Innate Sorcery'), self.monster(x=30)
        before = sorcerer.get_spell_save_dc()
        self.assertOk(self.use(sorcerer, 'Innate Sorcery'))
        self.assertEqual(sorcerer.get_spell_save_dc(), before + 1)
        response = self.assertOk(self.cast(sorcerer, 'Fire Bolt', ogre, 0))
        self.assertIn('Innate Sorcery', str(response.data['attack_rolls']))
        self.session.current_round = 11
        self.session.save()
        self.assertEqual(CombatParticipant.objects.get(pk=sorcerer.pk).get_spell_save_dc(), before)

    def test_potent_cantrip(self):
        wizard, ogre = self.hero('wizard', 3, 'Potent Cantrip'), self.monster()
        response = self.assertOk(self.cast(wizard, 'Fire Bolt', ogre, 0, roll=1))
        self.assertFalse(response.data['hit'])
        with patch('combat.spell_attacks.roll_d20', return_value=(2, '')):
            self.assertOk(self.cast(wizard, 'Fire Bolt', ogre, 0, roll=8))
        self.assertEqual(ogre.current_hp, 200 - 4)

    def test_sculpt_spells_and_empowered_evocation(self):
        wizard, ogre = self.hero('wizard', 10, 'Sculpt Spells', 'Empowered Evocation'), self.monster()
        ally = self.hero('fighter', 5)
        response = self.assertOk(self.cast(
            wizard, 'Fireball', ogre, 3, roll=3, target_ids=[ogre.pk, ally.pk]))
        ally.refresh_from_db()
        self.assertEqual(ally.current_hp, 100, response.data['message'])
        self.assertEqual(ogre.current_hp, 200 - (8 * 3 + 3))

    def test_overchannel_hurts_the_second_time(self):
        wizard, ogre = self.hero('wizard', 14, 'Overchannel'), self.monster()
        self.assertOk(self.cast(wizard, 'Fireball', ogre, 3, roll=2, overchannel=True))
        self.assertEqual((ogre.current_hp, wizard.current_hp), (200 - 48, 100))
        self.assertOk(self.cast(wizard, 'Fireball', ogre, 3, roll=2, overchannel=True))
        self.assertEqual(wizard.current_hp, 100 - 2 * 3 * 2)
        self.assertEqual(self.cast(wizard, 'Fire Bolt', ogre, 0, overchannel=True).status_code, 400)

    def test_magic_missile(self):
        wizard, ogre = self.hero('wizard', 14, 'Overchannel', 'Empowered Evocation'), self.monster()
        self.assertOk(self.cast(wizard, 'Magic Missile', ogre, 1, roll=1, overchannel=True))
        self.assertEqual(ogre.current_hp, 200 - (3 * 5 + 3))


class MartialTests(FeatureTestCase):
    def test_studied_attacks(self):
        fighter, ogre = self.hero('fighter', 13, 'Studied Attacks'), self.monster()
        self.assertOk(self.attack(fighter, ogre, roll=1))
        response = self.assertOk(self.attack(fighter, ogre))
        self.assertIn('Studied Attacks', str(response.data))
        self.assertNotIn('studied', fighter.feature_uses)

    def test_deflect_attacks(self):
        monk, ogre = self.hero('monk', 5, 'Deflect Attacks'), self.monster()
        club = {'name': 'Club', 'bonus': 5, 'damage': '2d8+2 bludgeoning'}
        with patch('random.randint', side_effect=lambda low, high: min(high, 8)), \
                patch('combat.combat_ai.roll_d20', return_value=(15, '')):
            result = _execute_attack(self.session, ogre, monk, club)
        self.assertEqual(result['damage'], 18 - (8 + 3 + 5))
        self.assertTrue(monk.reaction_used)

    def test_superior_defense(self):
        monk = self.hero('monk', 18, 'Superior Defense', "Monk's Focus")
        self.assertOk(self.use(monk, 'Superior Defense'))
        self.assertEqual(monk.get_ki_pool_remaining(), monk.get_ki_pool_max() - 3)
        monk.take_damage(20, damage_type='fire')
        self.assertEqual(monk.current_hp, 90)
        monk.take_damage(20, damage_type='force')
        self.assertEqual(monk.current_hp, 70)

    def test_disciplined_survivor(self):
        self.assertTrue(self.hero('monk', 14, 'Disciplined Survivor').is_proficient_in_save('CHA'))

    def test_ranger_features(self):
        ranger = self.hero('ranger', 14, 'Tireless', "Nature's Veil", 'Relentless Hunter')
        self.assertOk(self.use(ranger, 'Tireless', roll=5))
        self.assertEqual(ranger.temporary_hp, 8)
        self.assertOk(self.use(ranger, "Nature's Veil"))
        self.assertHas(ranger, 'invisible')
        ranger.is_concentrating, ranger.concentration_spell = True, "Hunter's Mark"
        with patch('random.randint', return_value=1):
            self.assertFalse(ranger.check_concentration(50)[0])
        restore_after_rest(ranger, is_long_rest=True)
        self.assertNotIn('tireless_used', ranger.feature_uses)


class OfferTests(FeatureTestCase):
    def offered(self, participant):
        data = self.client.get(f'/api/combat/sessions/{self.session.pk}/').data
        return next(p for p in data['participants'] if p['id'] == participant.pk)

    def test_the_website_learns_what_it_can_offer(self):
        cleric = self.hero('cleric', 5, 'Channel Divinity')
        rogue = self.hero('rogue', 5, 'Cunning Strike', 'Steady Aim')
        old = self.hero('rogue', 5, 'Cunning Strike', ruleset='2014')
        self.assertEqual([(a['name'], a['uses']) for a in self.offered(cleric)['class_actions']], [('Divine Spark', 2)])
        data = self.offered(rogue)
        self.assertEqual([s['name'] for s in data['cunning_strikes']], ['Poison', 'Trip', 'Withdraw'])
        self.assertEqual([a['name'] for a in data['class_actions']], ['Steady Aim'])
        self.assertNotIn('class_actions', self.offered(old))

    def test_not_out_of_turn_or_without_the_feature(self):
        cleric, rogue = self.hero('cleric', 5, 'Channel Divinity'), self.hero('rogue', 5, 'Steady Aim')
        self.assertEqual(self.use(rogue, 'Steady Aim').status_code, 400)
        self.assertEqual(self.use(cleric, 'Steady Aim').status_code, 400)
