"""SRD 5.2 class features that happen on their own, and those that wait for the next attack."""
from unittest.mock import patch

from bestiary.models import Condition
from characters.models import CharacterItem
from combat import srd_class_triggers as triggers
from combat.class_resources import restore_after_rest
from combat.combat_ai import _execute_attack
from combat.models import CombatParticipant
from combat.srd_class_features import describe, give_condition, slots_left
from combat.test_srd_class_features import FeatureTestCase
from items.models import DamageType, Weapon


class TriggerTestCase(FeatureTestCase):
    def claw(self, monster, target, roll=15, damage='1d8+4 slashing'):
        attack = {'name': 'Claw', 'bonus': 5, 'damage': damage, 'action_obj': None}
        with patch('random.randint', side_effect=lambda low, high: max(low, min(high, roll))):
            result = _execute_attack(self.session, monster, target, attack)
        monster.refresh_from_db()
        target.refresh_from_db()
        return result

    def wield(self, hero, name='Longsword', kind='martial_melee', dice='1d8', **more):
        slashing, _ = DamageType.objects.get_or_create(name='slashing')
        weapon = Weapon.objects.create(name=name, weapon_type=kind, damage_dice=dice, damage_type=slashing, **more)
        CharacterItem.objects.create(
            character=hero.character, item=weapon, is_equipped=True, equipment_slot='main_hand', quantity=1)
        return weapon

    def pact_warlock(self, level, *invocations):
        warlock = self.hero('warlock', level, 'Eldritch Invocations', spell_slots={'5': 2})
        warlock.character.features.update(selection=['Pact of the Blade', *invocations])
        return warlock

    def next_turn(self):
        self.session.refresh_from_db()
        return self.session.next_turn()

    def set_uses(self, participant, **uses):
        participant.feature_uses = {**(participant.feature_uses or {}), **uses}
        participant.save()


class InitiativeTests(TriggerTestCase):
    def test_each_class_gets_back_what_its_feature_says(self):
        rager = self.hero('barbarian', 15, 'Rage', 'Persistent Rage')
        self.set_uses(rager, rage_uses_remaining=0)
        self.assertEqual(triggers.on_initiative(rager), ['Persistent Rage'])
        self.assertEqual(rager.get_rage_uses_remaining(), 5)
        self.set_uses(rager, rage_uses_remaining=0)
        self.assertEqual(triggers.on_initiative(rager), [])  # once per long rest

        bard = self.hero('bard', 18, 'Bardic Inspiration', 'Superior Inspiration')
        self.set_uses(bard, bardic_inspiration_uses_remaining=0)
        triggers.on_initiative(bard)
        self.assertEqual(bard.get_bardic_inspiration_uses_remaining(), 2)

        druid = self.hero('druid', 20, 'Wild Shape', 'Archdruid')
        self.set_uses(druid, wild_shape_uses_remaining=0)
        triggers.on_initiative(druid)
        self.assertEqual(druid.get_wild_shape_uses_remaining(), 1)

    def test_monk_focus(self):
        monk = self.hero('monk', 15, "Monk's Focus", 'Uncanny Metabolism', 'Perfect Focus')
        monk.current_hp = 50
        self.set_uses(monk, ki_pool_remaining=1)
        self.assertEqual(triggers.on_initiative(monk), ['Uncanny Metabolism'])
        self.assertEqual(monk.get_ki_pool_remaining(), 15)
        self.assertGreaterEqual(monk.current_hp, 66)
        self.set_uses(monk, ki_pool_remaining=1)
        self.assertEqual(triggers.on_initiative(monk), ['Perfect Focus'])
        self.assertEqual(monk.get_ki_pool_remaining(), 4)

    def test_rolling_initiative_uses_them(self):
        rager = self.hero('barbarian', 15, 'Rage', 'Persistent Rage', 'Feral Instinct')
        rager.initiative = 0
        self.set_uses(rager, rage_uses_remaining=0)
        with patch('combat.views.session_views.roll_d20', return_value=(12, '')) as roll:
            self.assertOk(self.post('roll_initiative'))
        self.assertTrue(roll.call_args.kwargs['advantage'])
        rager.refresh_from_db()
        self.assertEqual(rager.initiative, 15)
        self.assertEqual(rager.get_rage_uses_remaining(), 5)

    def test_2014_characters_get_nothing(self):
        rager = self.hero('barbarian', 15, 'Rage', 'Persistent Rage', 'Feral Instinct', 'Fast Movement', ruleset='2014')
        self.set_uses(rager, rage_uses_remaining=0)
        self.assertEqual(triggers.on_initiative(rager), [])
        self.assertFalse(triggers.initiative_advantage(rager))
        self.assertEqual(rager.speed, 30)


