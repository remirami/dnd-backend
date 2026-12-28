"""Walls and other barriers made by spells, animated objects, and two protective spells."""
from combat import spell_walls
from combat.models import CombatParticipant
from combat.test_lasting_spells import LastingSpellCase, dice, saves


class SpellWallTests(LastingSpellCase):
    # The caster stands at (0, 0), the target at (20, 10) and the other enemy at (45, 35)
    def put(self, who, x, y):
        CombatParticipant.objects.filter(pk=who.pk).update(position_x=x, position_y=y)
        self.refresh()

    def walk(self, who, x, y):
        return self.client.post(f'/api/combat/sessions/{self.session.pk}/move/', {
            'participant_id': who.pk, 'target_x': x, 'target_y': y}, format='json')

    def refused(self, name, **extra):
        with self.assertRaises(AssertionError) as error:
            self.cast(name, **extra)
        return str(error.exception)

    def hp(self, who=None):
        self.refresh()
        return (who or self.target).current_hp

    def test_a_wall_is_straight_and_runs_across_or_along(self):
        self.assertEqual(spell_walls.direction(self.caster, 20, 5), [1, 0])
        self.assertEqual(spell_walls.direction(self.caster, 20, 5, 'along'), [0, 1])
        self.assertTrue(spell_walls.in_wall((20, 10), [1, 0], 50, 20, 35))
        self.assertFalse(spell_walls.in_wall((20, 10), [1, 0], 50, 25, 10))
        self.assertFalse(spell_walls.in_wall((20, 0), [1, 0], 50, 20, 35))

    def test_blade_barrier_is_a_wall_and_not_a_circle(self):
        with dice(1), saves(False):
            self.cast('Blade Barrier', targets=[], area_x=25, area_y=10)
            before = self.hp()
            self.next_turn(2)
            self.assertEqual(self.hp(), before)  # next to the wall
            self.put(self.target, 25, 35)
            self.next_turn(3)
        self.assertEqual(before - self.hp(), 6)

    def test_a_wall_can_run_along_the_line_of_sight(self):
        self.cast('Blade Barrier', targets=[], area_x=25, area_y=0, spell_choice='along')
        area = self.session.environmental_effects.get(is_active=True)
        self.assertEqual((area.spell['toward'], area.spell['wall']), ([0, 1], 100))

    def test_wall_of_fire_heats_only_its_far_side(self):
        self.put(self.target, 25, 10)
        self.put(self.other, 10, 10)
        self.cast('Wall of Fire', targets=[], area_x=15, area_y=10)
        near, far = self.hp(self.other), self.hp()
        with dice(1), saves(False):
            self.next_turn(3)
        self.assertEqual((far - self.hp(), near - self.hp(self.other)), (5, 0))

    def test_wall_of_force_stops_creatures_and_attacks(self):
        self.cast('Wall of Force', targets=[], area_x=10, area_y=10)
        self.assertIn('Wall of Force', self.refused('Fire Bolt'))
        self.assertEqual(spell_walls.barrier_between(self.target, self.caster), 'Wall of Force')
        self.assertIsNone(spell_walls.barrier_between(self.target, self.other))
        self.assertEqual(self.walk(self.caster, 15, 0).status_code, 400)
        self.assertEqual(self.walk(self.caster, 5, 0).status_code, 200)

    def test_wall_of_force_pushes_whoever_stands_there(self):
        self.cast('Wall of Force', targets=[], area_x=20, area_y=10)
        self.assertEqual((self.target.position_x, self.target.position_y), (25, 10))

    def test_monsters_stay_behind_a_wall_of_force(self):
        from combat.combat_ai import _execute_ai_movement
        self.cast('Wall of Force', targets=[], area_x=10, area_y=10)
        _execute_ai_movement(self.session, self.target, self.caster, preferred_mode='melee')
        self.refresh()
        self.assertGreater(self.target.position_x, 10)

    def test_prismatic_wall_harms_whoever_goes_through(self):
        self.cast('Prismatic Wall', targets=[], area_x=10, area_y=10)
        self.assertFalse(self.caster.is_concentrating)
        self.assertEqual(spell_walls.barrier_between(self.caster, self.target), 'Prismatic Wall')
        area = self.session.environmental_effects.get(is_active=True)
        before = self.hp()
        with dice(1), saves(False):
            spell_walls.pass_layers(self.session, area, self.target)
        self.assertEqual(before - self.hp(), 60)
        self.assertTrue(self.has('blinded') and self.has('restrained'))
        with saves(False):
            self.next_turn(3)  # back to the caster
        self.assertTrue(self.target.is_dead())  # it went to another plane

    def test_prismatic_wall_turns_to_stone(self):
        self.cast('Prismatic Wall', targets=[], area_x=10, area_y=10)
        area = self.session.environmental_effects.get(is_active=True)
        with dice(1), saves(False):
            spell_walls.pass_layers(self.session, area, self.caster)
        with saves(True):
            spell_walls.violet(self.session, self.caster, next(
                e for e in self.caster.feature_uses['spell_effects'] if e.get('violet')))
        self.assertFalse(self.caster.has_condition('blinded'))
        with saves(False):
            self.next_turn(8)
        self.assertTrue(self.has('petrified', self.caster))

    def test_prismatic_wall_blinds_nearby_and_needs_free_space(self):
        self.assertIn("can't stand in the space", self.refused('Prismatic Wall', targets=[], area_x=20, area_y=10))
        self.assertEqual(self.slots_used(9), 0)
        self.cast('Prismatic Wall', targets=[], area_x=10, area_y=10)
        with saves(False):
            self.next_turn()
        self.assertTrue(self.has('blinded'))

    def test_antilife_shell(self):
        self.put(self.target, 15, 0)
        self.cast('Antilife Shell', targets=[])
        cells = spell_walls.blocked_cells(self.session, self.target)
        self.assertIn((2, 0), cells)
        self.assertNotIn((3, 0), cells)
        self.assertEqual(spell_walls.blocked_cells(self.session, self.caster), set())
        self.assertIsNone(spell_walls.barrier_between(self.target, self.caster, True))  # it has Reach
        self.walk(self.caster, 10, 0)
        self.refresh()
        self.assertFalse(self.caster.is_concentrating)
        self.assertFalse(self.session.environmental_effects.filter(is_active=True).exists())

    def test_aura_of_life(self):
        friend = self.fighter('character', 15, position_x=10, name='Friend')
        self.cast('Aura of Life', targets=[])
        friend.take_damage(20, damage_type='necrotic')
        self.assertEqual(friend.current_hp, 990)
        self.target.take_damage(20, damage_type='necrotic')
        self.assertEqual(self.hp(), 980)
        CombatParticipant.objects.filter(pk=friend.pk).update(current_hp=0)
        self.next_turn()
        friend.refresh_from_db()
        self.assertEqual(friend.current_hp, 1)

    def test_mind_blank(self):
        self.cast('Mind Blank', targets=[self.caster])
        before = self.caster.current_hp
        self.caster.take_damage(20, damage_type='psychic')
        self.assertEqual(self.caster.current_hp, before)
        from combat.condition_effects import is_condition_immune
        self.assertTrue(is_condition_immune(self.caster, 'charmed'))


