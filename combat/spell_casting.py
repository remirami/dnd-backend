"""
Casting spells.

SpellCast plays out one spell of the `cast_spell` endpoint, and SpellOnTarget what it does to one of
its targets. Each step is a method, and what later steps need is kept on the object itself. Attack
rolls are in spell_attacks.py, and effects that last are in lasting_spells.py.
"""
import math
import random
import re

from rest_framework import status
from rest_framework.response import Response

from bestiary.models import Condition
from characters.models import CharacterSpell
from characters.spell_management import can_cast_spell
from combat import item_spells, lasting_spells
from combat import srd_class_features as class_features
from combat.potions import is_gaseous
from combat.aoe_utils import AOE_SPELL_TEMPLATES
from combat.battlefield import get_attack_cover
from combat.combat_ai import _split_half
from combat.condition_effects import auto_apply_condition_from_spell, is_auto_fail_save
from combat.feats_and_invocations import apply_agonizing_blast_bonus
from combat.models import CombatAction, CombatParticipant, ConditionApplication, EnvironmentalEffect
from combat.monster_spells import counterspell
from combat.reaction_spells import resolve_counterspell, resolve_dispel_magic
from combat.serializers import (
    CombatActionSerializer,
    CombatParticipantSerializer,
    CombatSessionSerializer,
    SpellRequestSerializer,
)
from combat.sorcery import (
    METAMAGIC_NAMES,
    TWINNED_SPELLS,
    apply_empowered_spell_reroll,
    can_use_metamagic,
    spend_sorcery_points,
)
from combat.spell_attacks import (
    attack_kind,
    critical_dice,
    curse_damage,
    roll_spell_attack,
    share_attacks,
    split_attacks,
)
from combat.spell_rules import (
    SPELL_RULES,
    apply_buff_to_target,
    apply_spell_post_effects,
    can_heal_target,
    get_spell_base_level,
    has_active_shield,
    is_buff_spell,
    is_cantrip,
    remove_caster_concentration_buffs,
    scale_cantrip_damage,
    scale_upcast_spell_damage,
)
from combat.spell_walls import barrier_between, creature_in_the_way
from combat.srd_casting import (
    cast_settings,
    caught_in_burst,
    cure_conditions,
    put_to_sleep,
    smite_bonus,
    smite_problem,
    special_range,
    spellcasting_modifier,
    true_strike_damage,
)
from combat.srd_class_features import QUARRY_KEYS
from combat.srd_class_triggers import rescue_save, save_advantage
from combat.subclasses import (
    _get_subclass_name,
    _has_feature_named,
    apply_elemental_affinity_damage,
    trigger_dark_ones_blessing,
)
from combat.summoning import command_summon_action, is_summoning_spell, spawn_summon
from combat.utils import calculate_damage, calculate_saving_throw, roll_d20
from spells.models import Spell

# Spells outside the official rules that take a Bonus Action
BONUS_ACTION_SPELLS = {
    'healing word', 'mass healing word', 'misty step', 'spiritual weapon',
    'hunter\'s mark', 'hex', 'sanctuary', 'shield of faith', 'divine favor',
    'expeditious retreat', 'magic weapon'
}

# Ranges of spells outside the official rules
SPELL_RANGES = {
    'cure wounds': 'Touch',
    'inflict wounds': 'Touch',
    'shocking grasp': 'Touch',
    'spare the dying': 'Touch',
    'guidance': 'Touch',
    'resistance': 'Touch',
    'identify': 'Touch',
    'mage armor': 'Touch',
    'protection from evil and good': 'Touch',
    'shield': 'Self',
    'shield of faith': '60 feet',
    'misty step': 'Self',
    'thunderwave': 'Self (15-foot cube)',
    'burning hands': 'Self (15-foot cone)',
    'color spray': 'Self (15-foot cone)',
    'cone of cold': 'Self (60-foot cone)',
    'lightning bolt': 'Self (100-foot line)',
    'gust of wind': 'Self (60-foot line)',
    'fear': 'Self (30-foot cone)',
    'prismatic spray': 'Self (60-foot cone)',
    'blur': 'Self',
    'mirror image': 'Self',
    'expeditious retreat': 'Self',
    'false life': 'Self',
    'fire bolt': '120 feet',
    'eldritch blast': '120 feet',
    'sacred flame': '60 feet',
    'guiding bolt': '120 feet',
    'magic missile': '120 feet',
    'healing word': '60 feet',
    'fireball': '150 feet',
    'hold person': '60 feet',
    'witch bolt': '30 feet',
    'ray of frost': '60 feet',
    'toll the dead': '60 feet',
    'vicious mockery': '60 feet',
    'scorching ray': '120 feet',
    'grease': '60 feet',
    'fog cloud': '120 feet',
    'shatter': '60 feet (10-foot radius)',
    'acid splash': '60 feet',
}


