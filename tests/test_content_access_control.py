"""Shared content is staff-managed; personal content is owner-only."""
from django.contrib.auth.models import User
from django.test import Client, TestCase
from rest_framework.test import APIClient

from bestiary.models import Enemy, EnemyStats
from campaigns.models import Campaign, CampaignCharacter
from characters.models import (
    Character,
    CharacterClass,
    CharacterFeature,
    CharacterProficiency,
    CharacterRace,
    CharacterSpell,
    CharacterStats,
)
from combat.models import CombatSession
from encounters.models import Encounter, EncounterEnemy
from items.models import Item, ItemCategory
from merchants.models import MerchantEncounter
from spells.models import Spell


class ContentAccessTestCase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('owner', password='pass12345')
        self.other = User.objects.create_user('other', password='pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345', is_staff=True)
        self.enemy = Enemy.objects.create(name='Goblin', creature_type='humanoid', challenge_rating='1/4')
        EnemyStats.objects.create(enemy=self.enemy, hit_points=7, armor_class=13)

    def client_for(self, user=None):
        client = APIClient()
        if user:
            client.force_authenticate(user=user)
        return client

    def make_character(self, user, name):
        char_class, _ = CharacterClass.objects.get_or_create(
            name='fighter', defaults={'hit_dice': 'd10', 'primary_ability': 'STR'})
        race, _ = CharacterRace.objects.get_or_create(name='human', defaults={'speed': 30})
        character = Character.objects.create(name=name, user=user, character_class=char_class, race=race)
        CharacterStats.objects.create(character=character, hit_points=10, max_hit_points=10, armor_class=12)
        return character


class SharedContentTests(ContentAccessTestCase):
    def setUp(self):
        super().setUp()
        self.item = Item.objects.create(name='Rope', category=ItemCategory.objects.create(name='Gear'))
        self.spell = Spell.objects.create(name='Fireball', level=3, school='evocation')
        self.urls = {
            'enemies': self.enemy.pk,
            'items': self.item.pk,
            'item-categories': self.item.category_id,
            'spells': self.spell.pk,
        }

    def test_everyone_can_read(self):
        for user in (None, self.other):
            for kind, pk in self.urls.items():
                self.assertEqual(self.client_for(user).get(f'/api/{kind}/{pk}/').status_code, 200, kind)

    def test_only_staff_can_change(self):
        endpoints = [*self.urls, 'weapons', 'armor', 'consumables', 'magic-items', 'item-properties']
        for user, expected in ((None, 401), (self.other, 403)):
            client = self.client_for(user)
            for kind in endpoints:
                self.assertEqual(client.post(f'/api/{kind}/', {'name': 'x'}).status_code, expected, kind)
            for kind, pk in self.urls.items():
                url = f'/api/{kind}/{pk}/'
                self.assertEqual(client.delete(url).status_code, expected, kind)
                self.assertEqual(client.patch(url, {'name': 'Hacked'}).status_code, expected, kind)
            for name in ('import_json', 'import_csv', 'import_srd'):
                self.assertEqual(client.post(f'/api/enemies/{name}/').status_code, expected, name)
        self.enemy.refresh_from_db()
        self.assertEqual(self.enemy.name, 'Goblin')

        response = self.client_for(self.staff).patch(f'/api/items/{self.item.pk}/', {'name': 'Silk Rope'})
        self.assertEqual(response.status_code, 200)

    def test_import_page_is_staff_only_and_uses_admin_login(self):
        self.assertEqual(Client().get('/api/enemies/import/').status_code, 302)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.staff)
        page = browser.get('/api/enemies/import/')
        self.assertContains(page, 'csrfmiddlewaretoken')
        # No file, so 400 means the request got past login and CSRF checks
        token = browser.cookies['csrftoken'].value
        self.assertEqual(browser.post('/api/enemies/import_json/', HTTP_X_CSRFTOKEN=token).status_code, 400)
        self.assertEqual(browser.post('/api/enemies/import_json/').status_code, 403)


