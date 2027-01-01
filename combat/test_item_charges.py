"""Wands, staffs and other magic items with charges or once-a-day powers."""
import json
from unittest import mock

from characters.inventory_management import unequip_item
from characters.models import CharacterItem
from characters.rest_mechanics import execute_long_rest
from combat import item_charges, item_powers, item_spells, magic_gear
from combat.models import CombatParticipant
from combat.spell_attacks import _attack_bonus
from combat.srd_class_features import roll_save
from combat.test_magic_gear import GearCase, rolls, save
from core.srd_content import srd_items
from items.models import Item
from spells.models import Spell


def dies(result):
    """The d20 that is rolled after an item's last charge."""
    return mock.patch('combat.item_charges.random.randint', return_value=result)


class ChargeCase(GearCase):
    def cast(self, row, spell, level=None, ok=True, distance=20, target=None, **data):
        CombatParticipant.objects.filter(pk=self.caster.pk).update(
            position_x=10, position_y=10, attacks_remaining=1, action_used=False, bonus_action_used=False)
        CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=10 + distance, position_y=10)
        target = target or self.target
        response = self.client.post(f'/api/combat/sessions/{self.session.pk}/cast_spell/', {
            'caster_id': self.caster.pk, 'item_id': row.item_id, 'spell_name': spell, 'spell_level': level,
            'target_ids': [target.pk], 'save_dc': 30, **data}, format='json')
        self.refresh()
        self.assertEqual(response.status_code, 200 if ok else 400, response.data)
        return response.data if ok else response.data['error']

    def left(self, row):
        return item_charges.left(CharacterItem.objects.get(pk=row.pk))

    def spent(self, row, charges):
        row.spent = {'charges': charges}
        row.save()

    def ready_to_act(self):
        CombatParticipant.objects.filter(pk=self.caster.pk).update(
            position_x=10, position_y=10, attacks_remaining=1, action_used=False, bonus_action_used=False)
        CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=30, position_y=10)

    def shown(self, key):
        return next((power for power in self.seen()['item_powers'] if power['key'] == key), None)


