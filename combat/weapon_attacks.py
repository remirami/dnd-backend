"""
Attacks with weapons, fists and monster actions.

WeaponAttack plays out one attack of the `attack` endpoint. Each step is a method, and what later
steps need is kept on the attack itself. Attack spells are in spell_attacks.py.
"""
import random
import re

from rest_framework import status
from rest_framework.response import Response

from combat import lasting_spells, magic_gear, supplies
from combat import srd_class_features as class_features
from combat import srd_class_triggers as class_triggers
from combat.potions import is_gaseous
from combat.battlefield import get_attack_cover
from combat.combat_ai import _roll_damage_parts, _split_half
from combat.condition_effects import (
    evaluate_attack_roll_conditions,
    is_auto_critical,
    is_auto_fail_save,
    is_condition_immune,
)
from combat.environmental_effects import (
    calculate_cover_ac_bonus,
    get_lighting_attack_modifier,
    get_weather_ranged_modifier,
)
from combat.feats_and_invocations import apply_power_attack_modifiers, trigger_gwm_bonus_attack
from combat.models import CombatAction, CombatParticipant, EnvironmentalEffect, ParticipantPosition
from combat.monster_effects import inflict_conditions
from combat.serializers import AttackRequestSerializer, CombatActionSerializer, CombatSessionSerializer
from combat.spell_attacks import sanctuary_stops, shield_deflects
from combat.spell_walls import barrier_between
from combat.srd_class_features import is_quarry
from combat.subclasses import (
    resolve_colossus_slayer,
    resolve_cutting_words,
    resolve_open_hand_technique,
    trigger_dark_ones_blessing,
)
from combat.utils import calculate_attack_roll, calculate_damage, check_hit, roll_d20
from combat.weapon_mastery import apply_mastery_on_hit, apply_mastery_on_miss
from items.models import DamageType as DamageTypeModel
from items.models import Weapon


