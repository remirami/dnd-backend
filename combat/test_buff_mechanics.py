from django.test import TestCase
from django.contrib.auth.models import User
from rest_framework.test import force_authenticate

from core.testing import AuthenticatedRequestFactory

from bestiary.models import Condition, Enemy, EnemyStats
from characters.models import Character, CharacterClass, CharacterRace, CharacterStats, CharacterSpell
from combat.models import CombatParticipant, CombatSession
from combat.views.session_views import CombatSessionViewSet
from combat.spell_rules import (
    is_buff_spell,
    apply_buff_to_target,
    remove_caster_concentration_buffs,
    BUFF_SPELL_RULES,
)
from combat.condition_effects import (
    evaluate_attack_roll_conditions,
    is_condition_immune,
    calculate_effective_speed,
)
from combat.serializers import CombatParticipantSerializer


class BuffMechanicsCombatTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='buff_tester', password='password123')
        self.factory = AuthenticatedRequestFactory(self.user)
        self.session = CombatSession.objects.create(created_by=self.user, status='active', current_round=1, current_turn_index=0)

        # Cleric caster
        self.cleric_class = CharacterClass.objects.create(name='cleric', hit_dice='d8', primary_ability='WIS')
        self.race = CharacterRace.objects.create(name='human', size='M', speed=30)
        self.cleric_char = Character.objects.create(
            name='Father Joseph', user=self.user, level=3, character_class=self.cleric_class, race=self.race
        )
        CharacterStats.objects.create(
            character=self.cleric_char, hit_points=25, max_hit_points=25, armor_class=16, wisdom=16, constitution=14, dexterity=10,
            spell_slots={'1': 4, '2': 2}, expended_spell_slots={'1': 0, '2': 0}
        )
        from characters.models import CharacterSpell
        CharacterSpell.objects.create(
            character=self.cleric_char, name='Shield of Faith', level=1, is_prepared=True
        )
        CharacterSpell.objects.create(
            character=self.cleric_char, name='Bless', level=1, is_prepared=True
        )
        CharacterSpell.objects.create(
            character=self.cleric_char, name='Shield', level=1, is_prepared=True
        )
        CharacterSpell.objects.create(
            character=self.cleric_char, name='Guidance', level=0, is_prepared=True
        )
        self.cleric_p = CombatParticipant.objects.create(
            combat_session=self.session,
            participant_type='character',
            character=self.cleric_char,
            current_hp=25,
            max_hp=25,
            armor_class=16,
            initiative=15
        )

        # Fighter ally
        self.fighter_class = CharacterClass.objects.create(name='fighter', hit_dice='d10', primary_ability='STR')
        self.fighter_char = Character.objects.create(
            name='Arthur', user=self.user, level=3, character_class=self.fighter_class, race=self.race
        )
        CharacterStats.objects.create(
            character=self.fighter_char, hit_points=30, max_hit_points=30, armor_class=16, strength=16, dexterity=12
        )
        self.fighter_p = CombatParticipant.objects.create(
            combat_session=self.session,
            participant_type='character',
            character=self.fighter_char,
            current_hp=30,
            max_hp=30,
            armor_class=16,
            initiative=12
        )

        # Undead enemy: Skeleton
        self.skeleton = Enemy.objects.create(name='Skeleton', hp=13, ac=13, challenge_rating='1/4', creature_type='undead')
        EnemyStats.objects.create(
            enemy=self.skeleton, strength=10, dexterity=14, constitution=15, intelligence=6, wisdom=8, charisma=5,
            hit_points=13, armor_class=13
        )
        self.skeleton_p = CombatParticipant.objects.create(
            combat_session=self.session,
            participant_type='enemy',
            name='Skeleton',
            current_hp=13,
            max_hp=13,
            armor_class=13,
            initiative=8
        )

    def test_buff_spell_definitions(self):
        """Verify buff spells are correctly recognized and categorized."""
        self.assertTrue(is_buff_spell('Protection from Evil and Good'))
        self.assertTrue(is_buff_spell('Protect from Undead'))
        self.assertTrue(is_buff_spell('Shield of Faith'))
        self.assertTrue(is_buff_spell('Bless'))
        self.assertTrue(is_buff_spell('Mage Armor'))
        self.assertTrue(is_buff_spell('Haste'))
        self.assertFalse(is_buff_spell('Fireball'))

    def test_shield_of_faith_ac_bonus_and_serialization(self):
        """Shield of Faith should increase effective AC by 2 and serialize in conditions and active_buffs."""
        base_ac = self.fighter_p.calculate_effective_ac()
        self.assertEqual(base_ac, 16)

        # Apply Shield of Faith
        applied = apply_buff_to_target(self.cleric_p, self.fighter_p, 'Shield of Faith')
        self.assertIsNotNone(applied)
        self.assertTrue(self.fighter_p.has_buff('Shield of Faith'))

        # Check effective AC has increased by 2
        buffed_ac = self.fighter_p.calculate_effective_ac()
        self.assertEqual(buffed_ac, 18)

        # Check serialization
        data = CombatParticipantSerializer(self.fighter_p).data
        self.assertEqual(data['effective_ac'], 18)
        self.assertEqual(len(data['active_buffs']), 1)
        self.assertEqual(data['active_buffs'][0]['name'], 'Shield of Faith')
        # Condition list contains buff object for UI compatibility
        cond_names = [c['name'] for c in data['conditions'] if isinstance(c, dict)]
        self.assertIn('Shield of Faith', cond_names)

    def test_protection_from_evil_and_good_against_undead(self):
        """Attacking an ally buffed with Protection from Evil and Good should impart Disadvantage to Undead attackers."""
        # Baseline: normal attack conditions
        adv, disadv, reasons = evaluate_attack_roll_conditions(self.skeleton_p, self.fighter_p)
        self.assertFalse(disadv)

        # Apply Protection from Evil and Good
        apply_buff_to_target(self.cleric_p, self.fighter_p, 'Protection from Evil and Good')
        self.assertTrue(self.fighter_p.has_buff('Protection from Evil and Good'))
        self.assertTrue(self.fighter_p.has_buff('Protection from Undead'))

        # Undead attacker should now suffer Disadvantage!
        adv, disadv, reasons = evaluate_attack_roll_conditions(self.skeleton_p, self.fighter_p)
        self.assertTrue(disadv)
        self.assertTrue(any('Protection from Evil and Good' in r for r in reasons))

        # Target should also be immune to charmed and frightened
        self.assertTrue(is_condition_immune(self.fighter_p, 'charmed'))
        self.assertTrue(is_condition_immune(self.fighter_p, 'frightened'))

    def test_haste_speed_and_ac(self):
        """Haste should double walking speed and provide +2 AC."""
        apply_buff_to_target(self.cleric_p, self.fighter_p, 'Haste')
        self.assertTrue(self.fighter_p.has_buff('Haste'))
        self.assertEqual(self.fighter_p.calculate_effective_ac(), 18)
        self.assertEqual(calculate_effective_speed(self.fighter_p, 30), 60)

    def test_haste_extra_action_economy(self):
        """Haste grants an additional action each turn (+1 attack on their turn, Dash consumes 1 action)."""
        self.fighter_p.reset_turn()
        self.assertEqual(self.fighter_p.attacks_remaining, 1)

        # Apply Haste
        apply_buff_to_target(self.cleric_p, self.fighter_p, 'Haste')
        self.assertTrue(self.fighter_p.has_buff('Haste'))

        # Applying Haste adds +1 hasted attack
        self.fighter_p.refresh_from_db()
        self.assertEqual(self.fighter_p.attacks_remaining, 2)

        # Resetting turn with Haste buff active calculates 1 base + 1 haste = 2 attacks
        self.fighter_p.reset_turn()
        self.assertEqual(self.fighter_p.attacks_remaining, 2)

        # Dashing with Haste expends 1 action, leaving 1 weapon attack remaining
        view = CombatSessionViewSet.as_view({'post': 'dash'})
        request = self.factory.post(
            f'/combat/sessions/{self.session.id}/dash/',
            {'participant_id': self.fighter_p.id},
            format='json'
        )
        force_authenticate(request, user=self.user)
        response = view(request, pk=self.session.id)
        self.assertEqual(response.status_code, 200)

        self.fighter_p.refresh_from_db()
        self.assertEqual(self.fighter_p.attacks_remaining, 1)
        self.assertFalse(self.fighter_p.action_used)

    def test_concentration_break_removes_buffs(self):
        """When caster's concentration breaks, buffs cast by them on allies must be removed."""
        self.cleric_p.is_concentrating = True
        self.cleric_p.concentration_spell = 'Shield of Faith'
        self.cleric_p.save()

        apply_buff_to_target(self.cleric_p, self.fighter_p, 'Shield of Faith')
        self.assertTrue(self.fighter_p.has_buff('Shield of Faith'))
        self.assertEqual(self.fighter_p.calculate_effective_ac(), 18)

        # Caster loses concentration
        remove_caster_concentration_buffs(self.cleric_p)

        # Fighter's buff should now be gone and AC back to 16
        self.fighter_p.refresh_from_db()
        self.assertFalse(self.fighter_p.has_buff('Shield of Faith'))
        self.assertEqual(self.fighter_p.calculate_effective_ac(), 16)

    def test_cast_spell_api_applies_buff(self):
        """Casting a buff spell via the API endpoint should attach the buff and return formatted info."""
        view = CombatSessionViewSet.as_view({'post': 'cast_spell'})
        request = self.factory.post(
            f'/combat/sessions/{self.session.id}/cast_spell/',
            {
                'caster_id': self.cleric_p.id,
                'target_id': self.fighter_p.id,
                'spell_name': 'Shield of Faith',
                'spell_level': 1,
                'requires_concentration': True,
            },
            format='json'
        )
        force_authenticate(request, user=self.user)
        response = view(request, pk=self.session.id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data.get('buff_applied'), 'Shield of Faith')
        self.assertIn('Shield of Faith', response.data.get('message', ''))

        # Fighter now has active buff
        self.fighter_p.refresh_from_db()
        self.assertTrue(self.fighter_p.has_buff('Shield of Faith'))
        self.assertEqual(self.fighter_p.calculate_effective_ac(), 18)

    def test_shield_spell_ac_bonus(self):
        """Shield spell should grant +5 AC until the start of next turn."""
        base_ac = self.cleric_p.calculate_effective_ac()
        self.assertEqual(base_ac, 16)

        apply_buff_to_target(self.cleric_p, self.cleric_p, 'Shield')
        self.assertTrue(self.cleric_p.has_buff('Shield'))
        self.assertEqual(self.cleric_p.calculate_effective_ac(), 21)

    def test_mage_armor_unarmored_ac(self):
        """Mage Armor sets unarmored base AC to 13 + Dex mod."""
        # Unarmored wizard (Dex 14 -> mod +2)
        wizard_class = CharacterClass.objects.create(name='wizard', hit_dice='d6', primary_ability='INT')
        wizard_char = Character.objects.create(
            name='Gandalf', user=self.user, level=1, character_class=wizard_class, race=self.race
        )
        CharacterStats.objects.create(
            character=wizard_char, hit_points=8, max_hit_points=8, armor_class=12, dexterity=14, intelligence=16
        )
        wizard_p = CombatParticipant.objects.create(
            combat_session=self.session,
            participant_type='character',
            character=wizard_char,
            current_hp=8,
            max_hp=8,
            armor_class=12,
            initiative=10
        )
        self.assertEqual(wizard_p.calculate_effective_ac(), 12)

        # Cast Mage Armor: 13 + Dex(2) = 15 AC
        apply_buff_to_target(wizard_p, wizard_p, 'Mage Armor')
        self.assertTrue(wizard_p.has_buff('Mage Armor'))
        self.assertEqual(wizard_p.calculate_effective_ac(), 15)

    def test_blur_gives_attackers_disadvantage(self):
        """Blur should give attackers Disadvantage on attack rolls."""
        adv, disadv, reasons = evaluate_attack_roll_conditions(self.skeleton_p, self.cleric_p)
        self.assertFalse(disadv)

        apply_buff_to_target(self.cleric_p, self.cleric_p, 'Blur')
        self.assertTrue(self.cleric_p.has_buff('Blur'))

        adv, disadv, reasons = evaluate_attack_roll_conditions(self.skeleton_p, self.cleric_p)
        self.assertTrue(disadv)
        self.assertTrue(any('Blur' in r for r in reasons))

    def test_bless_spell_cast_and_attack_modifier(self):
        """Bless applied via cast_spell API should grant +1d4 to attack rolls."""
        cast_view = CombatSessionViewSet.as_view({'post': 'cast_spell'})
        cast_req = self.factory.post(
            f'/combat/sessions/{self.session.id}/cast_spell/',
            {
                'caster_id': self.cleric_p.id,
                'target_id': self.fighter_p.id,
                'spell_name': 'Bless',
                'spell_level': 1,
                'requires_concentration': True,
            },
            format='json'
        )
        force_authenticate(cast_req, user=self.user)
        cast_resp = cast_view(cast_req, pk=self.session.id)

        self.assertEqual(cast_resp.status_code, 200)
        self.assertEqual(cast_resp.data.get('buff_applied'), 'Bless')

        self.fighter_p.refresh_from_db()
        self.assertTrue(self.fighter_p.has_buff('bless'))

        # Advance turn to fighter
        self.session.current_turn_index = 1
        self.session.save()
        self.fighter_p.attacks_remaining = 1
        self.fighter_p.action_used = False
        self.fighter_p.save()

        # Now have fighter attack skeleton
        attack_view = CombatSessionViewSet.as_view({'post': 'attack'})
        atk_req = self.factory.post(
            f'/combat/sessions/{self.session.id}/attack/',
            {
                'attacker_id': self.fighter_p.id,
                'target_id': self.skeleton_p.id,
                'attack_name': 'Longsword',
            },
            format='json'
        )
        force_authenticate(atk_req, user=self.user)
        atk_resp = attack_view(atk_req, pk=self.session.id)

        self.assertEqual(atk_resp.status_code, 200)
        adv_reasons = atk_resp.data.get('advantage_reasons', [])
        # Should record "Bless (+X)" in the roll's modifier reasons
        self.assertTrue(any('Bless' in r for r in adv_reasons), f"Bless not found in advantage_reasons: {adv_reasons}")

        # Verify saving throw also receives Bless bonus (+1d4)
        save_view = CombatSessionViewSet.as_view({'post': 'saving_throw'})
        save_req = self.factory.post(
            f'/combat/sessions/{self.session.id}/saving_throw/',
            {
                'participant_id': self.fighter_p.id,
                'save_type': 'DEX',
                'save_dc': 15,
            },
            format='json'
        )
        force_authenticate(save_req, user=self.user)
        save_resp = save_view(save_req, pk=self.session.id)
        self.assertEqual(save_resp.status_code, 200)
        roll = save_resp.data.get('roll')
        mod = self.fighter_p.get_ability_modifier('DEX')
        save_total = save_resp.data.get('save_total')
        bless_bonus = save_total - (roll + mod)
        self.assertGreaterEqual(bless_bonus, 1)
        self.assertLessEqual(bless_bonus, 4)

    def test_shield_spell_via_api(self):
        """Shield spell cast via API should grant +5 AC to caster."""
        cast_view = CombatSessionViewSet.as_view({'post': 'cast_spell'})
        cast_req = self.factory.post(
            f'/combat/sessions/{self.session.id}/cast_spell/',
            {
                'caster_id': self.cleric_p.id,
                'target_id': self.cleric_p.id,
                'spell_name': 'Shield',
                'spell_level': 1,
                'requires_concentration': False,
            },
            format='json'
        )
        force_authenticate(cast_req, user=self.user)
        cast_resp = cast_view(cast_req, pk=self.session.id)

        self.assertEqual(cast_resp.status_code, 200)
        self.cleric_p.refresh_from_db()
        self.assertTrue(self.cleric_p.has_buff('shield'))
        self.assertEqual(self.cleric_p.calculate_effective_ac(), 21)

    def test_mage_armor_via_api(self):
        """Mage Armor cast via API should set base unarmored AC to 13 + DEX mod."""
        wizard_class = CharacterClass.objects.create(name='wizard', hit_dice='d6', primary_ability='INT')
        wizard_char = Character.objects.create(
            name='Raistlin', user=self.user, level=1, character_class=wizard_class, race=self.race
        )
        CharacterStats.objects.create(
            character=wizard_char, hit_points=10, max_hit_points=10, armor_class=12, dexterity=14, intelligence=16,
            spell_slots={'1': 2}, expended_spell_slots={'1': 0}
        )
        CharacterSpell.objects.create(
            character=wizard_char, name='Mage Armor', level=1, is_prepared=True
        )
        wizard_session = CombatSession.objects.create(created_by=self.user, status='active', current_round=1, current_turn_index=0)
        wizard_p = CombatParticipant.objects.create(
            combat_session=wizard_session,
            participant_type='character',
            character=wizard_char,
            current_hp=10,
            max_hp=10,
            armor_class=12,
            initiative=11
        )
        self.assertEqual(wizard_p.calculate_effective_ac(), 12)

        cast_view = CombatSessionViewSet.as_view({'post': 'cast_spell'})
        cast_req = self.factory.post(
            f'/combat/sessions/{wizard_session.id}/cast_spell/',
            {
                'caster_id': wizard_p.id,
                'target_id': wizard_p.id,
                'spell_name': 'Mage Armor',
                'spell_level': 1,
                'requires_concentration': False,
            },
            format='json'
        )
        force_authenticate(cast_req, user=self.user)
        cast_resp = cast_view(cast_req, pk=wizard_session.id)

        self.assertEqual(cast_resp.status_code, 200)
        wizard_p.refresh_from_db()
        self.assertTrue(wizard_p.has_buff('mage armor'))
        # 13 base + 2 dex = 15 AC
        self.assertEqual(wizard_p.calculate_effective_ac(), 15)

    def test_touch_spell_range_enforcement_guidance(self):
        """Guidance is a Touch spell (5 ft): should be rejected if target is >5 ft, succeed within 5 ft or on self."""
        # Setup positions on tactical grid
        self.cleric_p.position_x = 0
        self.cleric_p.position_y = 0
        self.cleric_p.save(update_fields=['position_x', 'position_y'])

        self.fighter_p.position_x = 0
        self.fighter_p.position_y = 20  # 20 ft away!
        self.fighter_p.save(update_fields=['position_x', 'position_y'])

        cast_view = CombatSessionViewSet.as_view({'post': 'cast_spell'})

        # 1. Cast at Arthur 20 ft away -> should be rejected!
        cast_req_far = self.factory.post(
            f'/combat/sessions/{self.session.id}/cast_spell/',
            {
                'caster_id': self.cleric_p.id,
                'target_id': self.fighter_p.id,
                'spell_name': 'Guidance',
                'spell_level': 0,
                'requires_concentration': True,
            },
            format='json'
        )
        force_authenticate(cast_req_far, user=self.user)
        resp_far = cast_view(cast_req_far, pk=self.session.id)
        self.assertEqual(resp_far.status_code, 400)
        self.assertIn('Touch spell', resp_far.data['error'])

        # 2. Move Cleric adjacent to Arthur (0, 15) -> 5 ft distance
        self.cleric_p.position_y = 15
        self.cleric_p.save(update_fields=['position_y'])

        cast_req_reach = self.factory.post(
            f'/combat/sessions/{self.session.id}/cast_spell/',
            {
                'caster_id': self.cleric_p.id,
                'target_id': self.fighter_p.id,
                'spell_name': 'Guidance',
                'spell_level': 0,
                'requires_concentration': True,
            },
            format='json'
        )
        force_authenticate(cast_req_reach, user=self.user)
        resp_reach = cast_view(cast_req_reach, pk=self.session.id)
        self.assertEqual(resp_reach.status_code, 200)

        self.fighter_p.refresh_from_db()
        self.assertTrue(self.fighter_p.has_buff('guidance'))
        data = CombatParticipantSerializer(self.fighter_p).data
        buff_names = [b['name'] for b in data['active_buffs']]
        self.assertIn('Guidance', buff_names)

        # 3. Cast Guidance on self -> reset action economy and verify Touch self-cast succeeds immediately (0 ft)
        self.cleric_p.action_used = False
        self.cleric_p.attacks_remaining = 1
        self.cleric_p.save(update_fields=['action_used', 'attacks_remaining'])

        cast_req_self = self.factory.post(
            f'/combat/sessions/{self.session.id}/cast_spell/',
            {
                'caster_id': self.cleric_p.id,
                'target_id': self.cleric_p.id,
                'spell_name': 'Guidance',
                'spell_level': 0,
                'requires_concentration': True,
            },
            format='json'
        )
        force_authenticate(cast_req_self, user=self.user)
        resp_self = cast_view(cast_req_self, pk=self.session.id)
        self.assertEqual(resp_self.status_code, 200)
        self.cleric_p.refresh_from_db()
        self.assertTrue(self.cleric_p.has_buff('guidance'))