class ItemSpellTests(ChargeCase):
    def test_a_wand_casts_a_spell_that_its_owner_does_not_know(self):
        wand = self.equip('Wand of Fireballs')
        self.stats.expended_spell_slots = {}
        self.stats.save()
        with rolls(10, 3):
            answer = self.cast(wand, 'Fireball', 5, area_x=30, area_y=10)
        self.assertEqual((answer['spell_level'], answer['save_dc']), (5, 15))  # not the 30 that was sent
        self.assertEqual(self.left(wand), 4)
        self.assertTrue(CombatParticipant.objects.get(pk=self.caster.pk).action_used)
        self.stats.refresh_from_db()
        self.assertFalse(self.stats.expended_spell_slots)

    def test_a_higher_level_deals_more_damage(self):
        wand, damage = self.equip('Wand of Fireballs'), []
        for level in (3, 5):
            self.is_a('humanoid')
            with rolls(2, 1):
                damage.append(self.cast(wand, 'Fireball', level)['target_results'][0]['damage'])
        self.assertEqual(damage, [8, 10])

    def test_what_a_wand_cannot_do(self):
        wand = self.equip('Wand of Fireballs')
        self.assertIn('no item', self.cast(wand, 'Fireball', 6, ok=False))
        self.assertIn('no item', self.cast(wand, 'Lightning Bolt', 3, ok=False))
        self.assertIn("don't work", self.cast(wand, 'Fireball', 3, ok=False, metamagic='subtle'))
        self.spent(wand, 6)
        self.assertIn('1 charge left, and this takes 2', self.cast(wand, 'Fireball', 4, ok=False))
        self.assertEqual(self.left(wand), 1)
        wand.is_attuned = False
        wand.save()
        self.assertIn('no item', self.cast(wand, 'Fireball', 3, ok=False))

    def test_a_staff_uses_the_casters_own_save_dc(self):
        staff = self.equip('Staff of Fire')
        with rolls(10):
            dc = self.cast(staff, 'Fireball')['save_dc']
        self.assertEqual(dc, CombatParticipant.objects.get(pk=self.caster.pk).get_spell_save_dc())
        self.assertEqual(self.left(staff), 7)

    def test_magic_missile_and_healing(self):
        wand, staff = self.equip('Wand of Magic Missiles', slot='off_hand'), self.equip('Staff of Healing')
        self.assertEqual(self.cast(wand, 'Magic Missile', 3)['spell_level'], 3)
        self.assertEqual(self.left(wand), 4)
        CombatParticipant.objects.filter(pk=self.caster.pk).update(current_hp=1)
        self.cast(staff, 'Cure Wounds', 4, target=self.caster)
        self.assertGreater(CombatParticipant.objects.get(pk=self.caster.pk).current_hp, 1)
        self.assertEqual(self.left(staff), 6)

    def test_the_wand_of_fear_reaches_further_than_the_spell(self):
        wand = self.equip('Wand of Fear')
        with rolls(1):
            self.cast(wand, 'Fear', distance=60)
        self.assertEqual(self.left(wand), 4)
        self.target.refresh_from_db()
        self.assertTrue(self.target.conditions.filter(name__iexact='frightened').exists())

    def test_using_a_lasting_spell_again_is_free(self):
        staff = self.equip('Staff of the Magi')
        with rolls(1):
            self.cast(staff, 'Telekinesis')
        self.assertEqual(self.left(staff), 45)
        self.session.current_round += 1
        self.session.save()
        with rolls(1):
            self.cast(staff, 'Telekinesis')
        self.assertEqual(self.left(staff), 45)

    def test_the_circlet_works_once_a_day_and_with_its_own_bonus(self):
        circlet = self.equip('Circlet of Blasting', slot='helmet')
        with rolls(10):
            answer = self.cast(circlet, 'Scorching Ray')
        self.assertIn('15 vs AC', json.dumps(answer['target_results'], default=str) + answer['message'])
        self.assertIn('after a long rest', self.cast(circlet, 'Scorching Ray', ok=False))
        execute_long_rest(self.hero)
        with rolls(10):
            self.cast(circlet, 'Scorching Ray')

    def test_every_spell_of_every_item_can_be_cast(self):
        """Each one is known to the game, at the level that the item casts it."""
        from combat.spell_rules import SPELL_RULES
        for family, (_, spells) in item_spells.SPELLS.items():
            row = CharacterItem(item=Item.objects.filter(family=family).first(), spent={})
            for spell in spells:
                rule = SPELL_RULES[spell.name.lower()]
                self.assertTrue(rule['srd'], spell.name)
                self.assertGreaterEqual(spell.level, rule['base_level'], (family, spell.name))
                if spell.cost != item_spells.ONCE_A_DAY:
                    self.assertLessEqual(max(spell.costs().values()), item_charges.maximum(row), (family, spell.name))

    def test_what_the_website_shows(self):
        Spell.objects.get_or_create(name='Fireball', defaults={'level': 3, 'school': 'evocation'})
        wand = self.equip('Wand of Fireballs')
        self.spent(wand, 2)
        shown, = self.seen()['item_spells']
        self.assertEqual((shown['charges'], shown['max_charges'], shown['save_dc']), (5, 7, 15))
        self.assertEqual(shown['costs'], {'3': 1, '4': 2, '5': 3})
        self.assertEqual(shown['spell_details']['name'], 'Fireball')

    def test_monsters_and_empty_hands_have_none(self):
        self.assertEqual(item_spells.available(self.target), [])
        self.assertEqual(self.seen()['item_spells'], [])


class LastChargeTests(ChargeCase):
    def test_a_one_destroys_the_wand(self):
        wand = self.equip('Wand of Web')
        self.spent(wand, 6)
        with dies(1):
            self.cast(wand, 'Web', area_x=30, area_y=10)
        self.assertFalse(CharacterItem.objects.filter(pk=wand.pk).exists())
        self.assertTrue(self.session.actions.filter(description__contains='is destroyed').exists())

    def test_any_other_roll_keeps_it(self):
        wand = self.equip('Wand of Web')
        self.spent(wand, 6)
        with dies(2):
            self.cast(wand, 'Web', area_x=30, area_y=10)
        self.assertEqual(self.left(wand), 0)

    def test_some_staffs_become_plain_ones(self):
        for name, remains in (('Staff of Power', 'Quarterstaff +2'), ('Staff of the Woodlands', 'Quarterstaff')):
            staff = self.equip(name)
            with dies(1):
                item_charges.spend(staff, item_charges.maximum(staff))
            staff = CharacterItem.objects.get(pk=staff.pk)
            self.assertEqual((staff.item.name, staff.is_attuned, staff.spent), (remains, False, {}))
            staff.delete()

    def test_a_twenty_gives_a_staff_charges_back(self):
        staff = self.equip('Staff of the Magi')
        with mock.patch('combat.item_charges.random.randint', side_effect=[20, 6]):
            self.assertIn('regains 7', item_charges.spend(staff, 50))
        self.assertEqual(self.left(staff), 7)

    def test_the_list_matches_the_official_texts(self):
        for item in srd_items(Item.objects.filter(description__contains='last charge')):
            if item.family not in magic_gear.EFFECTS:
                continue  # it does nothing that costs charges
            breaks = 'On a 1' in item.description
            self.assertEqual(breaks, item.family in item_charges.FRAGILE, item.name)
            self.assertEqual('On a 20' in item.description, item.family in item_charges.LUCKY, item.name)


