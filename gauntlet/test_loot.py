"""Run-only equipment and loot in the Gauntlet."""
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from characters.inventory_management import equip_item
from characters.models import Character, CharacterClass, CharacterFeature, CharacterItem, CharacterRace, CharacterStats
from combat.test_srd_5_2_monsters import update
from gauntlet.models import GauntletRun
from gauntlet.services import copies, loot
from items.models import Item

ABILITIES = ('strength', 'dexterity', 'constitution', 'intelligence', 'wisdom', 'charisma')
SCORES = {
    'barbarian': (16, 14, 16, 8, 10, 8), 'bard': (8, 16, 14, 10, 10, 16), 'cleric': (14, 10, 14, 8, 16, 10),
    'druid': (8, 14, 14, 10, 16, 10), 'fighter': (16, 12, 14, 8, 10, 10), 'monk': (10, 16, 14, 8, 16, 8),
    'paladin': (16, 10, 14, 8, 10, 16), 'ranger': (10, 16, 14, 8, 16, 8), 'rogue': (8, 16, 14, 12, 10, 10),
    'sorcerer': (8, 14, 14, 10, 10, 16), 'warlock': (8, 14, 14, 10, 10, 16), 'wizard': (8, 14, 14, 16, 10, 10),
}


class LootCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        update('Commoner', 'Goblin Warrior', 'Ogre', 'Wolf')
        call_command('import_srd_items', verbosity=0)
        cls.user = User.objects.create_user('ann', password='x')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def character(self, class_name, level=6, name=None):
        character_class, _ = CharacterClass.objects.get_or_create(
            name=class_name, defaults={'hit_dice': 'd8', 'primary_ability': 'INT', 'saving_throw_proficiencies': 'INT,WIS'})
        race, _ = CharacterRace.objects.get_or_create(name='human')
        character = Character.objects.create(
            user=self.user, name=name or class_name.title(), character_class=character_class, race=race, level=level)
        CharacterStats.objects.create(
            character=character, **dict(zip(ABILITIES, SCORES[class_name])), hit_points=5, max_hit_points=40, armor_class=12,
            speed=30, spell_slots={'1': 4, '2': 3, '3': 3}, expended_spell_slots={'1': 2})
        return character

    def item(self, name):
        return Item.objects.get(name=name)

    def start(self, *characters):
        response = self.client.post('/api/gauntlet/', {
            'character_ids': [c.pk for c in characters], 'theme': 'colosseum'}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        return GauntletRun.objects.get(pk=response.json()['id'])

    def clear_wave(self, run):
        run.current_combat_session.participants.filter(participant_type='enemy').update(current_hp=0)
        response = self.client.post(f'/api/gauntlet/{run.pk}/sync_wave/')
        self.assertEqual(response.status_code, 200, response.content)
        run.refresh_from_db()
        return response.json()['run']

    def post(self, run, action, status=200, **data):
        response = self.client.post(f'/api/gauntlet/{run.pk}/{action}/', data, format='json')
        self.assertEqual(response.status_code, status, response.content)
        return response.json()


class CopyTests(LootCase):
    def test_a_run_leaves_the_character_alone(self):
        ada = self.character('wizard')
        CharacterFeature.objects.create(character=ada, name='Arcane Recovery', feature_type='class', description='.')
        CharacterItem.objects.create(character=ada, item=self.item('Potion of Healing'), quantity=3)
        equip_item(ada, self.item('Ring of Protection'))
        run = self.start(ada)
        hero = run.snapshot_heroes.get()
        twin = hero.character
        self.assertNotEqual(twin.pk, ada.pk)
        self.assertEqual(hero.original, ada)
        self.assertEqual((hero.current_hp, twin.stats.hit_points, twin.stats.expended_spell_slots), (40, 40, {}))
        self.assertEqual(twin.features.count(), 1)
        self.assertEqual(run.current_combat_session.participants.get(participant_type='character').character, twin)
        self.assertNotIn('Ring of Protection', [row.item.name for row in twin.character_items.all()])

        twin.stats.expended_spell_slots = {'3': 1}
        twin.stats.save()
        twin.character_items.all().delete()
        ada = Character.objects.get(pk=ada.pk)
        self.assertEqual((ada.stats.hit_points, ada.stats.expended_spell_slots), (5, {'1': 2}))
        self.assertEqual(ada.character_items.get(item__name='Potion of Healing').quantity, 3)

    def test_copies_stay_out_of_the_character_list(self):
        ada = self.character('wizard')
        run = self.start(ada)
        twin = run.snapshot_heroes.get().character
        listed = self.client.get('/api/characters/').json()
        listed = listed.get('results', listed) if isinstance(listed, dict) else listed
        self.assertEqual([c['id'] for c in listed], [ada.pk])
        self.assertEqual(self.client.get(f'/api/characters/{twin.pk}/').status_code, 404)
        self.assertEqual(self.user.characters.count(), 1)
        again = self.client.post('/api/gauntlet/', {'character_ids': [twin.pk], 'theme': 'crypt'}, format='json')
        self.assertEqual(again.status_code, 400)
        shown = self.client.get(f'/api/gauntlet/{run.pk}/').json()['snapshot_heroes'][0]
        self.assertEqual(shown['character_id'], ada.pk)

    def test_copies_go_when_their_run_and_fights_are_gone(self):
        ada = self.character('wizard')
        run = self.start(ada)
        copies.clean_up(self.user)
        self.assertEqual(Character.all_objects.filter(is_run_copy=True).count(), 1)
        self.post(run, 'abandon')
        copies.clean_up(self.user)  # its fight can still be looked at
        self.assertEqual(Character.all_objects.filter(is_run_copy=True).count(), 1)
        GauntletRun.objects.filter(pk=run.pk).update(current_combat_session=None)
        run.current_combat_session.delete()
        copies.clean_up(self.user)
        self.assertEqual(Character.all_objects.filter(is_run_copy=True).count(), 0)
        hero = run.snapshot_heroes.get()
        self.assertEqual((hero.character, hero.original, hero.name), (None, ada, 'Wizard'))
        self.assertEqual(self.client.get(f'/api/gauntlet/{run.pk}/').status_code, 200)

    def test_every_class_starts_with_basic_gear(self):
        expected = {
            'barbarian': (15, 'Greataxe'), 'bard': (15, 'Rapier'), 'cleric': (17, 'Mace'), 'druid': (16, 'Quarterstaff'),
            'fighter': (19, 'Longsword'), 'monk': (16, 'Quarterstaff'), 'paladin': (19, 'Longsword'),
            'ranger': (17, 'Longbow'), 'rogue': (15, 'Shortsword'), 'sorcerer': (12, 'Dagger'),
            'warlock': (14, 'Dagger'), 'wizard': (12, 'Quarterstaff'),
        }
        for class_name, (armor_class, weapon) in expected.items():
            with self.subTest(class_name):
                twin = copies.copy_for_run(self.character(class_name))
                worn = {row.equipment_slot: row.item.name for row in twin.character_items.filter(is_equipped=True)}
                self.assertEqual((twin.stats.armor_class, worn.get('main_hand')), (armor_class, weapon), worn)
                self.assertFalse(twin.character_items.filter(item__is_magical=True).exists())

    def test_a_mastered_weapon_is_handed_out(self):
        bo = self.character('fighter')
        CharacterFeature.objects.create(
            character=bo, name='Weapon Mastery', feature_type='class', description='.', selection=['Warhammer', 'Shortbow'])
        twin = copies.copy_for_run(bo)
        self.assertEqual(twin.character_items.get(equipment_slot='main_hand').item.name, 'Warhammer')


class FindTests(LootCase):
    def test_finds_suit_the_hero_and_the_wave(self):
        hoard = loot.Hoard()
        for class_name in SCORES:
            for level in (1, 6, 12):
                hero = copies.copy_for_run(self.character(class_name, level))
                for wave in (1, 3, 5, 6, 8, 10, 14):
                    with self.subTest(class_name, level=level, wave=wave):
                        group, item = loot.find(hero, wave, hoard)
                        self.assertTrue(loot.suits(hero, item))
                        self.assertIn(item.rarity, loot.chances(wave, level))
                        self.assertNotIn(item.family, loot.NOT_FOUND)

    def test_no_legendary_finds_for_beginners(self):
        self.assertEqual(set(loot.chances(10, 1)), {'rare'})
        self.assertEqual(set(loot.chances(10, 5)), {'rare', 'very_rare'})
        self.assertIn('legendary', loot.chances(10, 11))

    def test_what_suits_whom(self):
        wizard, fighter, rogue, cleric, paladin = (
            copies.copy_for_run(self.character(c)) for c in ('wizard', 'fighter', 'rogue', 'cleric', 'paladin'))
        for hero, name, fits in (
                (wizard, 'Greataxe +1', False), (wizard, 'Wand of the War Mage +1', True), (wizard, 'Shield +1', False),
                (fighter, 'Greataxe +1', True), (fighter, 'Wand of the War Mage +1', False),
                (fighter, 'Spell Scroll (Level 1)', False), (wizard, 'Spell Scroll (Level 1)', True),
                (wizard, 'Spell Scroll (Level 9)', False), (rogue, 'Greataxe +1', False), (rogue, 'Shortsword +1', True),
                (cleric, 'Holy Avenger Longsword', False), (paladin, 'Holy Avenger Longsword', True),
                (fighter, 'Leather Armor +1', False)):
            with self.subTest(hero=hero.name, item=name):
                self.assertEqual(loot.suits(hero, self.item(name)), fits)


class ChoiceTests(LootCase):
    def setUp(self):
        super().setUp()
        self.run_ = self.start(self.character('fighter', name='Bo'), self.character('wizard', name='Ada'))
        self.bo, self.ada = self.run_.snapshot_heroes.order_by('pk')

    def offer(self, hero, *names):
        hero.refresh_from_db()
        hero.loot = [loot._describe(hero.character, self.item(name)) for name in names]
        hero.save()

    def owned(self, hero):
        return {row.item.name: row for row in Character.all_objects.get(pk=hero.character_id).character_items.all()}

    def test_everyone_chooses_one_of_three_after_a_wave(self):
        heroes = self.clear_wave(self.run_)['snapshot_heroes']
        for hero in heroes:
            self.assertEqual(len({offered['name'] for offered in hero['loot']}), 3)
            self.assertTrue(all(offered['suits'] for offered in hero['loot'][:2]))
        again = self.client.post(f'/api/gauntlet/{self.run_.pk}/sync_wave/').json()['run']['snapshot_heroes']
        self.assertEqual([h['loot'] for h in again], [h['loot'] for h in heroes])

        chosen = heroes[0]['loot'][1]
        after = self.post(self.run_, 'choose_loot', hero_id=heroes[0]['id'], choice=1)['run']['snapshot_heroes']
        self.assertEqual(after[0]['loot'], [])
        self.assertEqual(after[1]['loot'], heroes[1]['loot'])
        self.assertIn(chosen['name'], [row['name'] for row in after[0]['gear']])
        self.post(self.run_, 'choose_loot', 400, hero_id=heroes[0]['id'], choice=1)
        self.post(self.run_, 'choose_loot', 400, hero_id=heroes[1]['id'], choice=7)
        self.post(self.run_, 'choose_loot', 400, hero_id=heroes[1]['id'], choice='x')

    def test_offers_take_few_queries(self):
        loot._official_names()
        with CaptureQueriesContext(connection) as queries:
            loot.offer(self.run_)
        self.assertLess(len(queries), 45)

    def test_better_gear_is_put_on_at_once(self):
        self.clear_wave(self.run_)
        self.offer(self.bo, 'Flame Tongue Longsword')
        self.post(self.run_, 'choose_loot', hero_id=self.bo.pk, choice=0)
        sword = self.owned(self.bo)['Flame Tongue Longsword']
        self.assertEqual((sword.is_equipped, sword.is_attuned, sword.equipment_slot), (True, True, 'main_hand'))
        self.assertFalse(self.owned(self.bo)['Longsword'].is_equipped)
        self.assertTrue(self.owned(self.bo)['Shield'].is_equipped)
        # A second one doesn't push the first away
        self.offer(self.bo, 'Longsword +1')
        self.post(self.run_, 'choose_loot', hero_id=self.bo.pk, choice=0)
        self.assertTrue(self.owned(self.bo)['Flame Tongue Longsword'].is_equipped)
        self.assertFalse(self.owned(self.bo)['Longsword +1'].is_equipped)

        self.offer(self.ada, 'Wand of Fireballs')
        self.post(self.run_, 'choose_loot', hero_id=self.ada.pk, choice=0)
        wand = self.owned(self.ada)['Wand of Fireballs']
        self.assertEqual((wand.is_attuned, wand.equipment_slot), (True, 'off_hand'))
        self.assertTrue(self.owned(self.ada)['Quarterstaff'].is_equipped)

    def test_finds_count_in_the_next_wave(self):
        self.clear_wave(self.run_)
        self.offer(self.bo, 'Amulet of Health')
        self.post(self.run_, 'choose_loot', hero_id=self.bo.pk, choice=0)
        self.offer(self.bo, 'Cloak of Protection')
        self.post(self.run_, 'choose_loot', hero_id=self.bo.pk, choice=0)
        self.post(self.run_, 'respite', choice_type='breather')
        self.post(self.run_, 'next_wave')
        self.run_.refresh_from_db()
        fighting = self.run_.current_combat_session.participants.get(character_id=self.bo.character_id)
        # Constitution 14 becomes 19: 2 more for each of 6 levels
        self.assertEqual((fighting.max_hp, fighting.armor_class), (52, 20))
        self.post(self.run_, 'change_gear', 400, hero_id=self.bo.pk, change='take_off',
                  character_item_id=self.owned(self.bo)['Amulet of Health'].pk)

    def test_scrolls_have_a_spell_and_rings_a_damage_type(self):
        self.clear_wave(self.run_)
        self.offer(self.ada, 'Spell Scroll (Level 3)', 'Ring of Resistance')
        self.ada.refresh_from_db()
        scroll, ring = self.ada.loot
        self.assertTrue(scroll['spell'] and ring['damage_type'])
        self.post(self.run_, 'choose_loot', hero_id=self.ada.pk, choice=0)
        self.assertEqual(self.owned(self.ada)['Spell Scroll (Level 3)'].scroll_spells, [scroll['spell']])
        self.offer(self.ada, 'Ring of Resistance')
        self.post(self.run_, 'choose_loot', hero_id=self.ada.pk, choice=0)
        ring = self.owned(self.ada)['Ring of Resistance']
        self.assertTrue(ring.chosen_type and ring.is_equipped)

    def test_items_change_hands(self):
        self.clear_wave(self.run_)
        self.offer(self.bo, 'Cloak of Protection')
        self.post(self.run_, 'choose_loot', hero_id=self.bo.pk, choice=0)
        cloak = self.owned(self.bo)['Cloak of Protection']
        self.assertTrue(cloak.is_attuned)
        run = self.post(self.run_, 'change_gear', hero_id=self.bo.pk, change='give', to_hero_id=self.ada.pk,
                        character_item_id=cloak.pk)['run']
        self.assertNotIn('Cloak of Protection', self.owned(self.bo))
        cloak = self.owned(self.ada)['Cloak of Protection']
        self.assertEqual((cloak.is_equipped, cloak.is_attuned), (False, False))
        self.assertEqual(run['snapshot_heroes'][0]['id'], self.bo.pk)
        self.post(self.run_, 'change_gear', hero_id=self.ada.pk, change='put_on', character_item_id=cloak.pk)
        self.assertTrue(self.owned(self.ada)['Cloak of Protection'].is_attuned)
        self.post(self.run_, 'change_gear', hero_id=self.ada.pk, change='take_off', character_item_id=cloak.pk)
        cloak = self.owned(self.ada)['Cloak of Protection']
        self.assertEqual((cloak.is_equipped, cloak.is_attuned), (False, False))

    def test_a_stack_is_handed_over_one_by_one(self):
        self.clear_wave(self.run_)
        self.offer(self.bo, 'Potion of Healing')
        self.post(self.run_, 'choose_loot', hero_id=self.bo.pk, choice=0)
        potions = self.owned(self.bo)['Potion of Healing']
        self.assertEqual(potions.quantity, 2)
        self.post(self.run_, 'change_gear', hero_id=self.bo.pk, change='give', to_hero_id=self.ada.pk,
                  character_item_id=potions.pk)
        self.assertEqual(self.owned(self.bo)['Potion of Healing'].quantity, 1)
        self.assertEqual(self.owned(self.ada)['Potion of Healing'].quantity, 1)
        self.post(self.run_, 'change_gear', 400, hero_id=self.bo.pk, change='put_on', character_item_id=potions.pk)

    def test_nobody_else_can_touch_the_items(self):
        self.clear_wave(self.run_)
        sword = self.owned(self.bo)['Longsword']
        self.post(self.run_, 'change_gear', 400, hero_id=self.ada.pk, change='take_off', character_item_id=sword.pk)
        stranger = APIClient()
        stranger.force_authenticate(User.objects.create_user('eve', password='x'))
        for action in ('choose_loot', 'change_gear'):
            response = stranger.post(f'/api/gauntlet/{self.run_.pk}/{action}/', {'hero_id': self.bo.pk, 'choice': 0})
            self.assertEqual(response.status_code, 404)

    def test_runs_from_before_loot_go_on(self):
        self.bo.character, self.bo.original = self.bo.original, None
        self.bo.save()
        self.run_.current_combat_session.participants.filter(character__name='Bo').update(character=self.bo.character)
        heroes = self.clear_wave(self.run_)['snapshot_heroes']
        self.assertEqual((heroes[0]['loot'], heroes[0]['gear'], heroes[0]['character_id']), ([], [], self.bo.character_id))
        self.assertTrue(heroes[1]['loot'])
