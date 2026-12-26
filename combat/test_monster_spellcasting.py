"""Monsters cast the spells in their stat blocks by the same rules as players."""
from unittest import mock

from bestiary.models import Condition, Enemy
from combat import lasting_spells, monster_spells
from combat.combat_ai import execute_ai_legendary_action, resolve_enemy_turn
from combat.models import CombatAction, CombatParticipant
from combat.test_lasting_spells import LastingSpellCase, saves
from combat.test_srd_5_2_monsters import MonsterFightCase, update


def always(name):
    """Make the monster choose this spell whenever it can."""
    return mock.patch.dict('combat.monster_spells.CONTROL', {name: 1000})


def hero_rolls(number):
    """The die that a target rolls for its first save against a spell."""
    return mock.patch('combat.views.combat_action_views.roll_d20', return_value=(number, str(number)))


class MonsterCastingCase(MonsterFightCase):
    def setUp(self):
        super().setUp()
        for name in ('incapacitated', 'unconscious', 'charmed', 'frightened', 'prone', 'restrained', 'paralyzed',
                     'invisible', 'blinded', 'poisoned'):
            Condition.objects.get_or_create(name=name)
        self.place(self.hero, 20, 20, current_hp=300, max_hp=300)

    def place(self, who, x, y, **values):
        CombatParticipant.objects.filter(pk=who.pk).update(position_x=x, position_y=y, **values)
        who.refresh_from_db()

    def on_map(self, name, x=20, y=10, **values):
        return self.monster(name, position_x=x, position_y=y, **values)

    def turn(self, monster):
        monster.refresh_from_db()
        monster.reset_turn()
        monster.save()
        entries = resolve_enemy_turn(self.session, monster)
        monster.refresh_from_db()
        self.hero.refresh_from_db()
        return entries

    def known(self, name):
        update(name)
        return {(s.name, s.level, s.cost) for s in monster_spells.spells_of(Enemy.objects.get(name=name))}

    def casts(self, monster, name):
        return CombatAction.objects.filter(actor=monster, attack_name=name).count()


class StatBlockTests(MonsterCastingCase):
    def test_spells_levels_and_costs_come_from_the_stat_block(self):
        self.assertLessEqual({
            ('Command', 2, 'action'), ('Fireball', 3, 'action'), ('Scorching Ray', 2, 'action'),
            ('Command', 2, 'legendary'), ('Scorching Ray', 2, 'legendary')}, self.known('Adult Red Dragon'))
        self.assertLessEqual({
            ('Fireball', 4, 'action'), ('Cone of Cold', 5, 'action'), ('Misty Step', 2, 'bonus'),
            ('Counterspell', 3, 'reaction'), ('Shield', 1, 'reaction')}, self.known('Mage'))
        self.assertEqual(self.known('Dust Mephit'), {('Sleep', 1, 'action')})
        self.assertEqual(
            self.known('Pit Fiend'),
            {('Fireball', 5, 'action'), ('Hold Monster', 7, 'action'), ('Wall of Fire', 4, 'action')})
        self.assertEqual({name for name, _, _ in self.known('Ancient Blue Dragon')} & {'Fly'}, set())

    def test_the_daily_limits_name_real_actions(self):
        update()
        for monster, action in monster_spells.DAILY_USES:
            names = {a.name.lower().replace('’', "'") for a in Enemy.objects.get(name__iexact=monster).actions.all()}
            self.assertIn(action, names, monster)

    def test_save_dc_is_the_stat_blocks(self):
        self.assertEqual(self.monster('Adult Red Dragon').get_spell_save_dc(), 20)
        self.assertEqual(self.monster('Dust Mephit').get_spell_save_dc(), 10)
        self.assertEqual(self.monster('Wolf').get_spell_save_dc(), 13)