class DawnTests(ChargeCase):
    def test_a_long_rest_brings_charges_back(self):
        wand = self.equip('Wand of Web')
        self.spent(wand, 7)
        with mock.patch('combat.item_charges.random.randint', return_value=2):
            execute_long_rest(self.hero)
        self.assertEqual(self.left(wand), 3)  # 1d6 + 1

    def test_every_recharge_can_be_rolled(self):
        for text in set(srd_items(Item.objects.exclude(magicitem__recharge='')).values_list('magicitem__recharge', flat=True)):
            if text:
                self.assertGreater(item_charges._roll(text), 0, text)

    def test_the_end_of_a_fight_does_too(self):
        wand = self.equip('Wand of Web')
        self.spent(wand, 1)
        self.client.post(f'/api/combat/sessions/{self.session.pk}/end/')
        self.assertEqual(self.left(wand), 7)

    def test_putting_a_wand_away_does_not_refill_it(self):
        spare = self.hero.character_items.create(item=Item.objects.get(name='Wand of Web'), equipment_slot='inventory')
        wand = self.equip('Wand of Web')
        self.spent(wand, 5)
        unequip_item(self.hero, wand.item)
        self.assertEqual(self.left(spare), 2)

    def test_players_cannot_set_charges_themselves(self):
        from characters.serializers import CharacterItemSerializer
        wand = self.equip('Wand of Web')
        self.spent(wand, 5)
        shown = CharacterItemSerializer(wand).data
        self.assertEqual(shown['charges_left'], 2)
        self.assertNotIn('spent', shown)


