"""Magic weapons, armor and shields in a fight."""
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase

from combat import magic_gear
from combat.combat_ai import _execute_attack
from combat.models import CombatParticipant
from combat.spell_attacks import roll_spell_attack
from combat.srd_class_features import roll_save
from combat.srd_class_triggers import initiative_advantage, save_advantage
from combat.test_lasting_spells import LastingSpellCase
from core.srd_content import srd_items
from items.models import Item


def rolls(d20, other=3):
    """Every d20 shows one number, and every other die another."""
    return mock.patch('random.randint', side_effect=lambda low, high: d20 if high == 20 else min(other, high))


def save(result):
    return mock.patch('combat.magic_gear.roll_save', return_value=(result, 'made the save' if result else 'failed the save'))


class GearCase(LastingSpellCase):
    @classmethod
    def setUpTestData(cls):
        call_command('import_srd_items', verbosity=0)

    def setUp(self):
        super().setUp()
        self.stats.strength = self.stats.dexterity = 10
        self.stats.save()

    def equip(self, name, slot='main_hand', hero=None, attuned=True, **more):
        item = Item.objects.get(name=name)
        return (hero or self.hero).character_items.create(
            item=item, equipment_slot=slot, is_equipped=True, is_attuned=attuned and item.requires_attunement, **more)

    def is_a(self, kind, hp=1000):
        self.target.feature_uses = {**(self.target.feature_uses or {}), 'creature_type': kind}
        self.target.current_hp = hp
        self.target.save()

    def attack(self, name, roll=15, distance=5, die=3, **data):
        CombatParticipant.objects.filter(pk=self.caster.pk).update(
            position_x=10, position_y=10, attacks_remaining=1, action_used=False)
        CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=10 + distance, position_y=10)
        with rolls(roll, die):
            response = self.client.post(f'/api/combat/sessions/{self.session.pk}/attack/', {
                'attacker_id': self.caster.pk, 'target_id': self.target.pk, 'attack_name': name, **data}, format='json')
        self.refresh()
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def damage(self, name, **options):
        return self.attack(name, **options)['damage']

    def power(self, item, ok=True, **data):
        response = self.client.post(f'/api/combat/sessions/{self.session.pk}/use_item_power/', {
            'participant_id': self.caster.pk, 'item_id': item.item_id, **data}, format='json')
        self.refresh()
        self.assertEqual(response.status_code, 200 if ok else 400, response.data)
        return response.data['message' if ok else 'error']

    def hurt(self, amount, damage_type):
        hero = CombatParticipant.objects.get(pk=self.caster.pk)
        hero.take_damage(amount, damage_type=damage_type)
        return hero.last_damage_dealt

    def seen(self):
        answer = self.client.get(f'/api/combat/sessions/{self.session.pk}/').json()
        return next(p for p in answer['participants'] if p['id'] == self.caster.pk)