class MonsterCastingTests(MonsterCastingCase):
    def test_a_naga_holds_a_hero_until_a_save_ends_it(self):
        naga = self.on_map('Spirit Naga')
        with always('hold person'), hero_rolls(1):
            entries = self.turn(naga)
        self.assertIn('Hold Person', [e.get('action_name') for e in entries])
        self.assertIn('paralyzed', self.conditions())
        self.assertTrue(naga.is_concentrating and naga.action_used)
        self.assertFalse(self.casts(naga, 'Bite'))
        naga.take_damage(5000)
        self.assertNotIn('paralyzed', self.conditions())

    def test_a_concentrating_monster_casts_no_second_concentration_spell(self):
        naga = self.on_map('Spirit Naga', is_concentrating=True, concentration_spell='Hold Person')
        with always('hold person'):
            self.turn(naga)
        self.assertEqual(self.casts(naga, 'Hold Person'), 0)

    def test_a_daily_spell_is_cast_once_at_its_level(self):
        dragon = self.on_map('Adult Red Dragon', x=20, y=5)
        targets = [self.hero]
        plan = monster_spells.plan_spell(self.session, dragon, targets, 'action', 1, only={'fireball'})
        self.assertEqual((plan.spell.level, plan.targets), (3, targets))
        entry = monster_spells.cast(self.session, dragon, plan)
        self.assertIn('Fireball', entry['message'])
        self.assertEqual(dragon.spell_uses_remaining, {'Fireball': 0})
        self.assertIsNone(monster_spells.plan_spell(self.session, dragon, targets, 'action', 1, only={'fireball'}))

    def test_an_area_spell_spares_the_monsters_allies(self):
        mage = self.on_map('Mage', y=0)
        friend = self.on_map('Wolf', x=20, y=25)
        with mock.patch('combat.monster_spells._area', return_value=('sphere', 60, False)):
            self.assertIsNone(monster_spells.plan_spell(
                self.session, mage, [self.hero], 'action', 1, only={'fireball'}))
        friend.delete()
        self.assertTrue(monster_spells.plan_spell(self.session, mage, [self.hero], 'action', 1, only={'fireball'}))

    def test_spirit_guardians_stays_and_hurts_again(self):
        priest = self.on_map('Priest', y=15)
        plan = monster_spells.plan_spell(self.session, priest, [self.hero], 'action', 1, only={'spirit guardians'})
        monster_spells.cast(self.session, priest, plan)
        area = self.session.environmental_effects.get(is_active=True)
        self.assertEqual((area.caster_id, area.spell['dc']), (priest.pk, 13))
        self.hero.refresh_from_db()
        before = self.hero.current_hp
        self.session.current_round += 1
        self.session.save()
        with saves(False):
            lasting_spells.end_turn(self.session, self.hero)
        self.hero.refresh_from_db()
        self.assertLess(self.hero.current_hp, before)

    def test_dragon_replaces_one_attack_with_a_spell(self):
        dragon = self.on_map('Adult Red Dragon', y=5, recharge_state={'Fire Breath': False})
        real = monster_spells.plan_spell

        def only_swaps(*args, only=None, **kwargs):
            plan = real(*args, only=only, **kwargs) if only else None
            return plan and plan._replace(value=1000)
        with mock.patch('combat.monster_spells.plan_spell', side_effect=only_swaps), \
                mock.patch('combat.models.CombatParticipant.check_recharges', return_value=[]):
            self.turn(dragon)
        self.assertEqual((self.casts(dragon, 'Scorching Ray'), self.casts(dragon, 'Rend')), (1, 2))

    def test_pit_fiend_casts_twice_and_waits_for_the_recharge(self):
        fiend = self.on_map('Pit Fiend', y=0)
        plan = monster_spells.plan_spell(self.session, fiend, [self.hero], 'action', 1, only={'fireball'})
        entries = monster_spells.cast_action(self.session, fiend, [self.hero], plan)
        self.assertEqual(len(entries), 2)
        self.assertFalse(fiend.recharge_state['Hellfire Spellcasting'])
        self.assertIsNone(monster_spells.plan_spell(self.session, fiend, [self.hero], 'action', 1))

    def test_devastating_spells_share_a_cooldown(self):
        mage = self.on_map('Mage', y=0)
        big = {'fireball', 'cone of cold'}

        def plan(round_number):
            self.session.current_round = round_number
            self.session.save()
            return monster_spells.plan_spell(self.session, mage, [self.hero], 'action', 1, only=big)
        self.assertTrue(monster_spells.cast(self.session, mage, plan(1)))
        self.assertEqual([bool(plan(n)) for n in (1, 2, 3, 4)], [False, False, False, True])

    def test_which_spells_are_devastating(self):
        update('Mage', 'Lich', 'Adult Red Dragon', 'Spirit Naga', 'Priest')
        big = {s.name for m in Enemy.objects.all() for s in monster_spells.spells_of(m)
               if monster_spells.is_devastating(s)}
        self.assertLessEqual({'Fireball', 'Cone of Cold', 'Finger of Death', 'Power Word Kill'}, big)
        self.assertEqual(big & {'Scorching Ray', 'Command', 'Healing Word', 'Misty Step', 'Shield', 'Hold Person',
                                'Spirit Guardians'}, set())

    def test_a_spell_it_cannot_cast_costs_nothing(self):
        mage = self.on_map('Mage')
        plan = monster_spells.plan_spell(self.session, mage, [self.hero], 'action', 1, only={'fireball'})
        answer = mock.Mock(status_code=400, data={'error': 'no'})
        with mock.patch('combat.monster_spells._through_the_endpoint', return_value=answer):
            self.assertIsNone(monster_spells.cast(self.session, mage, plan))
        mage.refresh_from_db()
        self.assertFalse(mage.action_used)
        self.assertGreater(mage.attacks_remaining, 0)

    def test_monster_charmed_by_a_hero_leaves_them_alone(self):
        wolf = self.on_map('Wolf', y=15)
        lasting_spells.add_effect(
            self.session, self.hero, wolf, 'Charm Monster', 4, 15, Condition.objects.get(name='charmed'))
        self.assertIn("charmed and won't attack", self.turn(wolf)[0]['message'])