class ItemPowerTests(ChargeCase):
    def test_the_wand_of_paralysis(self):
        wand = self.equip('Wand of Paralysis')
        self.ready_to_act()
        with rolls(1):
            text = self.power(wand, target_id=self.target.pk)
        self.assertIn('is Paralyzed', text)
        self.assertEqual(self.left(wand), 6)
        self.assertIn('already used their action', self.power(wand, ok=False, target_id=self.target.pk))
        self.assertEqual(self.left(wand), 6)

    def test_it_has_a_range(self):
        wand = self.equip('Wand of Paralysis')
        self.ready_to_act()
        CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=75)
        self.assertIn('60 feet', self.power(wand, ok=False, target_id=self.target.pk))
        self.assertEqual(self.left(wand), 7)

    def test_the_staff_of_striking_spends_up_to_three_charges_on_a_hit(self):
        self.is_a('humanoid')
        staff = self.equip('Staff of Striking')
        plain = self.damage('Staff of Striking')
        for charges in (1, 2, 3):
            self.power(staff)
            self.assertIn(f'({charges} charge', self.shown('charges')['label'])
        self.attack('Staff of Striking', roll=1)  # a miss keeps them ready
        self.assertEqual(self.left(staff), 10)
        self.assertEqual(self.damage('Staff of Striking'), plain + 9)
        self.assertEqual(self.left(staff), 7)
        self.assertEqual(self.damage('Staff of Striking'), plain)
        for _ in range(4):  # the fourth press takes them back
            self.power(staff)
        self.assertFalse(self.shown('charges')['active'])

    def test_the_staff_of_withering_weakens(self):
        self.is_a('humanoid')
        staff = self.equip('Staff of Withering')
        self.power(staff)
        with save(False):
            self.attack('Staff of Withering')
        self.assertEqual(self.left(staff), 2)
        self.target.refresh_from_db()
        with mock.patch('combat.srd_class_features.roll_d20', return_value=(10, '')) as roll:
            roll_save(self.target, 'CON', 10)
            roll_save(self.target, 'WIS', 10)
        self.assertEqual([call.kwargs['disadvantage'] for call in roll.call_args_list], [True, False])

    def test_thunder_and_lightning(self):
        self.is_a('humanoid')
        staff = self.equip('Staff of Thunder and Lightning')
        plain = self.damage('Staff of Thunder and Lightning')
        self.power(staff, power='lightning')
        self.assertEqual(self.damage('Staff of Thunder and Lightning'), plain + 6)
        self.assertIsNone(self.shown('lightning'))
        self.power(staff, power='both')
        with save(False):
            self.assertEqual(self.damage('Staff of Thunder and Lightning'), plain + 6)
        self.target.refresh_from_db()
        self.assertTrue(self.target.conditions.filter(name__iexact='stunned').exists())
        self.assertIsNotNone(self.shown('thunder'))  # using both at once leaves it unused

    def test_the_lightning_strike_and_the_thunderclap(self):
        staff = self.equip('Staff of Thunder and Lightning')
        for key, amount in (('bolt', 27), ('clap', 6)):
            self.is_a('humanoid')
            self.ready_to_act()
            with rolls(1), mock.patch('combat.item_powers.roll_save', return_value=(False, 'failed')):
                self.power(staff, power=key, target_id=self.target.pk)
            self.target.refresh_from_db()
            self.assertEqual(self.target.current_hp, 1000 - amount)
            self.ready_to_act()
            self.assertIn('no such power', self.power(staff, ok=False, power=key, target_id=self.target.pk))

    def test_the_dagger_of_venom(self):
        self.is_a('humanoid')
        dagger = self.equip('Dagger of Venom')
        plain = self.damage('Dagger of Venom')
        self.ready_to_act()
        self.power(dagger)
        self.is_a('humanoid')
        with save(False):
            self.attack('Dagger of Venom')
        self.target.refresh_from_db()
        self.assertEqual(self.target.current_hp, 1000 - plain - 6)
        self.assertTrue(self.target.conditions.filter(name__iexact='poisoned').exists())
        self.assertIsNone(self.shown('coated'))

    def test_the_poison_dries_up(self):
        dagger = self.equip('Dagger of Venom')
        self.ready_to_act()
        self.power(dagger)
        self.session.current_round += 11
        self.session.save()
        with save(False):
            self.attack('Dagger of Venom')
        self.target.refresh_from_db()
        self.assertFalse(self.target.conditions.filter(name__iexact='poisoned').exists())

    def test_the_mace_of_terror(self):
        mace = self.equip('Mace of Terror')
        self.ready_to_act()
        with rolls(1):
            self.assertIn('is Frightened', self.power(mace))
        self.assertEqual(self.left(mace), 2)

    def test_the_nine_lives_stealer(self):
        self.is_a('humanoid', hp=90)
        name = Item.objects.filter(family='Nine Lives Stealer').first().name
        sword = self.equip(name)
        with save(False):
            self.attack(name, roll=20)
        self.target.refresh_from_db()
        self.assertEqual(self.target.current_hp, 0)
        self.assertEqual(self.left(sword), 8)

    def test_items_that_help_with_magic(self):
        hero = CombatParticipant.objects.get(pk=self.caster.pk)
        before = sum(_attack_bonus(hero, 'fire bolt'))
        self.equip('Wand of the War Mage +2')
        self.assertEqual(sum(_attack_bonus(hero, 'fire bolt')), before + 2)
        self.assertTrue(magic_gear.ignores_half_cover(hero))
        self.equip('Staff of Frost', slot='off_hand')
        self.assertEqual(self.hurt(20, 'cold'), 10)

    def test_every_power_belongs_to_an_item_that_explains_itself(self):
        for family in {*item_powers.POWERS, *item_spells.SPELLS, *item_charges.FRAGILE}:
            self.assertIn(family, magic_gear.EFFECTS)
            self.assertTrue(Item.objects.filter(family=family).exists(), family)


class EquipTests(ChargeCase):
    def test_a_wand_and_a_staff_go_in_the_hands(self):
        from characters.inventory_management import equip_item
        for name in ('Wand of Fireballs', 'Staff of Fire', 'Circlet of Blasting'):
            item = Item.objects.get(name=name)
            self.hero.character_items.create(item=item, equipment_slot='inventory')
            self.assertTrue(equip_item(self.hero, item)[0], name)
            CharacterItem.objects.filter(item=item).update(is_attuned=True)
            hero = CombatParticipant.objects.get(pk=self.caster.pk)
            self.assertIn(name, {spell['item'] for spell in item_spells.available(hero)})