class WeaponAttack:
    """One attack, from checking the request to the answer for the website"""

    def __init__(self, view, request, session):
        self.view = view
        self.request = request
        self.session = session

    def resolve(self):
        """Play out the attack. A step that returns a response ends it there."""
        for step in (
            self._check_combatants,
            self._check_turn,
            self._choose_attack,
            self._read_requested_features,
            self._decide_melee_or_ranged,
            self._check_reach,
            self._check_cover,
            self._weigh_conditions,
            self._weigh_allies,
            self._weigh_overrides,
            self._weigh_surroundings,
            self._roll,
            self._add_bonuses,
            self._apply_power_attack,
            self._decide_hit,
            self._apply_reactions,
            self._choose_damage_type,
        ):
            response = step()
            if response is not None:
                return response

        if self.hit:
            self._hit()
        else:
            self._miss()
        self._record()
        lasting_spells.reveal(self.attacker)
        return self._response()

    def _choose_attack(self):
        """The weapon or monster attack to use. Actions with a saving throw are played out right here."""
        self._set_defaults()
        if self.attacker.character:
            self._choose_hero_weapon()
        elif self.resolved_enemy:
            self._match_monster_action()
            if self.matched_action and self.matched_action.attack_type == 'saving_throw':
                return self._resolve_save_action()
            self._choose_monster_attack()
        return None

    def _hit(self):
        """Damage and everything else that comes with a hit"""
        if self.matched_action and self.matched_action.damage_rolls.exists():
            self._roll_monster_damage()
        else:
            self._roll_weapon_damage()
        self._add_smite()
        self._add_sneak_attack()
        self._add_spell_damage()
        self._add_feature_damage()
        self._deal_damage()
        self._apply_feature_effects()
        self._apply_monster_conditions()
        self._apply_weapon_effects()

    @staticmethod
    def _refuse(message, code=status.HTTP_400_BAD_REQUEST):
        return Response({"error": message}, status=code)

    def _check_combatants(self):
        """Find attacker and target, and see whether this attack is possible at all"""
        if self.session.status != 'active':
            return self._refuse("Combat is not active")

        serializer = AttackRequestSerializer(data=self.request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        self.data = serializer.validated_data
        attacker_id = self.data['attacker_id']
        target_id = self.data.get('target_id')
        target_ids = self.data.get('target_ids', [])
        if not target_id and target_ids:
            target_id = target_ids[0]

        try:
            self.attacker = self.session.participants.get(pk=attacker_id)
            self.target = self.session.participants.get(pk=target_id) if target_id else None
        except CombatParticipant.DoesNotExist:
            return self._refuse("Attacker or target not found in combat", status.HTTP_404_NOT_FOUND)
        if not self.target:
            return self._refuse("Target not found in combat")

        if self.target.is_dead():
            return self._refuse(f"{self.target.get_name()} is dead and cannot be attacked.")
        gone = lasting_spells.away(self.target)
        if gone:
            return self._refuse(f"{self.target.get_name()} {gone} and can't be reached.")
        if self.target.pk in lasting_spells.charmers_of(self.attacker):
            return self._refuse(f"{self.attacker.get_name()} is charmed by {self.target.get_name()} and can't attack them.")

        if not self.attacker.is_active:
            return self._refuse("Attacker is not active")
        if is_gaseous(self.attacker):
            return self._refuse(f"{self.attacker.get_name()} is a cloud of mist and can't attack.")

        if self.attacker.is_incapacitated():
            return self._refuse(f"{self.attacker.get_name()} is {self.attacker.get_incapacitating_condition()} and cannot take actions.")

    def _check_turn(self):
        """Read the options, and check that the attacker has an attack left this turn"""
        # Get attack details
        self.is_dm_override = self.data.get('dm_override', False) or self.request.data.get('dm_override', False)

        # Check if it's attacker's turn
        current = self.session.get_current_participant()
        if not self.is_dm_override and current != self.attacker:
            return self._refuse(f"It is not {self.attacker.get_name()}'s turn")

        # Check if attacker has attacks remaining this turn
        if not self.is_dm_override and self.attacker.attacks_remaining <= 0:
            return self._refuse(f"{self.attacker.get_name()} has no attacks remaining this turn")

        self.attack_name = self.data.get('attack_name', None)
        self.has_inspiration = self.data.get('inspiration', False)
        self.other_modifiers = self.data.get('other_modifiers', 0)
        self.weapon_slot = self.data.get('weapon_slot', 'main_hand')

        # In 5e rules, advantage/disadvantage are governed by conditions, features, and environment.
        # Manual client overrides are only honored in test mode with dm_override or via inspiration.
        # Restrict dm_override in gauntlet runs to staff/superusers
        has_gauntlet = hasattr(self.session, 'gauntlet_runs') and self.session.gauntlet_runs.exists()
        if self.is_dm_override and has_gauntlet and not (self.request.user and (self.request.user.is_staff or self.request.user.is_superuser)):
            self.is_dm_override = False

        self.advantage = bool(self.data.get('advantage', False)) if self.is_dm_override else False
        self.disadvantage = bool(self.data.get('disadvantage', False)) if self.is_dm_override else False

    def _set_defaults(self):
        """An unarmed strike, until a weapon or a monster attack takes its place"""
        # Get equipped weapon for characters
        self.equipped_weapon = None
        self.damage_string = "1d4"  # Default unarmed
        self.use_ability = 'STR'  # Default to STR

        # Sane defaults in case modifiers are not set
        self.ability_mod = self.attacker.get_ability_modifier('STR')
        self.damage_ability_mod = self.ability_mod
        self.proficiency_bonus = 2
        self.proficiency = True

        # Resolve enemy model (either from encounter or by name for practice mode)
        self.resolved_enemy = self.attacker.resolve_enemy()

        self.matched_action = None
        self.claws = None

    def _choose_hero_weapon(self):
        """The named weapon, or else the one in hand, or fists"""
        # 1. Check if explicitly an Unarmed Strike / Martial Arts Strike
        is_unarmed_attack = bool(self.attack_name and any(u in self.attack_name.lower() for u in ['unarmed', 'martial arts']))
        if is_unarmed_attack:
            self.equipped_weapon = None
        elif self.attack_name:
            matched_ci = self.attacker.character.character_items.filter(
                item__name__iexact=self.attack_name,
                item__weapon__isnull=False
            ).select_related('item__weapon').first()
            if not matched_ci:
                matched_ci = self.attacker.character.character_items.filter(
                    item__name__icontains=self.attack_name,
                    item__weapon__isnull=False
                ).select_related('item__weapon').first()
            if matched_ci:
                self.equipped_weapon = matched_ci.item.weapon
            else:
                self.equipped_weapon = Weapon.objects.filter(name__iexact=self.attack_name).first()
                if not self.equipped_weapon:
                    self.equipped_weapon = Weapon.objects.filter(
                        name__icontains=self.attack_name, is_magical=False).first()

        # 2. Fall back to equipped weapon in slot if not an explicit unarmed attack
        if not is_unarmed_attack:
            if not self.equipped_weapon:
                self.equipped_weapon = self.attacker.get_equipped_weapon(self.weapon_slot)
            if not self.equipped_weapon and self.weapon_slot == 'main_hand':
                self.equipped_weapon = self.attacker.get_equipped_weapon('two_handed') or self.attacker.get_equipped_weapon('off_hand')

        if self.equipped_weapon:
            self.attack_name = self.attack_name or self.equipped_weapon.name
            self.damage_string = self.equipped_weapon.damage_dice

            # Check weapon type: ranged weapons use DEX, finesse can use DEX or STR, thrown melee weapons use STR
            self.is_weapon_ranged = (
                getattr(self.equipped_weapon, 'weapon_type', None) in ['simple_ranged', 'martial_ranged'] or
                'ranged' in str(getattr(self.equipped_weapon, 'weapon_type', '')).lower() or
                ((getattr(self.equipped_weapon, 'range_normal', 0) or 0) > 5 and not getattr(self.equipped_weapon, 'thrown', False))
            )
            str_mod = self.attacker.get_ability_modifier('STR')
            dex_mod = self.attacker.get_ability_modifier('DEX')
            if getattr(self.equipped_weapon, 'finesse', False):
                self.use_ability = 'DEX' if dex_mod > str_mod else 'STR'
            elif self.attacker.is_monk():
                # Monks can use DEX for monk weapons if DEX > STR
                self.use_ability = 'DEX' if dex_mod > str_mod else 'STR'
            elif self.is_weapon_ranged:
                self.use_ability = 'DEX'
            else:
                self.use_ability = 'STR'
        else:
            self.attack_name = self.attack_name or 'Unarmed Strike'
            if self.attacker.is_monk():
                self.damage_string = self.attacker.get_martial_arts_die()
                str_mod = self.attacker.get_ability_modifier('STR')
                dex_mod = self.attacker.get_ability_modifier('DEX')
                self.use_ability = 'DEX' if dex_mod > str_mod else 'STR'
            else:
                self.damage_string = "1"
                self.use_ability = 'STR'
            self.claws = magic_gear.claws(self.attacker, self.damage_string)
            self.damage_string = self.claws or self.damage_string

        self.ability_mod = self.attacker.get_ability_modifier(self.use_ability)
        self.damage_ability_mod = self.ability_mod
        self.proficiency_bonus = self.attacker.character.proficiency_bonus or 2
        self.proficiency = True

    def _match_monster_action(self):
        """The action in the stat block with the name of the attack"""
        # Check for EnemyAction
        if self.attack_name:
            self.matched_action = self.resolved_enemy.actions.filter(name__iexact=self.attack_name).first()
            if not self.matched_action:
                self.matched_action = self.resolved_enemy.actions.filter(name__icontains=self.attack_name.split()[0]).first()

    def _resolve_save_action(self):
        """A monster's action that calls for saving throws, such as a breath weapon"""
        if self.matched_action.has_recharge:
            if self.attacker.recharge_state is None:
                self.attacker.init_recharge_state()
            is_ready = self.attacker.recharge_state.get(self.matched_action.name, True)
            if not is_ready:
                return self._refuse(f"{self.matched_action.name} is still recharging and cannot be used.")

        save_ability = self.matched_action.saving_throw_ability or 'DEX'
        save_dc = self.matched_action.saving_throw_dc or 15

        # Support multi-target AoE if target_ids provided
        raw_target_ids = self.data.get('target_ids') or ([self.target.id] if self.target else [])
        aoe_targets = list(self.session.participants.filter(id__in=raw_target_ids, is_active=True))
        if not aoe_targets and self.target:
            aoe_targets = [self.target]

        # Roll damage once for the saving throw action
        self.damage_amount = 0
        dmg_rolls = list(self.matched_action.damage_rolls.all())
        first_dr = dmg_rolls[0] if dmg_rolls else None
        dmg_type = first_dr.damage_type.name.lower() if (first_dr and first_dr.damage_type) else None
        damage_parts = _roll_damage_parts(dmg_rolls)
        if dmg_rolls:
            self.damage_amount = sum(amount for amount, _ in damage_parts)
        else:
            self.damage_amount, _ = calculate_damage(self.damage_string, 0, False)

        summary_messages = []
        last_saved = True
        last_damage = 0
        last_target_hp = self.target.current_hp if self.target else 0
        last_cond = None
        last_s_roll = 10
        last_s_total = 10

        for cur_target in aoe_targets:
            save_mod = cur_target.get_save_modifier(save_ability) + cur_target.get_aura_of_protection_bonus()
            if is_auto_fail_save(cur_target, save_ability):
                saved = False
                s_roll = 1
                s_total = s_roll + save_mod
                s_breakdown = f"Auto-fail ({cur_target.get_incapacitating_condition()})"
            else:
                s_roll, s_breakdown = roll_d20(advantage=magic_gear.helps_save(
                    cur_target, breath=magic_gear.is_dragon_breath(self.attacker, self.matched_action.name)))
                s_total = s_roll + save_mod
                saved = (s_total >= save_dc)

            lr_note = ""
            if not saved and hasattr(cur_target, 'check_legendary_resistance'):
                used_lr, saved, lr_msg = cur_target.check_legendary_resistance(save_ability, save_dc, s_total)
                if used_lr:
                    lr_note = " 🛡️ [Legendary Resistance Used!]"

            share = class_features.damage_share(
                cur_target, save_ability, saved, self.matched_action.half_damage_on_save)
            target_damage = int(self.damage_amount * share)
            self.hp_left, self.concentration_broken = cur_target.take_damage(
                target_damage, damage_type=dmg_type, is_critical=False,
                damage_parts=(_split_half(damage_parts) if share < 1 else damage_parts) if target_damage else None)
            fort_note = ""
            if getattr(cur_target, 'last_undead_fortitude_triggered', False):
                f_info = getattr(cur_target, 'undead_fortitude_details', {}) or {}
                fort_note = f" 🧟 [Undead Fortitude: Remained at 1 HP (DC {f_info.get('dc', 0)})!]"

            cond_applied = None
            if not saved and self.matched_action.conditions_inflicted.exists():
                inflicted = inflict_conditions(self.session, self.attacker, cur_target, self.matched_action)
                cond_applied = ', '.join(inflicted) or None
                if 'prone' in [name.lower() for name in inflicted] and getattr(cur_target, 'is_flying', False):
                    fall_dmg, fall_msg = cur_target.handle_flying_fall(self.session)
                    if fall_msg:
                        summary_messages.append(fall_msg)

            if not saved:
                last_saved = False
            last_damage = target_damage
            last_target_hp = cur_target.current_hp
            last_cond = cond_applied
            last_s_roll = s_roll
            last_s_total = s_total

            save_desc = f"{cur_target.get_name()} rolled {s_breakdown} + {save_mod} = {s_total} vs DC {save_dc} {save_ability} save ({'SUCCESS' if saved else 'FAILED'}). Took {target_damage} {dmg_type or 'damage'}.{lr_note}{fort_note}"
            if cond_applied:
                save_desc += f" Inflicted {cond_applied}!"
            summary_messages.append(save_desc)

            CombatAction.objects.create(
                combat_session=self.session,
                actor=self.attacker,
                target=cur_target,
                action_type='attack',
                attack_name=self.matched_action.name,
                attack_roll=s_roll,
                attack_modifier=save_mod,
                attack_total=s_total,
                hit=not saved,
                damage_amount=target_damage,
                damage_type=first_dr.damage_type if first_dr else None,
                round_number=self.session.current_round,
                turn_number=self.session.current_turn_index,
                description=save_desc,
            )

        if self.matched_action.has_recharge:
            if self.attacker.recharge_state is None:
                self.attacker.recharge_state = {}
            self.attacker.recharge_state[self.matched_action.name] = False

        self.attacker.attacks_remaining = 0
        self.attacker.action_used = True
        update_fields = ['attacks_remaining', 'action_used']
        if self.matched_action.has_recharge:
            update_fields.append('recharge_state')
        self.attacker.save(update_fields=update_fields)

        overall_msg = f"{self.attacker.get_name()} uses {self.matched_action.name}! " + " ".join(summary_messages)

        return Response({
            "message": overall_msg,
            "saving_throw": {
                "ability": save_ability,
                "dc": save_dc,
                "roll": last_s_roll,
                "total": last_s_total,
                "saved": last_saved,
            },
            "hit": not last_saved,
            "damage": last_damage,
            "target_hp": last_target_hp,
            "attacks_remaining": 0,
            "condition_applied": last_cond,
            "breakdown": {"save": " ".join(summary_messages)},
        })

    def _choose_monster_attack(self):
        """Attack bonus and damage from the stat block"""
        if self.matched_action:
            self.attack_name = self.matched_action.name
            if self.matched_action.attack_bonus is not None:
                self.ability_mod = self.matched_action.attack_bonus
                self.proficiency_bonus = 0
                self.proficiency = False
            else:
                self.ability_mod = self.attacker.get_ability_modifier('STR')
                self.proficiency_bonus = 2
                self.proficiency = True
            self.damage_ability_mod = 0
        else:
            valid_attacks = self.resolved_enemy.attacks.exclude(name__icontains='multiattack')
            if valid_attacks.exists():
                enemy_atk = valid_attacks.filter(name__iexact=self.attack_name).first() if self.attack_name else valid_attacks.first()
                if not enemy_atk:
                    enemy_atk = valid_attacks.first()
                self.attack_name = enemy_atk.name
                self.damage_string = enemy_atk.damage
                self.ability_mod = enemy_atk.bonus
                self.proficiency_bonus = 0
                self.proficiency = False
                has_mod = bool(re.search(r'[+-]\s*\d+', self.damage_string))
                self.damage_ability_mod = 0 if has_mod else self.attacker.get_ability_modifier('STR')
            else:
                self.attack_name = self.attack_name or "Slam"
                self.ability_mod = self.attacker.get_ability_modifier('STR')
                self.proficiency_bonus = 2
                self.proficiency = True
                self.damage_ability_mod = self.ability_mod
                self.damage_string = "1d6"

    def _read_requested_features(self):
        """Class features that the player wants to use with this attack"""
        self.adv_reasons = []
        self.disadv_reasons = []
        self.extra_info = []

        self.feature_notes = []  # for the combat log
        try:
            self.cunning_strikes = class_features.requested_cunning_strikes(self.attacker, self.request.data)
            self.brutal_strikes = class_features.requested_brutal_strikes(self.attacker, self.request.data, self.use_ability)
        except class_features.FeatureError as error:
            return self._refuse(str(error))

        # Ranger Favored Enemy detection
        self.is_favored = False
        self.favored_enemy_type = None
        if hasattr(self.attacker, 'is_favored_enemy') and self.attacker.is_favored_enemy(self.target):
            self.is_favored = True
            self.favored_enemy_type = self.target.get_creature_type() if hasattr(self.target, 'get_creature_type') else 'humanoid'
        self.foe_slayer_used_on_attack = False

    def _decide_melee_or_ranged(self):
        """Whether this is a melee or a ranged attack"""
        # Determine melee vs ranged
        self.is_melee = True
        is_ranged_param = self.data.get('is_ranged')
        self.is_weapon_ranged = self.equipped_weapon and (
            getattr(self.equipped_weapon, 'weapon_type', None) in ['simple_ranged', 'martial_ranged'] or
            'ranged' in str(getattr(self.equipped_weapon, 'weapon_type', '')).lower() or
            ((getattr(self.equipped_weapon, 'range_normal', 0) or 0) > 5 and not getattr(self.equipped_weapon, 'thrown', False))
        )
        self.is_weapon_thrown = self.equipped_weapon and getattr(self.equipped_weapon, 'thrown', False)

        self.has_coords = (self.attacker.position_x != 0 or self.attacker.position_y != 0 or self.target.position_x != 0 or self.target.position_y != 0)
        self.dist = self.attacker.get_distance_to(self.target) if self.has_coords else 5
        self.reach = self.attacker.get_reach() if hasattr(self.attacker, 'get_reach') else 5

        if is_ranged_param is True:
            self.is_melee = False
        elif is_ranged_param is False:
            self.is_melee = True
        elif self.is_weapon_ranged:
            self.is_melee = False
        elif self.is_weapon_thrown and self.has_coords and self.dist > self.reach:
            # Target is beyond melee reach, but weapon is thrown -> make a ranged thrown attack!
            self.is_melee = False
        elif self.matched_action and getattr(self.matched_action, 'attack_type', '') == 'ranged_weapon':
            self.is_melee = False
        elif self.attack_name:
            lower_name = self.attack_name.lower()
            if any(term in lower_name for term in ['bow', 'crossbow', 'dart', 'sling', 'blowgun', 'ranged', 'ray', 'blast']):
                self.is_melee = False

    def _check_reach(self):
        """Refuse targets out of reach or range, with disadvantage at long range"""
        # Check grid reach for melee vs ranged
        if self.has_coords:
            if self.is_melee:
                if self.dist > self.reach:
                    return self._refuse(f"{self.target.get_name()} is out of melee reach ({self.dist} ft away, maximum reach is {self.reach} ft). Move closer first!")
            else:
                # 5e Ranged attack distance validation
                normal_range = (self.equipped_weapon and getattr(self.equipped_weapon, 'range_normal', 0)) or 0
                long_range = (self.equipped_weapon and getattr(self.equipped_weapon, 'range_long', 0)) or 0

                # 5e Fallback defaults for standard weapons if not populated in DB
                if normal_range <= 5:
                    lower_name = (self.attack_name or '').lower()
                    if 'javelin' in lower_name:
                        normal_range, long_range = 30, 120
                    elif 'shortbow' in lower_name:
                        normal_range, long_range = 80, 320
                    elif 'longbow' in lower_name:
                        normal_range, long_range = 150, 600
                    elif any(t in lower_name for t in ['dart', 'dagger', 'spear', 'handaxe', 'trident', 'hammer']):
                        normal_range, long_range = 20, 60
                    elif 'crossbow' in lower_name and 'heavy' in lower_name:
                        normal_range, long_range = 100, 400
                    elif 'crossbow' in lower_name:
                        normal_range, long_range = 80, 320
                    elif 'sling' in lower_name:
                        normal_range, long_range = 30, 120
                    elif not self.is_melee:
                        normal_range, long_range = 60, 180

                if long_range <= 0:
                    long_range = max(normal_range, normal_range * 3)

                if self.dist > long_range:
                    return self._refuse(f"{self.target.get_name()} is beyond weapon range ({self.dist} ft away, maximum range is {long_range} ft).")
                if self.dist > normal_range:
                    if self._ignores_range_and_cover():
                        pass
                    else:
                        self.disadvantage = True
                        if f"Long Range ({self.dist} ft > {normal_range} ft)" not in self.disadv_reasons:
                            self.disadv_reasons.append(f"Long Range ({self.dist} ft > {normal_range} ft)")

    def _ignores_range_and_cover(self):
        """Sharpshooter, and an Oathbow against its sworn enemy: no trouble with long range or partial cover"""
        return self.attacker.has_sharpshooter() or magic_gear.is_sworn_enemy(
            self.attacker, self.target, self.equipped_weapon)

    def _check_cover(self):
        """Work out cover, and refuse targets behind total cover"""
        # Check cover before rolling
        self.cover_bonus = 0
        target_has_full_cover = False
        target_position = None
        self.target_cover_type = None
        self.target_cover_source = None

        # 1. Directional & line-of-sight cover calculation (5e rules)
        # - Melee attacks within reach suffer NO cover from terrain props
        # - Ranged attacks suffer Total Cover (cannot be targeted) if solid obstacles block line of sight
        # - Ranged attacks suffer Half Cover (+2 AC) if low obstacles (barricades, crates) intervene
        if self.has_coords:
            t_tiles = self.target.get_size_dimensions()['tiles'] if hasattr(self.target, 'get_size_dimensions') else 1
            attack_cover = get_attack_cover(
                self.session.id or 0,
                self.attacker.position_x,
                self.attacker.position_y,
                self.target.position_x,
                self.target.position_y,
                is_melee=self.is_melee,
                target_size_tiles=t_tiles,
            )
            wall = barrier_between(self.attacker, self.target, self.is_melee)
            if wall:
                attack_cover = {'has_total_cover': True, 'source': wall}
            if attack_cover.get('has_total_cover'):
                target_has_full_cover = True
                self.target_cover_source = attack_cover.get('source')
            else:
                self.cover_bonus = attack_cover.get('cover_bonus', 0)
                self.target_cover_type = attack_cover.get('cover_type')
                self.target_cover_source = attack_cover.get('source')

        # 2. Also check ParticipantPosition.current_cover if set by EnvironmentalEffect (e.g. trench on tile)
        if not target_has_full_cover:
            try:
                target_position = self.target.position
                if target_position.current_cover:
                    env_cover = target_position.current_cover
                    env_bonus = calculate_cover_ac_bonus(env_cover)
                    if env_bonus > self.cover_bonus:
                        self.cover_bonus = env_bonus
                        self.target_cover_type = env_cover
                        self.target_cover_source = "Environmental Cover"
            except ParticipantPosition.DoesNotExist:
                pass

        # 5e Sharpshooter: Ranged weapon attacks ignore half cover and three-quarters cover
        if not self.is_melee and self._ignores_range_and_cover():
            self.cover_bonus = 0
            if self.target_cover_type in ['half', 'three_quarters']:
                self.target_cover_type = 'none'

        # Total cover prevents targeting directly
        if target_has_full_cover:
            return self._refuse(f"{self.target.get_name()} has total cover behind {self.target_cover_source or 'an obstacle'} and cannot be targeted directly.")

    def _weigh_conditions(self):
        """Advantage and disadvantage from enemies nearby, conditions and features"""
        # 5e Close Quarters: Ranged attack while a hostile is within 5 ft incurs disadvantage
        if self.has_coords and not self.is_melee:
            hostile_adjacent = [
                opp for opp in self.session.participants.filter(is_active=True, current_hp__gt=0).exclude(participant_type=self.attacker.participant_type)
                if self.attacker.is_adjacent_to(opp) and not opp.is_incapacitated()
            ]
            if hostile_adjacent:
                self.disadvantage = True
                if "Close Quarters (Hostile within 5 ft)" not in self.disadv_reasons:
                    self.disadv_reasons.append("Close Quarters (Hostile within 5 ft)")

        # 5e Dodge Action: Attacks against a dodging target have disadvantage
        if self.target.feature_uses and self.target.feature_uses.get('dodge_active') and not self.target.is_incapacitated():
            self.disadvantage = True
            if "Target is Dodging" not in self.disadv_reasons:
                self.disadv_reasons.append("Target is Dodging")

        cond_adv, cond_disadv, cond_reasons = evaluate_attack_roll_conditions(self.attacker, self.target, is_melee=self.is_melee)
        if cond_adv:
            self.advantage = True
        if cond_disadv:
            self.disadvantage = True
        for cr in cond_reasons:
            if 'advantage' in cr.lower() or 'prone (melee' in cr.lower() or ('invisible' in cr.lower() and 'target is' not in cr.lower()):
                self.adv_reasons.append(cr)
            else:
                self.disadv_reasons.append(cr)

        # Check 2024 Weapon Mastery: Vex (Advantage on next attack against target)
        if self.attacker.feature_uses and self.attacker.feature_uses.get('vex_target_id') == self.target.id:
            self.advantage = True
            if "Weapon Mastery: Vex (Advantage vs target)" not in self.adv_reasons:
                self.adv_reasons.append("Weapon Mastery: Vex (Advantage vs target)")
            self.attacker.feature_uses.pop('vex_target_id', None)
            self.attacker.save(update_fields=['feature_uses'])

        # Check 2024 Weapon Mastery: Sap (Disadvantage on next attack)
        if self.attacker.feature_uses and self.attacker.feature_uses.get('sapped'):
            self.disadvantage = True
            if "Weapon Mastery: Sap (Disadvantage on attack)" not in self.disadv_reasons:
                self.disadv_reasons.append("Weapon Mastery: Sap (Disadvantage on attack)")
            self.attacker.feature_uses.pop('sapped', None)
            self.attacker.save(update_fields=['feature_uses'])

        # Check Reckless Attack
        if self.attacker.feature_uses and self.attacker.feature_uses.get('reckless_attack_active') and self.is_melee and self.use_ability == 'STR':
            self.advantage = True
            self.adv_reasons.append("Reckless Attack")
        if self.target.feature_uses and self.target.feature_uses.get('reckless_attack_active'):
            self.advantage = True
            self.adv_reasons.append("Target is Reckless")

        if self.attacker.strikes_first():
            self.advantage = True
            self.adv_reasons.append('Ambush Instincts')

        for reason in class_features.attack_advantage(self.attacker, self.target):
            self.advantage = True
            self.adv_reasons.append(reason)

        if not self.is_melee and magic_gear.is_sworn_enemy(self.attacker, self.target, self.equipped_weapon):
            self.advantage = True
            self.adv_reasons.append("Oathbow: sworn enemy")
        elif magic_gear.forsakes_enemy(self.attacker, self.equipped_weapon):
            self.disadvantage = True
            self.disadv_reasons.append("Oathbow: its sworn enemy lives")

        # 5e Grappler Feat: Advantage on attack rolls against a creature you are grappling
        if self.attacker.has_grappler_feat() and self.target.grappled_by_id == self.attacker.id:
            self.advantage = True
            if "Grappler Feat (Attacking grappled target)" not in self.adv_reasons:
                self.adv_reasons.append("Grappler Feat (Attacking grappled target)")

    def _weigh_allies(self):
        """Advantage from Pack Tactics and flanking"""
        # Check Pack Tactics
        if self.attacker.has_trait('pack_tactics') or (self.resolved_enemy and hasattr(self.resolved_enemy, 'traits') and self.resolved_enemy.traits.filter(name__icontains='pack tactics').exists()):
            allies = self.session.participants.filter(
                participant_type=self.attacker.participant_type,
                is_active=True,
                current_hp__gt=0
            ).exclude(id__in=[self.attacker.id, self.target.id])
            # An ally has to be within 5 ft of the target and able to act
            if any(not a.is_incapacitated() and (not self.has_coords or a.is_adjacent_to(self.target)) for a in allies):
                self.advantage = True
                self.adv_reasons.append("Pack Tactics")

        # Flanking check for melee attacks (5e optional tactical rule)
        if self.is_melee:
            allies = self.session.participants.filter(
                participant_type=self.attacker.participant_type,
                is_active=True,
                current_hp__gt=0
            ).exclude(id=self.attacker.id)
            active_allies = [a for a in allies if not a.is_incapacitated()]
            if active_allies:
                if self.has_coords:
                    self.reach = self.attacker.get_reach() if hasattr(self.attacker, 'get_reach') else 5
                    attacker_dist = self.attacker.get_distance_to(self.target)
                    # Attacker must be in melee reach of target to flank
                    if attacker_dist <= self.reach:
                        # At least one ally must also be within 5 ft of target
                        flanking_ally = next((
                            a for a in active_allies
                            if a.get_distance_to(self.target) <= 5
                        ), None)
                        if flanking_ally:
                            self.advantage = True
                            if "Flanking" not in self.adv_reasons:
                                self.adv_reasons.append("Flanking")
                else:
                    self.advantage = True
                    if "Flanking" not in self.adv_reasons:
                        self.adv_reasons.append("Flanking")

    def _weigh_overrides(self):
        """Advantage from Heroic Inspiration and the DM"""
        # Check manual inspiration or DM override if provided
        if self.has_inspiration:
            self.advantage = True
            if "Heroic Inspiration" not in self.adv_reasons:
                self.adv_reasons.append("Heroic Inspiration")
        if self.is_dm_override:
            if self.data.get('advantage') and "DM Override" not in self.adv_reasons:
                self.advantage = True
                self.adv_reasons.append("DM Override")
            if self.data.get('disadvantage') and "DM Override" not in self.disadv_reasons:
                self.disadvantage = True
                self.disadv_reasons.append("DM Override")

    def _weigh_surroundings(self):
        """Advantage and disadvantage from light and weather"""
        # Get lighting effects for attacker
        self.lighting_modifier = None
        attacker_position = None
        self.attacker_lighting = None

        try:
            attacker_position = self.attacker.position
            if attacker_position.current_lighting:
                self.attacker_lighting = attacker_position.current_lighting
                has_darkvision = self.attacker.character.stats.darkvision > 0 if (self.attacker.character and hasattr(self.attacker.character, 'stats')) else False
                has_devils_sight = hasattr(self.attacker, 'has_devils_sight') and self.attacker.has_devils_sight()
                lighting_mod = get_lighting_attack_modifier(attacker_position.current_lighting, has_darkvision, has_devils_sight)
                self.lighting_modifier = lighting_mod
                if lighting_mod == 'disadvantage':
                    self.disadvantage = True
                    self.disadv_reasons.append("Darkness")
                elif lighting_mod == 'advantage':
                    self.advantage = True
                    self.adv_reasons.append("Illuminated")
        except ParticipantPosition.DoesNotExist:
            pass

        # Get weather effects for ranged attacks
        self.weather_modifier = None
        self.weather_effect = EnvironmentalEffect.objects.filter(
            combat_session=self.session,
            effect_type='weather',
            is_active=True
        ).first()
        if self.weather_effect and self.weather_effect.weather_type:
            weather_mod = get_weather_ranged_modifier(self.weather_effect.weather_type)
            self.weather_modifier = weather_mod
            if not self.is_melee:
                if weather_mod == 'disadvantage':
                    self.disadvantage = True
                    self.disadv_reasons.append("Harsh Weather")
                elif weather_mod == 'advantage':
                    self.advantage = True
                    self.adv_reasons.append("Favorable Wind")

    def _roll(self):
        """Settle advantage against disadvantage, and roll the d20"""
        if self.brutal_strikes and self.disadvantage:
            self.feature_notes.append("No Brutal Strike: the attack has disadvantage")
            self.brutal_strikes = []
        if self.advantage and (self.brutal_strikes or class_features.is_elusive(self.target)):
            # A Brutal Strike gives up its advantage, and nothing has advantage against an Elusive target
            self.advantage = False
            self.adv_reasons.clear()
        if self.brutal_strikes:
            class_features.start_brutal_strike(self.attacker)

        # 5e Advantage / Disadvantage resolution: if both are present, they cancel out
        self.final_advantage = bool(self.advantage and not self.disadvantage)
        self.final_disadvantage = bool(self.disadvantage and not self.advantage)

        # Roll attack with resolved advantage/disadvantage (with Halfling Lucky if applicable)
        attacker_lucky = getattr(self.attacker, 'has_lucky_trait', lambda: False)()
        self.roll, self.roll_breakdown = roll_d20(advantage=self.final_advantage, disadvantage=self.final_disadvantage, lucky=attacker_lucky)

        self.roll_annotation = self.roll_breakdown
        if self.final_advantage and self.adv_reasons:
            self.roll_annotation = f"{self.roll_breakdown} [{', '.join(self.adv_reasons)}]"
        elif self.final_disadvantage and self.disadv_reasons:
            self.roll_annotation = f"{self.roll_breakdown} [{', '.join(self.disadv_reasons)}]"
        elif self.advantage and self.disadvantage:
            self.roll_annotation = f"{self.roll_breakdown} [Adv & Dis Canceled]"
        if attacker_lucky and "Lucky" in self.roll_breakdown:
            self.roll_annotation += " 🍀 [Halfling Lucky]"

    def _add_bonuses(self):
        """Bonuses to the attack roll from items, spells and features"""
        # Get magic item bonuses
        self.magic_bonuses = self.attacker.get_magic_item_bonuses(self.equipped_weapon)
        more = magic_gear.to_hit(self.attacker, self.target, self.equipped_weapon)
        self.magic_bonuses['to_hit'] += more
        self.magic_bonuses['to_damage'] += more
        self.other_modifiers += self.magic_bonuses['to_hit']

        # 5e Bless buff: add +1d4 to attack rolls
        if hasattr(self.attacker, 'has_buff') and self.attacker.has_buff('bless'):
            bless_val = random.randint(1, 4)
            self.other_modifiers += bless_val
            self.adv_reasons.append(f"Bless (+{bless_val})")

        # 5e Bane debuff: subtract 1d4 from attack rolls
        if hasattr(self.attacker, 'has_buff') and self.attacker.has_buff('bane'):
            bane_val = random.randint(1, 4)
            self.other_modifiers -= bane_val
            self.adv_reasons.append(f"Bane (-{bane_val})")

        # 5e Magic Weapon buff: +1 to attack rolls
        if hasattr(self.attacker, 'has_buff') and self.attacker.has_buff('magic weapon'):
            self.other_modifiers += 1
            self.adv_reasons.append("Magic Weapon (+1)")

        sundering = class_features.sundering_bonus(self.attacker, self.target)
        if sundering:
            self.other_modifiers += sundering
            self.adv_reasons.append(f"Sundering Blow (+{sundering})")

        # Paladin Sacred Weapon: add Charisma modifier to attack rolls
        if self.attacker.feature_uses and self.attacker.feature_uses.get('sacred_weapon_active'):
            sw_bonus = self.attacker.feature_uses.get('sacred_weapon_bonus', 0)
            self.other_modifiers += sw_bonus
            self.adv_reasons.append(f"Sacred Weapon (+{sw_bonus})")

        # Bardic Inspiration on attack: if actor has bardic inspiration die and chooses to use it
        use_bi = self.request.data.get('use_bardic_inspiration')
        if self.attacker.feature_uses and self.attacker.feature_uses.get('has_bardic_inspiration'):
            die_str = self.attacker.feature_uses.get('has_bardic_inspiration', 'd6')
            die_sides = int(die_str.replace('d', '')) if 'd' in str(die_str) else 6
            if use_bi:
                bi_roll = random.randint(1, die_sides)
                self.other_modifiers += bi_roll
                self.adv_reasons.append(f"Bardic Inspiration (+{bi_roll})")
                self.attacker.feature_uses.pop('has_bardic_inspiration', None)
        # 5e Fighting Style: Archery (+2 to attack rolls with ranged weapons)
        self.is_ranged_weapon_attack = False
        if self.equipped_weapon:
            w_type = str(getattr(self.equipped_weapon, 'weapon_type', '')).lower()
            self.is_ranged_weapon_attack = ('ranged' in w_type) or (self.is_weapon_ranged and not self.is_weapon_thrown)
        elif not self.is_melee:
            self.is_ranged_weapon_attack = True

        if self.is_ranged_weapon_attack and hasattr(self.attacker, 'has_fighting_style') and self.attacker.has_fighting_style('archery'):
            self.other_modifiers += 2
            self.adv_reasons.append("Fighting Style: Archery (+2)")

    def _apply_power_attack(self):
        """Sharpshooter and Great Weapon Master: less accurate, more damage"""
        # 5e Feats: Sharpshooter & Great Weapon Master Power Attack (-5 to hit / +10 to damage)
        is_heavy_weapon = False
        if self.equipped_weapon:
            if getattr(self.equipped_weapon, 'heavy', False):
                is_heavy_weapon = True
            elif hasattr(self.equipped_weapon, 'properties'):
                try:
                    is_heavy_weapon = self.equipped_weapon.properties.filter(name__icontains='heavy').exists()
                except Exception:
                    pass
        elif any(w in (self.attack_name or '').lower() for w in ['greatsword', 'greataxe', 'maul', 'halberd', 'glaive', 'pike']):
            is_heavy_weapon = True

        power_attack_req = bool(
            self.request.data.get('power_attack') or
            self.request.data.get('sharpshooter') or
            self.request.data.get('great_weapon_master') or
            (self.attacker.feature_uses and (
                self.attacker.feature_uses.get('power_attack') or
                self.attacker.feature_uses.get('sharpshooter_active') or
                self.attacker.feature_uses.get('gwm_active')
            ))
        )
        pa_atk_mod, self.pa_dmg_mod, self.pa_note = apply_power_attack_modifiers(
            self.attacker,
            is_ranged=self.is_ranged_weapon_attack,
            is_heavy=is_heavy_weapon,
            power_attack_requested=power_attack_req
        )
        if pa_atk_mod != 0:
            self.other_modifiers += pa_atk_mod
            self.adv_reasons.append(self.pa_note)

    def _decide_hit(self):
        """Compare the attack roll with the armor class"""
        attacker_exhaustion = self.attacker.get_exhaustion_level() if hasattr(self.attacker, 'get_exhaustion_level') else 0
        self.attack_total, self.attack_breakdown = calculate_attack_roll(
            self.roll, self.ability_mod, self.proficiency_bonus, self.proficiency, self.other_modifiers,
            exhaustion_level=attacker_exhaustion
        )

        # Get target's effective AC (including armor, magic items, and cover)
        self.target_ac = self.target.calculate_effective_ac(cover_bonus=self.cover_bonus)
        self.target_ac += magic_gear.ranged_armor(self.target, not self.is_melee)

        # Check if hit (incorporates expanded critical threshold, e.g. Champion Improved Critical 19-20 / 18-20)
        crit_threshold = self.attacker.get_critical_threshold() if hasattr(self.attacker, 'get_critical_threshold') else 20
        is_natural_crit = (self.roll >= crit_threshold)
        if is_natural_crit:
            self.hit = True
            self.critical = True
            if self.roll < 20:
                self.adv_reasons.append(f"Improved Critical ({self.roll} >= {crit_threshold})")
                self.attack_breakdown += f" | 🎯 Improved Critical ({self.roll} >= {crit_threshold})"
        else:
            self.hit = self.roll != 1 and check_hit(self.attack_total, self.target_ac)
            self.critical = False
            chance = None if self.hit else class_triggers.second_chance(self.attacker)
            if chance:
                self.attack_total += chance[0] - self.roll
                self.roll = chance[0]
                self.critical = is_natural_crit = self.roll >= crit_threshold
                self.hit = self.critical or (self.roll != 1 and check_hit(self.attack_total, self.target_ac))
                self.feature_notes.append(f'{chance[1]}: a miss becomes a roll of {self.roll} ({self.attack_total})')

        # Ranger Level 20 Foe Slayer: can turn a miss into a hit against favored enemy
        if not self.hit and not is_natural_crit and self.is_favored and hasattr(self.attacker, 'has_foe_slayer') and self.attacker.has_foe_slayer():
            wis_mod = max(1, self.attacker.get_ability_modifier('WIS'))
            if self.attack_total + wis_mod >= self.target_ac:
                self.attack_total += wis_mod
                self.hit = True
                f_type_str = (self.favored_enemy_type or 'Enemy').title()
                self.attack_breakdown += f" | 🎯 Foe Slayer (+{wis_mod} WIS vs {f_type_str})"
                self.extra_info.append(f"Foe Slayer (+{wis_mod} to Hit)")
                self.foe_slayer_used_on_attack = True

        if self.hit and is_auto_critical(self.attacker, self.target, is_melee=self.is_melee):
            self.critical = True
        if self.critical and magic_gear.softens_criticals(self.target):
            self.critical = False
            self.feature_notes.append('Adamantine Armor: no critical hit')

    def _apply_reactions(self):
        """Sanctuary, Cutting Words and Shield can still stop a hit"""
        # 5e Sanctuary ward: attacker must make a Wisdom saving throw or attack is thwarted
        warded = sanctuary_stops(self.session, self.attacker, self.target) if self.hit else None
        if warded:
            self.hit = False
            self.attack_breakdown += f" | {warded}"

        # Bard (College of Lore): Cutting Words reaction reduces attack roll
        cw_bard_id = self.request.data.get('cutting_words_bard_id')
        if (self.request.data.get('use_cutting_words') or cw_bard_id) and self.hit and not self.critical:
            cw_bard = None
            if cw_bard_id:
                cw_bard = self.session.participants.filter(id=cw_bard_id, is_active=True).first()
            if not cw_bard:
                for p in self.session.participants.filter(participant_type=self.target.participant_type, is_active=True):
                    if hasattr(p, 'is_lore_bard') and p.is_lore_bard() and not p.reaction_used and not p.is_incapacitated():
                        cw_bard = p
                        break
            if cw_bard:
                cw_res = resolve_cutting_words(self.session, cw_bard, self.attacker, roll_type='attack', roll_value=self.attack_total)
                if cw_res.get('success'):
                    self.attack_total = cw_res['modified_value']
                    self.hit = check_hit(self.attack_total, self.target_ac)
                    self.attack_breakdown += f" | {cw_res.get('annotation')}"

        # 5e Defensive Reaction: Shield spell (+5 AC turns hit into a miss)
        if self.hit and not self.critical and shield_deflects(self.session, self.attacker, self.target, self.attack_total, self.target_ac):
            self.target_ac += 5
            self.hit = False

    def _choose_damage_type(self):
        """Start with no damage, and find its type"""
        # Calculate damage if hit or graze
        self.damage_amount = 0
        self.damage_breakdown = ""
        self.concentration_broken = False
        self.attack_damage_type = None
        self.typed_damage = []  # (amount, type) for monster attacks that deal several types
        self.extra_damage = []  # (amount, type) on top of a weapon's own damage
        self.resistance_note = ''
        self.attack_resistance_info = None
        self.extra_info = []
        self.smite_total = 0
        self.sa_total = 0
        self.mastery_res = None

        # Determine damage type
        if self.attacker.character:
            if self.equipped_weapon and getattr(self.equipped_weapon, 'damage_type', None):
                self.attack_damage_type = magic_gear.damage_type(self.attacker, self.target, self.equipped_weapon)
            elif self.claws:
                self.attack_damage_type = 'slashing'
            elif not self.equipped_weapon:
                self.attack_damage_type = 'bludgeoning'
                if class_features.has(self.attacker, 'Empowered Strikes'):
                    self.attack_damage_type = class_features.best_type(self.target, ('bludgeoning', 'force'))
        elif self.matched_action and self.matched_action.damage_rolls.exists():
            first_dr = self.matched_action.damage_rolls.first()
            if first_dr and first_dr.damage_type:
                self.attack_damage_type = first_dr.damage_type

        if not self.attack_damage_type and self.damage_string:
            ds_lower = str(self.damage_string).lower()
            if 'slashing' in ds_lower:
                self.attack_damage_type = 'slashing'
            elif 'piercing' in ds_lower:
                self.attack_damage_type = 'piercing'
            elif 'bludgeoning' in ds_lower:
                self.attack_damage_type = 'bludgeoning'

    def _roll_monster_damage(self):
        """Each type of damage in a monster's action"""
        total_dmg = 0
        dmg_parts = []
        for d in self.matched_action.damage_rolls.all():
            n_dice = d.dice_count * (2 if self.critical else 1)
            rolls = [random.randint(1, d.dice_sides) for _ in range(n_dice)]
            subtotal = sum(rolls) + d.damage_bonus
            total_dmg += max(0, subtotal)
            self.typed_damage.append((max(0, subtotal), d.damage_type or self.attack_damage_type))
            dt_name = f" {d.damage_type.name}" if d.damage_type else ""
            rolls_str = ', '.join(map(str, rolls))
            dmg_parts.append(f"{rolls_str} + {d.damage_bonus} = {subtotal}{dt_name}")
        self.damage_amount = max(1, total_dmg)
        self.damage_breakdown = " | ".join(dmg_parts)

    def _roll_weapon_damage(self):
        """Weapon dice with rage, fighting styles and Power Attack"""
        # Add rage damage bonus if Barbarian is raging and makes a melee Strength attack
        rage_bonus = 0
        if self.attacker.is_raging() and self.is_melee and self.use_ability == 'STR':
            rage_bonus = self.attacker.get_rage_damage_bonus()

        # 5e Fighting Style: Dueling (+2 damage when wielding a melee weapon in one hand and no other weapons)
        dueling_bonus = 0
        if self.is_melee and hasattr(self.attacker, 'has_fighting_style') and self.attacker.has_fighting_style('dueling'):
            is_two_handed = False
            if self.equipped_weapon:
                is_two_handed = getattr(self.equipped_weapon, 'two_handed', False)
                if not is_two_handed and hasattr(self.equipped_weapon, 'properties'):
                    try:
                        is_two_handed = self.equipped_weapon.properties.filter(name__icontains='two-handed').exists()
                    except Exception:
                        pass
            elif any(w in (self.attack_name or '').lower() for w in ['greatsword', 'greataxe', 'halberd', 'maul', 'glaive', 'pike']):
                is_two_handed = True

            off_hand_weapon = self.attacker.get_equipped_weapon('off_hand') if hasattr(self.attacker, 'get_equipped_weapon') else None
            if not is_two_handed and not off_hand_weapon:
                dueling_bonus = 2

        # 5e Fighting Style: Great Weapon Fighting (reroll 1s and 2s on damage dice for two-handed / versatile melee weapons)
        reroll_gwf = False
        treat_gwf_3 = False
        if self.is_melee and hasattr(self.attacker, 'has_fighting_style') and (self.attacker.has_fighting_style('great_weapon_fighting') or self.attacker.has_fighting_style('great weapon')):
            is_2h_or_versatile = False
            if self.equipped_weapon:
                is_2h_or_versatile = getattr(self.equipped_weapon, 'two_handed', False) or getattr(self.equipped_weapon, 'versatile', False)
                if not is_2h_or_versatile and hasattr(self.equipped_weapon, 'properties'):
                    try:
                        is_2h_or_versatile = self.equipped_weapon.properties.filter(name__iregex=r'two-handed|versatile').exists()
                    except Exception:
                        pass
            elif any(w in (self.attack_name or '').lower() for w in ['greatsword', 'greataxe', 'halberd', 'maul', 'glaive', 'pike', 'longsword', 'warhammer', 'battleaxe']):
                is_2h_or_versatile = True

            if is_2h_or_versatile:
                is_2024 = False
                if self.attacker.character and getattr(self.attacker.character, 'ruleset_version', '') == '2024':
                    is_2024 = True
                if is_2024:
                    treat_gwf_3 = True
                else:
                    reroll_gwf = True

        damage_modifier = self.damage_ability_mod + self.magic_bonuses['to_damage'] + rage_bonus + dueling_bonus + self.pa_dmg_mod
        self.damage_amount, self.damage_breakdown = calculate_damage(
            self.damage_string, damage_modifier, self.critical,
            reroll_ones_and_twos=reroll_gwf,
            treat_ones_and_twos_as_three=treat_gwf_3
        )
        if dueling_bonus:
            self.damage_breakdown += " | ⚔️ Dueling (+2)"
        if self.pa_dmg_mod > 0:
            self.damage_breakdown += f" | {self.pa_note}"

    def _add_smite(self):
        """Paladin: Divine Smite"""
        # Paladin: Divine Smite
        smite_slot = self.request.data.get('smite_slot_level') or (1 if self.request.data.get('use_divine_smite') else None)
        if smite_slot and self.is_melee and self.attacker.character and self.attacker.is_paladin():
            try:
                smite_slot = int(smite_slot)
                stats = getattr(self.attacker.character, 'stats', None)
                if stats:
                    slots = stats.spell_slots or {}
                    expended = stats.expended_spell_slots or {}
                    s_key = str(smite_slot)
                    max_s = int(slots.get(s_key, 0))
                    used_s = int(expended.get(s_key, 0))
                    if max_s > used_s:
                        expended[s_key] = used_s + 1
                        stats.expended_spell_slots = expended
                        stats.save(update_fields=['expended_spell_slots'])
                        # 2d8 for 1st level, +1d8 per slot level above 1st (max 5d8), +1d8 vs undead/fiend (max 6d8)
                        dice_count = min(5, 1 + smite_slot)
                        if self.target.is_undead() or self.target.is_fiend():
                            dice_count = min(6, dice_count + 1)
                        if self.critical:
                            dice_count *= 2
                        smite_rolls = [random.randint(1, 8) for _ in range(dice_count)]
                        self.smite_total = sum(smite_rolls)
                        self.damage_amount += self.smite_total
                        self.extra_damage.append((self.smite_total, 'radiant'))
                        self.damage_breakdown += f" | ⚡ Divine Smite ({dice_count}d8): +{self.smite_total} Radiant ({', '.join(map(str, smite_rolls))})"
            except Exception:
                pass

        if self.smite_total:
            protection = class_triggers.smite_of_protection(self.session, self.attacker)
            if protection:
                self.feature_notes.append(protection)

    def _add_sneak_attack(self):
        """Rogue: Sneak Attack"""
        # Rogue: Sneak Attack
        self.sneak_attacked = False
        wants_sa = self.request.data.get('use_sneak_attack', True)
        if wants_sa and self.attacker.is_rogue() and not self.attacker.feature_uses.get('sneak_attack_used_this_turn'):
            is_finesse = getattr(self.equipped_weapon, 'finesse', False)
            if not is_finesse and self.equipped_weapon and hasattr(self.equipped_weapon, 'properties'):
                try:
                    is_finesse = self.equipped_weapon.properties.filter(name__icontains='finesse').exists()
                except Exception:
                    pass
            is_finesse_or_ranged = (not self.is_melee) or is_finesse or (self.equipped_weapon and 'ranged' in str(getattr(self.equipped_weapon, 'weapon_type', '')).lower())
            if not is_finesse_or_ranged and not self.equipped_weapon:
                is_finesse_or_ranged = True

            has_sneak_condition = False
            if self.final_advantage and not self.final_disadvantage:
                has_sneak_condition = True
            elif not (self.disadvantage or self.final_disadvantage):
                allies = self.session.participants.filter(
                    participant_type=self.attacker.participant_type,
                    is_active=True,
                    current_hp__gt=0
                ).exclude(id=self.attacker.id)
                for ally in allies:
                    if not ally.is_incapacitated() and self.target.get_distance_to(ally) <= 5:
                        has_sneak_condition = True
                        break

            if is_finesse_or_ranged and has_sneak_condition:
                rogue_lvl = self.attacker.character.level or 1
                sa_dice = max(1, (rogue_lvl + 1) // 2)
                # Cunning Strike gives up dice before they're rolled
                sa_dice -= sum(class_features.CUNNING_STRIKES[name][0] for name in self.cunning_strikes)
                self.sneak_attacked = True
                if self.critical:
                    sa_dice *= 2
                sa_rolls = [random.randint(1, 6) for _ in range(sa_dice)]
                self.sa_total = sum(sa_rolls)
                self.damage_amount += self.sa_total
                self.damage_breakdown += f" | 🗡️ Sneak Attack ({sa_dice}d6): +{self.sa_total} ({', '.join(map(str, sa_rolls))})"
                if not isinstance(self.attacker.feature_uses, dict):
                    self.attacker.feature_uses = {}
                self.attacker.feature_uses['sneak_attack_used_this_turn'] = True
                self.attacker.save(update_fields=['feature_uses'])

    def _add_spell_damage(self):
        """Colossus Slayer, and spells such as Hunter's Mark and Hex"""
        # Ranger (Hunter): Colossus Slayer
        wants_cs = self.request.data.get('use_colossus_slayer', True)
        if wants_cs and self.hit:
            cs_dmg, cs_annot = resolve_colossus_slayer(self.attacker, self.target, is_critical=self.critical)
            if cs_dmg > 0:
                self.damage_amount += cs_dmg
                self.damage_breakdown += f" | {cs_annot}"

        # 5e Spell Damage Riders: Hunter's Mark, Hex, Divine Favor, Crusader's Mantle, Enlarge/Reduce, Magic Weapon
        if self.hit and hasattr(self.attacker, 'has_buff'):
            if self.attacker.has_buff("hunter's mark") and is_quarry(self.attacker, self.target, "hunter's mark"):
                hm_dice = 2 if self.critical else 1
                hm_sides = 10 if class_features.has(self.attacker, 'Foe Slayer') else 6
                hm_rolls = [random.randint(1, hm_sides) for _ in range(hm_dice)]
                hm_dmg = sum(hm_rolls)
                self.damage_amount += hm_dmg
                if self.attacker.uses_srd_5_2():
                    self.extra_damage.append((hm_dmg, 'force'))
                self.damage_breakdown += f" | 🏹 Hunter's Mark (+{hm_dmg})"
            if self.attacker.has_buff('hex') and is_quarry(self.attacker, self.target, 'hex'):
                hex_dice = 2 if self.critical else 1
                hex_rolls = [random.randint(1, 6) for _ in range(hex_dice)]
                hex_dmg = sum(hex_rolls)
                self.damage_amount += hex_dmg
                self.extra_damage.append((hex_dmg, 'necrotic'))
                self.damage_breakdown += f" | 🔮 Hex (+{hex_dmg} necrotic)"
            if self.attacker.has_buff('divine favor'):
                df_dice = 2 if self.critical else 1
                df_rolls = [random.randint(1, 4) for _ in range(df_dice)]
                df_dmg = sum(df_rolls)
                self.damage_amount += df_dmg
                self.extra_damage.append((df_dmg, 'radiant'))
                self.damage_breakdown += f" | ⚔️ Divine Favor (+{df_dmg} radiant)"
            if self.attacker.has_buff("crusader's mantle"):
                cm_dice = 2 if self.critical else 1
                cm_rolls = [random.randint(1, 4) for _ in range(cm_dice)]
                cm_dmg = sum(cm_rolls)
                self.damage_amount += cm_dmg
                self.extra_damage.append((cm_dmg, 'radiant'))
                self.damage_breakdown += f" | ☀️ Crusader's Mantle (+{cm_dmg} radiant)"
            if self.attacker.has_buff('enlarge/reduce'):
                en_dice = 2 if self.critical else 1
                en_rolls = [random.randint(1, 4) for _ in range(en_dice)]
                en_dmg = sum(en_rolls)
                self.damage_amount += en_dmg
                self.damage_breakdown += f" | 🍄 Enlarge (+{en_dmg})"
            if self.attacker.has_buff('magic weapon'):
                self.damage_amount += 1
                self.damage_breakdown += " | ⚔️ Magic Weapon (+1)"

    def _add_feature_damage(self):
        """Damage from Favored Enemy and other class features"""
        # Ranger Favored Enemy & Foe Slayer damage rider
        if self.is_favored and self.hit:
            f_type_str = (self.favored_enemy_type or 'Enemy').title()
            if not self.foe_slayer_used_on_attack and hasattr(self.attacker, 'has_foe_slayer') and self.attacker.has_foe_slayer():
                wis_mod = max(1, self.attacker.get_ability_modifier('WIS'))
                self.damage_amount += wis_mod
                self.damage_breakdown += f" | 🎯 Foe Slayer (+{wis_mod} WIS vs {f_type_str})"
                self.extra_info.append(f"Foe Slayer (+{wis_mod})")
            else:
                self.damage_breakdown += f" | 🎯 Favored Enemy ({f_type_str})"
                self.extra_info.append(f"Favored Enemy ({f_type_str})")

        riders = class_features.extra_hit_damage(self.attacker, self.target, self.critical, self.is_melee, self.use_ability)
        riders += lasting_spells.damage_added(self.attacker, self.target, self.critical)
        self.beheaded = magic_gear.beheads(self.attacker, self.target, self.equipped_weapon, self.roll)
        riders += magic_gear.damage_added(
            self.attacker, self.target, self.equipped_weapon, self.critical, self.roll,
            thrown=not self.is_melee, beheaded=self.beheaded)
        riders += supplies.poison_added(self.attacker, self.equipped_weapon, self.critical)
        enfeebled = min(lasting_spells.damage_lost(self.attacker), max(0, self.damage_amount - sum(
            amount for amount, _ in self.typed_damage + self.extra_damage)))
        if enfeebled:
            riders.append((-enfeebled, None, 'Ray of Enfeeblement' if lasting_spells.affected_by(
                self.attacker, 'ray of enfeeblement') else 'Potion of Diminution'))
        if self.brutal_strikes:
            riders.append((class_features.brutal_strike_damage(self.attacker, self.critical), None, 'Brutal Strike'))
        for rider_amount, rider_type, rider_name in riders:
            self.damage_amount += rider_amount
            if rider_type:
                self.extra_damage.append((rider_amount, rider_type))
            self.damage_breakdown += f" | ⚔️ {rider_name} ({rider_amount:+d}{' ' + rider_type if rider_type else ''})"
            self.feature_notes.append(f"{rider_name} ({rider_amount:+d})")

    def _deal_damage(self):
        """Take the damage off the target, with resistances"""
        if self.extra_damage:
            # Each type is resisted on its own
            base = self.damage_amount - sum(amount for amount, _ in self.typed_damage + self.extra_damage)
            self.typed_damage = [(base, self.attack_damage_type), *self.typed_damage, *self.extra_damage]
        self.target.shot = self.is_ranged_weapon_attack
        if magic_gear.wielded(self.attacker, self.equipped_weapon) == 'Vorpal Sword':
            self.target.pierced_type = 'slashing'
        self.hp_left, self.concentration_broken = self.target.take_damage(
            self.damage_amount, damage_type=self.attack_damage_type, is_critical=self.critical, damage_parts=self.typed_damage)
        self.target.shot, self.target.pierced_type = False, None
        self.attack_resistance_info = getattr(self.target, 'last_resistance_info', None)
        self.damage_dealt, self.resistance_note = self.target.last_damage_dealt, self.target.resistance_note()
        if getattr(self.target, 'last_relentless_endurance_triggered', False):
            self.damage_breakdown += " | 🛡️ Relentless Endurance: Kept at 1 HP!"
        if getattr(self.target, 'last_relentless_rage_triggered', False):
            rage_info = getattr(self.target, 'relentless_rage_details', {}) or {}
            self.damage_breakdown += f" | 🔥 Relentless Rage: Remained at 1 HP! (rolled {rage_info.get('total', 0)} vs DC {rage_info.get('dc', 10)})"
        if getattr(self.target, 'last_undead_fortitude_triggered', False):
            fort_info = getattr(self.target, 'undead_fortitude_details', {}) or {}
            self.damage_breakdown += f" | 🧟 Undead Fortitude: Remained at 1 HP! (rolled {fort_info.get('total', 0)} vs DC {fort_info.get('dc', 0)})"
        if getattr(self.target, 'last_death_ward_triggered', False):
            self.damage_breakdown += " | 🛡️ Death Ward: Ward broke and kept target at 1 HP!"

    def _apply_feature_effects(self):
        """What class features and feats do after a hit"""
        effect_notes = []
        if self.brutal_strikes:
            effect_notes += class_features.brutal_strike_effects(self.session, self.attacker, self.target, self.brutal_strikes)
        if self.cunning_strikes and self.sneak_attacked:
            effect_notes += class_features.cunning_strike_effects(self.session, self.attacker, self.target, self.cunning_strikes)
        elif self.cunning_strikes:
            effect_notes.append('No Cunning Strike: this hit had no Sneak Attack')
        effect_notes += class_triggers.after_hit(self.session, self.attacker, self.target, self.critical, not self.equipped_weapon)
        effect_notes += magic_gear.after_hit(
            self.session, self.attacker, self.target, self.equipped_weapon, self.roll, self.beheaded)
        self.hp_left = self.target.current_hp
        for effect_note in effect_notes:
            self.damage_breakdown += f" | {effect_note}"
        self.feature_notes += effect_notes

        # Warlock (Fiend Patron): Dark One's Blessing
        if self.hp_left <= 0:
            thp_g = trigger_dark_ones_blessing(self.attacker, self.target)
            if thp_g > 0:
                self.damage_breakdown += f" | 🔥 Dark One's Blessing: Gained {thp_g} Temp HP!"

        # Great Weapon Master: Bonus action attack on critical hit or reducing a target to 0 HP
        if self.is_melee and hasattr(self.attacker, 'has_great_weapon_master') and self.attacker.has_great_weapon_master():
            gwm_granted = trigger_gwm_bonus_attack(self.attacker, is_critical=self.critical, target_dropped_to_zero=(self.hp_left <= 0))
            if gwm_granted:
                self.damage_breakdown += " | ⚔️ Great Weapon Master: Bonus Attack Unlocked!"
                self.extra_info.append("Great Weapon Master: Bonus attack unlocked this turn!")

    def _apply_monster_conditions(self):
        """Conditions from a monster's attack, and its recharge"""
        # Check condition riders on hit (e.g. Wolf bite knock prone)
        if self.matched_action and self.matched_action.conditions_inflicted.exists() and not self.matched_action.saving_throw_dc:
            inflicted = inflict_conditions(self.session, self.attacker, self.target, self.matched_action)
            if inflicted:
                self.damage_breakdown += f" | Inflicted {', '.join(inflicted)}"
        elif self.matched_action and self.matched_action.saving_throw_dc and self.matched_action.conditions_inflicted.exists():
            rider_ability = self.matched_action.saving_throw_ability or 'STR'
            rider_dc = self.matched_action.saving_throw_dc
            t_mod = self.target.get_save_modifier(rider_ability)
            rider_adv = False
            for c in self.matched_action.conditions_inflicted.all():
                c_low = c.name.lower()
                if c_low == 'frightened' and getattr(self.target, 'has_brave_trait', lambda: False)():
                    rider_adv = True
                elif c_low == 'charmed' and getattr(self.target, 'has_fey_ancestry', lambda: False)():
                    rider_adv = True
                elif c_low == 'poisoned' and self.target.resists_being_poisoned():
                    rider_adv = True
            r_roll, r_breakdown = roll_d20(advantage=rider_adv, lucky=getattr(self.target, 'has_lucky_trait', lambda: False)())
            aura_bon = getattr(self.target, 'get_aura_of_protection_bonus', lambda: 0)()
            if (r_roll + t_mod + aura_bon) < rider_dc:
                cond_names = inflict_conditions(self.session, self.attacker, self.target, self.matched_action)
                for c in self.matched_action.conditions_inflicted.all():
                    if is_condition_immune(self.target, c.name):
                        self.damage_breakdown += f" | Target is IMMUNE to {c.name}!"
                if cond_names:
                    self.damage_breakdown += f" | Inflicted {', '.join(cond_names)} (failed DC {rider_dc} {rider_ability} save: {r_breakdown}+{t_mod})"

        # Lock recharge if applicable
        if self.matched_action and self.matched_action.has_recharge:
            self.attacker.recharge_state[self.matched_action.name] = False
            self.attacker.save(update_fields=['recharge_state'])

    def _apply_weapon_effects(self):
        """Open Hand Technique, Weapon Mastery, and the damage that got through"""
        # Monk (Warrior of the Open Hand): Open Hand Technique
        oht_technique = self.request.data.get('open_hand_technique')
        flurry_strikes_remaining = (self.attacker.feature_uses or {}).get('open_hand_flurry_attacks_remaining', 0) if self.attacker.feature_uses else 0
        if (oht_technique or flurry_strikes_remaining > 0) and hasattr(self.attacker, 'is_open_hand_monk') and self.attacker.is_open_hand_monk():
            chosen_tech = oht_technique or 'topple'
            oht_res = resolve_open_hand_technique(self.session, self.attacker, self.target, chosen_tech)
            if oht_res.get('annotation'):
                self.damage_breakdown += f" | {oht_res['annotation']}"
            if flurry_strikes_remaining > 0:
                self.attacker.feature_uses['open_hand_flurry_attacks_remaining'] = flurry_strikes_remaining - 1
                self.attacker.save(update_fields=['feature_uses'])

        # 2024 Weapon Mastery on Hit (Vex, Topple, Push, Sap, Slow, Cleave)
        cleave_tid = self.request.data.get('cleave_target_id')
        mastery_hit_res = apply_mastery_on_hit(
            session=self.session,
            attacker=self.attacker,
            target=self.target,
            weapon_name=self.attack_name,
            weapon_obj=self.equipped_weapon,
            damage_amount=self.damage_amount,
            damage_type=self.attack_damage_type,
            attack_total=self.attack_total,
            ability_mod=self.ability_mod,
            proficiency_bonus=self.proficiency_bonus,
            is_critical=self.critical,
            cleave_target_id=cleave_tid
        )
        if mastery_hit_res and mastery_hit_res.get('annotation'):
            self.damage_breakdown += f" | {mastery_hit_res['annotation']}"
            self.mastery_res = mastery_hit_res
        self.damage_amount = self.damage_dealt  # what the target really took

    def _miss(self):
        """What still happens on a miss, such as Graze"""
        class_features.missed(self.attacker, self.target)
        # 2024 Weapon Mastery: Graze (Deal ability modifier damage on miss)
        graze_res = apply_mastery_on_miss(
            session=self.session,
            attacker=self.attacker,
            target=self.target,
            weapon_name=self.attack_name,
            weapon_obj=self.equipped_weapon,
            ability_mod=self.ability_mod,
            damage_type=self.attack_damage_type
        )
        if graze_res:
            self.damage_amount = graze_res['damage_amount']
            self.damage_breakdown = graze_res['annotation']
            self.concentration_broken = graze_res['concentration_broken']
            self.mastery_res = graze_res

    def _record(self):
        """Write the attack to the combat log and use up the attacker's attack"""
        if self.equipped_weapon:
            self.feature_notes += class_triggers.horde_breaker(self.session, self.attacker, self.target, self.is_melee)

        # Resolve DamageType foreign key for combat action
        damage_type_fk = self.attack_damage_type if isinstance(self.attack_damage_type, DamageTypeModel) else None
        if not damage_type_fk and isinstance(self.attack_damage_type, str):
            damage_type_fk = DamageTypeModel.objects.filter(name__iexact=self.attack_damage_type).first()

        # Create combat action
        self.combat_action = CombatAction.objects.create(
            combat_session=self.session,
            actor=self.attacker,
            target=self.target,
            action_type='attack',
            attack_name=self.attack_name,
            attack_roll=self.roll,
            attack_modifier=self.ability_mod + (self.proficiency_bonus if self.proficiency else 0) + self.other_modifiers,
            attack_total=self.attack_total,
            hit=self.hit,
            damage_amount=self.damage_amount if (self.hit or self.damage_amount > 0) else None,
            damage_type=damage_type_fk,
            critical=self.critical,
            round_number=self.session.current_round,
            turn_number=self.session.current_turn_index,
            is_advantage=self.final_advantage,
            is_disadvantage=self.final_disadvantage,
            description=f"{self.roll_annotation} | {self.attack_breakdown}" + (f" | {self.damage_breakdown}" if (not self.hit and self.damage_breakdown) else "")
                + ''.join(f" | {note}" for note in self.feature_notes)
                + self.resistance_note
        )

        # 2024 Weapon Mastery: Nick (Off-hand attack made as part of Attack action instead of Bonus Action)
        is_off_hand = self.request.data.get('is_off_hand') or (self.weapon_slot == 'off_hand')
        has_nick = self.attacker.has_weapon_mastery(weapon_name=self.attack_name, property_name='Nick')
        if is_off_hand:
            if not has_nick:
                self.attacker.bonus_action_used = True
            else:
                self.extra_info.append("Nick: No Bonus Action used")

        # Decrement attacks remaining
        self.attacker.attacks_remaining -= 1
        if self.attacker.attacks_remaining <= 0:
            self.attacker.action_used = True
        self.attacker.save()

    def _response(self):
        """The answer for the website"""
        if hasattr(self.session, '_prefetched_objects_cache'):
            self.session._prefetched_objects_cache.clear()
        fresh_session = self.view.get_queryset().get(pk=self.session.pk)
        session_data = self.view.get_serializer(fresh_session).data if hasattr(self.view, 'get_serializer') else CombatSessionSerializer(fresh_session).data

        self.extra_info = (self.extra_info or []) + self.feature_notes
        if self.smite_total:
            self.extra_info.append(f"Divine Smite (+{self.smite_total} Radiant)")
        if self.sa_total:
            self.extra_info.append(f"Sneak Attack (+{self.sa_total})")
        msg_suffix = f" ({', '.join(self.extra_info)})" if self.extra_info else ""

        return Response({
            "message": f"{self.attacker.get_name()} attacks {self.target.get_name()}{msg_suffix}",
            "attack_roll": self.roll,
            "attack_total": self.attack_total,
            "attack_breakdown": self.attack_breakdown,
            "target_ac": self.target_ac,
            "cover_bonus": self.cover_bonus,
            "weapon_used": self.attack_name if self.equipped_weapon else None,
            "ability_used": self.use_ability,
            "magic_bonuses": self.magic_bonuses,
            "hit": self.hit,
            "critical": self.critical,
            "is_advantage": self.final_advantage,
            "is_disadvantage": self.final_disadvantage,
            "advantage": self.final_advantage,
            "disadvantage": self.final_disadvantage,
            "advantage_reasons": self.adv_reasons,
            "disadvantage_reasons": self.disadv_reasons,
            "damage": self.damage_amount if (self.hit or self.damage_amount > 0) else 0,
            "resistance_info": self.attack_resistance_info if (self.hit or self.damage_amount > 0) else None,
            "target_hp": self.target.current_hp,
            "attacks_remaining": self.attacker.attacks_remaining,
            "is_favored_enemy": self.is_favored,
            "favored_enemy_type": self.favored_enemy_type,
            "weapon_mastery": self.mastery_res,
            "environmental_effects": {
                "cover": self.cover_bonus > 0,
                "cover_type": self.target_cover_type,
                "cover_source": self.target_cover_source,
                "cover_bonus": self.cover_bonus,
                "lighting": self.attacker_lighting,
                "lighting_modifier": self.lighting_modifier,
                "weather": self.weather_effect.weather_type if self.weather_effect else None,
                "weather_modifier": self.weather_modifier,
            },
            "breakdown": {
                "roll": self.roll_breakdown,
                "attack": self.attack_breakdown,
                "damage": self.damage_breakdown if (self.hit or self.damage_amount > 0) else None
            },
            "concentration_broken": self.concentration_broken if (self.hit or self.damage_amount > 0) else False,
            "action": CombatActionSerializer(self.combat_action).data,
            "session": session_data
        })
