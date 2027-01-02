"""Spell Scrolls, and the ordinary supplies that are thrown or put on a weapon."""
from unittest import mock

from characters.models import CharacterItem
from combat import item_charges, item_spells, lasting_spells, spell_scrolls, supplies
from combat.models import CombatParticipant
from combat.monster_effects import repeat_saves
from combat.srd_class_features import give_condition
from combat.test_item_charges import ChargeCase
from combat.test_magic_gear import rolls
from items.models import Item


class ScrollTests(ChargeCase):
    def scroll(self, level, *spells, quantity=1):
        name = f'Spell Scroll (Level {level})' if level else 'Spell Scroll (Cantrip)'
        return self.hero.character_items.create(
            item=Item.objects.get(name=name), quantity=quantity, scroll_spells=list(spells))

    def slots(self, **slots):
        self.stats.spell_slots = {level.strip('_'): count for level, count in slots.items()}
        self.stats.expended_spell_slots = {}
        self.stats.save()

    def offered(self):
        return item_spells.available(CombatParticipant.objects.get(pk=self.caster.pk))

    def test_a_scroll_casts_its_spell_once_without_a_slot(self):
        self.slots(_3=2)
        scroll = self.scroll(3, 'Fireball', 'Fly', quantity=3)
        shown = {spell['name']: spell for spell in self.offered()}
        self.assertEqual({name: spell['scrolls'] for name, spell in shown.items()}, {'Fireball': 1, 'Fly': 1})
        self.assertEqual((shown['Fireball']['save_dc'], shown['Fireball']['check_dc']), (15, None))
        with rolls(10, 3):
            answer = self.cast(scroll, 'Fireball')
        self.assertEqual((answer['spell_level'], answer['save_dc']), (3, 15))
        scroll.refresh_from_db()
        self.assertEqual((scroll.quantity, scroll.scroll_spells), (2, ['Fly']))
        self.stats.refresh_from_db()
        self.assertFalse(self.stats.expended_spell_slots)
        self.assertIn('no item', self.cast(scroll, 'Fireball', ok=False))

    def test_the_last_scroll_is_gone(self):
        self.slots(_3=2)
        scroll = self.scroll(3, 'Fireball')
        with rolls(10, 3):
            self.cast(scroll, 'Fireball')
        self.assertFalse(CharacterItem.objects.filter(pk=scroll.pk).exists())

    def test_a_spell_that_is_too_difficult(self):
        self.slots(_3=2)
        scroll = self.scroll(7, 'Finger of Death', quantity=2)
        scroll.scroll_spells = ['Finger of Death'] * 2
        scroll.save()
        self.assertEqual(self.offered()[0]['check_dc'], 17)
        with rolls(1):
            answer = self.cast(scroll, 'Finger of Death')
        self.assertTrue(answer['fizzled'])
        self.assertEqual(self.target.current_hp, 1000)
        self.assertTrue(self.caster.action_used)
        scroll.refresh_from_db()
        self.assertEqual(scroll.quantity, 1)
        with rolls(20):
            answer = self.cast(scroll, 'Finger of Death')
        self.assertNotIn('fizzled', answer)
        self.assertEqual(answer['save_dc'], 18)
        self.assertFalse(CharacterItem.objects.filter(pk=scroll.pk).exists())

    def test_a_spell_that_goes_on_outlasts_its_scroll(self):
        self.slots(_5=1)
        scroll = self.scroll(5, 'Telekinesis')
        with rolls(10):
            self.cast(scroll, 'Telekinesis')
        self.assertFalse(CharacterItem.objects.filter(pk=scroll.pk).exists())
        self.assertIn('no more scrolls', self.cast(scroll, 'Telekinesis', ok=False))
        self.session.current_round += 1
        self.session.save()
        self.assertEqual([spell['name'] for spell in self.offered()], ['Telekinesis'])
        with rolls(10):
            self.cast(scroll, 'Telekinesis')

    def test_a_counterspell_does_not_cost_the_scroll(self):
        self.slots(_3=2)
        scroll = self.scroll(3, 'Fireball')
        with mock.patch('combat.spell_casting.resolve_counterspell', return_value=(True, {'message': 'Countered'})):
            self.cast(scroll, 'Fireball', counterspell={'participant_id': self.target.pk})
        self.assertTrue(CharacterItem.objects.filter(pk=scroll.pk).exists())

    def test_choosing_a_spell(self):
        scroll = self.scroll(3, quantity=1)
        url, query = f'/api/characters/{self.hero.pk}/scroll_spells/', {'character_item_id': scroll.pk}
        self.assertEqual(self.offered(), [])
        CombatParticipant.objects.update(is_active=False)
        offered = self.client.get(url, query).json()['spells']
        self.assertIn('Fireball', offered)
        self.assertNotIn('Revivify', offered)  # not a Wizard's
        self.assertNotIn('Fire Bolt', offered)
        self.assertEqual(self.client.post(url, {**query, 'spell': 'Revivify'}, format='json').status_code, 400)
        self.assertEqual(
            self.client.post(url, {**query, 'spell': 'Fireball'}, format='json').json()['scroll_spells'], ['Fireball'])
        self.assertEqual(self.client.post(url, {**query, 'spell': 'Fly'}, format='json').status_code, 400)
        CombatParticipant.objects.update(is_active=True)
        scroll.scroll_spells = []
        scroll.save()
        self.assertEqual(self.client.post(url, {**query, 'spell': 'Fly'}, format='json').status_code, 400)

    def test_every_level_of_scroll_is_known(self):
        levels = sorted(spell_scrolls.level_of(item) for item in Item.objects.filter(family='Spell Scroll'))
        self.assertEqual(levels, list(range(10)))

    def test_beads_from_a_necklace(self):
        necklace = self.equip('Necklace of Fireballs', slot='amulet')
        with rolls(2, 1):
            answer = self.cast(necklace, 'Fireball', 7, distance=50)
        self.assertEqual((answer['target_results'][0]['damage'], self.left(necklace)), (12, 4))
        self.assertIn('range', self.cast(necklace, 'Fireball', 3, distance=90, ok=False).lower())
        item_charges.dawn(self.hero)
        self.assertEqual(self.left(necklace), 4)  # its beads don't come back


