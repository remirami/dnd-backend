"""Drinking potions in a fight, and what they share with the spells they copy."""
from unittest import mock

from django.core.management import call_command

from bestiary.models import Condition
from combat import potions
from combat.combat_ai import _execute_attack
from combat.models import CombatParticipant
from combat.srd_class_features import roll_save
from combat.test_lasting_spells import LastingSpellCase
from items.models import Item
from items.srd_items import srd_item_entries


class PotionTests(LastingSpellCase):
    @classmethod
    def setUpTestData(cls):
        call_command('import_srd_items', verbosity=0)

    def drink(self, name, target=None, quantity=1, ok=True):
        """The caster gets the potion, and drinks it or gives it to the target."""
        if quantity:
            self.hero.character_items.create(item=Item.objects.get(name=name), quantity=quantity)
        CombatParticipant.objects.filter(pk=self.caster.pk).update(bonus_action_used=False)
        data = {'participant_id': self.caster.pk, 'item_name': name, **({'target_id': target.pk} if target else {})}
        response = self.client.post(f'/api/combat/sessions/{self.session.pk}/use_item/', data, format='json')
        self.assertEqual(response.status_code, 200 if ok else 400, response.data)
        self.refresh()
        return response.data['message' if ok else 'error']

    def attack(self, **data):
        CombatParticipant.objects.filter(pk=self.caster.pk).update(position_x=10, position_y=10)
        CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=15, position_y=10)
        response = self.client.post(f'/api/combat/sessions/{self.session.pk}/attack/', {
            'attacker_id': self.caster.pk, 'target_id': self.target.pk, **data}, format='json')
        self.refresh()
        return response

    def seen(self):
        """The hero as the website gets it."""
        answer = self.client.get(f'/api/combat/sessions/{self.session.pk}/').json()
        return next(p for p in answer['participants'] if p['id'] == self.caster.pk)

    def badges(self):
        return {c['name'].lower() for c in self.seen()['conditions']}

    def hurt(self, amount, damage_type):
        self.caster.take_damage(amount, damage_type=damage_type)
        return self.caster.last_damage_dealt

    def test_a_potion_takes_a_bonus_action_and_is_used_up(self):
        self.caster.current_hp = 900
        self.caster.save()
        self.assertIn('restoring', self.drink('Potion of Healing', quantity=2))
        self.assertGreater(self.caster.current_hp, 900)
        self.assertTrue(self.caster.bonus_action_used)
        self.assertFalse(self.caster.action_used)
        self.assertEqual(self.caster.attacks_remaining, 1)
        self.assertEqual(self.hero.character_items.get().quantity, 1)
        again = self.client.post(f'/api/combat/sessions/{self.session.pk}/use_item/', {
            'participant_id': self.caster.pk, 'item_name': 'Potion of Healing'})
        self.assertIn('bonus action', again.data['error'])
        self.drink('Potion of Healing', quantity=0)
        self.assertFalse(self.hero.character_items.exists())
        self.assertIn("doesn't have", self.drink('Potion of Healing', quantity=0, ok=False))

    def test_the_stronger_healing_potion_is_not_used_for_the_plain_one(self):
        self.hero.character_items.create(item=Item.objects.get(name='Potion of Healing (Supreme)'))
        self.assertIn("doesn't have", self.drink('Potion of Healing', quantity=0, ok=False))

    def test_only_on_your_own_turn_and_for_someone_near(self):
        ally = self.fighter('character', 1, character=self.hero, position_x=30)
        self.assertIn('too far', self.drink('Potion of Speed', ally, ok=False))
        CombatParticipant.objects.filter(pk=ally.pk).update(position_x=5, position_y=0, current_hp=0)
        self.assertIn('Only a healing potion', self.drink('Potion of Speed', ally, quantity=0, ok=False))
        self.assertIn('administers', self.drink('Potion of Healing', ally))
        ally.refresh_from_db()
        self.assertGreater(ally.current_hp, 0)
        self.assertEqual(self.hero.character_items.get().item.name, 'Potion of Speed')
        self.next_turn()
        self.assertIn('turn', self.drink('Potion of Speed', quantity=0, ok=False))

    def test_speed_is_haste_without_concentration(self):
        armor_class, speed = self.caster.calculate_effective_ac(), self.caster.speed
        self.drink('Potion of Speed')
        self.assertEqual(self.caster.calculate_effective_ac(), armor_class + 2)
        self.assertEqual(self.caster.speed, 2 * speed)
        self.assertEqual(self.caster.attacks_remaining, 2)
        self.assertFalse(self.caster.is_concentrating)
        self.assertIn('haste', self.badges())
        # A second one in the same turn doesn't give yet another attack
        self.drink('Potion of Speed')
        self.assertEqual(self.caster.attacks_remaining, 2)
        self.session.current_round = 12
        self.session.save()
        self.next_turn(3)
        self.assertEqual(self.caster.speed, speed)
        self.assertNotIn('haste', self.badges())

    def test_the_haste_spell_doubles_speed(self):
        speed = self.caster.speed
        self.cast('Haste', targets=[self.caster])
        self.assertEqual(self.caster.speed, 2 * speed)
        # A potion's Haste is still there when the spell ends
        self.drink('Potion of Speed')
        self.assertEqual(self.caster.speed, 2 * speed)

    def test_heroism(self):
        self.drink('Potion of Heroism')
        self.assertEqual(self.seen()['temp_hp'], 10)
        self.assertTrue(self.caster.has_buff('bless'))
        self.hurt(12, 'fire')
        self.assertEqual(self.caster.current_hp, 998)

    def test_temporary_hit_points_from_a_spell_absorb_damage(self):
        self.cast('False Life', targets=[self.caster])
        self.hurt(5, 'fire')
        self.assertEqual(self.caster.current_hp, 1000)

    def test_giant_strength(self):
        self.drink('Potion of Giant Strength (Hill)')
        self.assertEqual(self.caster.get_ability_modifier('STR'), 5)
        self.assertEqual(self.caster.get_save_modifier('STR'), 5)
        self.assertEqual(self.seen()['character']['stats']['strength_modifier'], 5)
        self.drink('Potion of Giant Strength (Storm)')
        self.assertEqual(self.caster.get_ability_modifier('STR'), 9)
        self.assertIn('already as strong', self.drink('Potion of Giant Strength (Fire)', ok=False))
        self.assertTrue(self.hero.character_items.exists())
        self.assertIn('potion of giant strength (storm)', self.badges())

    def test_resistance(self):
        with mock.patch('combat.potions.random.choice', return_value='fire'):
            self.drink('Potion of Resistance')
        self.assertEqual((self.hurt(20, 'fire'), self.hurt(20, 'cold')), (10, 20))
        self.drink('Potion of Invulnerability')
        self.assertEqual((self.hurt(20, 'fire'), self.hurt(20, 'cold'), self.hurt(20, 'slashing')), (10, 10, 10))
        self.session.current_round = 12
        self.session.save()
        self.next_turn(3)
        self.assertEqual((self.hurt(20, 'fire'), self.hurt(20, 'cold')), (10, 20))

    def test_an_attack_ends_invisibility(self):
        self.drink('Potion of Invisibility')
        self.assertTrue(self.has('invisible', self.caster))
        self.next_turn(3)
        self.assertTrue(self.has('invisible', self.caster))
        response = self.attack()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(self.has('invisible', self.caster))
        self.assertTrue(self.session.actions.filter(description__contains='no longer invisible').exists())

    def test_a_spell_ends_invisibility(self):
        self.drink('Potion of Invisibility')
        self.cast('Magic Missile')
        self.assertFalse(self.has('invisible', self.caster))

    def test_the_invisibility_spell_ends_with_an_attack_too(self):
        self.cast('Invisibility', targets=[self.caster])
        self.assertTrue(self.has('invisible', self.caster))
        self.assertTrue(self.caster.is_concentrating)
        CombatParticipant.objects.filter(pk=self.caster.pk).update(action_used=False, attacks_remaining=1)
        self.assertEqual(self.attack().status_code, 200)
        self.assertFalse(self.has('invisible', self.caster))
        self.assertFalse(self.caster.has_buff('invisibility'))
        self.assertFalse(self.caster.is_concentrating)

    def test_greater_invisibility_stays(self):
        self.cast('Greater Invisibility', targets=[self.caster])
        CombatParticipant.objects.filter(pk=self.caster.pk).update(action_used=False, attacks_remaining=1)
        self.attack()
        self.assertTrue(self.has('invisible', self.caster))
        self.assertTrue(self.caster.is_concentrating)

    def test_a_monster_becomes_visible_too(self):
        self.target.conditions.add(Condition.objects.get(name='invisible'))
        self.target.add_buff('Invisibility', caster_id=self.target.pk)
        CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=5, position_y=0)
        self.target.refresh_from_db()
        _execute_attack(self.session, self.target, self.caster, {'name': 'Claw', 'bonus': 5, 'damage': '1d4'})
        self.refresh()
        self.assertFalse(self.has('invisible'))

    def test_gaseous_form(self):
        self.drink('Potion of Gaseous Form')
        self.assertEqual((self.caster.speed, self.caster.get_fly_speed()), (10, 10))
        self.assertTrue(self.seen()['is_gaseous'])
        self.assertEqual((self.hurt(20, 'slashing'), self.hurt(20, 'fire')), (10, 20))
        self.assertFalse(self.caster.apply_condition(Condition.objects.get(name='prone')))
        self.assertIn('mist', self.attack().data['error'])
        spell = self.client.post(f'/api/combat/sessions/{self.session.pk}/cast_spell/', {
            'caster_id': self.caster.pk, 'spell_name': 'Fire Bolt', 'spell_level': 0, 'target_ids': [self.target.pk]},
            format='json')
        self.assertIn('mist', spell.data['error'])
        self.assertIn("can't use items", self.drink('Potion of Speed', ok=False))
        CombatParticipant.objects.filter(pk=self.caster.pk).update(altitude=10, is_flying=True)
        url = f'/api/combat/sessions/{self.session.pk}/end_gaseous_form/'
        self.assertEqual(self.client.post(url, {'participant_id': self.caster.pk}).status_code, 200)
        self.refresh()
        self.assertFalse(self.seen()['is_gaseous'])
        self.assertEqual(self.caster.altitude, 0)  # it fell
        response = self.attack()
        self.assertEqual(response.status_code, 200, response.data)

    def test_flying(self):
        self.assertFalse(self.caster.can_fly())
        self.drink('Potion of Flying')
        self.assertEqual(self.caster.get_fly_speed(), self.caster.speed)
        self.assertTrue(self.caster.has_hover())

    def test_growing_and_shrinking(self):
        with mock.patch('combat.srd_class_features.roll_d20', return_value=(10, '')) as roll:
            self.drink('Potion of Growth')
            roll_save(self.caster, 'STR', 10)
            self.assertTrue(roll.call_args.kwargs['advantage'])
            self.drink('Potion of Diminution')
            roll_save(self.caster, 'STR', 10)
            self.assertTrue(roll.call_args.kwargs['disadvantage'])
        self.assertFalse(self.caster.has_buff('enlarge/reduce'))

    def test_poison(self):
        with mock.patch('combat.potions.roll_save', return_value=(False, 'failed the CON save')):
            self.drink('Potion of Poison')
        self.assertLess(self.caster.current_hp, 1000)
        self.assertTrue(self.has('poisoned', self.caster))
        self.assertIn('no longer poisoned', self.drink('Elixir of Health'))
        self.assertFalse(self.has('poisoned', self.caster))
        self.assertIn("isn't", self.drink('Elixir of Health', ok=False))

    def test_vitality(self):
        self.caster.set_exhaustion_level(2)
        self.drink('Potion of Vitality')
        self.assertEqual(self.caster.get_exhaustion_level(), 0)
        self.assertFalse(self.has('exhaustion', self.caster))

    def test_animal_friendship_only_charms_beasts(self):
        self.assertIn('no beast', self.drink('Potion of Animal Friendship', ok=False))
        with mock.patch.object(CombatParticipant, 'get_creature_type', return_value='beast'), \
                mock.patch('combat.potions.roll_save', return_value=(False, 'failed the WIS save')):
            self.drink('Potion of Animal Friendship', quantity=0)
        self.assertTrue(self.has('charmed'))
        self.assertFalse(self.has('charmed', self.other))  # too far away

    def test_dispel_magic_does_not_end_a_potion(self):
        self.drink('Potion of Speed')
        self.cast('Dispel Magic', targets=[self.caster])
        self.assertTrue(self.caster.has_buff('haste'))

    def test_every_potion_either_works_or_says_that_it_does_not(self):
        official = {
            entry['item']['name'] for entry in srd_item_entries()
            if entry['consumable'] and entry['consumable']['consumable_type'] == 'potion'}
        self.assertLessEqual(set(potions.EFFECTS), official | {'Antitoxin'})  # which isn't magical
        self.assertEqual(set(potions.DRINK) | set(potions.HEALING), set(potions.EFFECTS))
        self.assertIn("can't be used", self.drink('Potion of Climbing', ok=False))
        for item in Item.objects.filter(name__in=official):
            answer = self.client.get(f'/api/items/{item.pk}/').json()
            with self.subTest(item.name):
                self.assertEqual(answer['in_fights'] == 'none', answer['drink'] is None)