class WeaponTests(GearCase):
    """Every die but the d20 shows a 3, or its highest number."""

    def test_flame_tongue_burns_only_while_it_is_lit(self):
        sword = self.equip('Flame Tongue Longsword')
        self.assertEqual(self.damage('Flame Tongue Longsword'), 3)
        self.assertEqual([p['label'] for p in self.seen()['item_powers']], ['Light blade'])
        self.assertIn('flames', self.power(sword))
        self.assertTrue(self.caster.bonus_action_used)
        self.assertTrue(self.seen()['item_powers'][0]['active'])
        self.assertEqual(self.damage('Flame Tongue Longsword'), 9)
        self.assertEqual(self.damage('Flame Tongue Longsword', roll=20), 18)
        self.assertIn('bonus action', self.power(sword, ok=False))
        CombatParticipant.objects.filter(pk=self.caster.pk).update(bonus_action_used=False)
        self.assertIn('go out', self.power(sword))
        self.assertEqual(self.damage('Flame Tongue Longsword'), 3)

    def test_nothing_happens_without_attunement_or_in_the_backpack(self):
        sword = self.equip('Frost Brand Longsword', attuned=False)
        self.assertEqual(self.damage('Frost Brand Longsword'), 3)
        self.assertEqual(self.hurt(10, 'fire'), 10)
        sword.is_attuned = True
        sword.save()
        self.assertEqual(self.damage('Frost Brand Longsword'), 6)
        self.assertEqual(self.hurt(10, 'fire'), 5)
        sword.is_equipped = False
        sword.save()
        self.assertEqual(self.damage('Frost Brand Longsword'), 3)
        self.assertEqual(self.hurt(10, 'fire'), 10)

    def test_more_damage_to_some_kinds_of_creatures(self):
        for name, kind, plain, more in (
            ('Dragon Slayer Longsword', 'dragon', 4, 9), ('Holy Avenger Longsword', 'fiend', 6, 6),
            ('Holy Avenger Longsword', 'undead', 6, 6), ('Sun Blade (Longsword)', 'undead', 5, 3),
            ('Vicious Longsword', 'beast', 9, 0), ('Mace of Disruption', 'undead', 3, 6),
            ('Mace of Smiting', 'construct', 4, 2), ('Thunderous Greatclub', 'beast', 3 + 5 + 3, 0),
        ):
            with self.subTest(name, kind=kind):
                self.hero.character_items.all().delete()
                self.equip(name)
                self.is_a('humanoid')
                self.assertEqual(self.damage(name), plain)
                self.is_a(kind)
                self.assertEqual(self.damage(name), plain + more)

    def test_giants_can_fall(self):
        self.equip('Giant Slayer Longsword')
        self.is_a('giant')
        with save(True):
            self.assertEqual(self.damage('Giant Slayer Longsword'), 10)
        self.assertFalse(self.has('prone'))
        with save(False):
            self.attack('Giant Slayer Longsword')
        self.assertTrue(self.has('prone'))

    def test_mace_of_disruption_destroys_or_frightens(self):
        self.equip('Mace of Disruption')
        self.is_a('undead', hp=30)
        with save(True):
            self.attack('Mace of Disruption')
        self.assertTrue(self.has('frightened'))
        with save(False):
            self.attack('Mace of Disruption')
        self.assertEqual(self.target.current_hp, 0)
        self.assertTrue(self.target.is_dead())

    def test_mace_of_smiting_on_a_twenty(self):
        self.equip('Mace of Smiting')
        self.assertEqual(self.damage('Mace of Smiting', roll=20), 3 * 2 + 1 + 7)
        self.is_a('construct', hp=40)
        self.assertEqual(self.damage('Mace of Smiting', roll=20), 3 * 2 + 3 + 14)
        self.assertTrue(self.target.is_dead())

    def test_life_stealing(self):
        self.equip('Longsword of Life Stealing')
        self.assertEqual(self.damage('Longsword of Life Stealing', roll=20), 6 + 15)
        self.assertEqual(self.caster.temporary_hp, 15)
        self.is_a('undead')
        self.assertEqual(self.damage('Longsword of Life Stealing', roll=20), 6)

    def test_sharpness_tires_the_target(self):
        self.equip('Longsword of Sharpness')
        self.assertEqual(self.damage('Longsword of Sharpness', roll=20), 6 + 14)
        self.assertEqual(self.target.get_exhaustion_level(), 1)
        self.attack('Longsword of Sharpness')
        self.assertEqual(self.target.get_exhaustion_level(), 1)

    def test_vorpal_sword(self):
        self.equip('Vorpal Longsword')
        self.is_a('ooze')
        self.assertEqual(self.damage('Vorpal Longsword', roll=20), 6 + 3 + 30)
        with mock.patch.object(CombatParticipant, '_reduce_damage', return_value=(5, {'type': 'resistance'})):
            self.assertEqual(self.target._resist_damage(10, 'slashing')[0], 5)
            self.target.pierced_type = 'slashing'
            self.assertEqual(self.target._resist_damage(10, 'slashing')[0], 10)
        self.is_a('humanoid')
        with mock.patch.object(CombatParticipant, 'check_legendary_resistance', return_value=(True, True, '')):
            self.assertEqual(self.damage('Vorpal Longsword', roll=20), 39)
        self.attack('Vorpal Longsword', roll=20)
        self.assertTrue(self.target.is_dead())

    def test_a_wound_stops_healing_until_a_save(self):
        self.equip('Longsword of Wounding')
        with save(False):
            self.assertEqual(self.damage('Longsword of Wounding'), 9)
        hp = self.target.current_hp
        self.assertEqual(self.target.heal(50), hp)
        with mock.patch('combat.lasting_spells.roll_save', return_value=(True, 'made the save')):
            self.next_turn(2)
        self.assertEqual(self.target.heal(5), hp + 5)

    def test_dwarven_thrower(self):
        self.equip('Dwarven Thrower (Warhammer)')
        name = 'Dwarven Thrower (Warhammer)'
        self.assertEqual(self.damage(name), 6)
        self.assertEqual(self.damage(name, distance=20), 9)
        self.is_a('giant')
        self.assertEqual(self.damage(name, distance=20), 12)

    def test_javelin_of_lightning_takes_the_better_type(self):
        self.equip('Javelin of Lightning')
        with mock.patch.object(CombatParticipant, '_reduce_damage', side_effect=lambda amount, kind: (
                (amount, None) if kind == 'lightning' else (amount // 2, {
                    'type': 'resistance', 'source': 'Test', 'damage_type': kind, 'original_damage': amount,
                    'actual_damage': amount // 2}))):
            self.assertEqual(self.damage('Javelin of Lightning'), 3)

    def test_oathbow(self):
        bow = self.equip('Oathbow (Longbow)')
        self.assertIn('Choose an enemy', self.power(bow, ok=False, target_id=self.caster.pk))
        self.assertEqual(self.damage('Oathbow (Longbow)', distance=50), 3)
        self.assertIn('swears', self.power(bow, target_id=self.target.pk))
        self.assertFalse(self.caster.bonus_action_used)
        self.assertIn('no such power', self.power(bow, ok=False, target_id=self.other.pk))
        answer = self.attack('Oathbow (Longbow)', distance=200)  # beyond 150 ft is long range
        self.assertEqual(answer['damage'], 3 + 9)
        self.assertTrue(answer['advantage'])
        self.equip('Dagger', 'off_hand')
        self.assertTrue(self.attack('Dagger')['disadvantage'])
        CombatParticipant.objects.filter(pk=self.target.pk).update(current_hp=0, is_active=False)
        self.assertFalse(magic_gear.forsakes_enemy(self.caster, Item.objects.get(name='Dagger').weapon))

    def test_scimitar_of_speed_attacks_once_more(self):
        self.equip('Scimitar of Speed')
        self.attack('Scimitar of Speed')
        self.assertEqual(self.caster.attacks_remaining, 0)
        self.power(self.hero.character_items.get())
        self.assertEqual(self.caster.attacks_remaining, 1)
        self.assertTrue(self.caster.bonus_action_used)

    def test_powers_only_work_on_your_own_turn(self):
        sword = self.equip('Flame Tongue Longsword')
        self.session.next_turn()
        self.assertIn("not Hero's turn", self.power(sword, ok=False))

    def test_an_opportunity_attack_burns_too(self):
        self.power(self.equip('Flame Tongue Longsword'))
        CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=5, position_y=0)
        with rolls(15):
            response = self.client.post(f'/api/combat/sessions/{self.session.pk}/opportunity_attack/', {
                'attacker_id': self.caster.pk, 'target_id': self.target.pk}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['damage'], 9)


class ArmorTests(GearCase):
    def claw(self, roll=20, ranged=False):
        self.refresh()
        CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=5, position_y=0)
        self.refresh()
        action = None
        if ranged:
            action = mock.Mock(attack_type='ranged_weapon', reach_or_range='range 80/320 ft.', saving_throw_dc=None, has_recharge=False)
            action.conditions_inflicted.exists.return_value = False
        with rolls(roll):
            return _execute_attack(self.session, self.target, self.caster, {
                'name': 'Claw', 'bonus': 5, 'damage': '1d8+4 slashing', 'action_obj': action})

    def test_the_owner_chooses_what_armor_resists(self):
        armor = self.equip('Chain Mail of Resistance', 'armor')
        self.assertEqual(self.hurt(10, 'fire'), 10)
        url = f'/api/characters/{self.hero.pk}/choose_item_type/'
        choice = {'character_item_id': armor.pk, 'damage_type': 'Fire'}
        self.assertIn('during a fight', self.client.post(url, choice).data['error'])
        self.session.status = 'ended'
        self.session.save()
        self.assertIn("can't protect", self.client.post(url, {**choice, 'damage_type': 'slashing'}).data['error'])
        self.assertEqual(self.client.post(url, choice).data['chosen_type'], 'fire')
        self.assertEqual(self.hurt(10, 'fire'), 5)
        self.assertEqual(self.hurt(10, 'cold'), 10)
        # It stays when the armor is taken off and put on again
        for action in ('unequip_item', 'equip_item'):
            answer = self.client.post(f'/api/characters/{self.hero.pk}/{action}/', {
                'item_id': armor.item_id, 'character_item_id': armor.pk}, format='json')
            self.assertEqual(answer.status_code, 200, answer.data)
        self.assertEqual(self.hero.character_items.get().chosen_type, 'fire')

    def test_armor_of_vulnerability_is_cursed(self):
        armor = self.equip('Plate Armor of Vulnerability', 'armor', chosen_type='piercing')
        self.assertEqual([self.hurt(10, kind) for kind in ('piercing', 'slashing', 'fire')], [5, 20, 10])
        hero = CombatParticipant.objects.get(pk=self.caster.pk)
        hero.take_damage(10, damage_type='slashing')
        self.assertIn('VULNERABLE', hero.resistance_note())
        armor.delete()
        self.assertEqual(self.hurt(10, 'slashing'), 10)

    def test_armor_of_invulnerability_and_missile_attraction(self):
        self.equip('Armor of Invulnerability', 'armor')
        self.assertEqual([self.hurt(10, kind) for kind in ('slashing', 'fire')], [5, 10])
        self.hero.character_items.all().delete()
        self.equip('Shield of Missile Attraction', 'off_hand')
        lost = [hit['target_hp_before'] - hit['target_hp_after'] for hit in (
            self.claw(roll=19), self.claw(roll=19, ranged=True))]
        self.assertEqual(lost, [7, 3])

    def test_adamantine_armor_stops_critical_hits(self):
        self.assertTrue(self.claw()['critical'])
        self.equip('Adamantine Chain Mail', 'armor')
        hit = self.claw()
        self.assertTrue(hit['hit'])
        self.assertFalse(hit['critical'])

    def test_arrow_catching_shield(self):
        self.equip('Arrow-Catching Shield', 'off_hand')
        self.assertEqual(self.claw(ranged=True)['target_ac'], self.claw()['target_ac'] + 2)

    def test_spellguard_shield(self):
        self.assertFalse(save_advantage(self.caster, 'WIS', magic=True))
        self.equip('Spellguard Shield', 'off_hand')
        self.assertTrue(save_advantage(self.caster, 'WIS', magic=True))
        self.assertFalse(save_advantage(self.caster, 'WIS'))
        attack = roll_spell_attack(self.session, self.target, self.caster, 'ranged', 'Fire Bolt')
        self.assertTrue(attack['disadvantage'])

    def test_dragon_scale_mail_helps_against_breath(self):
        self.equip('Dragon Scale Mail', 'armor', chosen_type='acid')
        self.assertTrue(save_advantage(self.caster, 'DEX', breath=True))
        self.assertFalse(save_advantage(self.caster, 'DEX', magic=True))
        self.assertEqual(self.hurt(10, 'acid'), 5)
        self.is_a('dragon')
        self.assertTrue(magic_gear.is_dragon_breath(self.target, 'Acid Breath'))
        self.assertFalse(magic_gear.is_dragon_breath(self.other, 'Acid Breath'))

    def test_holy_avenger_protects_friends_nearby(self):
        self.equip('Holy Avenger Longsword')
        friend = self.fighter('character', 1, position_x=5, position_y=0)
        self.assertTrue(save_advantage(friend, 'WIS', magic=True))
        self.assertFalse(save_advantage(self.target, 'WIS', magic=True))
        friend.position_x = 25
        self.assertFalse(save_advantage(friend, 'WIS', magic=True))
        with rolls(10) as die:
            roll_save(self.caster, 'WIS', 10, magic=True)
        self.assertEqual(sum(call.args == (1, 20) for call in die.call_args_list), 2)

    def test_warning_and_sentinel_shield_help_initiative(self):
        self.assertFalse(initiative_advantage(self.caster))
        friend = self.fighter('character', 1, position_x=20, position_y=0)
        self.equip('Longsword of Warning')
        self.assertTrue(initiative_advantage(self.caster))
        self.assertTrue(initiative_advantage(friend))
        self.assertFalse(initiative_advantage(self.target))
        self.hero.character_items.all().delete()
        self.equip('Sentinel Shield', 'off_hand')
        self.assertTrue(initiative_advantage(self.caster))
        self.assertFalse(initiative_advantage(friend))

    def test_demon_armor_gives_claws(self):
        self.assertEqual(self.damage('Unarmed Strike'), 1)
        self.equip('Demon Chain Mail', 'armor')
        answer = self.attack('Unarmed Strike')
        self.assertEqual(answer['damage'], 3 + 1)
        self.assertEqual(self.session.actions.last().damage_type.name.lower(), 'slashing')


class DescriptionTests(GearCase):
    def test_every_effect_belongs_to_an_official_item(self):
        families = set(srd_items(Item.objects.all()).values_list('family', flat=True))
        for table in (magic_gear.EFFECTS, magic_gear.CHOICES, magic_gear.IN_PART):
            self.assertLessEqual(set(table), families)

    def test_the_card_says_what_an_item_does(self):
        item = self.client.get(f"/api/items/{Item.objects.get(name='Flame Tongue Longsword').pk}/").json()
        self.assertIn('2d6 fire', item['power'])
        self.assertEqual((item['in_fights'], item['type_choices']), ('all', []))
        ring = self.client.get(f"/api/items/{Item.objects.get(name='Ring of Resistance').pk}/").json()
        self.assertEqual(len(ring['type_choices']), 10)


class TableTests(SimpleTestCase):
    def test_tables_agree(self):
        self.assertLessEqual(magic_gear.IN_PART | set(magic_gear.CHOICES), set(magic_gear.EFFECTS))
