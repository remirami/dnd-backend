"""New choices are limited to SRD 5.2, and existing characters keep what they have."""
from django.contrib.auth.models import User
from rest_framework.test import APITestCase

from characters.models import (
    Character,
    CharacterBackground,
    CharacterClass,
    CharacterFeat,
    CharacterItem,
    CharacterRace,
    CharacterStats,
    Feat,
)
from items.models import Item


class SrdChoicesTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('player', password='x')
        self.client.force_authenticate(self.user)
        race, background = CharacterRace.objects.create, CharacterBackground.objects.create
        self.elf = race(name='Elf (2024)', size='M', source_ruleset='2024')
        self.old_elf = race(name='elf', size='M', source_ruleset='2014')
        self.aasimar = race(name='Aasimar (2024)', size='M', source_ruleset='2024')
        self.half_orc = race(name='half-orc', size='M', source_ruleset='2014')
        self.sage = background(name='Sage', source_ruleset='2024')
        self.farmer = background(name='Farmer', source_ruleset='2024')
        self.fighter = CharacterClass.objects.create(name='fighter', hit_dice='d10')
        self.alert = Feat.objects.get_or_create(name='Alert')[0]
        self.lucky = Feat.objects.get_or_create(name='Lucky')[0]
        self.dagger = Item.objects.create(name='Dagger')
        self.blunderbuss = Item.objects.create(name='Blunderbuss')
        self.homemade = Item.objects.create(name="Grandma's Rolling Pin")
        self.old = Character.objects.create(
            user=self.user, name='Grok', race=self.half_orc, background=self.farmer, character_class=self.fighter,
            level=4, ruleset_version='2014', pending_asi_levels=[4])
        CharacterStats.objects.create(character=self.old, hit_points=30, max_hit_points=30, armor_class=15)
        CharacterFeat.objects.create(character=self.old, feat=self.lucky, level_taken=1)

    def names(self, url):
        data = self.client.get(url).data
        return [row['name'] for row in (data['results'] if isinstance(data, dict) else data)]

    def create(self, **changes):
        return self.client.post('/api/characters/', {
            'name': 'New', 'race_id': self.elf.pk, 'background_id': self.sage.pk,
            'character_class_id': self.fighter.pk, 'ruleset_version': '2024', **changes}, format='json')

    def test_lists_only_offer_srd_5_2(self):
        for ruleset in ('', '?ruleset=2024', '?ruleset=2014', '?ruleset=all'):
            self.assertEqual(self.names(f'/api/character-races/{ruleset}'), ['Elf (2024)'])
            self.assertEqual(self.names(f'/api/character-backgrounds/{ruleset}'), ['Sage'])
        self.assertEqual(self.client.get(f'/api/character-races/{self.half_orc.pk}/').status_code, 200)
        feats = self.names(f'/api/characters/{self.old.pk}/available_feats/')
        self.assertIn('Alert', feats)
        self.assertNotIn('Lucky', feats)
        items = self.names('/api/items/')
        self.assertIn('Dagger', items)
        self.assertIn("Grandma's Rolling Pin", items)
        self.assertNotIn('Blunderbuss', items)

    def test_new_characters_must_use_srd_5_2(self):
        for changes in (
            {'race_id': self.half_orc.pk}, {'race_id': self.aasimar.pk}, {'race_id': self.old_elf.pk},
            {'background_id': self.farmer.pk}, {'ruleset_version': '2014'},
        ):
            self.assertEqual(self.create(**changes).status_code, 400, changes)
        response = self.create()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Character.objects.get(name='New').ruleset_version, '2024')

    def test_random_characters_use_srd_5_2(self):
        for _ in range(5):
            response = self.client.post(
                '/api/characters/generate_random/', {'preview': True, 'ruleset_version': '2014'}, format='json')
            self.assertEqual(response.status_code, 200, response.data)
            chosen = [response.data[key] for key in ('race_id', 'background_id', 'ruleset_version')]
            self.assertEqual(chosen, [self.elf.pk, self.sage.pk, '2024'])

    def test_existing_character_keeps_everything(self):
        url = f'/api/characters/{self.old.pk}/'
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.patch(url, {
            'name': 'Grok the Bold', 'race_id': self.half_orc.pk, 'background_id': self.farmer.pk,
            'ruleset_version': '2014'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.old.refresh_from_db()
        self.assertEqual((self.old.name, self.old.race, self.old.background, self.old.ruleset_version),
                         ('Grok the Bold', self.half_orc, self.farmer, '2014'))
        self.assertTrue(self.old.character_feats.filter(feat=self.lucky).exists())

    def test_new_feats_and_items_must_be_srd_5_2(self):
        url = f'/api/characters/{self.old.pk}/'
        choice = {'level': 4, 'choice_type': 'feat'}
        sharpshooter = Feat.objects.get_or_create(name='Sharpshooter')[0]
        refused = self.client.post(url + 'apply_asi/', {**choice, 'feat_id': sharpshooter.pk}, format='json')
        self.assertEqual(refused.status_code, 404, refused.data)
        taken = self.client.post(url + 'apply_asi/', {**choice, 'feat_id': self.alert.pk}, format='json')
        self.assertEqual(taken.status_code, 200, taken.data)

        add = lambda item: self.client.post(url + 'inventory/', {'item_id': item.pk}, format='json').status_code  # noqa: E731
        self.assertEqual([add(self.blunderbuss), add(self.dagger), add(self.homemade)], [404, 200, 200])
        CharacterItem.objects.create(character=self.old, item=self.blunderbuss, quantity=1, equipment_slot='inventory')
        self.assertEqual(add(self.blunderbuss), 200)  # more of what they already carry