class BonusActionTests(MonsterCastingCase):
    def test_mage_steps_away_and_still_acts_three_times_a_day(self):
        mage = self.on_map('Mage')
        for number in range(4):
            self.place(mage, 20, 15, action_used=False, bonus_action_used=False)
            entries = monster_spells.bonus_spell(self.session, mage, [self.hero], 10)
            self.assertEqual(bool(entries), number < 3)
            if entries:
                self.assertGreater(mage.get_distance_to(self.hero), 5)
                self.assertTrue(mage.bonus_action_used)
                self.assertFalse(mage.action_used)

    def test_priest_heals_a_hurt_ally_and_keeps_its_action(self):
        priest = self.on_map('Priest')
        friend = self.on_map('Wolf', x=30, y=10, current_hp=20)
        entries = monster_spells.bonus_spell(self.session, priest, [self.hero], 0)
        friend.refresh_from_db()
        self.assertEqual(entries[0]['action_name'], 'Healing Word')
        self.assertGreater(friend.current_hp, 20)
        self.assertEqual((priest.action_used, priest.bonus_action_used), (False, True))

    def test_cultist_calls_a_spiritual_weapon_and_strikes_again(self):
        cultist = self.on_map('Cultist Fanatic')
        for _ in range(2):
            CombatParticipant.objects.filter(pk=cultist.pk).update(bonus_action_used=False)
            cultist.refresh_from_db()
            entries = monster_spells.bonus_spell(self.session, cultist, [self.hero], 5)
            self.assertEqual(entries[0]['action_name'], 'Spiritual Weapon')
        weapons = [p for p in self.session.participants.all() if p.is_spell_object()]
        self.assertEqual(len(weapons), 1)
        self.assertEqual(CombatAction.objects.filter(actor=weapons[0], attack_name='Spiritual Weapon Strike').count(), 2)
        self.assertEqual(cultist.feature_uses['actions_used_today'], {'Spiritual Weapon': 1})


class LegendarySpellTests(MonsterCastingCase):
    def test_legendary_spell_is_cast_once_until_the_next_turn(self):
        dragon = self.on_map('Adult Black Dragon', y=10, legendary_actions_max=3, legendary_actions_remaining=3)
        dragon.reset_turn()
        dragon.save()
        with always('fear'), hero_rolls(1):
            entry = execute_ai_legendary_action(self.session, dragon)
        self.assertEqual(entry['action_name'], 'Frightful Presence')
        self.assertIn('frightened', self.conditions())
        dragon.refresh_from_db()
        self.assertEqual((dragon.action_used, dragon.legendary_actions_remaining), (False, 2))
        spell = next(s for s in monster_spells.spells_of(dragon.resolve_enemy()) if s.cost == 'legendary')
        self.assertFalse(monster_spells.can_cast(dragon, spell))
        dragon.reset_turn()
        self.assertTrue(monster_spells.can_cast(dragon, spell))


class ReactionTests(LastingSpellCase):
    def setUp(self):
        super().setUp()
        update('Mage')
        self.mage = self.fighter('enemy', 3, name='Mage', position_x=30)

    def test_mage_counters_a_strong_spell_but_not_a_weak_one(self):
        self.assertNotIn('countered', self.cast('Magic Missile').data)
        with mock.patch.object(CombatParticipant, 'get_save_modifier', return_value=-30):
            response = self.cast('Fireball', area_x=20, area_y=10)
        self.assertTrue(response.data['countered'])
        self.assertEqual(self.slots_used(3), 0)
        self.mage.refresh_from_db()
        self.assertTrue(self.mage.reaction_used)
        self.assertNotIn('countered', self.cast('Fireball', area_x=20, area_y=10).data)

    def test_mage_raises_a_shield_against_a_close_hit(self):
        from combat.spell_attacks import shield_deflects
        self.assertFalse(shield_deflects(self.session, self.caster, self.mage, 30, 15))
        self.assertTrue(shield_deflects(self.session, self.caster, self.mage, 16, 15))
        self.assertFalse(shield_deflects(self.session, self.caster, self.mage, 16, 15))
        self.assertEqual(self.mage.feature_uses['actions_used_today'], {'Protective Magic': 1})

    def test_a_charmed_hero_cannot_harm_the_charmer(self):
        lasting_spells.add_effect(
            self.session, self.mage, self.caster, 'Charm Person', 1, 15, Condition.objects.get(name='charmed'))
        with self.assertRaisesMessage(AssertionError, 'charmed by'):
            self.cast('Fire Bolt', targets=[self.mage])
        self.cast('Fire Bolt')
        response = self.client.post(f'/api/combat/sessions/{self.session.pk}/attack/', {
            'attacker_id': self.caster.pk, 'target_id': self.mage.pk, 'attack_name': 'Dagger'}, format='json')
        self.assertIn('charmed by', str(response.data))