class TurnTests(TriggerTestCase):
    def test_self_restoration(self):
        monk = self.hero('monk', 10, 'Self-Restoration')
        self.monster()
        give_condition(self.session, monk, 'poisoned', 'Venom', repeat_save=('CON', 99))
        give_condition(self.session, monk, 'frightened', 'Roar', repeat_save=('WIS', 99))
        self.next_turn()
        self.assertHas(monk, 'frightened', False)
        self.assertHas(monk, 'poisoned')

    def test_heroic_warrior_rerolls_a_miss(self):
        fighter = self.hero('fighter', 10, 'Heroic Warrior')
        ogre = self.monster()
        fighter.reset_turn()
        self.assertTrue(fighter.feature_uses['heroic_inspiration'])
        with patch('combat.srd_class_triggers.roll_d20', return_value=(19, '')):
            response = self.attack(fighter, ogre, roll=2)
        self.assertTrue(response.data['hit'])
        self.assertNotIn('heroic_inspiration', fighter.feature_uses)

    def test_holy_nimbus(self):
        paladin = self.hero('paladin', 20, 'Holy Nimbus', spell_slots={'5': 1})
        zombie = self.monster(hp=200)
        self.assertOk(self.use(paladin, 'Holy Nimbus'))
        self.next_turn()
        zombie.refresh_from_db()
        self.assertEqual(zombie.current_hp, 200 - 3 - 6)
        with patch.object(CombatParticipant, 'is_undead', return_value=True):
            self.assertTrue(triggers.save_advantage(paladin, 'WIS', zombie))
        self.assertFalse(triggers.save_advantage(paladin, 'WIS', zombie))
        # Used up, it takes a level 5 slot
        paladin.feature_uses.pop('holy_nimbus')
        paladin.bonus_action_used = False
        paladin.save()
        self.session.current_turn_index = 0
        self.session.save()
        self.assertOk(self.use(paladin, 'Holy Nimbus'))
        paladin.character.stats.refresh_from_db()
        self.assertEqual(slots_left(paladin), {})

    def test_a_monster_that_holy_nimbus_kills_loses_its_turn(self):
        paladin = self.hero('paladin', 20, 'Holy Nimbus')
        self.monster('Weak', hp=1)
        strong = self.monster('Strong', x=40)
        self.assertOk(self.use(paladin, 'Holy Nimbus'))
        self.assertEqual(self.next_turn(), strong)

    def test_speed(self):
        self.assertEqual(self.hero('barbarian', 5, 'Fast Movement').speed, 40)
        self.assertEqual(self.hero('ranger', 6, 'Roving').speed, 40)
        self.assertEqual(self.hero('monk', 2, 'Unarmored Movement').speed, 40)
        self.assertEqual(self.hero('monk', 18, 'Unarmored Movement').speed, 60)

    def test_defy_death(self):
        fighter = self.hero('fighter', 18, 'Survivor')
        fighter.current_hp = 0
        fighter.save()
        fighter.make_death_save(roll=18)
        self.assertEqual(fighter.current_hp, 1)


