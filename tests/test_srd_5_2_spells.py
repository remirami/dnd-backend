"""The SRD 5.2.1 spells: how they get in the database, and what they do in combat."""
import re
from unittest import mock

from django.apps import apps
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from rest_framework.test import APITestCase

from bestiary.models import Condition, Enemy
from characters.models import Character, CharacterClass, CharacterRace, CharacterSpell, CharacterStats
from combat.lasting_spells import NOTHING_WHEN_CAST
from combat.models import CombatAction, CombatParticipant, CombatSession, ParticipantPosition
from spells.models import Spell
from spells.srd_spells import load_srd_spells, update_srd_spells


class SpellLibraryTests(APITestCase):
    def setUp(self):
        self.classes = {n: CharacterClass.objects.create(name=n, hit_dice='d8') for n in ('wizard', 'warlock', 'paladin', 'druid')}
        self.user = User.objects.create_user('player', password='x')
        self.hero = Character.objects.create(
            user=self.user, name='Hero', race=CharacterRace.objects.create(name='Human', size='M'),
            character_class=self.classes['wizard'], level=20)

    def old_spell(self, name, **fields):
        return Spell.objects.create(name=name, slug=name.lower().replace(' ', '-'), **{
            'level': 1, 'school': 'evocation', 'casting_time': '1 action', 'range': 'Touch', 'components': 'V',
            'duration': 'Instantaneous', 'description': f'Old {name}', **fields})

    def know(self, name, spell=None, **fields):
        return CharacterSpell.objects.create(character=self.hero, name=name, spell=spell, level=1, **fields)

    def test_update_renames_corrects_and_adds(self):
        cure = self.old_spell('Cure Wounds')
        broken = self.old_spell('Feeblemind', level=8)
        homemade = self.old_spell('Hadrian\'s Handy Hammer')
        known = [
            self.know('Cure Wounds', cure, school='evocation', description='Old Cure Wounds'),
            self.know('Feeblemind', broken, description='My own notes'),
            self.know('Hex'),
        ]

        updated, added = update_srd_spells(apps.get_model)
        self.assertEqual((updated, added), (2, 337))
        self.assertEqual(Spell.objects.count(), 340)
        cure.refresh_from_db()
        self.assertIn('2d8', cure.description)
        self.assertEqual((cure.school, cure.source_ruleset), ('abjuration', '2024'))
        broken.refresh_from_db()
        self.assertEqual(broken.name, 'Befuddlement')
        homemade.refresh_from_db()
        self.assertEqual(homemade.description, 'Old Hadrian\'s Handy Hammer')
        self.assertEqual([c.name for c in Spell.objects.get(name='Hex').classes.all()], ['warlock'])

        for spell in known:
            spell.refresh_from_db()
        self.assertEqual((known[0].description, known[0].school), (cure.description, 'abjuration'))
        self.assertEqual((known[1].name, known[1].spell_id), ('Befuddlement', broken.pk))
        self.assertEqual(known[1].description, 'My own notes')
        self.assertEqual(known[2].spell.name, 'Hex')

        # Doing it again changes nothing
        self.assertEqual(update_srd_spells(apps.get_model), (339, 0))
        self.assertEqual(Spell.objects.count(), 340)

    def test_new_spells_are_offered_to_their_classes(self):
        call_command('import_srd_spells', verbosity=0)
        self.client.force_authenticate(self.user)
        response = self.client.get('/api/characters/starting_spell_choices/?class_name=Warlock')
        self.assertIn("'Hex'", str(response.data))
        response = self.client.get(f"/api/spells/{Spell.objects.get(name='Ice Knife').pk}/")
        self.assertEqual(response.data['mechanics']['burst'], '2d6')


class SpellCombatTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('player', password='x')
        self.client.force_authenticate(self.user)
        for name in ('incapacitated', 'unconscious', 'blinded', 'poisoned', 'charmed', 'frightened', 'prone',
                     'restrained', 'paralyzed', 'stunned', 'deafened', 'petrified', 'invisible'):
            Condition.objects.get_or_create(name=name)
        self.hero = Character.objects.create(
            user=self.user, name='Hero', race=CharacterRace.objects.create(name='Human', size='M'), level=1, ruleset_version='2024',
            character_class=CharacterClass.objects.create(name='wizard', hit_dice='d6'))
        CharacterStats.objects.create(
            character=self.hero, hit_points=500, max_hit_points=500, armor_class=10, intelligence=16,
            spell_save_dc=99)
        self.session = CombatSession.objects.create(created_by=self.user, status='active', current_round=1)
        self.caster = self.fighter('character', 20, 100, character=self.hero, position_x=10)
        self.target = self.fighter('enemy', 10, 1000, position_x=15)
        self.bystander = self.fighter('enemy', 5, 1000, position_x=20)

    def fighter(self, kind, initiative, hp, **fields):
        return CombatParticipant.objects.create(
            combat_session=self.session, participant_type=kind, initiative=initiative, current_hp=hp, max_hp=1000,
            armor_class=10, is_active=True, position_y=10, attacks_remaining=1, **fields)

    def cast(self, name, level=None, targets=None, **extra):
        data = next(s for s in load_srd_spells() if s['name'] == name)
        CharacterSpell.objects.get_or_create(
            character=self.hero, name=name, defaults={'level': data['level'], 'is_prepared': True})
        CombatParticipant.objects.filter(pk=self.caster.pk).update(
            action_used=False, bonus_action_used=False, attacks_remaining=1)
        response = self.client.post(f'/api/combat/sessions/{self.session.pk}/cast_spell/', {
            'caster_id': self.caster.pk, 'target_ids': [t.pk for t in targets or [self.target]],
            'spell_name': name, 'spell_level': data['level'] if level is None else level, **extra}, format='json')
        for participant in (self.caster, self.target, self.bystander):
            participant.refresh_from_db()
        return response

    def highest(self, *args, **kwargs):
        """Cast with every die showing its highest number, except that a d20 isn't a critical hit."""
        with mock.patch('combat.utils.random.randint', side_effect=lambda low, high: 19 if high == 20 else high):
            return self.cast(*args, **kwargs)

    def test_srd_numbers_win_over_the_website(self):
        old = {'damage_string': '1d4', 'save_type': 'WIS', 'half_on_save': False}
        self.assertEqual(self.highest('Vicious Mockery', **old).data['damage'], 6)
        self.assertEqual(self.highest('Circle of Death', 7, **old).data['damage'], 80)
        response = self.highest('Poison Spray', save_type='CON', save_dc=10)
        self.assertIsNone(response.data['save_type'])
        self.assertEqual(response.data['damage'], 12)
        response = self.highest('Inflict Wounds', 2)
        self.assertEqual((response.data['save_type'], response.data['damage']), ('CON', 30))

    def test_healing_adds_the_modifier(self):
        response = self.highest('Cure Wounds', 2, [self.caster], damage_string='1d8+3', is_healing=False)
        self.assertEqual(response.data['healing_amount'], 4 * 8 + 3)
        self.assertEqual(self.highest('Heal', 7, [self.caster]).data['healing_amount'], 80)
        self.caster.conditions.add(Condition.objects.get(name='stunned'), Condition.objects.get(name='blinded'))
        self.caster.conditions.remove(Condition.objects.get(name='stunned'))
        self.highest('Power Word Heal', 9, [self.caster])
        self.assertEqual(self.caster.current_hp, 1000)

    def test_two_kinds_of_damage(self):
        with mock.patch('combat.models.CombatParticipant.take_damage', autospec=True, return_value=(1, False)) as hurt:
            self.highest('Ice Storm', 5)
        self.assertEqual(hurt.call_args.kwargs['damage_parts'], [(30, 'bludgeoning'), (24, 'cold')])

    def test_ice_knife_hits_one_and_bursts_over_its_neighbors(self):
        response = self.highest('Ice Knife', 2)
        damage = {r['target_id']: r['damage'] for r in response.data['target_results']}
        # The caster stands next to the target
        self.assertEqual(damage, {self.target.pk: 10 + 18, self.bystander.pk: 18, self.caster.pk: 18})

    def test_smites_follow_a_hit(self):
        response = self.cast('Divine Smite')
        self.assertEqual(response.status_code, 400)
        self.assertIn('right after you hit', response.data['error'])
        CombatAction.objects.create(
            combat_session=self.session, actor=self.caster, target=self.target, action_type='attack', hit=True,
            round_number=self.session.current_round, turn_number=self.session.current_turn_index)
        response = self.highest('Divine Smite', 2)
        self.assertEqual(response.data['damage'], 24)
        self.assertTrue(self.caster.bonus_action_used)
        self.assertFalse(self.caster.action_used)

    def test_hex_empowers_the_caster_against_one_target(self):
        self.assertEqual(self.cast('Hex').status_code, 200)
        self.assertTrue(self.caster.has_buff('hex'))
        self.assertFalse(self.target.has_buff('hex'))
        self.assertTrue(self.caster.is_concentrating)
        from combat.views.combat_action_views import _is_quarry
        self.assertTrue(_is_quarry(self.caster, self.target, 'hex'))
        self.assertFalse(_is_quarry(self.caster, self.bystander, 'hex'))

    def test_befuddlement_stops_spellcasting(self):
        self.assertEqual(self.highest('Befuddlement').data['damage'], 120)
        self.assertFalse(self.target.can_cast_enemy_spell('Fireball'))
        self.caster.add_buff('Befuddlement', concentration=False)
        self.assertEqual(self.cast('Fire Bolt').status_code, 400)

    def names(self, participant):
        return {c.name for c in participant.conditions.all()}

    def test_sleep(self):
        from combat.monster_effects import repeat_saves
        self.assertEqual(self.cast('Sleep').data['damage'], 0)
        self.assertEqual(self.names(self.target), {'incapacitated'})
        repeat_saves(self.session, self.target)
        self.target.refresh_from_db()
        self.assertEqual(self.names(self.target), {'unconscious'})
        self.target.take_damage(1)
        self.assertEqual(self.names(self.target), set())

    def test_power_word_kill_above_100_hp(self):
        self.assertEqual(self.highest('Power Word Kill').data['target_results'][0]['damage'], 144)

    def test_longstrider(self):
        before = self.caster.speed
        self.assertEqual(self.cast('Longstrider', targets=[self.caster]).status_code, 200)
        self.assertEqual(self.caster.speed, before + 10)

    def test_a_chosen_damage_type(self):
        self.assertEqual(self.cast('Chromatic Orb', damage_type_name='cold').data['damage_type'], 'cold')
        self.assertEqual(self.cast('Chromatic Orb', damage_type_name='love').data['damage_type'], 'acid')

    def rolling(self, *d20s):
        """The d20 rolls of the coming spell attacks. Damage dice show their highest number."""
        self.d20 = mock.Mock(side_effect=[(roll, '') for roll in d20s])
        return mock.patch('combat.spell_attacks.roll_d20', self.d20)

    def set_level(self, level):
        Character.objects.filter(pk=self.hero.pk).update(level=level)

    def test_a_miss_does_nothing(self):
        CombatParticipant.objects.filter(pk=self.target.pk).update(armor_class=16)
        with self.rolling(10):  # 10 + 2 proficiency + 3 intelligence
            data = self.highest('Ray of Sickness').data
        self.assertEqual((data['hit'], data['damage'], self.target.current_hp), (False, 0, 1000))
        self.assertEqual(self.names(self.target), set())
        self.assertIn('misses', data['message'])
        self.assertIn('15 vs AC 16 - MISS', data['message'])
        action = CombatAction.objects.get(attack_name='Ray of Sickness')
        self.assertEqual((action.attack_roll, action.attack_total, action.hit), (10, 15, False))
        self.hero.stats.refresh_from_db()
        self.assertEqual(self.hero.stats.expended_spell_slots, {'1': 1})

        with self.rolling(11):
            data = self.highest('Ray of Sickness').data
        self.assertEqual((data['hit'], data['critical'], data['damage']), (True, False, 16))
        self.assertEqual(self.names(self.target), {'poisoned'})

    def test_natural_20_and_1(self):
        CombatParticipant.objects.filter(pk=self.target.pk).update(armor_class=40)
        with self.rolling(20):
            data = self.highest('Fire Bolt').data
        self.assertEqual((data['hit'], data['critical'], data['damage']), (True, True, 20))
        CombatParticipant.objects.filter(pk=self.target.pk).update(armor_class=2)
        with self.rolling(1):
            self.assertFalse(self.highest('Fire Bolt').data['hit'])

    def test_each_beam_and_ray_rolls(self):
        self.set_level(11)
        with self.rolling(15, 1, 20):
            data = self.highest('Eldritch Blast').data
        self.assertEqual(data['damage'], 10 + 20)
        self.assertEqual([a['hit'] for a in data['attack_rolls']], [True, False, True])
        with self.rolling(15, 15, 1, 15):  # two at the target, then two at the bystander
            data = self.highest('Scorching Ray', 3, [self.target, self.bystander]).data
        self.assertEqual([r['damage'] for r in data['target_results']], [24, 12])

    def test_acid_arrow_splashes_on_a_miss(self):
        with self.rolling(1):
            data = self.highest('Acid Arrow').data
        self.assertEqual((data['hit'], data['damage']), (False, 8))

    def test_ice_knife_bursts_even_when_it_misses(self):
        with self.rolling(1):
            data = self.highest('Ice Knife').data
        self.assertEqual({r['damage'] for r in data['target_results']}, {12})

    def test_hex_adds_damage_to_each_beam(self):
        self.set_level(5)
        self.cast('Hex')
        with self.rolling(15, 20), \
                mock.patch('combat.models.CombatParticipant.take_damage', autospec=True, return_value=(1, False)) as hurt:
            self.highest('Eldritch Blast')
        self.assertEqual(hurt.call_args.kwargs['damage_parts'], [(30, 'force'), (6, 'necrotic'), (12, 'necrotic')])
        with self.rolling(15, 15):
            self.assertEqual(self.highest('Eldritch Blast', targets=[self.bystander]).data['damage'], 20)

    def test_guiding_bolt_helps_the_next_attack_once(self):
        CombatParticipant.objects.filter(pk=self.caster.pk).update(position_x=0)
        with self.rolling(15, 15, 15):
            self.highest('Guiding Bolt')
            self.highest('Fire Bolt')
            self.highest('Fire Bolt')
        self.assertEqual([c.kwargs['advantage'] for c in self.d20.call_args_list], [False, True, False])

    def test_an_enemy_next_to_you_hinders_ranged_spells_only(self):
        with self.rolling(15, 15):
            self.highest('Fire Bolt')
            self.highest('Shocking Grasp')
        self.assertEqual([c.kwargs['disadvantage'] for c in self.d20.call_args_list], [True, False])

    def test_shield_and_sanctuary_stop_a_spell_attack(self):
        CombatParticipant.objects.filter(pk=self.target.pk).update(feature_uses={'can_cast_shield': True}, participant_type='character')
        with self.rolling(8):  # 13 against 10, and 15 with Shield
            self.assertFalse(self.highest('Fire Bolt').data['hit'])
        self.assertTrue(self.target.reaction_used)
        self.target.add_buff('sanctuary', concentration=False)
        with self.rolling(19, 2):  # the attack, then the caster's Wisdom save
            self.assertFalse(self.highest('Fire Bolt').data['hit'])

    def test_every_spell_can_be_cast(self):
        CharacterStats.objects.filter(character=self.hero).update(spell_slots={}, expended_spell_slots={})
        hit = CombatAction.objects.create(
            combat_session=self.session, actor=self.caster, target=self.target, action_type='attack', hit=True,
            round_number=self.session.current_round, turn_number=self.session.current_turn_index)
        Enemy.objects.create(name='Skeleton', hp=13, ac=13, challenge_rating='1/4')
        for spell in load_srd_spells():
            if spell['name'] in ('Revivify', 'Raise Dead', 'Resurrection', 'True Resurrection'):
                continue
            with self.subTest(spell['name']):
                # A long log and spell list make every cast slower
                CombatAction.objects.exclude(pk=hit.pk).delete()
                CharacterSpell.objects.all().delete()
                self.session.environmental_effects.all().delete()
                cache.clear()  # the API's rate limit
                self.session.participants.exclude(pk__in=[self.caster.pk, self.target.pk, self.bystander.pk]).delete()
                for participant in (self.caster, self.target):
                    participant.conditions.clear()
                    CombatParticipant.objects.filter(pk=participant.pk).update(
                        current_hp=900, feature_uses={}, is_active=True, is_concentrating=False)
                    ParticipantPosition.objects.filter(participant=participant).delete()
                CombatParticipant.objects.filter(pk=self.target.pk).update(position_x=15, position_y=10)
                mechanics = spell['mechanics']
                hostile = set(mechanics) & {'damage', 'after_hit', 'target_range'} or spell['range'] != 'Self'
                helps = mechanics.get('healing') or spell['name'] == 'Spare the Dying'
                on = self.caster if helps or not hostile else self.target
                # This one has to be aimed, at free tiles
                aim = {'area_x': 40, 'area_y': 15} if spell['name'] == 'Prismatic Wall' else {}
                if spell['name'] == 'Spare the Dying':
                    CombatParticipant.objects.filter(pk=self.target.pk).update(current_hp=0, participant_type='character')
                    on = self.target
                with mock.patch('combat.views.CombatSessionViewSet.get_serializer', return_value=mock.Mock(data={})), \
                        mock.patch('combat.spell_attacks.roll_d20', return_value=(19, '')):
                    response = self.cast(spell['name'], targets=[on], **aim)
                self.assertEqual(response.status_code, 200, response.data)
                dice = re.match(r'(\d+)d', mechanics.get('damage', ''))
                # These harm on later turns, or by themselves where they appear
                later = spell['name'] in ('Spiritual Weapon', 'Flame Blade', "Dragon's Breath") or (
                    spell['name'].lower() in NOTHING_WHEN_CAST)
                if dice and not later:
                    self.assertGreaterEqual(response.data['damage'], int(dice[1]) // 2)
                CombatParticipant.objects.filter(pk=self.target.pk).update(participant_type='enemy')
