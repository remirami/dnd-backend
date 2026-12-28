"""The last lasting spells: walls of wind and ice, hands, spheres, mazes and other ways to leave a fight."""
from unittest import mock

from combat import lasting_spells
from combat.combat_ai import resolve_enemy_turn
from combat.models import CombatParticipant
from combat.test_lasting_spells import LastingSpellCase, dice, saves


class LastLastingSpellTests(LastingSpellCase):
    def move(self, who, x, y):
        CombatParticipant.objects.filter(pk=who.pk).update(position_x=x, position_y=y)
        self.refresh()

    def lost(self, who=None):
        who = who or self.target
        who.refresh_from_db()
        return who.max_hp - who.current_hp

    def place(self, who=None):
        who = who or self.target
        who.refresh_from_db()
        return who.position_x, who.position_y

    def logged(self, text):
        return self.session.actions.filter(description__contains=text).exists()

    def refused(self, text, name, **extra):
        with self.assertRaisesMessage(AssertionError, text):
            self.cast(name, **extra)

    def test_gust_of_wind_pushes_along_its_line(self):
        self.move(self.target, 10, 0)
        self.cast('Gust of Wind', area_x=10, area_y=0)
        self.assertEqual(self.place(), (25, 0))
        self.assertEqual(self.place(self.other), (45, 35))
        with saves(False):
            self.next_turn(2)
        self.assertEqual(self.place(), (40, 0))
        with saves(True):
            self.next_turn(3)
        self.assertEqual(self.place(), (40, 0))

    def test_a_push_stops_at_another_creature(self):
        self.move(self.target, 10, 0)
        self.move(self.other, 20, 0)
        self.cast('Gust of Wind', targets=[self.target], area_x=10, area_y=0)
        self.assertEqual(self.place(), (15, 0))

    def test_wind_wall_spoils_shots_through_it(self):
        self.cast('Wind Wall', targets=[self.target], area_x=20, area_y=10)
        self.assertGreater(self.lost(), 0)
        for melee in (False, True):
            hindered = lasting_spells.attack_hindered(self.caster, self.target, melee)
            self.assertEqual(any('Wind Wall' in reason for reason in hindered), not melee)

    def test_wall_of_ice_chills_whoever_goes_through(self):
        self.cast('Wall of Ice', targets=[], area_x=20, area_y=25)
        with dice(1), saves(False):
            lasting_spells.after_move(self.session, self.target, [(20, 10), (20, 20)])
            self.assertEqual(self.lost(), 0)  # still in front of it
            lasting_spells.after_move(self.session, self.target, [(20, 20), (20, 25), (20, 30)])
        self.assertEqual(self.lost(), 5)

    def test_delayed_blast_fireball_grows_and_explodes(self):
        self.cast('Delayed Blast Fireball', targets=[], area_x=20, area_y=10)
        self.assertEqual(self.lost(), 0)
        with dice(1):
            self.next_turn(4)
            self.assertEqual(self.lost(), 0)
            with saves(False):
                self.client.post(f'/api/combat/participants/{self.caster.pk}/end_concentration/')
        self.assertEqual(self.lost(), 14)
        self.assertEqual(self.lost(self.other), 0)

    def test_dragons_breath_is_exhaled_with_an_action(self):
        response = self.cast("Dragon's Breath", targets=[self.caster], damage_type_name='cold')
        self.assertTrue(response.data['is_bonus_action'])
        self.assertEqual(self.lost(self.caster), 0)
        self.move(self.target, 5, 5)
        with dice(2):
            response = self.cast("Dragon's Breath", damage_type_name='cold')
        self.assertFalse(response.data['is_bonus_action'])
        self.assertEqual((self.lost(), self.slots_used(2)), (6, 1))

    def test_arcane_hand_strikes_pushes_and_grapples(self):
        with dice(10):
            self.cast('Arcane Hand', spell_choice='fist')
        self.assertGreater(self.lost(), 0)
        lost = self.lost()
        self.next_turn(3)
        self.cast('Arcane Hand', spell_choice='grasp')
        self.assertTrue(self.has('grappled'))
        self.assertEqual((self.lost(), self.slots_used(5)), (lost, 1))
        with saves(True):
            self.next_turn(2)
        self.assertFalse(self.has('grappled'))
        self.next_turn()
        before = self.place()
        self.cast('Arcane Hand', spell_choice='push')
        self.assertNotEqual(self.place(), before)

    def test_maze_takes_the_target_out_of_the_fight(self):
        self.cast('Maze')
        self.refused("can't be reached", 'Fire Bolt')
        self.assertEqual(self.target.take_damage(50)[0], 1000)
        with mock.patch('combat.utils.roll_d20', return_value=(5, 0)):
            self.next_turn()
            done = resolve_enemy_turn(self.session, self.target)
            self.assertIn('lost in a maze', done[0]['message'])
            self.next_turn()
        self.assertTrue(lasting_spells.away(self.target))
        with mock.patch('combat.utils.roll_d20', return_value=(20, 0)):
            self.next_turn(3)
        self.assertIsNone(lasting_spells.away(self.target))
        self.assertFalse(self.caster.is_concentrating)

    def test_resilient_sphere_and_banishment_keep_everything_out(self):
        for name in ('Resilient Sphere', 'Banishment'):
            self.cast(name)
            self.assertTrue(lasting_spells.away(self.target), name)
            self.assertEqual(self.target.speed, 0)
            self.assertEqual(self.target.take_damage(50)[0], 1000)
            self.client.post(f'/api/combat/participants/{self.caster.pk}/end_concentration/')
            self.refresh()
            self.assertIsNone(lasting_spells.away(self.target))

    def test_reverse_gravity_drops_its_targets_at_the_end(self):
        self.cast('Reverse Gravity')
        self.assertEqual(self.target.speed, 0)
        with dice(1):
            self.client.post(f'/api/combat/participants/{self.caster.pk}/end_concentration/')
        self.assertEqual(self.lost(), 10)
        self.assertTrue(self.has('prone'))

    def test_levitate_and_forcecage_hold_their_target(self):
        for name in ('Levitate', 'Forcecage'):
            self.cast(name)
            self.assertEqual(self.target.speed, 0, name)
            self.assertFalse(self.target.is_incapacitated())
            self.client.post(f'/api/combat/participants/{self.caster.pk}/end_concentration/')
            self.refresh()

    def test_polymorph_and_calm_emotions_end_with_damage(self):
        for name in ('Polymorph', 'Calm Emotions'):
            with mock.patch.object(CombatParticipant, 'get_creature_type', return_value='humanoid'):
                self.cast(name)
            self.assertTrue(lasting_spells.stays_out(self.target), name)
            self.target.take_damage(1)
            self.refresh()
            self.assertIsNone(lasting_spells.stays_out(self.target))

    def test_calm_emotions_frees_an_ally(self):
        from bestiary.models import Condition
        self.caster.conditions.add(Condition.objects.get(name='frightened'))
        self.cast('Calm Emotions', targets=[self.caster])
        self.assertFalse(self.has('frightened', self.caster))
        self.assertIsNone(lasting_spells.stays_out(self.caster))

    def test_faithful_hound_bites_an_enemy_next_to_it(self):
        self.cast('Faithful Hound', targets=[], area_x=20, area_y=10)
        with dice(1), saves(False):
            self.next_turn(3)
        self.assertEqual((self.lost(), self.lost(self.other)), (4, 0))
        self.assertTrue(self.logged('Faithful Hound bites'))

    def test_globe_of_invulnerability_stops_lower_spells(self):
        self.cast('Globe of Invulnerability', targets=[])
        for blocked, level in ((True, 5), (False, 6)):
            shielded = lasting_spells.shielded_from(self.session, self.target, level, [self.caster])
            self.assertEqual(bool(shielded), blocked)
        self.assertEqual(lasting_spells.shielded_from(self.session, self.caster, 1, [self.caster]), [])

    def test_warding_bond_halves_and_shares_damage(self):
        friend = self.fighter('character', 1, position_x=5, position_y=0)
        self.cast('Warding Bond', targets=[friend])
        friend.refresh_from_db()
        friend.take_damage(20)
        self.assertEqual((self.lost(friend), self.lost(self.caster)), (10, 10))

    def test_giant_insect_joins_the_fight(self):
        self.cast('Giant Insect', targets=[])
        insect = self.session.participants.get(name__startswith='Giant')
        self.assertEqual((insect.max_hp, insect.armor_class), (30, 15))
        self.client.post(f'/api/combat/participants/{self.caster.pk}/end_concentration/')
        insect.refresh_from_db()
        self.assertFalse(insect.is_active)