class SaveTests(TriggerTestCase):
    def test_danger_sense_and_rage(self):
        rager = self.hero('barbarian', 2, 'Danger Sense', 'Rage')
        self.assertTrue(triggers.save_advantage(rager, 'DEX'))
        self.assertFalse(triggers.save_advantage(rager, 'STR'))
        self.set_uses(rager, is_raging=True)
        self.assertTrue(triggers.save_advantage(rager, 'STR'))

    def test_stroke_of_luck_only_when_it_helps_and_once_per_rest(self):
        rogue = self.hero('rogue', 20, 'Stroke of Luck')
        self.assertEqual(triggers.rescue_save(rogue, 'WIS', 5, 8, 30), (8, ''))
        self.assertEqual(triggers.rescue_save(rogue, 'WIS', 5, 8, 20)[0], 23)
        self.assertEqual(triggers.rescue_save(rogue, 'WIS', 5, 8, 20)[0], 8)
        restore_after_rest(rogue, is_long_rest=False)
        self.assertEqual(triggers.rescue_save(rogue, 'WIS', 5, 8, 20)[0], 23)

    def test_stroke_of_luck_on_an_attack(self):
        rogue = self.hero('rogue', 20, 'Stroke of Luck')
        ogre = self.monster()
        self.assertOk(self.use(rogue, 'Stroke of Luck'))
        response = self.attack(rogue, ogre, roll=1)
        self.assertTrue(response.data['critical'])
        self.assertFalse(self.attack(rogue, ogre, roll=1).data['hit'])
        self.assertEqual(self.use(rogue, 'Stroke of Luck').status_code, 400)

    def test_dark_ones_own_luck(self):
        warlock = self.hero('warlock', 6, "Dark One's Own Luck")
        with patch('random.randint', return_value=6):
            self.assertEqual(triggers.rescue_save(warlock, 'WIS', 5, 8, 14)[0], 14)
        self.assertEqual(warlock.feature_uses['dark_luck_used'], 1)
        self.assertEqual(triggers.rescue_save(warlock, 'WIS', 5, 8, 19)[0], 8)

    def test_countercharm(self):
        bard = self.hero('bard', 7, 'Countercharm')
        friend = self.hero('fighter', 5)
        with patch('combat.srd_class_triggers.roll_d20', return_value=(17, '')) as roll:
            self.assertEqual(triggers.rescue_save(friend, 'WIS', 5, 8, 15, ['Poisoned'])[0], 8)
            self.assertEqual(triggers.rescue_save(friend, 'WIS', 5, 8, 15, ['Frightened'])[0], 20)
            self.assertTrue(roll.call_args.kwargs['advantage'])
        bard.refresh_from_db()
        self.assertTrue(bard.reaction_used)


class DefenceTests(TriggerTestCase):
    def test_retaliation(self):
        rager = self.hero('barbarian', 10, 'Retaliation')
        self.wield(rager)
        ogre = self.monster()
        result = self.claw(ogre, rager)
        self.assertIn('Retaliation', result['reaction'])
        self.assertEqual(ogre.current_hp, 200 - 8 - 3)
        self.assertTrue(rager.reaction_used)
        self.claw(ogre, rager)
        self.assertEqual(ogre.current_hp, 189)

    def test_no_retaliation_from_afar(self):
        rager = self.hero('barbarian', 10, 'Retaliation')
        self.claw(self.monster(x=30), rager)
        self.assertFalse(rager.reaction_used)

    def test_multiattack_defense(self):
        ranger = self.hero('ranger', 7, 'Defensive Tactics', chosen={'Defensive Tactics': 'Multiattack Defense'})
        ogre, other = self.monster(), self.monster('Troll')
        self.assertFalse(self.claw(ogre, ranger)['is_disadvantage'])
        self.assertTrue(self.claw(ogre, ranger)['is_disadvantage'])
        self.assertFalse(self.claw(other, ranger)['is_disadvantage'])

    def test_escape_the_horde(self):
        ranger = self.hero('ranger', 7, 'Defensive Tactics', chosen={'Defensive Tactics': 'Escape the Horde'})
        self.assertTrue(triggers.evades_opportunity_attacks(ranger))

    def test_superior_hunters_defense(self):
        ranger = self.hero('ranger', 15, "Superior Hunter's Defense")
        ogre = self.monster()
        self.claw(ogre, ranger)
        self.assertEqual(ranger.current_hp, 100 - 6)
        self.claw(ogre, ranger)  # the same type is still resisted this turn
        self.assertEqual(ranger.current_hp, 100 - 12)
        self.session.current_turn_index += 1
        self.session.save()
        self.claw(CombatParticipant.objects.get(pk=ogre.pk), CombatParticipant.objects.get(pk=ranger.pk))
        ranger.refresh_from_db()
        self.assertEqual(ranger.current_hp, 100 - 24)

    def test_fiendish_resilience(self):
        warlock = self.hero('warlock', 10, 'Fiendish Resilience')
        self.assertOk(self.use(warlock, 'Fiendish Resilience', mode='fire'))
        warlock.take_damage(20, damage_type='fire')
        warlock.take_damage(20, damage_type='cold')
        self.assertEqual(warlock.current_hp, 70)
        self.assertEqual(self.use(warlock, 'Fiendish Resilience', mode='cold').status_code, 400)

    def test_smite_of_protection(self):
        paladin = self.hero('paladin', 15, 'Smite of Protection')
        friend = self.hero('wizard', 5)
        self.monster()
        before = friend.calculate_effective_ac()
        triggers.smite_of_protection(self.session, paladin)
        friend.refresh_from_db()
        self.assertEqual(friend.calculate_effective_ac(), before + 2)
        self.assertEqual(friend.calculate_effective_ac(cover_bonus=2), before + 2)
        paladin.refresh_from_db()
        paladin.reset_turn()
        friend.refresh_from_db()
        self.assertEqual(friend.calculate_effective_ac(), before)


