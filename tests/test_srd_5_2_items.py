"""The SRD 5.2.1 equipment and magic items: loading them, and what they do for a character."""
from django.apps import apps
from django.contrib.auth.models import User
from django.core.management import call_command
from rest_framework.test import APITestCase

from characters.inventory_management import accessory_slot, equip_item, recalculate_armor_class
from characters.models import Character, CharacterClass, CharacterItem, CharacterRace, CharacterStats
from combat.models import CombatParticipant, CombatSession
from core.srd_content import find_starting_gear
from items.models import Armor, Consumable, Item, ItemCategory, MagicItem, Weapon
from items.srd_items import srd_item_entries, update_srd_items
from merchants.rarity_weights import select_random_items


class OfficialItemsTest(APITestCase):
    @classmethod
    def setUpTestData(cls):
        # What an older database has: old names, wrong numbers, and an item that isn't official
        category = ItemCategory.objects.create(name='Magic Item')
        cls.crossbow = Weapon.objects.create(name='Crossbow, light', damage_dice='1d6', weapon_type='simple_ranged')
        cls.ring = MagicItem.objects.create(name='Ring of Protection', category=category, bonus_to_hit=5)
        cls.plain = Item.objects.create(name='Flame Tongue Longsword', description='Mine')
        cls.own = MagicItem.objects.create(name="Grandmother's Spoon", is_magical=True, bonus_to_ac=1)
        call_command('import_srd_items', verbosity=0)

        cls.user = User.objects.create_user('smith', password='x')
        cls.hero = Character.objects.create(
            user=cls.user, name='Smith', level=5,
            character_class=CharacterClass.objects.create(name='Fighter', hit_dice='d10', primary_ability='STR'),
            race=CharacterRace.objects.create(name='Human'))
        CharacterStats.objects.create(
            character=cls.hero, strength=16, dexterity=14, constitution=14, intelligence=10, wisdom=10, charisma=10,
            hit_points=40, max_hit_points=40, armor_class=12)

    def setUp(self):
        self.client.force_authenticate(self.user)

    def equip(self, name, slot='main_hand', attuned=False):
        success, message, owned = equip_item(self.hero, Item.objects.get(name=name), slot)
        self.assertTrue(success, message)
        if attuned:
            owned.is_attuned = True
            owned.save()
        return owned

    def fighter(self):
        session = CombatSession.objects.create(created_by=self.user, status='active')
        return CombatParticipant.objects.create(
            combat_session=session, character=Character.objects.get(pk=self.hero.pk), participant_type='character',
            initiative=10, current_hp=20, max_hp=40, armor_class=12)

    def test_every_item_is_there_once(self):
        names = [entry['item']['name'] for entry in srd_item_entries()]
        self.assertEqual(len(names), len(set(names)))
        self.assertGreater(len(names), 1000)
        self.assertEqual(Item.objects.filter(name__in=names).count(), len(names))
        self.assertFalse(Item.objects.filter(name__contains='{').exists())
        self.assertFalse(Item.objects.filter(name__in=names, is_magical=True, description='').exists())

    def test_older_items_are_updated_in_place(self):
        crossbow = Weapon.objects.get(pk=self.crossbow.pk)
        self.assertEqual((crossbow.name, crossbow.damage_dice, crossbow.loading), ('Light Crossbow', '1d8', True))
        ring = MagicItem.objects.get(pk=self.ring.pk)
        self.assertEqual((ring.bonus_to_hit, ring.bonus_to_ac, ring.bonus_to_saves), (0, 1, 1))
        self.assertTrue(ring.requires_attunement)
        self.assertEqual(Weapon.objects.get(pk=self.plain.pk).damage_dice, '1d8')
        self.assertEqual(MagicItem.objects.get(pk=self.own.pk).bonus_to_ac, 1)

    def test_loading_again_changes_nothing(self):
        before = (Item.objects.count(), Weapon.objects.count(), MagicItem.objects.count(),
                  Item.properties.through.objects.count())
        updated, added = update_srd_items(apps.get_model)
        self.assertEqual((updated, added), (len(srd_item_entries()), 0))
        self.assertEqual(before, (Item.objects.count(), Weapon.objects.count(), MagicItem.objects.count(),
                                  Item.properties.through.objects.count()))

    def test_numbers_follow_the_rules(self):
        plate = Armor.objects.get(name='Plate Armor +1')
        self.assertEqual((plate.base_ac, plate.value, plate.rarity), (18, 5500, 'rare'))  # the SRD's own example
        self.assertEqual(Item.objects.get(name='Torch').cost_cp, 1)
        self.assertEqual(Item.objects.get(name='Potion of Healing').value, 50)
        self.assertEqual(Item.objects.get(name='Spell Scroll (Level 3)').value, 300)
        self.assertIsNone(Item.objects.get(name='Dragon Orb').cost_cp)
        mithral = Armor.objects.get(name='Mithral Plate Armor')
        self.assertEqual((mithral.min_strength, mithral.stealth_disadvantage), (0, False))
        blade = Weapon.objects.get(name='Sun Blade (Longsword)')
        self.assertEqual((blade.finesse, blade.damage_type.name.lower()), (True, 'radiant'))
        self.assertEqual(Item.objects.get(name='Holy Avenger Longsword').attunement_by, 'a Paladin')
        self.assertEqual(Consumable.objects.get(name='Potion of Speed').consumable_type, 'potion')

    def test_a_magic_weapon_only_helps_its_own_attacks(self):
        self.equip('Shortsword +2')
        self.equip('Dagger', 'off_hand')
        hero = self.fighter()
        magic, ordinary = hero.get_equipped_weapon('main_hand'), hero.get_equipped_weapon('off_hand')
        self.assertEqual(hero.get_magic_item_bonuses(magic)['to_hit'], 2)
        self.assertEqual(hero.get_magic_item_bonuses(magic)['to_damage'], 2)
        self.assertEqual(hero.get_magic_item_bonuses(ordinary)['to_hit'], 0)
        self.assertEqual(hero.get_magic_item_bonuses()['to_hit'], 0)

    def test_magic_armor_and_accessories_raise_armor_class(self):
        self.equip('Chain Mail +1')
        self.equip('Shield +2')
        self.assertEqual(recalculate_armor_class(self.hero), 16 + 1 + 2 + 2)
        owned = self.equip('Cloak of Protection')
        self.assertEqual(recalculate_armor_class(self.hero), 21)  # not attuned yet
        owned.is_attuned = True
        owned.save()
        self.assertEqual(recalculate_armor_class(self.hero), 22)

    def test_a_giants_belt_gives_its_strength(self):
        self.equip('Belt of Giant Strength (Fire)', attuned=True)
        self.assertEqual(CharacterStats.objects.get(character=self.hero).effective_strength, 25)

    def test_worn_items_leave_the_hands_free(self):
        self.equip('Longsword')
        for name, slot in {
            'Belt of Dwarvenkind': 'belt', 'Bracers of Defense': 'gloves', 'Boots of Striding and Springing': 'boots',
            'Ring of X-ray Vision': 'ring', 'Goggles of Night': 'eyes', 'Headband of Intellect': 'helmet',
            'Robe of the Archmagi': 'cloak', 'Ioun Stone (Mastery)': 'other', 'Stone of Good Luck (Luckstone)': 'other',
        }.items():
            self.assertEqual(self.equip(name).equipment_slot, slot, name)
        worn = CharacterItem.objects.filter(character=self.hero, is_equipped=True)
        self.assertEqual(worn.filter(equipment_slot='other').count(), 2)
        self.assertEqual(worn.get(equipment_slot='main_hand').item.name, 'Longsword')
        self.assertIsNone(accessory_slot(Item.objects.get(name='Wand of Fireballs')))

    def test_searching_shows_the_ordinary_item_first(self):
        found = self.client.get('/api/items/?search=longsword').json()['results']
        self.assertEqual(found[0]['name'], 'Longsword')
        magic = next(item for item in found if item['name'] == 'Longsword +1')
        self.assertEqual(magic['magic']['bonus_to_hit'], 1)
        found = self.client.get('/api/items/?search=vorpal sword').json()['results']
        self.assertIn('Vorpal Greatsword', [item['name'] for item in found])
        rings = self.client.get('/api/items/?item_type=ring').json()
        self.assertEqual(rings['count'], 22)

    def test_new_characters_are_not_offered_magic_weapons(self):
        weapons = self.client.get('/api/weapons/').json()
        self.assertEqual(len(weapons), 38)
        self.assertGreater(len(self.client.get('/api/weapons/?is_magical=true').json()), 400)
        self.assertIsNone(find_starting_gear('Vorpal Longsword'))
        self.assertEqual(find_starting_gear('Crossbow Bolt').name, 'Bolts')

    def test_random_items_are_varied_and_have_a_price(self):
        rare = Item.objects.filter(rarity='rare')
        found = select_random_items(7, 200, rare)
        self.assertGreater(len({item.family for item in found}), 50)
        self.assertFalse([item for item in select_random_items(12, 300) if item.rarity == 'artifact'])

    def test_drinking_a_healing_potion_keeps_the_other_potions(self):
        for name in ('Potion of Climbing', 'Potion of Healing (Greater)', 'Potion of Healing'):
            CharacterItem.objects.create(character=self.hero, item=Item.objects.get(name=name))
        hero = self.fighter()
        url = f'/api/combat/sessions/{hero.combat_session_id}/use_item/'
        answer = self.client.post(url, {'participant_id': hero.id, 'item_name': 'Potion of Climbing'})
        self.assertEqual(answer.status_code, 400)
        answer = self.client.post(url, {'participant_id': hero.id, 'item_name': 'Potion of Healing (Greater)'})
        self.assertEqual(answer.status_code, 200, answer.content)
        self.assertGreaterEqual(answer.json()['heal_amount'], 8)
        left = set(CharacterItem.objects.filter(character=self.hero).values_list('item__name', flat=True))
        self.assertEqual(left, {'Potion of Climbing', 'Potion of Healing'})

    def test_browsing_shows_each_item_once_with_its_versions(self):
        with self.assertNumQueries(1):
            found = self.client.get('/api/items/catalog/').json()
        entries = {(entry['name'], entry['rarity']): entry for entry in found}
        self.assertEqual(len(entries), len(found))
        self.assertLess(len(found), 500)
        official = {entry['item']['name'] for entry in srd_item_entries()}
        self.assertLessEqual(official, {version['name'] for entry in found for version in entry['versions']})

        self.assertEqual(entries['Longsword', 'ordinary']['summary'], '1d8 slashing')
        self.assertEqual(entries['Shield', 'ordinary']['summary'], '+2 AC')
        self.assertEqual(entries['Torch', 'ordinary']['versions'][0]['price'], '1 CP')
        plus_one = entries['Weapon +1', 'uncommon']
        self.assertEqual((len(plus_one['versions']), plus_one['kind'], plus_one['in_fights']), (38, 'weapon', 'all'))
        self.assertEqual(entries['Flame Tongue', 'rare']['in_fights'], 'all')
        self.assertEqual(entries['Dagger of Venom', 'rare']['in_fights'], 'all')
        self.assertEqual(entries['Demon Armor', 'very_rare']['in_fights'], 'part')
        self.assertEqual(entries['Wand of Fireballs', 'rare']['in_fights'], 'all')
        self.assertEqual(entries['Wand of Wonder', 'rare']['in_fights'], 'none')
        self.assertEqual(entries['Ioun Stone', 'very_rare']['in_fights'], 'part')
        self.assertIsNone(entries['Rope', 'ordinary']['in_fights'])
        self.assertEqual({entry['kind'] for entry in found}, {
            'weapon', 'armor', 'ammunition', 'potion', 'scroll', 'ring', 'rod', 'staff', 'wand', 'wondrous', 'tool',
            'gear'})

    def test_one_item_has_all_its_numbers(self):
        def item(name):
            return self.client.get(f"/api/items/{Item.objects.get(name=name).pk}/").json()
        sword = item('Longsword +1')
        self.assertEqual((sword['damage_dice'], sword['damage_type'].lower()), ('1d8', 'slashing'))
        self.assertEqual((sword['magic']['bonus_to_hit'], sword['price'], sword['in_fights']), (1, '415 GP', 'all'))
        self.assertEqual(item('Chain Mail')['base_ac'], 16)
        self.assertEqual(item('Dragon Orb')['price'], 'Priceless')
        self.assertEqual(item('Quarterstaff')['price'], '2 SP')
        self.assertEqual(item('Staff of the Magi')['price'], '200,000 GP')
        self.assertEqual(item('Potion of Climbing')['in_fights'], 'none')