class SpellCast:
    """One spell, from checking the request to the answer for the website"""

    def __init__(self, view, request, session):
        self.view = view
        self.request = request
        self.session = session
        self.target_results = []
        self.combat_actions = []

    def resolve(self):
        """Play out the spell. Casting any spell ends invisibility that isn't of the kind that stays."""
        response = self._play_out()
        if response.status_code == status.HTTP_200_OK and self.was_hidden and self.clean_spell_name not in (
                'invisibility', 'greater invisibility'):
            self.caster.refresh_from_db()
            lasting_spells.reveal(self.caster)
            if 'session' in response.data:
                response.data['session'] = self._session_data()
        return response

    def _play_out(self):
        """The steps of a spell. One that returns a response ends it there."""
        for step in (
            self._read_request,
            self._check_caster,
            self._check_item,
            self._check_metamagic,
            self._read_rules,
            self._check_action,
            self._check_spell_slots,
            self._find_targets,
            self._check_protection,
            self._spend_metamagic,
            self._look_up_spell,
            self._share_missiles,
            self._check_targets_alive,
            self._settle_rules,
            self._find_range,
            self._check_range,
            self._check_cover,
            self._check_features,
            self._offer_counterspell,
            self._read_scroll,
            self._cast_special_spell,
        ):
            response = step()
            if response is not None:
                return response

        self._choose_affected()
        self._find_caster_level()
        self._work_out_damage()
        self._plan_attacks()
        self._roll_damage()
        self._add_bonuses()
        for target in self.targets:
            SpellOnTarget(self, target).resolve()
        if not self.targets:
            self._log_without_target()
        self._make_area()
        self._summon()
        self._use_action()
        self._apply_features_after()
        desc = self._describe()
        self._spend_slot()
        return self._response(desc)

    def _cast_special_spell(self):
        """Spells with rules of their own are played out right here, and others start their concentration"""
        if self.clean_spell_name == 'dispel magic' and self.targets:
            return self._dispel_magic()
        self._start_concentration()
        if self.clean_spell_name == 'magic missile':
            return self._magic_missile()
        if self.clean_spell_name == 'power word kill' and self.targets:
            return self._power_word_kill()
        if self.clean_spell_name == 'power word stun' and self.targets:
            return self._power_word_stun()
        return None

    @staticmethod
    def _refuse(message, code=status.HTTP_400_BAD_REQUEST):
        return Response({"error": message}, status=code)

    def _read_request(self):
        """Read what the player or monster wants to cast"""
        if self.session.status != 'active':
            return self._refuse("Combat is not active")

        serializer = SpellRequestSerializer(data=self.request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        self.data = serializer.validated_data
        self.caster_id = self.data['caster_id']
        self.target_id = self.data.get('target_id')
        self.target_ids = self.data.get('target_ids') or []
        if not self.target_ids and self.target_id:
            self.target_ids = [self.target_id]
        self.spell_name = self.data['spell_name']
        self.spell_level = self.data.get('spell_level')
        self.save_type = self.data.get('save_type', '')
        self.save_dc = self.data.get('save_dc')
        self.damage_string = self.data.get('damage_string', '')
        self.is_healing = self.data.get('is_healing', False)
        self.is_ritual = self.data.get('is_ritual', False) or self.request.data.get('is_ritual', False)
        self.requires_concentration = self.data.get('requires_concentration', False) or self.request.data.get('requires_concentration', False)
        self.is_bonus_action = self.data.get('is_bonus_action', False) or self.request.data.get('is_bonus_action', False)
        self.casting_time = self.data.get('casting_time', '') or self.request.data.get('casting_time', '')
        self.half_on_save = self.data.get('half_on_save', True)

        # Metamagic handling (SRD 5.2 5e Sorcerer feature)
        self.metamagic = (self.data.get('metamagic') or self.request.data.get('metamagic') or '').strip().lower()
        self.twinned_target_id = self.data.get('twinned_target_id') or self.request.data.get('twinned_target_id')
        self.careful_target_ids = self.data.get('careful_target_ids') or self.request.data.get('careful_target_ids') or []
        self.metamagic_cost = 0
        self.metamagic_applied = None
        self.metamagic_annotation = ""
        self.empowered_annotation = ""

    def _check_caster(self):
        """Find the caster, and check that they can act now"""
        try:
            self.caster = self.session.participants.get(pk=self.caster_id)
        except CombatParticipant.DoesNotExist:
            return self._refuse("Caster not found in combat", status.HTTP_404_NOT_FOUND)

        # Set by combat.monster_spells for an action that has its own limit, such as Misty Step
        self.caster.casts_from_stat_block = getattr(self.request, 'from_stat_block', False)

        if not self.caster.is_active:
            return self._refuse("Caster is not active")
        if is_gaseous(self.caster):
            return self._refuse(f"{self.caster.get_name()} is a cloud of mist and can't cast spells.")
        self.was_hidden = lasting_spells.is_hidden(self.caster)

        if self.caster.is_incapacitated():
            return self._refuse(f"{self.caster.get_name()} is {self.caster.get_incapacitating_condition()} and cannot take actions.")

        dm_override = self.data.get('dm_override', False) or self.request.data.get('dm_override', False)
        # Check if it's caster's turn
        current = self.session.get_current_participant()
        if not dm_override and current != self.caster:
            return self._refuse(f"It is not {self.caster.get_name()}'s turn")

    def _check_item(self):
        """Find the spell in the wand or other item that it's cast from, if there is one"""
        self.item = None
        item_id = self.data.get('item_id')
        if item_id:
            self.item = item_spells.find(self.caster, item_id, self.spell_name, self.spell_level)
            if not self.item:
                return self._refuse(f"{self.caster.get_name()} holds no item that casts {self.spell_name} like that.")
            if self.metamagic or self.request.data.get('overchannel'):
                return self._refuse("Metamagic and Overchannel don't work on a spell from an item.")
            self.spell_level = self.item.level
            self.save_dc = self.item.dc
            self.is_ritual = False
        # Read by the attack rolls in spell_attacks.py
        self.caster.item_attack_bonus = self.item.attack_bonus if self.item else None

    def _check_metamagic(self):
        """Check that the caster can use the Metamagic option they chose"""
        if self.metamagic:
            can_meta, m_cost, meta_reason = can_use_metamagic(self.caster, self.metamagic, spell_level=self.spell_level)
            if not can_meta:
                return self._refuse(meta_reason)
            self.metamagic_cost = m_cost
            self.metamagic_applied = METAMAGIC_NAMES.get(self.metamagic, self.metamagic.title())

            if self.metamagic == 'quickened':
                self.is_bonus_action = True
            elif self.metamagic == 'subtle':
                self.metamagic_annotation = "🔮 Subtle Spell (1 SP): Cast without verbal or somatic components"

    def _read_rules(self):
        """The spell's official rules, which win over what the website sent"""
        self.clean_spell_name = self.spell_name.strip().lower()
        if self.save_dc and not self.item:  # the website sends the DC on the character sheet
            self.save_dc += class_features.spell_dc_bonus(self.caster)

        # The SRD 5.2.1 decides how its spells work, whatever the website sent
        self.spell_choice = self.request.data.get('spell_choice')
        self.rule_def = lasting_spells.rule_for_choice(
            SPELL_RULES.get(self.clean_spell_name) or {}, self.clean_spell_name, self.spell_choice)
        self.is_srd_spell = bool(self.rule_def.get('srd'))
        if self.is_srd_spell:
            self.is_bonus_action = self.rule_def['is_bonus_action'] or self.metamagic == 'quickened'
            self.casting_time = ''
            self.requires_concentration = lasting_spells.needs_concentration(self.clean_spell_name, self.spell_level)
        self.repeating = lasting_spells.is_repeat(self.session, self.caster, self.clean_spell_name, self.spell_level)
        if self.repeating:  # such as Call Lightning on later turns: no new slot
            self.spell_level = lasting_spells.repeatable_spell(self.caster)['level']
            self.is_bonus_action = lasting_spells.repeatable_spell(self.caster)['cost'] == 'bonus'
        elif self.item and self.item.size:  # such as the Wand of Fear, with a bigger cone
            self.rule_def = {**self.rule_def, 'range': re.sub(r'\d+', str(self.item.size), self.rule_def['range'], count=1)}
        elif self.item and self.item.reach:
            self.rule_def = {**self.rule_def, 'range': f'{self.item.reach} feet', 'target_range': f'{self.item.reach} feet'}
        self.free_action = self.repeating and lasting_spells.repeatable_spell(self.caster)['cost'] == 'free'

    def _check_action(self):
        """See whether the spell takes an action or a Bonus Action, and whether the caster has it left"""
        if self.caster.has_buff('Befuddlement'):
            return self._refuse(f"{self.caster.get_name()}'s mind is broken by Befuddlement and can't cast spells.")
        if self.clean_spell_name == 'spare the dying':
            if 'grave' in _get_subclass_name(self.caster) or _has_feature_named(self.caster, 'circle of mortality'):
                if self.request.data.get('as_bonus_action') or (self.caster.action_used and not self.caster.bonus_action_used):
                    self.is_bonus_action = True

        if self.is_bonus_action or 'bonus' in str(self.casting_time).lower() or (
            self.clean_spell_name in BONUS_ACTION_SPELLS and not self.is_srd_spell
        ):
            self.is_bonus_action = True

        if self.free_action:
            pass
        elif self.is_bonus_action:
            if self.caster.bonus_action_used:
                return self._refuse(f"{self.caster.get_name()} has already used their bonus action this turn")
        else:
            if self.caster.action_used or self.caster.attacks_remaining <= 0:
                return self._refuse(f"{self.caster.get_name()} has already used their action this turn")

    def _check_spell_slots(self):
        """Check that the caster knows the spell and has a slot for it, or that the item has the charges"""
        if self.item:
            problem = None if self.repeating else self.item.problem()
            return self._refuse(problem) if problem else None

        # Validate spell slots for player characters
        if self.caster.character:

            if not can_cast_spell(self.caster.character, self.spell_name, allow_ritual=self.is_ritual):
                # Check if it's a ritual spell
                try:
                    spell = CharacterSpell.objects.get(character=self.caster.character, name=self.spell_name)
                    if spell.is_ritual and self.is_ritual:
                        # Allow ritual casting even if not prepared
                        pass
                    else:
                        return self._refuse(f"{self.caster.get_name()} cannot cast {self.spell_name}. Spell must be prepared (for prepared casters) or known (for known casters).")
                except CharacterSpell.DoesNotExist:
                    return self._refuse(f"{self.caster.get_name()} does not know {self.spell_name}")

            # Check remaining spell slots (accounting for created slots via Font of Magic)
            if self.spell_level and self.spell_level > 0 and not self.is_ritual and not self.repeating and hasattr(self.caster.character, 'stats') and self.caster.character.stats:
                stats = self.caster.character.stats
                level_str = str(self.spell_level)
                created_count = int((stats.created_spell_slots or {}).get(level_str, 0))
                has_configured_slots = bool(stats.spell_slots and isinstance(stats.spell_slots, dict) and any(int(v) > 0 for v in stats.spell_slots.values()))
                if has_configured_slots or created_count > 0:
                    base_slots = int(stats.spell_slots.get(level_str, 0)) if (stats.spell_slots and isinstance(stats.spell_slots, dict)) else 0
                    max_slots = base_slots + created_count
                    expended = int((stats.expended_spell_slots or {}).get(level_str, 0))
                    if max_slots <= 0 or expended >= max_slots:
                        return self._refuse(f"{self.caster.get_name()} has no level {self.spell_level} spell slots remaining.")

        # Validate spell slots for enemies
        if self.caster.participant_type == 'enemy' and not self.repeating and not self.caster.can_cast_enemy_spell(self.spell_name):
            return self._refuse(f"{self.caster.get_name()} has no spell slots remaining for {self.spell_name}")

    def _find_targets(self):
        """The creatures that the spell is aimed at"""
        self.targets = []
        if self.target_ids:
            for tid in self.target_ids:
                if tid == self.caster.id:
                    self.targets.append(self.caster)
                else:
                    t_obj = self.session.participants.filter(pk=tid).first()
                    if t_obj:
                        self.targets.append(t_obj)
        elif self.target_id:
            if self.target_id == self.caster.id:
                self.targets = [self.caster]
            else:
                try:
                    self.targets = [self.session.participants.get(pk=self.target_id)]
                except CombatParticipant.DoesNotExist:
                    return self._refuse("Target not found in combat", status.HTTP_404_NOT_FOUND)

        # Auto-target self for Self-range spells or self-buffs if no target is specified
        # Metamagic: Twinned Spell adds second target
        if self.metamagic == 'twinned' and self.twinned_target_id:
            if self.caster.uses_srd_5_2() and self.spell_name.strip().lower() not in TWINNED_SPELLS:
                return self._refuse(f"Twinned Spell only works on spells that target more creatures with a higher-level slot, and {self.spell_name} doesn't.")
            if not any(t.id == self.twinned_target_id for t in self.targets):
                t_twin = self.session.participants.filter(pk=self.twinned_target_id, is_active=True, current_hp__gt=0).first()
                if t_twin:
                    self.targets.append(t_twin)

        if not self.targets:
            self_buffs = {'shield', 'blur', 'mirror image', 'false life', 'expeditious retreat', 'fire shield', 'armor of agathys', 'blink', 'mage armor'}
            if self.clean_spell_name in self_buffs:
                self.targets = [self.caster]

        self.primary_target = self.targets[0] if self.targets else None

    def _check_protection(self):
        """Refuse targets that a charm, a globe or a wall keeps out of reach"""
        if self.is_srd_spell:
            problem = lasting_spells.cant_cast(
                self.session, self.caster, self.primary_target, self.clean_spell_name, self.repeating, subtle=self.metamagic == 'subtle')
            aim_x, aim_y = self.request.data.get('area_x'), self.request.data.get('area_y')
            if not problem and self.clean_spell_name == 'prismatic wall':
                if isinstance(aim_x, int) and isinstance(aim_y, int):
                    problem = creature_in_the_way(self.session, self.caster, aim_x, aim_y, self.spell_choice, 90)
                else:
                    problem = "Aim the Prismatic Wall at free tiles on the battlefield."
            if problem:
                return self._refuse(problem)
        harmful = self.rule_def.get('damage') or self.rule_def.get('save_type')
        charmer = next((t for t in self.targets if t.pk in lasting_spells.charmers_of(self.caster)), None) if harmful else None
        if charmer:
            return self._refuse(f"{self.caster.get_name()} is charmed by {charmer.get_name()} and can't harm them.")
        shielded = lasting_spells.shielded_from(self.session, self.caster, self.spell_level, self.targets)
        if shielded and len(shielded) == len(self.targets):
            return self._refuse(f"{shielded[0].get_name()} is inside a Globe of Invulnerability, which stops this spell.")
        walls = {t.pk: barrier_between(self.caster, t) for t in self.targets}
        if self.targets and all(walls.values()):
            return self._refuse(f"{walls[self.targets[0].pk]} is between {self.caster.get_name()} and {self.targets[0].get_name()}.")
        self.targets = [t for t in self.targets if t not in shielded and not walls[t.pk] and (t.pk == self.caster.pk or not lasting_spells.away(t))]
        self.primary_target = self.targets[0] if self.targets else None

    def _spend_metamagic(self):
        """Pay for Metamagic, now that the spell is known to work"""
        # Deduct Metamagic sorcery points once casting is validated
        if self.metamagic and self.metamagic_cost > 0:
            spent = spend_sorcery_points(self.caster, self.metamagic_cost)
            if not spent:
                return self._refuse(f"Failed to spend {self.metamagic_cost} Sorcery Points for {self.metamagic_applied}.")
            self.metamagic_annotation = f"🔮 {self.metamagic_applied} ({self.metamagic_cost} SP)"

    def _look_up_spell(self):
        """The spell in the library, if it has it"""
        # Resolve spell metadata from central spell library
        self.spell_damage_type = None
        self.spell_obj = None
        try:
            self.spell_obj = Spell.objects.filter(name__iexact=self.spell_name).first()
            if self.spell_obj:
                spell_dmg = self.spell_obj.damage_progression.first()
                if spell_dmg and spell_dmg.damage_type:
                    self.spell_damage_type = spell_dmg.damage_type
        except Exception:
            pass  # Graceful fallback if spell library unavailable

    def _share_missiles(self):
        """Magic Missile: one entry in the list of targets for each dart"""
        # Magic Missile 5e target normalization: 3 darts at level 1 (+1 per upcast level)
        self.missile_count = 3 + max(0, (int(self.spell_level) if self.spell_level is not None else 1) - 1)
        if self.clean_spell_name == 'magic missile':
            if not self.targets:
                return self._refuse("Magic Missile requires at least one target.")
            if len(self.targets) == 1:
                self.targets = [self.targets[0]] * self.missile_count
            elif len(self.targets) < self.missile_count:
                while len(self.targets) < self.missile_count:
                    self.targets.append(self.primary_target)
            elif len(self.targets) > self.missile_count:
                self.targets = self.targets[:self.missile_count]

    def _check_targets_alive(self):
        """Refuse dead targets, or the ones that are not dying for a spell that needs it"""
        # Target validation for dead/dying creatures
        is_resurrection = self.clean_spell_name in {'revivify', 'raise dead', 'resurrection', 'true resurrection'}
        if not is_resurrection:
            for t in self.targets:
                if t.is_dead():
                    return self._refuse(f"{t.get_name()} is dead and cannot be targeted by {self.spell_name}.")

        if self.rule_def.get('requires_zero_hp'):
            for t in self.targets:
                if t.current_hp > 0 or t.is_dead():
                    return self._refuse(f"{self.spell_name} can only target a dying creature (at 0 HP and not dead). {t.get_name()} is not dying.")

    def _settle_rules(self):
        """Whether the spell needs concentration, and what a successful save does"""
        if not self.requires_concentration and not self.is_srd_spell:
            if self.rule_def.get('requires_concentration'):
                self.requires_concentration = True
            elif self.spell_obj:
                if hasattr(self.spell_obj, 'concentration'):
                    self.requires_concentration = bool(self.spell_obj.concentration)
                elif callable(getattr(self.spell_obj, 'requires_concentration', None)):
                    self.requires_concentration = bool(self.spell_obj.requires_concentration())
                else:
                    self.requires_concentration = bool(getattr(self.spell_obj, 'requires_concentration', False))

        if 'half_on_save' not in self.request.data and 'half_on_save' in self.rule_def:
            self.half_on_save = self.rule_def['half_on_save']

    def _find_range(self):
        """The spell's range, and whether it covers an area"""
        raw_range = None
        if self.is_srd_spell:
            raw_range = self.rule_def.get('target_range') or self.rule_def['range']
            if self.clean_spell_name in ('spare the dying', 'true strike'):
                raw_range = special_range(self.caster, self.clean_spell_name)
        elif self.clean_spell_name in SPELL_RANGES:
            raw_range = SPELL_RANGES[self.clean_spell_name]
        elif self.clean_spell_name in SPELL_RULES and SPELL_RULES[self.clean_spell_name].get('range'):
            raw_range = SPELL_RULES[self.clean_spell_name]['range']
        elif self.spell_obj and self.spell_obj.range:
            raw_range = self.spell_obj.range.strip()

        # Check AoE template definitions (e.g. Thunderwave, Burning Hands) if range is just 'Self'
        self.aoe_template = AOE_SPELL_TEMPLATES.get(self.clean_spell_name) or AOE_SPELL_TEMPLATES.get(self.clean_spell_name.replace(' ', '_'))
        if self.aoe_template and (not raw_range or raw_range.lower() == 'self'):
            raw_range = f"Self ({self.aoe_template['size']}-foot {self.aoe_template['shape']})"

        self.lower_range = raw_range.lower() if raw_range else ''
        self.is_aoe_spell = any(s in self.lower_range for s in ['cone', 'cube', 'sphere', 'cylinder', 'line', 'emanation']) or bool(self.aoe_template)
        self.srd_area = self.rule_def.get('area') if self.is_srd_spell else None
        self.is_aoe_spell = self.is_aoe_spell or bool(self.srd_area)

    def _check_range(self):
        """Refuse targets out of range"""
        if self.lower_range:
            if self.lower_range == 'self' or (self.lower_range.startswith('self') and not self.is_aoe_spell):
                for t in self.targets:
                    if t != self.caster:
                        return self._refuse(f"{self.spell_name} has a range of Self and can only target yourself.")
            elif self.is_aoe_spell and self.lower_range.startswith('self'):
                # For Self-area spells (e.g. Self (15-foot cube), Self (15-foot cone)),
                # the effect originates from caster; targets in the blast area can be up to area_size + 15 ft away.
                area_match = re.search(r'(\d+)', self.lower_range)
                max_reach = (int(area_match.group(1)) + 15) if area_match else 30
                for t in self.targets:
                    if t == self.caster:
                        continue
                    has_coords = (self.caster.position_x != 0 or self.caster.position_y != 0 or t.position_x != 0 or t.position_y != 0)
                    if not has_coords:
                        continue
                    dist = self.caster.get_distance_to(t)
                    if dist > max_reach:
                        return self._refuse(f"{self.spell_name} affects an area originating from you up to {max_reach} ft away, but {t.get_name()} is {dist} ft away.")
            else:
                reach = self.caster.get_reach() if hasattr(self.caster, 'get_reach') else 5
                for t in self.targets:
                    if t == self.caster:
                        continue
                    has_coords = (self.caster.position_x != 0 or self.caster.position_y != 0 or t.position_x != 0 or t.position_y != 0)
                    if not has_coords:
                        continue
                    dist = self.caster.get_distance_to(t)
                    if self.lower_range == 'touch':
                        effective_reach = reach
                        if self.clean_spell_name == 'spare the dying':
                            if 'grave' in _get_subclass_name(self.caster) or _has_feature_named(self.caster, 'circle of mortality'):
                                effective_reach = 30
                        if dist > effective_reach:
                            if effective_reach > reach:
                                return self._refuse(f"{self.spell_name} (Circle of Mortality 30 ft range): {t.get_name()} is {dist} ft away. Move closer first!")
                            return self._refuse(f"{self.spell_name} is a Touch spell: {t.get_name()} is {dist} ft away (maximum reach is {reach} ft). Move closer first!")
                    else:
                        range_match = re.search(r'(\d+)', self.lower_range)
                        if range_match:
                            max_range = int(range_match.group(1)) * (5280 if 'mile' in self.lower_range else 1)
                            area_size = max(20, self.srd_area['size']) if self.srd_area else 20
                            allowed_dist = (max_range + area_size) if self.is_aoe_spell else max_range
                            if dist > allowed_dist:
                                return self._refuse(f"{self.spell_name} has a range of {max_range} ft, but {t.get_name()} is {dist} ft away.")

    def _check_cover(self):
        """Refuse targets behind total cover"""
        # 5e Line of Sight & Total Cover check for targeted spells
        # (Spells requiring a target cannot target a creature behind Total Cover)
        if not self.is_aoe_spell and not self.is_healing:
            for t in set(self.targets):
                if t.id == self.caster.id:
                    continue
                if self.caster.position_x is not None and t.position_x is not None:
                    is_touch_spell = 'touch' in self.lower_range
                    t_tiles = t.get_size_dimensions()['tiles'] if hasattr(t, 'get_size_dimensions') else 1
                    t_cover = get_attack_cover(
                        self.session.id or 0,
                        self.caster.position_x,
                        self.caster.position_y,
                        t.position_x,
                        t.position_y,
                        is_melee=is_touch_spell,
                        target_size_tiles=t_tiles,
                    )
                    if t_cover.get('has_total_cover'):
                        return self._refuse(f"{t.get_name()} has total cover behind {t_cover.get('source', 'an obstacle')} and cannot be targeted by {self.spell_name}.")

    def _check_features(self):
        """Check smites, and class features that change spells"""
        if self.rule_def.get('after_hit'):
            problem = smite_problem(self.session, self.caster, self.targets, self.rule_def, self.spell_name)
            if problem:
                return self._refuse(problem)

        try:
            self.spell_features = class_features.SpellFeatures(
                self.caster, self.spell_obj, self.spell_level, is_cantrip=self.spell_level == 0 or bool(self.spell_obj and self.spell_obj.level == 0),
                is_healing=bool(self.rule_def.get('healing') if self.is_srd_spell else self.is_healing), targets=self.targets,
                overchannel=self.request.data.get('overchannel'))
        except class_features.FeatureError as error:
            return self._refuse(str(error))

    def _offer_counterspell(self):
        """A Counterspell can stop the spell"""
        # 5e Counterspell Reaction Interception
        counter_req = self.request.data.get('counterspell') or (
            None if self.repeating or self.metamagic == 'subtle' else counterspell(self.session, self.caster, self.spell_level))
        if counter_req:
            counter_p_id = counter_req.get('participant_id')
            counter_slot = int(counter_req.get('slot_level', 3))
            try:
                counter_actor = self.session.participants.get(pk=counter_p_id)
                is_countered, c_details = resolve_counterspell(
                    counter_actor, self.caster, self.clean_spell_name, self.spell_level or 1, counter_slot
                )
                if is_countered:
                    # The spell fails and the action is wasted, but the slot isn't expended. Charges are.
                    if self.item:
                        fate = self.item.interrupt()
                        if fate:
                            lasting_spells._log(self.session, self.caster, fate)
                    if self.caster.participant_type == 'enemy':
                        self.caster.use_enemy_spell(self.spell_name)
                    if self.is_bonus_action:
                        self.caster.bonus_action_used = True
                        self.caster.save(update_fields=['bonus_action_used'])
                    else:
                        self.caster.action_used = True
                        self.caster.save(update_fields=['action_used'])

                    CombatAction.objects.create(
                        combat_session=self.session,
                        actor=counter_actor,
                        target=self.caster,
                        action_type='reaction',
                        attack_name='Counterspell',
                        is_reaction=True,
                        round_number=self.session.current_round,
                        turn_number=self.session.current_turn_index,
                        description=c_details['message']
                    )
                    return Response({
                        "countered": True,
                        "message": c_details['message'],
                        "counterspell": c_details
                    }, status=status.HTTP_200_OK)
            except CombatParticipant.DoesNotExist:
                pass

    def _read_scroll(self):
        """A spell of a higher level than the reader can cast takes an ability check"""
        text = self.item.misread() if self.item and not self.repeating else None
        if not text:
            return None
        if self.is_bonus_action:
            self.caster.bonus_action_used = True
        else:
            self.caster.action_used = True
            self.caster.attacks_remaining = 0
        self.caster.save(update_fields=['bonus_action_used', 'action_used', 'attacks_remaining'])
        CombatAction.objects.create(
            combat_session=self.session, actor=self.caster, action_type='spell', attack_name=self.spell_name, hit=False,
            round_number=self.session.current_round, turn_number=self.session.current_turn_index, description=text)
        return Response({"fizzled": True, "message": text})

    def _dispel_magic(self):
        """Dispel Magic ends spells instead of having an effect of its own"""
        target = self.targets[0]
        dispelled, d_details = resolve_dispel_magic(self.caster, target, self.spell_level or 3)
        # Consume slot
        if self.item:
            self._spend_slot()
        elif self.caster.character and hasattr(self.caster.character, 'stats') and self.caster.character.stats:
            stats = self.caster.character.stats
            level_str = str(self.spell_level or 3)
            if not stats.expended_spell_slots:
                stats.expended_spell_slots = {}
            stats.expended_spell_slots[level_str] = stats.expended_spell_slots.get(level_str, 0) + 1
            stats.save(update_fields=['expended_spell_slots'])
        self.caster.action_used = True
        self.caster.save(update_fields=['action_used'])

        act = CombatAction.objects.create(
            combat_session=self.session,
            actor=self.caster,
            target=target,
            action_type='spell',
            attack_name='Dispel Magic',
            round_number=self.session.current_round,
            turn_number=self.session.current_turn_index,
            description=d_details['message']
        )
        return Response({
            "message": d_details['message'],
            "dispelled": dispelled,
            "details": d_details,
            "target_buffs": target.get_active_buffs(),
            "action": CombatActionSerializer(act).data
        }, status=status.HTTP_200_OK)

    def _start_concentration(self):
        """Concentrate on the spell, which ends an earlier one"""
        # Handle concentration
        if self.requires_concentration and not self.repeating:
            if self.caster.is_concentrating and self.caster.concentration_spell == self.spell_name:
                lasting_spells.end_for_caster(self.caster)
                self.caster.refresh_from_db(fields=['feature_uses'])
            elif self.caster.is_concentrating:
                try:
                    remove_caster_concentration_buffs(self.caster)
                except Exception:
                    pass
            self.caster.is_concentrating = True
            self.caster.concentration_spell = self.spell_name
            self.caster.save(update_fields=['is_concentrating', 'concentration_spell'])
            lasting_spells.remember_cast(self.session, self.caster, self.spell_name, self.spell_level, self.primary_target)
            for t in self.targets:  # the end of the earlier spell may have changed them
                if t is not self.caster:
                    t.refresh_from_db()

    def _magic_missile(self):
        """Magic Missile, from the first dart to the answer"""
        self._throw_missiles()
        self._use_action()

        # Description summary
        if len(self.target_results) == 1:
            desc = self.combat_actions[0].description
        else:
            total_all_dmg = sum(tr["damage"] for tr in self.target_results)
            desc = f"{self.caster.get_name()} casts Magic Missile, firing {self.missile_count} darts across {len(self.target_results)} targets for {total_all_dmg} force damage total"
        desc = ' '.join([desc, *(f"[{note}]" for note in self.spell_features.after(damaged=True, healed_others=False))])

        self._spend_slot()
        return self._missile_answer(desc)

    def _throw_missiles(self):
        """The darts at each target. They always hit, unless a Shield stops them."""
        # Group darts by unique target maintaining order
        target_darts = {}
        for t in self.targets:
            if t.id not in target_darts:
                target_darts[t.id] = {"target": t, "dart_rolls": []}
            # 5e: Each dart deals 1d4 + 1 force damage
            roll_dmg = self.spell_features.roll("1d4+1", calculate_damage("1d4+1", 0, False)[0])
            if t is self.targets[0] and not any(d["dart_rolls"] for d in target_darts.values()):
                roll_dmg += self.spell_features.bonus  # one damage roll
            target_darts[t.id]["dart_rolls"].append(roll_dmg)

        for tid, tdata in target_darts.items():
            t = tdata["target"]
            dart_rolls = tdata["dart_rolls"]
            darts_count = len(dart_rolls)
            is_shielded = has_active_shield(t)

            if is_shielded:
                t_damage = 0
                concentration_broken = False
                dart_word = "dart" if darts_count == 1 else "darts"
                t_desc = f"{self.caster.get_name()} casts Magic Missile at {t.get_name()}, but a Shield spell absorbs all {darts_count} {dart_word}! (0 damage)"
            else:
                t_damage = sum(dart_rolls)
                _new_hp, concentration_broken = t.take_damage(t_damage, damage_type='force')
                t_damage = t.last_damage_dealt
                rolls_breakdown = " + ".join(str(r) for r in dart_rolls)
                dart_word = "dart" if darts_count == 1 else "darts"
                t_desc = f"{self.caster.get_name()} casts Magic Missile, striking {t.get_name()} with {darts_count} {dart_word} for {t_damage} force damage! ({rolls_breakdown})"

            t_resistance_info = getattr(t, 'last_resistance_info', None)
            if not is_shielded:
                t_desc += t.resistance_note()

            self.target_results.append({
                "target_id": t.id,
                "target_name": t.get_name(),
                "target_hp": t.current_hp,
                "darts_count": darts_count,
                "dart_rolls": dart_rolls,
                "save_roll": None,
                "save_total": None,
                "save_success": None,
                "damage": t_damage,
                "healing": 0,
                "shield_negated": is_shielded,
                "concentration_broken": concentration_broken,
                "condition_applied": None,
                "condition_immune": None,
                "post_effects": [],
                "resistance_info": t_resistance_info,
            })

            act = CombatAction.objects.create(
                combat_session=self.session,
                actor=self.caster,
                target=t,
                action_type='spell',
                attack_name='Magic Missile',
                damage_amount=t_damage if t_damage > 0 else None,
                round_number=self.session.current_round,
                turn_number=self.session.current_turn_index,
                description=t_desc
            )
            self.combat_actions.append(act)

    def _missile_answer(self, desc):
        """The answer for the website after Magic Missile"""
        first_tr = self.target_results[0] if self.target_results else {}
        return Response({
            "message": desc,
            "spell_name": self.spell_name,
            "spell_level": self.spell_level,
            "is_bonus_action": self.is_bonus_action,
            "target": self.primary_target.get_name() if self.primary_target else None,
            "target_id": self.primary_target.id if self.primary_target else None,
            "target_hp": self.primary_target.current_hp if self.primary_target else None,
            "target_results": self.target_results,
            "is_healing": False,
            "healing_amount": 0,
            "save_type": None,
            "save_dc": None,
            "save_roll": None,
            "save_total": None,
            "save_success": None,
            "damage": first_tr.get("damage", 0),
            "condition_applied": None,
            "concentration_started": False,
            "action": CombatActionSerializer(self.combat_actions[0]).data if self.combat_actions else None,
            "session": self._session_data()
        })

    def _power_word_kill(self):
        """Power Word Kill: death for a creature with 100 hit points or fewer, damage for others"""
        target = self.targets[0]
        target_hp = target.current_hp or 0
        killed = target_hp <= 100
        if killed:
            damage = target_hp
            target.take_damage(damage, damage_type='psychic', is_critical=False)
            desc = f"💀 {self.caster.get_name()} utters Power Word Kill! {target.get_name()} ({target_hp} HP ≤ 100) dies instantly!"
        else:
            damage, _ = calculate_damage('12d12', 0, False)
            target.take_damage(damage, damage_type='psychic', is_critical=False)
            desc = f"{self.caster.get_name()} utters Power Word Kill! {target.get_name()} ({target_hp} HP > 100) takes {damage} psychic damage."
        return self._finish_power_word(
            'Power Word Kill', target, desc, {"killed": killed, "damage": damage}, damage_amount=damage)

    def _power_word_stun(self):
        """Power Word Stun: stuns a creature with 150 hit points or fewer"""
        target = self.targets[0]
        target_hp = target.current_hp or 0
        stunned = target_hp <= 150
        if stunned:
            immune = False
            try:
                c_stun = Condition.objects.filter(name__iexact='stunned').first()
                if c_stun:
                    immune = not target.apply_condition(c_stun)
            except Exception:
                pass
            desc = f"⚡ {self.caster.get_name()} speaks Power Word Stun! {target.get_name()} ({target_hp} HP ≤ 150) is stunned!"
            if immune:
                stunned = False
                desc = f"🛡️ {self.caster.get_name()} speaks Power Word Stun, but {target.get_name()} is immune to being stunned!"
        else:
            desc = f"{self.caster.get_name()} speaks Power Word Stun on {target.get_name()}, but they have {target_hp} HP (>150 HP) and are unaffected!"
        return self._finish_power_word(
            'Power Word Stun', target, desc,
            {"stunned": stunned, "condition_applied": "stunned" if stunned else None})

    def _finish_power_word(self, name, target, desc, result, **log_values):
        """Use up the action and the slot, and answer the website"""
        if self.is_bonus_action:
            self.caster.bonus_action_used = True
            self.caster.save(update_fields=['bonus_action_used'])
        else:
            self.caster.action_used = True
            self.caster.save(update_fields=['action_used'])

        if self.caster.character and hasattr(self.caster.character, 'stats') and self.caster.character.stats:
            if self.spell_level and self.spell_level > 0 and not self.is_ritual:
                stats = self.caster.character.stats
                level_str = str(self.spell_level)
                if not stats.expended_spell_slots:
                    stats.expended_spell_slots = {}
                stats.expended_spell_slots[level_str] = stats.expended_spell_slots.get(level_str, 0) + 1
                stats.save(update_fields=['expended_spell_slots'])
        elif self.caster.participant_type == 'enemy':
            self.caster.use_enemy_spell(self.spell_name)

        act = CombatAction.objects.create(
            combat_session=self.session,
            actor=self.caster,
            target=target,
            action_type='spell',
            attack_name=name,
            round_number=self.session.current_round,
            turn_number=self.session.current_turn_index,
            description=desc,
            **log_values
        )
        return Response({
            "message": desc,
            "spell_name": self.spell_name,
            "spell_level": self.spell_level,
            "target": target.get_name(),
            "target_id": target.id,
            "target_hp": target.current_hp,
            "target_results": [{
                "target_id": target.id,
                "target_name": target.get_name(),
                "target_hp": target.current_hp,
                **result,
            }],
            "action": CombatActionSerializer(act).data,
            "session": self._session_data()
        }, status=status.HTTP_200_OK)

    def _choose_affected(self):
        """Healing spells, and areas that spare their caster"""
        healing_spell_names = {'cure wounds', 'healing word', 'prayer of healing', 'mass cure wounds', 'heal', 'mass heal'}
        if self.is_healing or self.clean_spell_name in healing_spell_names:
            self.is_healing = True

        # For offensive AoE spells (e.g. Thunderwave, Burning Hands, Cone of Cold),
        # exclude caster from being targeted or damaged by their own blast
        helps_caster = self.clean_spell_name == 'calm emotions' or (
            self.is_srd_spell and not (self.rule_def.get('damage') or self.rule_def.get('save_type')))
        if self.is_aoe_spell and not self.is_healing and not helps_caster:
            self.targets = [t for t in self.targets if t.id != self.caster.id]

    def _find_caster_level(self):
        """The level that decides how strong a cantrip is, and the spell's own level"""
        # Resolve fallbacks for save_type, damage_string, and damage_type from spell rules if not provided
        # 5e Cantrip scaling based on character level / CR & Leveled Spell Upcasting
        self.caster_lvl = 1
        if self.caster.character:
            self.caster_lvl = self.caster.character.level or 1
        elif self.caster.resolve_enemy():
            cr_val = self.caster.resolve_enemy().challenge_rating or 1
            try:
                self.caster_lvl = int(float(cr_val))
            except (ValueError, TypeError):
                self.caster_lvl = 1
        elif hasattr(self.caster, 'character_level') and self.caster.character_level:
            self.caster_lvl = self.caster.character_level
        elif hasattr(self.caster, 'level') and self.caster.level:
            self.caster_lvl = self.caster.level

        self.is_a_cantrip = (self.spell_level == 0) or is_cantrip(self.clean_spell_name) or (self.spell_obj and self.spell_obj.level == 0)
        self.base_lvl = get_spell_base_level(self.clean_spell_name, spell_obj=self.spell_obj, aoe_template=self.aoe_template)

    def _work_out_damage(self):
        """The dice, the saving throw and the type of damage or healing"""
        self.damage2 = self.hit_damage = None
        self.waits_in_area = False  # nothing happens to creatures in a Web until their turn
        if self.is_srd_spell:
            self._use_official_rules()
        elif not self.damage_string:
            self._find_damage()
        else:
            self._scale_damage()
        self._fill_gaps()

    def _use_official_rules(self):
        """Damage and saving throw from the official rules"""
        srd_cast = cast_settings(
            self.rule_def, self.spell_level, self.caster_lvl, self.request.data.get('damage_type_name'),
        )
        if self.clean_spell_name == 'true strike':
            srd_cast.update(true_strike_damage(self.caster, self.caster_lvl))
        elif self.clean_spell_name == 'spiritual weapon':
            srd_cast['damage_string'] = ''  # the weapon that appears makes the attack
        self.save_type = srd_cast['save_type']
        self.half_on_save = srd_cast['half_on_save']
        self.is_healing = srd_cast['is_healing']
        self.damage_string = srd_cast['damage_string']
        self.spell_damage_type = srd_cast['damage_type']
        self.damage2, self.hit_damage = srd_cast['damage2'], srd_cast['hit_damage']
        self.waits_in_area = self.clean_spell_name in lasting_spells.NOTHING_WHEN_CAST or (
            self.clean_spell_name in lasting_spells.GIVE_AN_ACTION and not self.repeating)
        if self.waits_in_area:
            self.save_type = self.damage_string = ''
            if self.clean_spell_name == "dragon's breath":
                self.targets = []  # nobody is breathed at yet
        if self.rule_def.get('burst') and self.primary_target:
            self.targets = self.targets + caught_in_burst(self.session, self.primary_target, self.rule_def['burst_radius'], self.targets)

    def _find_damage(self):
        """Damage or healing from the rules, when the request has none"""
        if self.aoe_template and self.aoe_template.get('base_damage'):
            base_formula = self.aoe_template['base_damage']
            if self.is_a_cantrip:
                self.damage_string = scale_cantrip_damage(base_formula, self.caster_lvl)
            else:
                self.damage_string = scale_upcast_spell_damage(self.clean_spell_name, base_formula, self.base_lvl, self.spell_level)
        elif self.rule_def.get('damage'):
            base_formula = self.rule_def['damage'].split()[0]
            if self.is_a_cantrip:
                self.damage_string = scale_cantrip_damage(base_formula, self.caster_lvl)
            else:
                self.damage_string = scale_upcast_spell_damage(self.clean_spell_name, base_formula, self.base_lvl, self.spell_level)
        elif self.rule_def.get('healing'):
            base_formula = self.rule_def['healing'].split()[0]
            self.damage_string = scale_upcast_spell_damage(self.clean_spell_name, base_formula, self.base_lvl, self.spell_level)
        elif self.spell_obj and self.spell_obj.damage_progression.first():
            base_formula = self.spell_obj.damage_progression.first().damage_dice
            if self.is_a_cantrip:
                self.damage_string = scale_cantrip_damage(base_formula, self.caster_lvl)
            else:
                self.damage_string = scale_upcast_spell_damage(self.clean_spell_name, base_formula, self.base_lvl, self.spell_level)

    def _scale_damage(self):
        """Strengthen the damage that was sent for a higher level or slot"""
        if self.is_a_cantrip and self.caster_lvl >= 5:
            # If an unscaled 1-die cantrip formula (e.g. "1d10") was passed, scale it to match character level
            self.damage_string = scale_cantrip_damage(self.damage_string, self.caster_lvl)
        elif not self.is_a_cantrip and self.spell_level:
            if int(self.spell_level) > self.base_lvl:
                self.damage_string = scale_upcast_spell_damage(self.clean_spell_name, self.damage_string, self.base_lvl, self.spell_level)

    def _fill_gaps(self):
        """Saving throw and damage type from the rules, when the request has none"""
        if not self.save_type and not self.is_srd_spell:
            if self.aoe_template and self.aoe_template.get('save_type'):
                self.save_type = self.aoe_template['save_type'].upper()
            elif self.rule_def.get('save_type'):
                self.save_type = self.rule_def['save_type'].upper()
        if not self.spell_damage_type and not self.is_srd_spell:
            if self.aoe_template and self.aoe_template.get('damage_type'):
                self.spell_damage_type = self.aoe_template['damage_type']
            elif self.rule_def.get('damage_type'):
                self.spell_damage_type = self.rule_def['damage_type']
        if self.save_type and not self.save_dc:
            self.save_dc = self.caster.get_spell_save_dc() or 13

    def _plan_attacks(self):
        """Spells such as Fire Bolt need an attack roll, and some make several attacks"""
        self.spell_attack = attack_kind(self.caster, self.rule_def, self.clean_spell_name) if self.targets and not self.is_healing and not self.waits_in_area else None
        self.shard = self.hit_damage if self.spell_attack else None  # Ice Knife: the attack is for the shard, not the burst
        self.attack_formula = self.shard[0] if self.shard else self.damage_string
        attack_count = 1
        if self.spell_attack:
            attack_count, self.attack_formula = split_attacks(self.clean_spell_name, self.attack_formula, self.spell_level)
            self.attack_shares = share_attacks(attack_count, [self.primary_target] if self.shard else self.targets)

    def _roll_damage(self):
        """Roll damage or healing once, for everyone it affects"""
        self.base_damage = 0
        base_formula = self.attack_formula if self.spell_attack and not self.shard else self.damage_string
        if base_formula:
            if self.metamagic == 'empowered':
                m_dice = re.match(r'(\d+)d(\d+)', base_formula.strip())
                if m_dice:
                    d_count, d_sides = int(m_dice.group(1)), int(m_dice.group(2))
                    initial_rolls = [random.randint(1, d_sides) for _ in range(d_count)]
                    cha_mod = self.caster.get_ability_modifier('CHA')
                    new_rolls, new_sum, emp_note = apply_empowered_spell_reroll(d_count, d_sides, cha_mod, initial_rolls)
                    self.base_damage = new_sum
                    self.empowered_annotation = emp_note
                else:
                    self.base_damage, _ = calculate_damage(base_formula, 0, False)
            else:
                self.base_damage, _ = calculate_damage(base_formula, 0, False)
            self.base_damage = self.spell_features.roll(base_formula, self.base_damage)
            if self.rule_def.get('damage_adds_modifier'):
                self.base_damage += spellcasting_modifier(self.caster)

    def _add_bonuses(self):
        """What the caster adds to the damage or healing"""
        # Caster-side damage bonuses, noted in every target's combat log line
        self.caster_rider_str = ""
        if self.spell_features.maximum and self.base_damage:
            self.caster_rider_str += f" [{'Supreme Healing' if self.is_healing else 'Overchannel'}: highest roll]"
        if self.spell_features.bonus and self.base_damage and not self.is_healing:
            self.base_damage += self.spell_features.bonus
            self.caster_rider_str += f" [{self.spell_features.bonus_name}: +{self.spell_features.bonus}]"

        # Sorcerer (Draconic Sorcery): Elemental Affinity adds CHA mod to matching elemental spell damage
        if self.damage_string and not self.is_healing and self.base_damage > 0:
            ea_bonus, ea_annot = apply_elemental_affinity_damage(self.caster, self.spell_damage_type, self.base_damage)
            if ea_bonus > 0:
                self.base_damage += ea_bonus
                self.caster_rider_str += f" [{ea_annot}]"

        if self.is_healing and self.rule_def.get('healing_adds_modifier'):
            self.base_damage += spellcasting_modifier(self.caster)
        self.damage2_roll = self.spell_features.roll(self.damage2[0], calculate_damage(self.damage2[0], 0, False)[0]) if self.damage2 else 0
        # Mass Heal has 700 hit points to give, to everyone in turn
        self.healing_pool = 700 if self.clean_spell_name == 'mass heal' else None
        if self.healing_pool or self.clean_spell_name == 'power word heal':
            self.is_healing = True

    def _log_without_target(self):
        """Log a spell that has no target"""
        act = CombatAction.objects.create(
            combat_session=self.session,
            actor=self.caster,
            target=None,
            action_type='spell',
            attack_name=self.spell_name,
            round_number=self.session.current_round,
            turn_number=self.session.current_turn_index,
            description=f"{self.caster.get_name()} casts {self.spell_name}"
        )
        self.combat_actions.append(act)

    def _make_area(self):
        """Fog, darkness and other areas that stay on the battlefield"""
        # 5E Persistent Ground & Environmental Spell Effects
        ongoing = {'name': self.clean_spell_name, 'concentration': True}  # Fog Cloud and Darkness
        # The website sends the middle of the area that the player aimed at
        aimed_x, aimed_y = self.request.data.get('area_x'), self.request.data.get('area_y')
        if isinstance(aimed_x, int) and isinstance(aimed_y, int):
            effect_origin_x, effect_origin_y = aimed_x, aimed_y
        elif self.primary_target:
            effect_origin_x, effect_origin_y = self.primary_target.position_x, self.primary_target.position_y
        else:
            effect_origin_x, effect_origin_y = self.caster.position_x, self.caster.position_y

        if self.clean_spell_name == 'fog cloud':
            EnvironmentalEffect.objects.create(
                combat_session=self.session,
                effect_type='weather',
                weather_type='heavy_fog',
                lighting_area_x=effect_origin_x,
                lighting_area_y=effect_origin_y,
                lighting_area_radius=20,
                caster=self.caster,
                spell=ongoing,
                description=f"Fog Cloud creates a 20-ft radius sphere of dense fog centered at ({effect_origin_x} ft, {effect_origin_y} ft) (Heavily Obscured)."
            )
        elif self.clean_spell_name == 'darkness':
            EnvironmentalEffect.objects.create(
                combat_session=self.session,
                effect_type='lighting',
                lighting_type='magical_darkness',
                lighting_area_x=effect_origin_x,
                lighting_area_y=effect_origin_y,
                lighting_area_radius=15,
                caster=self.caster,
                spell=ongoing,
                description=f"Magical Darkness shrouds a 15-ft radius sphere around ({effect_origin_x} ft, {effect_origin_y} ft)."
            )
        else:
            lasting_spells.start_area(
                self.session, self.caster, self.spell_name, self.spell_level, self.save_dc or self.caster.get_spell_save_dc() or 13,
                effect_origin_x, effect_origin_y, targets=[] if self.waits_in_area else self.targets,
                damage_type=self.spell_damage_type, choice=self.spell_choice)

    def _summon(self):
        """Creatures and objects that the spell brings to the fight"""
        self.summoned_entity = None
        if is_summoning_spell(self.clean_spell_name):
            target_pos_x = self.request.data.get('target_x') if self.request.data.get('target_x') is not None else self.request.data.get('position_x')
            target_pos_y = self.request.data.get('target_y') if self.request.data.get('target_y') is not None else self.request.data.get('position_y')
            if target_pos_x is None and self.primary_target and self.primary_target.id != self.caster.id:
                target_pos_x = self.primary_target.position_x
                target_pos_y = self.primary_target.position_y
            creature_choice = self.request.data.get('creature_choice') or self.spell_choice
            self.summoned_entity = spawn_summon(
                session=self.session,
                caster=self.caster,
                spell_name=self.clean_spell_name,
                position_x=target_pos_x,
                position_y=target_pos_y,
                creature_choice=creature_choice,
                spell_level=self.spell_level
            )
            # Spiritual Weapon: In 5e, makes an attack on the turn it is cast!
            if self.clean_spell_name == 'spiritual weapon' and self.primary_target and self.primary_target.id != self.caster.id:
                command_summon_action(
                    session=self.session,
                    caster=self.caster,
                    summon=self.summoned_entity,
                    command_type='attack',
                    target=self.primary_target,
                    is_dm_override=True
                )

    def _use_action(self):
        """Use up the caster's action or Bonus Action"""
        if self.free_action:
            pass
        elif self.is_bonus_action:
            self.caster.bonus_action_used = True
            self.caster.save(update_fields=['bonus_action_used'])
        else:
            self.caster.action_used = True
            if hasattr(self.caster, 'has_buff') and self.caster.has_buff('haste') and self.caster.attacks_remaining > 1:
                self.caster.attacks_remaining = 1
            else:
                self.caster.attacks_remaining = 0
            self.caster.save(update_fields=['action_used', 'attacks_remaining'])

    def _apply_features_after(self):
        """What class features do once the spell is cast"""
        if any(t.pk == self.caster.pk for t in self.targets):
            self.caster.refresh_from_db()  # the spell changed the caster too
        feature_notes = self.spell_features.after(
            damaged=any(tr['damage'] for tr in self.target_results),
            healed_others=any(tr['healing'] for tr in self.target_results if tr['target_id'] != self.caster.pk))
        if feature_notes and self.combat_actions:
            self.combat_actions[0].description += ''.join(f' [{note}]' for note in feature_notes)
            self.combat_actions[0].save(update_fields=['description'])

    def _describe(self):
        """One line about the whole spell"""
        # Action description summary
        if len(self.targets) > 1:
            total_dmg = sum(tr["damage"] for tr in self.target_results)
            total_heal = sum(tr["healing"] for tr in self.target_results)
            if self.is_healing:
                desc = f"{self.caster.get_name()} casts {self.spell_name} healing {len(self.targets)} targets for {total_heal} HP total"
            else:
                desc = f"{self.caster.get_name()} casts {self.spell_name} hitting {len(self.targets)} targets for {total_dmg} damage total"
        elif len(self.targets) == 1 and self.combat_actions:
            desc = self.combat_actions[0].description
        else:
            desc = f"{self.caster.get_name()} casts {self.spell_name}"
        return desc

    def _spend_slot(self):
        """Use up the charges of an item or the spell slot, first one made with Font of Magic"""
        if self.item:
            fate = None if self.repeating else self.item.pay()
            if fate:
                lasting_spells._log(self.session, self.caster, fate)
            return
        # Decrement player character spell slots (prefer consuming created slots from Font of Magic)
        if self.caster.character and hasattr(self.caster.character, 'stats') and self.caster.character.stats:
            if self.spell_level and self.spell_level > 0 and not self.is_ritual and not self.repeating:
                stats = self.caster.character.stats
                level_str = str(self.spell_level)
                created = stats.created_spell_slots or {}
                if int(created.get(level_str, 0)) > 0:
                    created[level_str] = int(created[level_str]) - 1
                    stats.created_spell_slots = created
                    stats.save(update_fields=['created_spell_slots'])
                else:
                    if not stats.expended_spell_slots or not isinstance(stats.expended_spell_slots, dict):
                        stats.expended_spell_slots = {}
                    current_used = stats.expended_spell_slots.get(level_str, 0)
                    stats.expended_spell_slots[level_str] = current_used + 1
                    stats.save(update_fields=['expended_spell_slots'])

        # Decrement enemy spell slots
        if self.caster.participant_type == 'enemy' and not self.repeating:
            self.caster.use_enemy_spell(self.spell_name)

    def _session_data(self):
        """The whole fight, read anew after the spell"""
        if hasattr(self.session, '_prefetched_objects_cache'):
            self.session._prefetched_objects_cache.clear()
        fresh_session = self.view.get_queryset().get(pk=self.session.pk)
        return self.view.get_serializer(fresh_session).data if hasattr(self.view, 'get_serializer') else CombatSessionSerializer(fresh_session).data

    def _response(self, desc):
        """The answer for the website"""
        first_tr = self.target_results[0] if self.target_results else {}
        return Response({
            "message": desc,
            "spell_name": self.spell_name,
            "spell_level": self.spell_level,
            "damage_string": self.damage_string,
            "is_bonus_action": self.is_bonus_action,
            "target": self.primary_target.get_name() if self.primary_target else None,
            "target_id": self.primary_target.id if self.primary_target else None,
            "target_hp": self.primary_target.current_hp if self.primary_target else None,
            "target_results": self.target_results,
            "is_healing": self.is_healing,
            "healing_amount": first_tr.get("healing", 0),
            "save_type": self.save_type if self.save_type else None,
            "save_dc": self.save_dc,
            "save_roll": first_tr.get("save_roll"),
            "save_total": first_tr.get("save_total"),
            "save_success": first_tr.get("save_success"),
            "hit": first_tr.get("hit"),
            "critical": first_tr.get("critical", False),
            "attack_rolls": first_tr.get("attack_rolls", []),
            "damage": first_tr.get("damage", 0),
            "damage_type": self.spell_damage_type,
            "condition_applied": first_tr.get("condition_applied"),
            "buff_applied": first_tr.get("buff_applied"),
            "concentration_started": self.requires_concentration,
            "metamagic": self.metamagic_applied,
            "metamagic_annotation": self.metamagic_annotation,
            "empowered_annotation": self.empowered_annotation,
            "sorcery_points": self.caster.get_sorcery_points(),
            "action": CombatActionSerializer(self.combat_actions[0]).data if self.combat_actions else None,
            "summon": CombatParticipantSerializer(self.summoned_entity).data if self.summoned_entity else None,
            "session": self._session_data()
        })


class SpellOnTarget:
    """What a spell does to one of its targets"""

    def __init__(self, cast, target):
        self.cast = cast
        self.session = cast.session
        self.caster = cast.caster
        self.target = target
        self.save_roll = None
        self.save_total = None
        self.save_success = None
        self.damage = 0
        self.healing = 0
        self.condition = None
        self.concentration_broken = False
        self.attack_rolls = []
        self.attack_hit = None  # stays None for spells without an attack roll
        self.shard_damage = None
        self.notes = self.cast.caster_rider_str
        # Each part of the damage is resisted on its own
        self.damage_parts = None

    def resolve(self):
        """Attack rolls, saving throw and damage, then everything else that comes with the spell"""
        cast = self.cast
        self._start_damage()
        if cast.spell_attack and self.target.pk in cast.attack_shares:
            self._attack()
        elif cast.spell_attack and not cast.shard:
            self.attack_hit = False  # there were fewer rays or beams than targets
            self.base_damage = 0
        elif cast.damage2:
            self.damage_parts = [(self.base_damage, cast.spell_damage_type), (cast.damage2_roll, cast.damage2[1])]
            self.base_damage += cast.damage2_roll
        self._adjust_damage()

        if cast.is_healing:
            self._heal()
        elif cast.rule_def.get('stabilizes_dying') or cast.clean_spell_name == 'spare the dying':
            self._stabilize()
        elif cast.save_type and cast.save_dc:
            self._save()
        elif self.base_damage > 0:
            self._take_damage()
        self._finish_damage()
        self._push()
        self._apply_effects()
        self._apply_buff()
        self._result()
        self._log()

    def _start_damage(self):
        """The damage that was rolled for everyone. Toll the Dead rolls more for a wounded target."""
        # Dedicated 5e Toll the Dead calculation (1d8 necrotic if uninjured, 1d12 necrotic if injured)
        if self.cast.clean_spell_name == 'toll the dead':
            dice_die = '1d12' if (self.target.current_hp is not None and self.target.max_hp is not None and self.target.current_hp < self.target.max_hp) else '1d8'
            t_formula = scale_cantrip_damage(dice_die, self.cast.caster_lvl)
            self.base_damage, _ = calculate_damage(t_formula, 0, False)
            if self.target == self.cast.primary_target or not self.cast.damage_string:
                self.cast.damage_string = t_formula
        else:
            self.base_damage = self.cast.base_damage

    def _attack(self):
        """Roll the attacks at this target"""
        self.attack_rolls = [
            roll_spell_attack(self.session, self.caster, self.target, self.cast.spell_attack, self.cast.clean_spell_name)
            for _ in range(self.cast.attack_shares[self.target.pk])
        ]
        hits = [a for a in self.attack_rolls if a['hit']]
        self.attack_hit = bool(hits)
        if self.cast.shard:
            self.shard_damage = sum(
                calculate_damage(self.cast.attack_formula, 0, a['critical'])[0] for a in hits)
            self.curse_parts = [part for a in hits for part in curse_damage(self.caster, self.target, a['critical'])]
        elif hits:
            amount = 0
            for a in hits:
                # The first hit of the spell uses the roll that metamagic and features already changed
                amount += self.cast.base_damage if self.cast.base_damage else self.cast.spell_features.roll(
                    self.cast.attack_formula, calculate_damage(self.cast.attack_formula, 0, False)[0])
                amount += critical_dice(self.cast.attack_formula) if a['critical'] else 0
                self.cast.base_damage = 0
            if self.cast.clean_spell_name == 'eldritch blast':
                ab_bonus, ab_annot = apply_agonizing_blast_bonus(self.caster, self.cast.clean_spell_name, len(hits))
                if ab_bonus > 0:
                    amount += ab_bonus
                    self.notes += f" [{ab_annot}]"
            self.damage_parts = [(amount, self.cast.spell_damage_type)]
            if self.cast.damage2:
                extra = self.cast.damage2_roll + (critical_dice(self.cast.damage2[0]) if hits[0]['critical'] else 0)
                self.damage_parts.append((extra, self.cast.damage2[1]))
            self.curse_parts = [part for a in hits for part in curse_damage(self.caster, self.target, a['critical'])]
            self.base_damage = sum(part[0] for part in self.damage_parts)
        else:
            self.curse_parts = []
            self.notes = ''
            # Acid Arrow splashes for half of its damage when it misses, and so do an Evoker's cantrips
            splashes = self.cast.clean_spell_name == 'acid arrow' or self.cast.spell_features.potent_cantrip
            self.base_damage = self.cast.base_damage // 2 if splashes else 0
            if self.cast.spell_features.potent_cantrip and self.base_damage:
                self.notes = ' [Potent Cantrip: half damage on a miss]'
        for curse_amount, curse_type, curse_name in self.curse_parts:
            if not self.cast.shard:
                self.damage_parts.append((curse_amount, curse_type))
                self.base_damage += curse_amount
            self.notes += f" [{curse_name}: +{curse_amount} {curse_type}]"

    def _adjust_damage(self):
        """Smites, and spells that heal a set amount"""
        if self.cast.rule_def.get('after_hit'):
            self.base_damage += smite_bonus(self.target, self.cast.spell_name)
        if self.cast.healing_pool is not None or self.cast.clean_spell_name == 'power word heal':
            missing = max(0, (self.target.max_hp or 0) - (self.target.current_hp or 0))
            self.base_damage = missing if self.cast.healing_pool is None else min(missing, self.cast.healing_pool)
            if self.cast.healing_pool is not None:
                self.cast.healing_pool -= self.base_damage

    def _heal(self):
        """Give hit points back"""
        if not can_heal_target(self.target, self.cast.spell_name):
            self.healing = 0
            c_type = self.target.get_creature_type() or 'undead'
            self.notes += f" [No effect on {c_type}]"
        else:
            has_circle_of_mortality = False
            if self.caster:
                has_circle_of_mortality = bool('grave' in _get_subclass_name(self.caster) or _has_feature_named(self.caster, 'circle of mortality'))

            is_max_healing = (hasattr(self.target, 'has_buff') and self.target.has_buff('beacon of hope')) or (has_circle_of_mortality and self.target.current_hp == 0)
            if is_max_healing and self.cast.damage_string:
                m_dice = re.match(r'(\d+)d(\d+)', self.cast.damage_string.strip())
                if m_dice:
                    max_val = int(m_dice.group(1)) * int(m_dice.group(2))
                    mod = self.caster.get_ability_modifier('WIS') if self.caster else 0
                    self.healing = max_val + mod
                    if has_circle_of_mortality and self.target.current_hp == 0:
                        self.notes += " [Circle of Mortality: Max Healing on 0 HP target!]"
                    else:
                        self.notes += " [Beacon of Hope: Max Healing!]"
                else:
                    self.healing = max(1, self.base_damage)
            elif self.cast.healing_pool is not None or self.cast.clean_spell_name == 'power word heal':
                self.healing = self.base_damage
            else:
                self.healing = max(1, self.base_damage)
            self.target.heal(self.healing)
            cured = cure_conditions(self.target, self.cast.spell_name)
            if cured:
                self.notes += f" [No longer {', '.join(cured)}]"

    def _stabilize(self):
        """Spare the Dying"""
        if self.target.current_hp == 0 and not self.target.is_dead():
            self.target.stabilize()
            self.notes += " [Stabilized at 0 HP]"
        else:
            self.notes += " [No effect: Target is not dying]"

    def _save(self):
        """The saving throw against the spell"""
        # Metamagic: Careful Spell auto-succeeds for chosen/friendly targets
        self.is_careful_protected = bool(self.cast.metamagic == 'careful' and (self.target.id in self.cast.careful_target_ids or self.target.participant_type == self.caster.participant_type))
        if self.target.pk in self.cast.spell_features.sculpted:
            self.save_roll = 20
            self.save_total = self.cast.save_dc + 5
            self.save_success = True
            self.notes += " [Sculpt Spells: protected]"
        elif self.is_careful_protected:
            self.save_roll = 20
            self.save_total = self.cast.save_dc + 5
            self.save_success = True
            self.notes += " [Careful Spell: Auto-Succeeded Save!]"
        elif is_auto_fail_save(self.target, self.cast.save_type):
            self.save_roll = 1
            save_mod = self.target.get_ability_modifier(self.cast.save_type)
            self.save_total = self.save_roll + save_mod
            self.save_success = False
        else:
            self._roll_save()

        if self.base_damage > 0:
            self._take_saved_damage()

    def _roll_save(self):
        """Roll the saving throw, with everything that helps or hinders it"""
        target_save_adv = save_advantage(self.target, self.cast.save_type.upper(), self.caster, magic=True)
        target_save_disadv = (
            class_features.takes_staggered(self.target) or self.cast.metamagic == 'heightened'
            or lasting_spells.save_hindered(self.target, self.cast.save_type))
        if self.cast.metamagic == 'heightened':
            self.notes += " [Heightened Spell: Disadvantage on Save]"
        if self.cast.save_type.upper() in ['INT', 'WIS', 'CHA'] and getattr(self.target, 'has_gnome_cunning', lambda: False)():
            target_save_adv = True
        if ('charm' in self.cast.clean_spell_name or 'hypnotic' in self.cast.clean_spell_name) and getattr(self.target, 'has_fey_ancestry', lambda: False)():
            target_save_adv = True
        if ('fear' in self.cast.clean_spell_name or 'fright' in self.cast.clean_spell_name) and getattr(self.target, 'has_brave_trait', lambda: False)():
            target_save_adv = True
        if (self.cast.spell_damage_type == 'poison' or 'poison' in self.cast.clean_spell_name) and getattr(self.target, 'has_dwarven_resilience', lambda: False)():
            target_save_adv = True
        if (self.cast.rule_def.get('condition') or '').lower() == 'poisoned' and self.target.resists_being_poisoned():
            target_save_adv = True
        if self.cast.save_type.upper() in ['WIS'] and hasattr(self.target, 'has_buff') and self.target.has_buff('beacon of hope'):
            target_save_adv = True

        self.save_roll, _ = roll_d20(advantage=target_save_adv, disadvantage=target_save_disadv, lucky=getattr(self.target, 'has_lucky_trait', lambda: False)())
        # A monster's modifier comes from its stat block
        save_mod = (self.target.get_ability_modifier if self.target.character else self.target.get_save_modifier)(self.cast.save_type)
        prof_bonus = self.target.character.proficiency_bonus if self.target.character else 2
        prof = self.target.is_proficient_in_save(self.cast.save_type)
        aura_bonus = getattr(self.target, 'get_aura_of_protection_bonus', lambda: 0)()
        magic_saves_bonus = self.target.get_magic_item_bonuses().get('to_saves', 0) if hasattr(self.target, 'get_magic_item_bonuses') else 0
        save_other_mods = aura_bonus + magic_saves_bonus
        if hasattr(self.target, 'has_buff') and self.target.has_buff('bless'):
            b_val = random.randint(1, 4)
            save_other_mods += b_val
            self.notes += f" [Bless (+{b_val})]"
        if hasattr(self.target, 'has_buff') and self.target.has_buff('bane'):
            bane_val = random.randint(1, 4)
            save_other_mods -= bane_val
            self.notes += f" [Bane (-{bane_val})]"
        t_exhaustion = getattr(self.target, 'get_exhaustion_level', lambda: 0)()
        self.save_total, _ = calculate_saving_throw(
            self.save_roll, save_mod, prof_bonus, prof,
            other_modifiers=save_other_mods,
            exhaustion_level=t_exhaustion
        )
        self.save_total, rescued = rescue_save(self.target, self.cast.save_type.upper(), self.save_roll, self.save_total, self.cast.save_dc)
        if rescued:
            self.notes += f" [{rescued}]"
        self.save_success = (self.save_total >= self.cast.save_dc)
        if not self.save_success and hasattr(self.target, 'check_legendary_resistance'):
            used_lr, self.save_success, lr_msg = self.target.check_legendary_resistance(self.cast.save_type, self.cast.save_dc, self.save_total)
            if used_lr:
                self.notes += " [Legendary Resistance Used!]"

    def _take_saved_damage(self):
        """Damage that depends on the saving throw"""
        share = class_features.damage_share(self.target, self.cast.save_type.upper(), self.save_success, self.cast.half_on_save)
        if self.save_success and self.cast.spell_features.potent_cantrip:
            share = 0.5
            self.notes += " [Potent Cantrip: half damage]"
        if self.target.pk in self.cast.spell_features.sculpted or (self.is_careful_protected and self.caster.uses_srd_5_2()):
            share = 0
        self.damage = int(self.base_damage * share)
        if self.damage_parts and share < 1:
            self.damage_parts = _split_half(self.damage_parts)
        if self.shard_damage:  # the shard hits before the burst
            self.damage_parts = [
                (self.shard_damage, self.cast.hit_damage[1]), (self.damage, self.cast.spell_damage_type),
                *(part[:2] for part in self.curse_parts),
            ]
            self.damage = sum(part[0] for part in self.damage_parts)
            self.notes += f" [{self.shard_damage} {self.cast.hit_damage[1]} from the hit]"
        if self.damage > 0:
            hp_left, self.concentration_broken = self.target.take_damage(
                self.damage, damage_type=self.cast.spell_damage_type, is_critical=False, damage_parts=self.damage_parts,
            )
            self._note_survival(hp_left)

    def _take_damage(self):
        """Damage without a saving throw"""
        self.damage = self.base_damage
        hp_left, self.concentration_broken = self.target.take_damage(
            self.damage, damage_type=self.cast.spell_damage_type, damage_parts=self.damage_parts,
            is_critical=any(a['critical'] for a in self.attack_rolls),
        )
        self._note_survival(hp_left)

    def _note_survival(self, hp_left):
        """Features that keep a creature standing, and those that reward the caster for a kill"""
        if getattr(self.target, 'last_relentless_endurance_triggered', False):
            self.notes += " [Relentless Endurance: Kept at 1 HP]"
        if getattr(self.target, 'last_relentless_rage_triggered', False):
            r_info = getattr(self.target, 'relentless_rage_details', {}) or {}
            self.notes += f" [Relentless Rage: Remained at 1 HP (DC {r_info.get('dc', 10)})]"
        if getattr(self.target, 'last_undead_fortitude_triggered', False):
            f_info = getattr(self.target, 'undead_fortitude_details', {}) or {}
            self.notes += f" [Undead Fortitude: Remained at 1 HP (DC {f_info.get('dc', 0)})]"
        if hp_left <= 0:
            thp_g = trigger_dark_ones_blessing(self.caster, self.target)
            if thp_g > 0:
                self.notes += f" [Dark One's Blessing: +{thp_g} Temp HP]"

    def _finish_damage(self):
        """What the target really took, and what that does"""
        # What the target really took, after resistances
        self.damage_dealt = self.target.last_damage_dealt if self.damage > 0 else 0
        self.resist_str = self.target.resistance_note() if self.damage > 0 else ''
        if self.cast.rule_def.get('heals_caster_half') and self.damage_dealt > 1:
            self.caster.heal(self.damage_dealt // 2)
            self.notes += f" [{self.caster.get_name()} regains {self.damage_dealt // 2} HP]"
        if self.cast.clean_spell_name == 'befuddlement' and self.save_success is False:
            self.target.add_buff('Befuddlement', caster_id=self.caster.id, concentration=False,
                       description="Can't cast spells or take the Magic action.")

    def _push(self):
        """Thunderwave and Repelling Blast push the target away"""
        # 5E Thunderwave & Repelling Blast Forced Movement: Push 10 feet away from caster
        self.pushed_str = ""
        is_repelling = (self.cast.clean_spell_name == 'eldritch blast' and self.damage > 0 and hasattr(self.caster, 'has_eldritch_invocation') and self.caster.has_eldritch_invocation('repelling_blast'))
        if ((self.cast.clean_spell_name == 'thunderwave' and self.save_success is False) or is_repelling) and self.target.is_active and self.target.current_hp > 0:
            dx = (self.target.position_x or 0) - (self.caster.position_x or 0)
            dy = (self.target.position_y or 0) - (self.caster.position_y or 0)
            dist = math.hypot(dx, dy)
            if dist == 0:
                dx, dy, dist = 1, 0, 1
            dir_x = 1 if dx > 0 else (-1 if dx < 0 else 0)
            dir_y = 1 if dy > 0 else (-1 if dy < 0 else 0)
            # SRD 5.2 5E: pushed 10 feet away (2 squares)
            if abs(dx) > abs(dy) * 1.5:
                step_x = dir_x * 10
                step_y = 0
            elif abs(dy) > abs(dx) * 1.5:
                step_x = 0
                step_y = dir_y * 10
            else:
                step_x = dir_x * 10
                step_y = dir_y * 10
            # Clamp strictly to battlefield grid boundaries [0, 45] ft cols, [0, 35] ft rows
            new_x = max(0, min(45, (self.target.position_x or 0) + step_x))
            new_y = max(0, min(35, (self.target.position_y or 0) + step_y))
            # Check if destination tile is already occupied by another active participant
            occ = self.session.participants.filter(
                position_x=new_x, position_y=new_y, is_active=True, current_hp__gt=0
            ).exclude(id=self.target.id).first()
            if occ:
                # If blocked at 10 ft, attempt 5 ft push
                half_x = max(0, min(45, (self.target.position_x or 0) + (step_x // 2)))
                half_y = max(0, min(35, (self.target.position_y or 0) + (step_y // 2)))
                occ_half = self.session.participants.filter(
                    position_x=half_x, position_y=half_y, is_active=True, current_hp__gt=0
                ).exclude(id=self.target.id).first()
                if not occ_half:
                    new_x, new_y = half_x, half_y
                else:
                    new_x, new_y = self.target.position_x, self.target.position_y

            if new_x != self.target.position_x or new_y != self.target.position_y:
                self.target.position_x = new_x
                self.target.position_y = new_y
                self.target.save(update_fields=['position_x', 'position_y'])
                try:
                    pos = self.target.position
                    pos.x = new_x
                    pos.y = new_y
                    pos.save()
                except Exception:
                    pass
                blast_source = "Repelling Blast" if is_repelling else "Thunderwave"
                self.pushed_str = f" and was blasted 10 ft away by {blast_source} to ({new_x} ft, {new_y} ft)"

    def _apply_effects(self):
        """Conditions and other effects of the spell"""
        # Apply spell post-effects (e.g. Shocking Grasp reaction prevention, Ray of Frost speed reduction)
        took_effect = not self.cast.waits_in_area and (
            self.save_success is False or (not self.cast.save_type and self.attack_hit is not False)
            or (self.cast.clean_spell_name == 'calm emotions' and self.target.participant_type == self.caster.participant_type))
        self.post_effects = apply_spell_post_effects(self.caster, self.target, self.cast.spell_name, hit_or_save_failed=took_effect)
        if self.post_effects:
            self.notes += f" [{' '.join(self.post_effects)}]"

        # Auto-apply conditions from spell (if not healing, and save failed or no save)
        self.condition = None
        if not self.cast.is_healing and took_effect:
            if self.cast.clean_spell_name == 'sleep':
                self.condition = put_to_sleep(self.target, self.cast.save_dc)
            else:
                self.condition = auto_apply_condition_from_spell(self.target, self.cast.spell_name)
            if self.condition and self.cast.clean_spell_name != 'sleep' and not lasting_spells.gives_condition_for_long(self.cast.spell_name):
                ConditionApplication.objects.create(
                    participant=self.target,
                    condition=self.condition,
                    applied_round=self.session.current_round,
                    applied_turn=self.session.current_turn_index,
                    duration_type='round',
                    duration_rounds=1,
                    expires_at_round=self.session.current_round + 1,
                    source_type='spell',
                    source_name=self.cast.spell_name
                )

        if took_effect and self.cast.is_srd_spell:
            lasting_spells.add_effect(
                self.session, self.caster, self.target, self.cast.spell_name, self.cast.spell_level, self.cast.save_dc or self.caster.get_spell_save_dc() or 13, self.condition,
                choice=self.cast.spell_choice)
            special = lasting_spells.special_effect(
                self.session, self.caster, self.target, self.cast.spell_name, self.cast.spell_choice, self.cast.spell_level,
                self.cast.save_dc or self.caster.get_spell_save_dc() or 13)
            self.notes += f" [{special}]" if special else ''
        elif self.cast.clean_spell_name == 'ray of enfeeblement' and self.save_success:
            self.target.feature_uses = {**(self.target.feature_uses or {}), 'weakened_by': self.caster.pk}
            self.target.save(update_fields=['feature_uses'])
        if self.cast.clean_spell_name == 'earthquake' and took_effect and self.target.is_concentrating:
            lasting_spells.lose_concentration(self.target)
            self.concentration_broken = True

    def _apply_buff(self):
        """Buffs such as Bless and Shield of Faith"""
        self.buff_applied = None
        if is_buff_spell(self.cast.spell_name):
            # You mark or curse the target, and it's you who then deals more damage to it
            buffed = self.caster if self.cast.clean_spell_name in ('hex', "hunter's mark") else self.target
            self.buff_applied = apply_buff_to_target(self.caster, buffed, self.cast.spell_name, spell_level=self.cast.spell_level)
            if buffed is not self.target:
                self.caster.feature_uses[QUARRY_KEYS[self.cast.clean_spell_name]] = self.target.id
                self.caster.save(update_fields=['feature_uses'])

    def _result(self):
        """This target's part of the answer for the website"""
        resistance_info = getattr(self.target, 'last_resistance_info', None)
        self.condition_immune = getattr(self.target, 'last_condition_immune', None)

        self.cast.target_results.append({
            "target_id": self.target.id,
            "target_name": self.target.get_name(),
            "target_hp": self.target.current_hp,
            "position_x": self.target.position_x,
            "position_y": self.target.position_y,
            "pushed": bool(self.pushed_str),
            "save_roll": self.save_roll,
            "save_total": self.save_total,
            "save_success": self.save_success,
            "hit": self.attack_hit,
            "critical": any(a['critical'] for a in self.attack_rolls),
            "attack_rolls": [
                {key: a[key] for key in ('roll', 'total', 'ac', 'hit', 'critical', 'text')} for a in self.attack_rolls
            ],
            "damage": self.damage_dealt,
            "healing": self.healing,
            "concentration_broken": self.concentration_broken,
            "condition_applied": self.condition.name if self.condition else None,
            "buff_applied": self.buff_applied['name'] if self.buff_applied else None,
            "condition_immune": self.condition_immune,
            "post_effects": self.post_effects,
            "resistance_info": resistance_info,
        })

    def _description(self):
        """The line for the combat log"""
        # Create individual action log
        condition_str = ""
        if self.condition:
            condition_str = f" [{self.condition.name.capitalize()} applied]"
        elif self.condition_immune:
            condition_str = f" [IMMUNE to {self.condition_immune}!]"

        buff_str = ""
        if self.buff_applied:
            buff_str = f" [Buff: {self.buff_applied['name']}]"

        if self.buff_applied:
            desc = f"{self.caster.get_name()} casts {self.cast.spell_name} on {self.target.get_name()}, granting {self.buff_applied['name']}!{buff_str}{self.notes}"
        elif self.cast.is_healing:
            desc = f"{self.caster.get_name()} casts {self.cast.spell_name} on {self.target.get_name()}, restoring {self.healing} HP{condition_str}{self.notes}"
        elif self.damage > 0:
            save_str = f" (rolled {self.save_total} vs DC {self.cast.save_dc} - {'SAVED' if self.save_success else 'FAILED'})" if self.cast.save_type else ""
            dmg_type_str = f" {self.cast.spell_damage_type}" if self.cast.spell_damage_type else ""
            desc = f"{self.caster.get_name()} casts {self.cast.spell_name} on {self.target.get_name()} for {self.damage_dealt}{dmg_type_str} damage{save_str}{self.pushed_str}{self.resist_str}{condition_str}{self.notes}"
        elif self.attack_hit is False and not self.cast.save_type:
            desc = f"{self.caster.get_name()} casts {self.cast.spell_name} on {self.target.get_name()} and misses{self.notes}"
        else:
            save_str = f" (rolled {self.save_total} vs DC {self.cast.save_dc} - SAVED, 0 damage)" if self.cast.save_type else ""
            desc = f"{self.caster.get_name()} casts {self.cast.spell_name} on {self.target.get_name()}{save_str}{self.pushed_str}{condition_str}{self.notes}"

        if self.attack_rolls:
            desc += f" [Attack: {'; '.join(a['text'] for a in self.attack_rolls)}]"
        return desc

    def _log(self):
        """Write the spell to the combat log"""
        # The log has room for one roll, so with several it's the best one
        shown = max(self.attack_rolls, key=lambda a: (a['hit'], a['critical'], a['total'])) if self.attack_rolls else {}

        act = CombatAction.objects.create(
            combat_session=self.session,
            actor=self.caster,
            target=self.target,
            action_type='spell',
            attack_name=self.cast.spell_name,
            attack_roll=shown.get('roll'),
            attack_modifier=shown.get('modifier'),
            attack_total=shown.get('total'),
            hit=self.attack_hit,
            critical=shown.get('critical', False),
            is_advantage=shown.get('advantage', False),
            is_disadvantage=shown.get('disadvantage', False),
            damage_amount=self.damage_dealt if self.damage > 0 else None,
            save_type=self.cast.save_type if self.cast.save_type else None,
            save_dc=self.cast.save_dc,
            save_roll=self.save_roll,
            save_success=self.save_success,
            round_number=self.session.current_round,
            turn_number=self.session.current_turn_index,
            description=self._description()
        )
        self.cast.combat_actions.append(act)