class AnimateObjectsTests(LastingSpellCase):
    def objects(self):
        return list(self.session.participants.filter(is_active=True, name__contains='Animated Object'))

    def command(self, kind='attack', **extra):
        CombatParticipant.objects.filter(pk=self.caster.pk).update(bonus_action_used=False)
        response = self.client.post(f'/api/combat/sessions/{self.session.pk}/command_summon/', {
            'caster_id': self.caster.pk, 'summon_id': self.objects()[0].pk, 'command_type': kind, **extra}, format='json')
        self.refresh()
        return response

    def test_one_bonus_action_commands_them_all(self):
        self.cast('Animate Objects')
        objects = self.objects()
        self.assertEqual(len(objects), 3)  # Intelligence +3
        self.assertEqual(len({(o.position_x, o.position_y) for o in objects}), 3)
        self.assertEqual((objects[0].armor_class, objects[0].max_hp, objects[0].get_creature_type()), (15, 10, 'construct'))
        before = self.target.current_hp
        with dice(4):
            response = self.command(target_id=self.target.pk)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self.caster.bonus_action_used)
        self.assertEqual(before - self.target.current_hp, 21)
        self.next_turn(3)
        self.assertEqual(self.session.get_current_participant(), self.caster)  # they have no turn of their own

    def test_large_objects_count_as_two(self):
        self.cast('Animate Objects', spell_choice='large')
        self.assertEqual([(o.max_hp, o.get_size()) for o in self.objects()], [(20, 'L')])

    def test_they_go_with_the_concentration(self):
        self.cast('Animate Objects')
        self.assertEqual(self.command('dismiss').status_code, 200)
        self.assertEqual(self.objects(), [])
        self.assertFalse(self.caster.is_concentrating)


class ReportTests(LastingSpellCase):
    def test_report_and_export_of_a_practice_fight(self):
        self.cast('Fire Bolt')
        url = f'/api/combat/sessions/{self.session.pk}'
        self.assertIsNone(self.client.get(f'{url}/report/').data['encounter'])
        self.assertEqual(self.client.get(f'{url}/export/').status_code, 200)
        self.assertEqual(self.client.get(f'{url}/export/?format=json').status_code, 200)
        exported = self.client.get(f'{url}/export/?format=csv')
        self.assertEqual((exported.status_code, exported['Content-Type']), (200, 'text/csv'))
        self.assertIn(b'Actor', exported.content)