class AttackTests(TriggerTestCase):
    def test_horde_breaker(self):
        ranger = self.hero('ranger', 5, "Hunter's Prey", chosen={"Hunter's Prey": 'Horde Breaker'})
        self.wield(ranger)
        first, second = self.monster(), self.monster('Troll', x=5, y=5)
        self.assertOk(self.attack(ranger, first))
        second.refresh_from_db()
        self.assertEqual(second.current_hp, 200 - 8 - 3)
        self.attack(ranger, first)
        second.refresh_from_db()
        self.assertEqual(second.current_hp, 189)

    def test_tactical_master(self):
        fighter = self.hero('fighter', 9, 'Weapon Mastery', 'Tactical Master')
        self.wield(fighter, 'Greatsword', dice='2d6')
        ogre = self.monster()
        self.assertOk(self.use(fighter, 'Tactical Master', mode='sap'))
        swing = {'attacker_id': fighter.pk, 'target_id': ogre.pk, 'attack_name': 'Greatsword'}
        self.assertOk(self.post('attack', 15, **swing))
        ogre.refresh_from_db()
        self.assertTrue(ogre.feature_uses['sapped'])
        self.assertOk(self.use(fighter, 'Tactical Master', mode='normal'))
        before = ogre.current_hp
        fighter.attacks_remaining = 1
        fighter.save()
        self.assertOk(self.post('attack', 1, **swing))  # a miss: Graze again
        ogre.refresh_from_db()
        self.assertEqual(ogre.current_hp, before - 3)

    def test_quivering_palm(self):
        monk = self.hero('monk', 17, "Monk's Focus", 'Quivering Palm')
        ogre = self.monster()
        self.assertEqual(self.use(monk, 'Quivering Palm', mode='release').status_code, 400)
        self.assertOk(self.use(monk, 'Quivering Palm', mode='prepare'))
        self.assertOk(self.attack(monk, ogre))
        self.assertEqual(monk.get_ki_pool_remaining(), 13)
        monk.action_used, monk.attacks_remaining = False, 1
        monk.save()
        before = ogre.current_hp
        self.assertOk(self.use(monk, 'Quivering Palm', roll=5, mode='release'))
        ogre.refresh_from_db()
        self.assertEqual(ogre.current_hp, before - 50)
        self.assertTrue(monk.action_used)

    def test_hurl_through_hell(self):
        warlock = self.hero('warlock', 14, 'Hurl Through Hell', spell_slots={'5': 1})
        Condition.objects.get_or_create(name='incapacitated')
        ogre = self.monster()
        self.assertOk(self.use(warlock, 'Hurl Through Hell'))
        self.assertOk(self.attack(warlock, ogre, roll=10))
        self.assertHas(ogre, 'incapacitated')
        self.assertLessEqual(ogre.current_hp, 120)
        self.assertEqual(sum(slots_left(warlock).values()), 1)
        # The second time takes the slot
        self.assertOk(self.use(warlock, 'Hurl Through Hell'))
        self.assertOk(self.attack(warlock, ogre, roll=10))
        warlock.character.stats.refresh_from_db()
        self.assertEqual(slots_left(warlock), {})
        self.assertEqual(self.use(warlock, 'Hurl Through Hell').status_code, 400)

    def test_pact_weapon(self):
        warlock = self.pact_warlock(12, 'Lifedrinker', 'Eldritch Smite', 'Devouring Blade')
        self.assertEqual(warlock._calculate_attacks_per_action(), 3)
        ogre = self.monster()
        warlock.current_hp = 40
        warlock.save()
        self.assertOk(self.use(warlock, 'Eldritch Smite'))
        self.assertOk(self.attack(warlock, ogre))
        self.assertHas(ogre, 'prone')
        self.assertLessEqual(ogre.current_hp, 200 - 6 * 8 - 6)
        self.assertEqual(warlock.current_hp, 48)
        warlock.character.stats.refresh_from_db()
        self.assertEqual(slots_left(warlock), {5: 1})
        self.assertEqual(warlock.character.stats.hit_dice_used, 1)

    def test_fiendish_vigor(self):
        warlock = self.pact_warlock(2, 'Fiendish Vigor')
        self.assertOk(self.use(warlock, 'Fiendish Vigor'))
        self.assertEqual(warlock.temporary_hp, 12)

    def test_instinctive_pounce(self):
        rager = self.hero('barbarian', 7, 'Rage', 'Instinctive Pounce')
        self.assertOk(self.use(rager, 'Rage'))
        self.assertEqual(rager.movement_remaining, 45)