class SupplyTests(ChargeCase):
    def give(self, name, quantity=1):
        return self.hero.character_items.create(item=Item.objects.get(name=name), quantity=quantity)

    def use(self, name, roll=1, die=3, distance=15, ok=True, **data):
        CombatParticipant.objects.filter(pk=self.caster.pk).update(
            position_x=10, position_y=10, attacks_remaining=1, action_used=False, bonus_action_used=False)
        CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=10 + distance, position_y=10)
        with rolls(roll, die):
            response = self.client.post(f'/api/combat/sessions/{self.session.pk}/use_item/', {
                'participant_id': self.caster.pk, 'target_id': self.target.pk, 'item_name': name, **data}, format='json')
        self.refresh()
        self.assertEqual(response.status_code, 200 if ok else 400, response.data)
        return response.data['message' if ok else 'error']

    def lost(self):
        return 1000 - self.target.current_hp

    def start_turn(self, roll=10, die=3):
        with rolls(roll, die):
            lasting_spells.start_turn(self.session, self.target)
        self.refresh()

    def test_acid_takes_the_place_of_an_attack(self):
        acid = self.give('Acid', 2)
        self.assertIn('takes 6 acid damage', self.use('Acid'))
        self.assertEqual((self.lost(), self.caster.attacks_remaining, self.caster.action_used), (6, 0, True))
        acid.refresh_from_db()
        self.assertEqual(acid.quantity, 1)
        self.assertIn('made the DEX save', self.use('Acid', roll=20))
        self.assertEqual(self.lost(), 6)
        self.assertIn('has no Acid', self.use('Acid', ok=False))

    def test_what_cannot_be_hit(self):
        self.give('Acid')
        self.assertIn('more than 20 feet', self.use('Acid', distance=30, ok=False))
        self.assertIn('Choose an enemy', self.use('Acid', target_id=self.caster.pk, ok=False))
        self.assertEqual(self.hero.character_items.get().quantity, 1)

    def test_alchemists_fire_goes_on_burning(self):
        self.give("Alchemist's Fire")
        self.assertIn('starts burning', self.use("Alchemist's Fire"))
        self.start_turn()
        self.start_turn()
        self.assertEqual(self.lost(), 9)
        self.assertEqual(lasting_spells.dispel(self.target, 9, 5), ([], []))

    def test_holy_water_only_hurts_fiends_and_undead(self):
        self.give('Holy Water', 2)
        self.is_a('humanoid')
        self.assertIn('only gets wet', self.use('Holy Water'))
        self.assertEqual(self.lost(), 0)
        self.is_a('undead')
        self.use('Holy Water')
        self.assertEqual(self.lost(), 6)

    def test_oil_burns_once(self):
        self.give('Oil')
        self.assertIn('covered in oil', self.use('Oil'))
        for amount, kind, total in ((1, 'cold', 1), (1, 'fire', 7), (1, 'fire', 8)):
            self.target.take_damage(amount, damage_type=kind)
            self.assertEqual(1000 - self.target.current_hp, total)

    def test_a_net_holds_until_it_is_torn_off(self):
        net = self.give('Net')
        self.assertIn('is caught', self.use('Net'))
        self.assertTrue(self.target.has_condition('restrained'))
        net.refresh_from_db()
        self.assertEqual((net.quantity, supplies.left(net)), (1, 0))
        self.assertIn('has no Net', self.use('Net', ok=False))
        self.start_turn(roll=1)
        self.assertTrue(self.target.has_condition('restrained'))
        self.assertTrue(self.target.action_used)
        self.start_turn(roll=20)
        self.assertFalse(self.target.has_condition('restrained'))
        item_charges.dawn(self.hero)
        net.refresh_from_db()
        self.assertEqual(supplies.left(net), 1)

    def test_a_netted_creature_next_to_an_enemy_fights_on(self):
        self.give('Net')
        self.use('Net', distance=5)
        CombatParticipant.objects.filter(pk=self.target.pk).update(action_used=False)
        self.start_turn(roll=20)
        self.assertTrue(self.target.has_condition('restrained'))
        self.assertFalse(self.target.action_used)

    def test_poison_on_a_weapon_is_used_by_the_next_hit(self):
        self.give('Basic Poison')
        self.assertIn('holds no piercing', self.use('Basic Poison', ok=False))
        self.equip('Longsword')
        before = self.damage('Longsword')
        self.use('Basic Poison')
        self.assertTrue(self.caster.bonus_action_used)
        self.assertEqual([self.damage('Longsword') - before for _ in range(2)], [3, 0])

    def test_antitoxin_helps_against_being_poisoned(self):
        self.give('Antitoxin', 2)
        self.use('Antitoxin', target_id=self.caster.pk)
        self.assertIn('protected already', self.use('Antitoxin', target_id=self.caster.pk, ok=False))
        give_condition(self.session, self.caster, 'poisoned', 'a test', repeat_save=('CON', 15))
        with mock.patch('combat.monster_effects.roll_d20', return_value=(1, '')) as rolled:
            repeat_saves(self.session, self.caster)
        self.assertTrue(rolled.call_args.kwargs['advantage'])

    def test_items_say_what_they_do(self):
        shown = self.client.get(f"/api/items/{Item.objects.get(name='Net').pk}/").json()
        self.assertEqual((shown['supply']['how'], shown['in_fights']), ('throw', 'all'))
        shown = self.client.get(f"/api/items/{Item.objects.get(name='Spell Scroll (Level 3)').pk}/").json()
        self.assertEqual((shown['supply'], shown['in_fights']), (None, 'all'))
        self.assertIn('without a spell slot', shown['power'])

    def test_antitoxin_is_shown_as_working(self):
        shown = self.client.get(f"/api/items/{Item.objects.get(name='Antitoxin').pk}/").json()
        self.assertEqual((shown['in_fights'], shown['supply']), ('all', None))
        self.assertIn('Poisoned', shown['drink'])