class EncounterOwnershipTests(ContentAccessTestCase):
    def setUp(self):
        super().setUp()
        self.encounter = Encounter.objects.create(name='Ambush', created_by=self.owner)
        self.member = EncounterEnemy.objects.create(
            encounter=self.encounter, enemy=self.enemy, name='Goblin 1', current_hp=7)
        self.url = f'/api/encounters/{self.encounter.pk}/'
        self.member_url = f'/api/encounter-enemies/{self.member.pk}/'

    def test_only_owner_and_staff_have_access(self):
        for user, expected in ((None, 401), (self.other, 404)):
            client = self.client_for(user)
            for url in (self.url, self.member_url):
                self.assertEqual(client.get(url).status_code, expected)
                self.assertEqual(client.delete(url).status_code, expected)
            attack = client.post(f'{self.url}attack/', {'enemy_id': self.member.pk, 'damage': 5})
            self.assertEqual(attack.status_code, expected)
            self.assertEqual(client.post(f'{self.member_url}damage/', {'amount': 5}).status_code, expected)
        self.member.refresh_from_db()
        self.assertEqual(self.member.current_hp, 7)
        for user in (self.owner, self.staff):
            self.assertEqual(self.client_for(user).get(self.url).status_code, 200)

    def test_created_encounter_belongs_to_creator(self):
        response = self.client_for(self.other).post('/api/encounters/', {'name': 'Mine'}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Encounter.objects.get(pk=response.data['id']).created_by, self.other)

    def test_cannot_use_or_extend_another_users_encounter(self):
        client = self.client_for(self.other)
        added = client.post('/api/encounter-enemies/', {
            'encounter': self.encounter.pk, 'enemy': self.enemy.pk, 'name': 'Spy', 'current_hp': 1})
        self.assertEqual(added.status_code, 400)
        self.assertIn('encounter', added.data)

        campaign = Campaign.objects.create(name='Theirs', owner=self.other)
        linked = client.post(f'/api/campaigns/{campaign.pk}/add_encounter/', {'encounter_id': self.encounter.pk})
        self.assertEqual(linked.status_code, 404)

        combat = client.post('/api/combat/sessions/', {'encounter_id': self.encounter.pk}, format='json')
        self.assertEqual(combat.status_code, 400)

        session = CombatSession.objects.create(created_by=self.other)
        joined = client.post(f'/api/combat/sessions/{session.pk}/add_participant/', {
            'participant_type': 'enemy', 'encounter_enemy_id': self.member.pk}, format='json')
        self.assertEqual(joined.status_code, 404)

    def test_ownerless_encounters_stay_usable(self):
        encounter = Encounter.objects.create(name='System')
        response = self.client_for(self.other).post(
            '/api/combat/sessions/', {'encounter_id': encounter.pk}, format='json')
        self.assertEqual(response.status_code, 201)


class LinkedRecordTests(ContentAccessTestCase):
    """A payload must not point at another user's character or campaign."""

    def setUp(self):
        super().setUp()
        self.hero = self.make_character(self.owner, 'Hero')
        self.mine = self.make_character(self.other, 'Mine')
        self.campaign = Campaign.objects.create(name='Owned', owner=self.owner)
        self.merchant = MerchantEncounter.objects.create(
            campaign=self.campaign, encounter_number=1, merchant_name='Bob')

    def test_character_records(self):
        client = self.client_for(self.other)
        payloads = {
            'character-proficiencies': {
                'proficiency_type': 'skill', 'skill_name': 'Stealth',
                'proficiency_level': 'proficient', 'item_name': '', 'ability_score': 'DEX'},
            'character-features': {'name': 'Curse', 'feature_type': 'class', 'description': 'x'},
            'character-spells': {'name': 'Hex', 'level': 1, 'school': 'enchantment'},
        }
        for kind, data in payloads.items():
            blocked = client.post(f'/api/{kind}/', {**data, 'character': self.hero.pk}, format='json')
            self.assertEqual(blocked.status_code, 400, kind)
            self.assertIn('character', blocked.data, kind)
            allowed = client.post(f'/api/{kind}/', {**data, 'character': self.mine.pk}, format='json')
            self.assertEqual(allowed.status_code, 201, (kind, allowed.data))
            moved = client.patch(f'/api/{kind}/{allowed.data["id"]}/', {'character': self.hero.pk}, format='json')
            self.assertEqual(moved.status_code, 400, kind)
        for model in (CharacterProficiency, CharacterFeature, CharacterSpell):
            self.assertFalse(model.objects.filter(character=self.hero).exists())

    def test_campaign_characters(self):
        client = self.client_for(self.other)
        own_campaign = Campaign.objects.create(name='Theirs', owner=self.other)
        for campaign, character in ((self.campaign, self.mine), (own_campaign, self.hero)):
            response = client.post('/api/campaign-characters/', {
                'campaign': campaign.pk, 'character_id': character.pk, 'current_hp': 5, 'max_hp': 5,
            }, format='json')
            self.assertEqual(response.status_code, 400)
        self.assertFalse(CampaignCharacter.objects.exists())

    def test_campaign_owner_cannot_be_reassigned(self):
        self.client_for(self.owner).patch(
            f'/api/campaigns/{self.campaign.pk}/', {'owner': self.other.pk}, format='json')
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.owner, self.owner)

    def test_character_cannot_be_given_to_another_user(self):
        self.client_for(self.other).patch(
            f'/api/characters/{self.mine.pk}/', {'user': self.owner.pk}, format='json')
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.user, self.other)

    def test_merchants(self):
        url = f'/api/merchants/{self.merchant.pk}/'
        for user, expected in ((None, 401), (self.other, 404)):
            client = self.client_for(user)
            for path in (url, f'{url}inventory/', f'{url}transactions/'):
                self.assertEqual(client.get(path).status_code, expected)
            self.assertEqual(client.delete(url).status_code, expected)
            self.assertEqual(client.post(f'{url}purchase/', {}).status_code, expected)
        self.assertEqual(self.client_for(self.owner).get(url).status_code, 200)
        created = self.client_for(self.other).post('/api/merchants/', {
            'campaign': self.campaign.pk, 'encounter_number': 2, 'merchant_name': 'Fake'}, format='json')
        self.assertEqual(created.status_code, 400)