class ActionTests(TriggerTestCase):
    def test_restoring_touch(self):
        paladin = self.hero('paladin', 14, 'Lay On Hands', 'Restoring Touch')
        friend = self.hero('fighter', 5)
        give_condition(self.session, friend, 'blinded', 'Dust', repeat_save=('CON', 99))
        self.assertOk(self.use(paladin, 'Restoring Touch', friend))
        self.assertHas(friend, 'blinded', False)
        self.assertEqual(paladin.get_lay_on_hands_pool(), 65)
        self.assertNotIn('blinded', friend.feature_uses['save_ends'])

    def test_lay_on_hands_takes_a_bonus_action(self):
        for ruleset, bonus in (('2024', True), ('2014', False)):
            paladin = self.hero('paladin', 5, 'Lay On Hands', ruleset=ruleset)
            self.assertOk(self.use(paladin, 'Lay on Hands', amount=1))
            self.assertEqual((paladin.bonus_action_used, paladin.action_used), (bonus, not bonus))

    def test_wild_resurgence(self):
        druid = self.hero('druid', 5, 'Wild Shape', 'Wild Resurgence')
        self.assertEqual(self.use(druid, 'Wild Resurgence').status_code, 400)
        self.set_uses(druid, wild_shape_uses_remaining=0)
        self.assertOk(self.use(druid, 'Wild Resurgence'))
        self.assertEqual(druid.get_wild_shape_uses_remaining(), 1)
        druid.character.stats.refresh_from_db()
        self.assertEqual(slots_left(druid)[1], 3)

    def test_the_website_gets_them_as_cards(self):
        names = {card['name'] for card in describe(self.pact_warlock(5, 'Eldritch Smite'))['class_actions']}
        self.assertEqual(names, {'Eldritch Smite'})
        names = {card['name'] for card in describe(self.hero('fighter', 9, 'Tactical Master'))['class_actions']}
        self.assertEqual(names, {'Tactical Master'})
