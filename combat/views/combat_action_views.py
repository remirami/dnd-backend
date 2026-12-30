"""
Combat Action Views - Core combat action endpoints.

Contains the CombatActionMixin with attack, cast_spell, and saving_throw actions.
"""
import logging
import random

from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response

from combat import lasting_spells
from combat.feature_actions import FeatureUse
from combat.models import CombatAction, CombatParticipant, CombatSession
from combat.serializers import CombatActionSerializer, CombatParticipantSerializer, CombatSessionSerializer
from combat.spell_casting import SpellCast
from combat.utils import calculate_damage, calculate_saving_throw, roll_d20
from combat.weapon_attacks import WeaponAttack

logger = logging.getLogger('combat')


class CombatActionMixin:
    """Mixin providing core combat actions: attack, cast_spell, saving_throw."""

    @action(detail=True, methods=['post'])
    def attack(self, request, pk=None):
        """Make an attack"""
        return WeaponAttack(self, request, self.get_object()).resolve()

    @action(detail=True, methods=['post'])
    def cast_spell(self, request, pk=None):
        """Cast a spell"""
        return SpellCast(self, request, self.get_object()).resolve()

    @action(detail=True, methods=['post'])
    def saving_throw(self, request, pk=None):
        """Make a saving throw"""
        session = self.get_object()
        
        if session.status != 'active':
            return Response(
                {"error": "Combat is not active"},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        participant_id = request.data.get('participant_id')
        save_type = request.data.get('save_type')
        save_dc = request.data.get('save_dc')
        advantage = request.data.get('advantage', False)
        disadvantage = request.data.get('disadvantage', False)
        
        if not all([participant_id, save_type, save_dc]):
            return Response(
                {"error": "Missing required fields: participant_id, save_type, save_dc"},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        save_dc = int(save_dc)
        
        try:
            participant = session.participants.get(pk=participant_id)
        except CombatParticipant.DoesNotExist:
            return Response(
                {"error": "Participant not found in combat"},
                status=status.HTTP_404_NOT_FOUND
            )
        
        # Gnome Cunning: Advantage on mental saves vs magic
        from combat.srd_class_triggers import rescue_save, save_advantage
        save_adv = advantage or save_advantage(participant, save_type.upper())
        disadvantage = disadvantage or lasting_spells.save_hindered(participant, save_type)
        if save_type.upper() in ['INT', 'WIS', 'CHA'] and getattr(participant, 'has_gnome_cunning', lambda: False)():
            save_adv = True
        
        # Haste: Advantage on DEX saves
        if save_type.upper() == 'DEX' and hasattr(participant, 'has_buff') and participant.has_buff('haste'):
            save_adv = True

        # Beacon of Hope: Advantage on WIS saves
        if save_type.upper() == 'WIS' and hasattr(participant, 'has_buff') and participant.has_buff('beacon of hope'):
            save_adv = True
        
        roll, roll_breakdown = roll_d20(advantage=save_adv, disadvantage=disadvantage, lucky=getattr(participant, 'has_lucky_trait', lambda: False)())
        proficiency = participant.is_proficient_in_save(save_type)
        # A monster's modifier comes from its stat block
        ability_mod = (participant.get_ability_modifier if participant.character else participant.get_save_modifier)(save_type)
        aura_bonus = getattr(participant, 'get_aura_of_protection_bonus', lambda: 0)()
        magic_saves_bonus = participant.get_magic_item_bonuses().get('to_saves', 0) if hasattr(participant, 'get_magic_item_bonuses') else 0
        proficiency_bonus = participant.character.proficiency_bonus if participant.character else 2
        p_exhaustion = getattr(participant, 'get_exhaustion_level', lambda: 0)()
        save_total, save_breakdown = calculate_saving_throw(
            roll, ability_mod, proficiency_bonus, proficiency,
            other_modifiers=aura_bonus + magic_saves_bonus,
            exhaustion_level=p_exhaustion
        )

        # Bless buff: add +1d4 to saving throws
        bless_save_bonus = 0
        if hasattr(participant, 'has_buff') and participant.has_buff('bless'):
            bless_save_bonus = random.randint(1, 4)
            save_total += bless_save_bonus

        # Bane debuff: subtract 1d4 from saving throws
        bane_save_penalty = 0
        if hasattr(participant, 'has_buff') and participant.has_buff('bane'):
            bane_save_penalty = random.randint(1, 4)
            save_total -= bane_save_penalty

        # Resistance buff: add +1d4 to saving throws
        resistance_save_bonus = 0
        if hasattr(participant, 'has_buff') and participant.has_buff('resistance'):
            resistance_save_bonus = random.randint(1, 4)
            save_total += resistance_save_bonus

        save_total, rescued = rescue_save(participant, save_type.upper(), roll, save_total, save_dc)
        save_success = save_total >= save_dc
        used_legendary_res = False
        lr_msg = ""
        if not save_success and hasattr(participant, 'check_legendary_resistance'):
            used_lr, save_success, lr_msg = participant.check_legendary_resistance(save_type, save_dc, save_total)
            if used_lr:
                used_legendary_res = True

        save_desc = f"{participant.get_name()} makes a {save_type} saving throw (rolled {save_total} vs DC {save_dc} - {'SUCCESS' if save_success else 'FAILED'})"
        if lr_msg:
            save_desc += f". {lr_msg}"
        if rescued:
            save_desc += f". {rescued}"
        
        # Create combat action
        combat_action = CombatAction.objects.create(
            combat_session=session,
            actor=participant,
            action_type='other',
            save_type=save_type,
            save_dc=save_dc,
            save_roll=roll,
            save_success=save_success,
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=save_desc
        )
        
        return Response({
            "message": save_desc,
            "save_type": save_type,
            "roll": roll,
            "save_total": save_total,
            "save_dc": save_dc,
            "save_success": save_success,
            "used_legendary_resistance": used_legendary_res,
            "breakdown": {
                "roll": roll_breakdown,
                "save": save_breakdown
            },
            "action": CombatActionSerializer(combat_action).data
        })

    @action(detail=True, methods=['post'])
    def font_of_magic(self, request, pk=None):
        """
        Font of Magic: Convert spell slot to sorcery points, or create a spell slot.
        Payload:
        - participant_id: ID of the participant (Sorcerer)
        - action_type: 'convert_slot' (slot -> points) or 'create_slot' (points -> slot)
        - slot_level: 1 to 5 (or 1 to 9 for convert)
        - dm_override: optional bool
        """
        session = self.get_object()
        if session.status != 'active':
            return Response({"error": "Combat is not active"}, status=status.HTTP_400_BAD_REQUEST)

        participant_id = request.data.get('participant_id') or request.data.get('caster_id')
        action_type = request.data.get('action_type')
        slot_level = request.data.get('slot_level')
        dm_override = request.data.get('dm_override', False)

        if not participant_id or not action_type or slot_level is None:
            return Response(
                {"error": "Missing required fields: participant_id, action_type, slot_level"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            slot_level = int(slot_level)
        except (ValueError, TypeError):
            return Response({"error": "slot_level must be an integer"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            participant = session.participants.get(pk=participant_id)
        except CombatParticipant.DoesNotExist:
            return Response({"error": "Participant not found"}, status=status.HTTP_404_NOT_FOUND)

        if not participant.is_active:
            return Response({"error": "Participant is not active"}, status=status.HTTP_400_BAD_REQUEST)

        current = session.get_current_participant()
        if not dm_override and current != participant:
            return Response({"error": f"It is not {participant.get_name()}'s turn"}, status=status.HTTP_400_BAD_REQUEST)

        # 5e: Font of Magic conversion requires a Bonus Action
        if not dm_override and participant.bonus_action_used:
            return Response({"error": f"{participant.get_name()} has already used their bonus action this turn"}, status=status.HTTP_400_BAD_REQUEST)

        from combat.sorcery import convert_slot_to_sorcery_points, create_slot_from_sorcery_points, get_sorcery_points_info

        if action_type == 'convert_slot':
            success, points_gained, msg = convert_slot_to_sorcery_points(participant, slot_level)
            if not success:
                return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        elif action_type == 'create_slot':
            success, cost, msg = create_slot_from_sorcery_points(participant, slot_level)
            if not success:
                return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        else:
            return Response({"error": f"Invalid action_type: '{action_type}'. Use 'create_slot' or 'convert_slot'."}, status=status.HTTP_400_BAD_REQUEST)

        participant.bonus_action_used = True
        participant.save(update_fields=['bonus_action_used'])

        # Create CombatAction log
        act = CombatAction.objects.create(
            combat_session=session,
            actor=participant,
            action_type='special',
            attack_name='Font of Magic',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=f"✨ {participant.get_name()} used Font of Magic: {msg}"
        )

        sp_info = get_sorcery_points_info(participant)
        spell_slots = {}
        expended_spell_slots = {}
        created_spell_slots = {}
        if participant.character and hasattr(participant.character, 'stats') and participant.character.stats:
            spell_slots = participant.character.stats.spell_slots
            expended_spell_slots = participant.character.stats.expended_spell_slots
            created_spell_slots = participant.character.stats.created_spell_slots

        return Response({
            "message": msg,
            "action_type": action_type,
            "slot_level": slot_level,
            "sorcery_points": sp_info,
            "spell_slots": spell_slots,
            "expended_spell_slots": expended_spell_slots,
            "created_spell_slots": created_spell_slots,
            "bonus_action_used": participant.bonus_action_used,
            "action": CombatActionSerializer(act).data
        })

    @action(detail=True, methods=['post'])
    def use_item(self, request, pk=None):
        """
        Use an item/consumable in combat (e.g. Potion of Healing).
        Standard 5e: Consumes Action, heals drinker or target ally.
        """
        session = self.get_object()
        if session.status != 'active':
            return Response({"error": "Combat is not active"}, status=status.HTTP_400_BAD_REQUEST)
        
        participant_id = request.data.get('participant_id')
        target_id = request.data.get('target_id')
        item_name = request.data.get('item_name', 'Potion of Healing')
        
        try:
            user_part = session.participants.get(id=participant_id)
        except CombatParticipant.DoesNotExist:
            return Response({"error": "Participant not found"}, status=status.HTTP_404_NOT_FOUND)
        
        is_thief = hasattr(user_part, 'is_thief') and user_part.is_thief()
        use_fast_hands = bool(request.data.get('as_bonus_action') or (is_thief and (user_part.action_used or request.data.get('use_fast_hands'))))

        if use_fast_hands:
            if not is_thief and not (user_part.feature_uses and user_part.feature_uses.get('has_fast_hands')):
                return Response({"error": "Only Thief Rogues with Fast Hands can use items as a bonus action."}, status=status.HTTP_400_BAD_REQUEST)
            if user_part.bonus_action_used:
                return Response({"error": f"{user_part.get_name()} has already used their bonus action this turn."}, status=status.HTTP_400_BAD_REQUEST)
        else:
            if user_part.action_used or user_part.attacks_remaining <= 0:
                if is_thief and not user_part.bonus_action_used:
                    use_fast_hands = True
                else:
                    return Response({"error": f"{user_part.get_name()} has already used their action this turn."}, status=status.HTTP_400_BAD_REQUEST)
        
        # Target defaults to self
        if not target_id or int(target_id) == user_part.id:
            target = user_part
        else:
            try:
                target = session.participants.get(id=target_id)
            except CombatParticipant.DoesNotExist:
                target = user_part
        
        # Validate target
        if target.participant_type == 'enemy':
            return Response({"error": "Cannot use beneficial supplies on a hostile enemy."}, status=status.HTTP_400_BAD_REQUEST)
        if target.current_hp <= 0 and target.death_save_failures >= 3:
            return Response({"error": "Target is deceased. Simple potions cannot revive the dead."}, status=status.HTTP_400_BAD_REQUEST)
        
        # Roll healing based on potion type (Standard 5e formulas)
        lower_name = item_name.lower()
        if 'healing' not in lower_name:
            return Response({"error": f"{item_name} can't be used in a fight yet."}, status=status.HTTP_400_BAD_REQUEST)
        if 'supreme' in lower_name:
            heal_amount = sum(random.randint(1, 4) for _ in range(10)) + 20
        elif 'superior' in lower_name:
            heal_amount = sum(random.randint(1, 4) for _ in range(8)) + 8
        elif 'greater' in lower_name:
            heal_amount = sum(random.randint(1, 4) for _ in range(4)) + 4
        else:
            # Standard Potion of Healing: 2d4 + 2
            heal_amount = random.randint(1, 4) + random.randint(1, 4) + 2
            
        old_hp = target.current_hp
        target.heal(heal_amount)
        actual_healed = target.current_hp - old_hp
        
        # Consume Action or Bonus Action (Fast Hands)
        if use_fast_hands:
            user_part.bonus_action_used = True
            user_part.save(update_fields=['bonus_action_used'])
        else:
            user_part.action_used = True
            user_part.attacks_remaining = 0
            user_part.save(update_fields=['action_used', 'attacks_remaining'])
        
        # Consume from inventory if character owns this item
        if user_part.character:
            tier = next((t for t in ('supreme', 'superior', 'greater') if t in lower_name), None)
            potions = user_part.character.character_items.filter(item__name__icontains='healing', item__consumable__isnull=False)
            if tier:
                ci = potions.filter(item__name__icontains=tier).first()
            else:
                ci = potions.exclude(item__name__iregex='supreme|superior|greater').first()
            if ci:
                if ci.quantity > 1:
                    ci.quantity -= 1
                    ci.save(update_fields=['quantity'])
                else:
                    ci.delete()
        
        # Log action
        action_prefix = "Fast Hands (Bonus Action): " if use_fast_hands else ""
        desc = (
            f"{action_prefix}{user_part.get_name()} drinks a {item_name}, restoring {heal_amount} HP."
            if user_part.id == target.id else
            f"{action_prefix}{user_part.get_name()} administers a {item_name} to {target.get_name()}, restoring {heal_amount} HP."
        )
        combat_action = CombatAction.objects.create(
            combat_session=session,
            actor=user_part,
            target=target,
            action_type='item',
            attack_name=item_name,
            damage_amount=heal_amount,
            hit=True,
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc
        )
        
        return Response({
            "message": desc,
            "heal_amount": heal_amount,
            "actual_healed": actual_healed,
            "target_hp": target.current_hp,
            "action": CombatActionSerializer(combat_action).data
        })

    @action(detail=True, methods=['post'])
    def use_feature(self, request, pk=None):
        """
        Use a class feature or racial trait in combat (e.g. Lay on Hands, Second Wind).
        """
        return FeatureUse(request, self.get_object()).resolve()


    @action(detail=True, methods=['post'])
    def move(self, request, pk=None):
        """
        Move a combat participant on the tactical battle grid.
        POST /api/combat/sessions/{id}/move/
        Request body: { "participant_id": 1, "target_x": 15, "target_y": 10 }
        """
        session = self.get_object()
        if session.status != 'active':
            return Response({"error": "Combat is not active."}, status=status.HTTP_400_BAD_REQUEST)
        
        participant_id = request.data.get('participant_id')
        target_x = request.data.get('target_x')
        target_y = request.data.get('target_y')
        
        if participant_id is None or target_x is None or target_y is None:
            return Response({"error": "participant_id, target_x, and target_y are required."}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            participant = session.participants.get(id=participant_id)
        except CombatParticipant.DoesNotExist:
            return Response({"error": "Participant not found."}, status=status.HTTP_404_NOT_FOUND)
        
        if not participant.is_active or participant.current_hp <= 0:
            return Response({"error": f"{participant.get_name()} is defeated and cannot move."}, status=status.HTTP_400_BAD_REQUEST)
        
        if participant.is_incapacitated():
            return Response({"error": f"{participant.get_name()} is {participant.get_incapacitating_condition()} and cannot move."}, status=status.HTTP_400_BAD_REQUEST)

        if participant.grappled_by_id:
            grappler_name = participant.grappled_by.get_name() if participant.grappled_by else "another creature"
            return Response({"error": f"{participant.get_name()} is grappled by {grappler_name} and cannot move (speed 0)."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            target_x = int(target_x)
            target_y = int(target_y)
        except (ValueError, TypeError):
            return Response({"error": "target_x and target_y must be integers."}, status=status.HTTP_400_BAD_REQUEST)

        # Snap to 5-ft grid
        target_x = round(target_x / 5.0) * 5
        target_y = round(target_y / 5.0) * 5

        from combat.battlefield import is_tile_solid
        mover_tiles = participant.get_size_dimensions()['tiles'] if hasattr(participant, 'get_size_dimensions') else 1

        # Check full footprint of mover (arena bounds, solid obstacles, and other combatant occupancy)
        for ox in range(mover_tiles):
            for oy in range(mover_tiles):
                cx = target_x + ox * 5
                cy = target_y + oy * 5
                if cx < 0 or cx > 45 or cy < 0 or cy > 35:
                    return Response({
                        "error": f"Creature footprint extends out of arena bounds at ({cx} ft, {cy} ft)."
                    }, status=status.HTTP_400_BAD_REQUEST)
                if is_tile_solid(session.id or 0, cx // 5, cy // 5):
                    return Response({
                        "error": f"Creature footprint overlaps an impassable solid obstacle at ({cx} ft, {cy} ft)."
                    }, status=status.HTTP_400_BAD_REQUEST)
                if session.participants.filter(position_x=cx, position_y=cy, is_active=True, current_hp__gt=0).exclude(id=participant.id).exists():
                    return Response({
                        "error": f"Destination square at ({cx} ft, {cy} ft) is already occupied."
                    }, status=status.HTTP_400_BAD_REQUEST)


        # Calculate tile-by-tile path cost on the 5e grid (accounting for difficult terrain & obstacles)
        from combat.battlefield import calculate_tile_path
        path_cost, move_path = calculate_tile_path(
            session, participant, participant.position_x, participant.position_y, target_x, target_y
        )

        if path_cost == float('inf'):
            return Response({
                "error": "Destination is blocked by an obstacle or impassable terrain."
            }, status=status.HTTP_400_BAD_REQUEST)

        if path_cost == 0:
            return Response({
                "message": f"{participant.get_name()} is already at ({target_x}, {target_y})",
                "participant": CombatParticipantSerializer(participant).data,
                "distance_moved": 0
            })

        rem_movement = participant.movement_remaining
        if path_cost > rem_movement:
            return Response({
                "error": f"Not enough movement. Path requires {path_cost} ft (due to difficult terrain or obstacles), but {participant.get_name()} only has {rem_movement} ft remaining."
            }, status=status.HTTP_400_BAD_REQUEST)

        dist_moved = path_cost

        # Check Opportunity Attacks along the actual path traveled
        free_movement = (participant.feature_uses or {}).get('free_movement') or 0
        from combat.srd_class_triggers import evades_opportunity_attacks
        moves_freely = path_cost <= free_movement  # such as after Withdraw: it doesn't provoke
        is_disengaged = moves_freely or bool(participant.feature_uses and participant.feature_uses.get('disengaged'))
        oa_results = []
        mover_fell_unconscious = False
        mover_halted_by_sentinel = False
        halt_tile = None

        enemies = session.participants.filter(
            is_active=True,
            current_hp__gt=0
        ).exclude(participant_type=participant.participant_type)

        for enemy in enemies:
            if not enemy.can_use_reaction() or enemy.is_incapacitated():
                continue
            if (enemy.feature_uses or {}).get('no_opportunity_attacks'):  # Staggering Blow
                continue

            # 5e Rules: A creature grappled by the mover is being dragged along and does not get an Opportunity Attack against the grappler
            if participant.is_grappling and (enemy.grappled_by_id == participant.id or enemy in participant.grappling_targets.all()):
                continue

            # Sentinel: Disengage does NOT prevent opportunity attacks from a Sentinel
            if is_disengaged and not (hasattr(enemy, 'has_sentinel') and enemy.has_sentinel()):
                continue

            enemy_x = enemy.position_x
            enemy_y = enemy.position_y
            provoked = False
            provoke_step = -1
            from combat.feats_and_invocations import check_polearm_entry_provocation, apply_sentinel_opportunity_hit
            for step_idx in range(len(move_path) - 1):
                step_from = move_path[step_idx]
                step_to = move_path[step_idx + 1]
                d_from = max(abs(step_from[0] - enemy_x), abs(step_from[1] - enemy_y))
                d_to = max(abs(step_to[0] - enemy_x), abs(step_to[1] - enemy_y))
                if d_from <= 5 and d_to > 5:
                    provoked = True
                    provoke_step = step_idx
                    break
                # Polearm Master: Enter weapon reach provokes opportunity attack
                if check_polearm_entry_provocation(participant, enemy, step_from, step_to):
                    provoked = True
                    provoke_step = step_idx
                    break

            if provoked:
                enemy.use_reaction()
                # Execute Opportunity Attack
                raw_d20, _ = roll_d20(disadvantage=evades_opportunity_attacks(participant))
                atk_bonus = 2
                dmg_str = "1d6+2"
                dmg_rolls = []
                resolved_enemy = enemy.resolve_enemy()
                if resolved_enemy:
                    melee_act = resolved_enemy.actions.filter(attack_type='melee_weapon').first()
                    if melee_act:
                        atk_bonus = melee_act.attack_bonus or 2
                        dmg_rolls = list(melee_act.damage_rolls.all())
                elif enemy.character and enemy.character.stats:
                    atk_bonus = enemy.character.stats.strength_modifier + 2
                
                total_atk = raw_d20 + atk_bonus
                target_ac = participant.calculate_effective_ac() if hasattr(participant, 'calculate_effective_ac') else participant.armor_class
                hit = (total_atk >= target_ac or raw_d20 == 20) and raw_d20 != 1
                
                damage_dealt = 0
                desc_extra = ""
                if hit:
                    crit = raw_d20 == 20
                    weapon = enemy.get_equipped_weapon('main_hand')
                    # Each type is resisted on its own
                    parts = [
                        (calculate_damage(d.formula, critical=crit)[0], d.damage_type) for d in dmg_rolls
                    ] or [(calculate_damage(dmg_str, critical=crit)[0], weapon.damage_type if weapon else None)]
                    participant.take_damage(
                        max(1, sum(amount for amount, _ in parts)), damage_type=parts[0][1], damage_parts=parts)
                    damage_dealt = participant.last_damage_dealt
                    desc_extra = participant.resistance_note()
                    if participant.current_hp <= 0:
                        mover_fell_unconscious = True
                    # Sentinel: Speed becomes 0 on hit
                    if hasattr(enemy, 'has_sentinel') and enemy.has_sentinel():
                        sentinel_applied, sentinel_msg = apply_sentinel_opportunity_hit(participant, enemy)
                        if sentinel_applied:
                            desc_extra += f" {sentinel_msg}"
                            mover_halted_by_sentinel = True
                            if 0 <= provoke_step < len(move_path):
                                halt_tile = move_path[provoke_step]
                
                desc = f"⚠️ Opportunity Attack! {enemy.get_name()} strikes at {participant.get_name()}: rolled {total_atk} vs AC {target_ac} ({'HIT for ' + str(damage_dealt) + ' dmg' if hit else 'MISSED'}).{desc_extra}"
                CombatAction.objects.create(
                    combat_session=session,
                    actor=enemy,
                    target=participant,
                    action_type='opportunity_attack',
                    hit=hit,
                    damage_amount=damage_dealt,
                    round_number=session.current_round,
                    turn_number=session.current_turn_index,
                    description=desc
                )
                oa_results.append({
                    "attacker": enemy.get_name(),
                    "hit": hit,
                    "attack_roll": total_atk,
                    "damage": damage_dealt,
                    "target_hp_remaining": participant.current_hp,
                    "description": desc
                })
                if mover_fell_unconscious or mover_halted_by_sentinel:
                    break

        # If mover was dropped to 0 HP by an opportunity attack, they collapse at their original tile
        # If halted by Sentinel, they stop at the tile where they were intercepted
        if mover_halted_by_sentinel and not mover_fell_unconscious:
            halt_x, halt_y = halt_tile if halt_tile else (participant.position_x, participant.position_y)
            participant.position_x = halt_x
            participant.position_y = halt_y
            participant.save(update_fields=['position_x', 'position_y'])
            desc = f"{participant.get_name()}'s speed was reduced to 0 by Sentinel! Movement halted at ({halt_x} ft, {halt_y} ft)."
        elif not mover_fell_unconscious:
            participant.position_x = target_x
            participant.position_y = target_y
            if moves_freely:
                participant.feature_uses['free_movement'] = free_movement - dist_moved
            else:
                participant.movement_used += dist_moved
            participant.save(update_fields=['position_x', 'position_y', 'movement_used', 'feature_uses'])
            desc = f"{participant.get_name()} moved {dist_moved} ft to ({target_x} ft, {target_y} ft)."

            # 5e Grapple: Drag the grappled victim along with the grappler
            if participant.is_grappling:
                for victim in participant.grappling_targets.filter(is_active=True):
                    candidate_tiles = []
                    if len(move_path) >= 2:
                        candidate_tiles.append(move_path[-2])
                    for dx in [0, -5, 5]:
                        for dy in [0, -5, 5]:
                            if dx == 0 and dy == 0:
                                continue
                            candidate_tiles.append((target_x + dx, target_y + dy))

                    dragged_pos = None
                    for cx, cy in candidate_tiles:
                        if 0 <= cx <= 45 and 0 <= cy <= 35:
                            if not is_tile_solid(session.id or 0, cx // 5, cy // 5):
                                occ = session.participants.filter(
                                    position_x=cx, position_y=cy, is_active=True, current_hp__gt=0
                                ).exclude(id__in=[participant.id, victim.id]).exists()
                                if not occ:
                                    dragged_pos = (cx, cy)
                                    break

                    if dragged_pos:
                        victim.position_x = dragged_pos[0]
                        victim.position_y = dragged_pos[1]
                        victim.save(update_fields=['position_x', 'position_y'])
                        desc += f" Dragging {victim.get_name()} to ({dragged_pos[0]} ft, {dragged_pos[1]} ft)."
        else:
            participant.movement_used += 5
            participant.save(update_fields=['movement_used', 'current_hp', 'is_active'])
            desc = f"{participant.get_name()} attempted to move {dist_moved} ft but was struck down by an opportunity attack at ({participant.position_x} ft, {participant.position_y} ft)!"

        CombatAction.objects.create(
            combat_session=session,
            actor=participant,
            target=participant,
            action_type='move',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc
        )
        end = (participant.position_x, participant.position_y)
        lasting_spells.after_move(
            session, participant, move_path[:move_path.index(end) + 1] if end in move_path else [])

        # Refetch fresh session from DB so serialized participants contain updated coordinates
        fresh_session = CombatSession.objects.prefetch_related(
            'participants',
            'participants__conditions',
            'actions',
        ).get(id=session.id)

        return Response({
            "message": desc,
            "participant": CombatParticipantSerializer(participant).data,
            "opportunity_attacks": oa_results,
            "session": CombatSessionSerializer(fresh_session).data
        })

    @action(detail=True, methods=['post'])
    def dash(self, request, pk=None):
        """
        Take the Dash action.
        POST /api/combat/sessions/{id}/dash/
        Payload: { "participant_id": 1 }
        """
        session = self.get_object()
        if session.status != 'active':
            return Response({"error": "Combat is not active."}, status=status.HTTP_400_BAD_REQUEST)
        
        participant_id = request.data.get('participant_id')
        try:
            participant = session.participants.get(id=participant_id)
        except CombatParticipant.DoesNotExist:
            return Response({"error": "Participant not found."}, status=status.HTTP_404_NOT_FOUND)
        
        if participant.action_used or participant.attacks_remaining <= 0:
            return Response({"error": f"{participant.get_name()} has already used their action this turn."}, status=status.HTTP_400_BAD_REQUEST)
        
        if hasattr(participant, 'has_buff') and participant.has_buff('haste') and participant.attacks_remaining > 1:
            participant.attacks_remaining -= 1
        else:
            participant.action_used = True
            participant.attacks_remaining = 0
        if not participant.feature_uses:
            participant.feature_uses = {}
        participant.feature_uses['dash_active'] = True
        participant.save(update_fields=['action_used', 'attacks_remaining', 'feature_uses'])

        desc = f"{participant.get_name()} takes the Dash action, doubling their movement speed for this turn (+{participant.speed} ft)!"
        CombatAction.objects.create(
            combat_session=session,
            actor=participant,
            target=participant,
            action_type='dash',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc
        )

        fresh_session = CombatSession.objects.prefetch_related('participants', 'participants__conditions', 'actions').get(id=session.id)
        return Response({
            "message": desc,
            "participant": CombatParticipantSerializer(participant).data,
            "session": CombatSessionSerializer(fresh_session).data
        })

    @action(detail=True, methods=['post'])
    def disengage(self, request, pk=None):
        """
        Take the Disengage action.
        POST /api/combat/sessions/{id}/disengage/
        Payload: { "participant_id": 1 }
        """
        session = self.get_object()
        if session.status != 'active':
            return Response({"error": "Combat is not active."}, status=status.HTTP_400_BAD_REQUEST)
        
        participant_id = request.data.get('participant_id')
        try:
            participant = session.participants.get(id=participant_id)
        except CombatParticipant.DoesNotExist:
            return Response({"error": "Participant not found."}, status=status.HTTP_404_NOT_FOUND)
        
        if participant.action_used or participant.attacks_remaining <= 0:
            return Response({"error": f"{participant.get_name()} has already used their action this turn."}, status=status.HTTP_400_BAD_REQUEST)
        
        if hasattr(participant, 'has_buff') and participant.has_buff('haste') and participant.attacks_remaining > 1:
            participant.attacks_remaining -= 1
        else:
            participant.action_used = True
            participant.attacks_remaining = 0
        if not participant.feature_uses:
            participant.feature_uses = {}
        participant.feature_uses['disengaged'] = True
        participant.save(update_fields=['action_used', 'attacks_remaining', 'feature_uses'])

        desc = f"{participant.get_name()} takes the Disengage action! Their movement will not provoke opportunity attacks for the rest of this turn."
        CombatAction.objects.create(
            combat_session=session,
            actor=participant,
            target=participant,
            action_type='disengage',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc
        )

        fresh_session = CombatSession.objects.prefetch_related('participants', 'participants__conditions', 'actions').get(id=session.id)
        return Response({
            "message": desc,
            "participant": CombatParticipantSerializer(participant).data,
            "session": CombatSessionSerializer(fresh_session).data
        })

    @action(detail=True, methods=['post'])
    def dodge(self, request, pk=None):
        """
        Take the Dodge action.
        POST /api/combat/sessions/{id}/dodge/
        Payload: { "participant_id": 1 }
        """
        session = self.get_object()
        if session.status != 'active':
            return Response({"error": "Combat is not active."}, status=status.HTTP_400_BAD_REQUEST)
        
        participant_id = request.data.get('participant_id')
        try:
            participant = session.participants.get(id=participant_id)
        except CombatParticipant.DoesNotExist:
            return Response({"error": "Participant not found."}, status=status.HTTP_404_NOT_FOUND)
        
        if participant.action_used or participant.attacks_remaining <= 0:
            return Response({"error": f"{participant.get_name()} has already used their action this turn."}, status=status.HTTP_400_BAD_REQUEST)
        
        participant.action_used = True
        participant.attacks_remaining = 0
        if not participant.feature_uses:
            participant.feature_uses = {}
        participant.feature_uses['dodge_active'] = True
        participant.save(update_fields=['action_used', 'attacks_remaining', 'feature_uses'])

        desc = f"{participant.get_name()} takes the Dodge action! Attacks against them have disadvantage until the start of their next turn."
        CombatAction.objects.create(
            combat_session=session,
            actor=participant,
            target=participant,
            action_type='dodge',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc
        )

        fresh_session = CombatSession.objects.prefetch_related('participants', 'participants__conditions', 'actions').get(id=session.id)
        return Response({
            "message": desc,
            "participant": CombatParticipantSerializer(participant).data,
            "session": CombatSessionSerializer(fresh_session).data
        })

    @action(detail=True, methods=['post'])
    def set_altitude(self, request, pk=None):
        """
        Change flying altitude or take off / land.
        POST /api/combat/sessions/{id}/set_altitude/
        Payload: { "participant_id": 1, "altitude": 30 }
        """
        session = self.get_object()
        if session.status != 'active':
            return Response({"error": "Combat is not active."}, status=status.HTTP_400_BAD_REQUEST)

        participant_id = request.data.get('participant_id')
        target_altitude = request.data.get('altitude')

        if target_altitude is None:
            return Response({"error": "altitude is required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            target_altitude = max(0, int(target_altitude))
        except (ValueError, TypeError):
            return Response({"error": "altitude must be a non-negative integer."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            participant = session.participants.get(id=participant_id)
        except CombatParticipant.DoesNotExist:
            return Response({"error": "Participant not found."}, status=status.HTTP_404_NOT_FOUND)

        if not participant.is_active or participant.current_hp <= 0:
            return Response({"error": f"{participant.get_name()} is defeated and cannot fly."}, status=status.HTTP_400_BAD_REQUEST)

        if participant.is_incapacitated():
            return Response({"error": f"{participant.get_name()} is {participant.get_incapacitating_condition()} and cannot fly."}, status=status.HTTP_400_BAD_REQUEST)

        if participant.grappled_by:
            return Response({"error": f"{participant.get_name()} is grappled and cannot fly (speed 0)."}, status=status.HTTP_400_BAD_REQUEST)

        # Check fly speed
        fly_speed = participant.get_fly_speed()
        if target_altitude > 0 and fly_speed <= 0 and not participant.can_fly():
            return Response({"error": f"{participant.get_name()} does not have a flying speed or spell."}, status=status.HTTP_400_BAD_REQUEST)

        current_alt = participant.altitude or 0
        alt_change = abs(target_altitude - current_alt)

        if alt_change > 0:
            if alt_change > participant.movement_remaining:
                return Response(
                    {"error": f"Changing altitude by {alt_change} ft exceeds remaining movement ({participant.movement_remaining} ft)."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            participant.movement_used += alt_change

        old_alt = participant.altitude or 0
        participant.altitude = target_altitude
        participant.is_flying = (target_altitude > 0)
        participant.save(update_fields=['altitude', 'is_flying', 'movement_used'])

        if target_altitude == 0:
            desc = f"{participant.get_name()} descends and touches down on the ground."
        elif old_alt == 0:
            desc = f"🛫 {participant.get_name()} takes flight and ascends to {target_altitude} ft!"
        else:
            direction = "ascends" if target_altitude > old_alt else "descends"
            desc = f"🛫 {participant.get_name()} {direction} to an altitude of {target_altitude} ft."

        CombatAction.objects.create(
            combat_session=session,
            actor=participant,
            action_type='move',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc
        )

        fresh_session = CombatSession.objects.prefetch_related('participants', 'participants__conditions', 'actions').get(id=session.id)
        return Response({
            "message": desc,
            "participant": CombatParticipantSerializer(participant).data,
            "session": CombatSessionSerializer(fresh_session).data
        })

    @action(detail=True, methods=['post'])
    def stabilize(self, request, pk=None):
        """Administer first aid to stabilize an unconscious, dying participant (DC 10 Medicine check)."""
        session = self.get_object()
        if session.status != 'active':
            return Response(
                {"error": "Combat is not active"},
                status=status.HTTP_400_BAD_REQUEST
            )

        data = request.data
        healer_id = data.get('healer_id') or data.get('actor_id')
        target_id = data.get('target_id')

        if not healer_id or not target_id:
            return Response(
                {"error": "Both healer_id and target_id are required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            healer = session.participants.get(pk=healer_id)
            target = session.participants.get(pk=target_id)
        except CombatParticipant.DoesNotExist:
            return Response(
                {"error": "Healer or target participant not found in combat."},
                status=status.HTTP_404_NOT_FOUND
            )

        if not healer.is_active or healer.current_hp <= 0:
            return Response(
                {"error": f"{healer.get_name()} is defeated and cannot stabilize others."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if healer.is_incapacitated():
            return Response(
                {"error": f"{healer.get_name()} is {healer.get_incapacitating_condition()} and cannot take actions."},
                status=status.HTTP_400_BAD_REQUEST
            )

        is_dm_override = data.get('dm_override', False)
        current = session.get_current_participant()
        if not is_dm_override and current != healer:
            return Response(
                {"error": f"It is not {healer.get_name()}'s turn."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not is_dm_override and healer.action_used:
            return Response(
                {"error": f"{healer.get_name()} has already used their action this turn."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if target.is_dead():
            return Response(
                {"error": f"{target.get_name()} is dead and cannot be stabilized."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if target.current_hp > 0:
            return Response(
                {"error": f"{target.get_name()} has {target.current_hp} HP and does not need stabilization."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if target.is_stable():
            return Response(
                {"error": f"{target.get_name()} is already stable."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Reach check: Touch/adjacent (5 ft or healer reach)
        has_coords = (healer.position_x is not None and healer.position_y is not None and
                      target.position_x is not None and target.position_y is not None and
                      (healer.position_x != 0 or healer.position_y != 0 or target.position_x != 0 or target.position_y != 0))
        if has_coords:
            dist = healer.get_distance_to(target)
            reach = healer.get_reach() if hasattr(healer, 'get_reach') else 5
            if dist > reach:
                return Response(
                    {"error": f"{target.get_name()} is {dist} ft away. You must be within reach ({reach} ft) to administer first aid."},
                    status=status.HTTP_400_BAD_REQUEST
                )

        # Check for Healer's Kit
        # In 5e SRD, using a Healer's Kit automatically succeeds at stabilizing without rolling a Medicine check.
        use_healers_kit = data.get('use_healers_kit', False)
        if use_healers_kit:
            kit_ci = None
            if healer.character:
                kit_ci = healer.character.character_items.filter(item__name__icontains="healer's kit").first()
                if not kit_ci:
                    kit_ci = healer.character.character_items.filter(item__name__icontains="healers kit").first()
            if not kit_ci:
                return Response(
                    {"error": f"{healer.get_name()} does not have a Healer's Kit."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if kit_ci.quantity > 1:
                kit_ci.quantity -= 1
                kit_ci.save(update_fields=['quantity'])
            else:
                kit_ci.delete()

            if not is_dm_override:
                healer.action_used = True
                healer.save(update_fields=['action_used'])

            target.stabilize()
            desc = (
                f"🩺 {healer.get_name()} uses a Healer's Kit on {target.get_name()}! "
                f"Automatic success! {target.get_name()} is stabilized at 0 HP."
            )
            CombatAction.objects.create(
                combat_session=session,
                actor=healer,
                target=target,
                action_type='item',
                attack_name="Healer's Kit",
                round_number=session.current_round,
                turn_number=session.current_turn_index,
                description=desc
            )
            fresh_session = CombatSession.objects.prefetch_related('participants', 'participants__conditions', 'actions').get(id=session.id)
            return Response({
                "success": True,
                "used_healers_kit": True,
                "message": desc,
                "healer": CombatParticipantSerializer(healer).data,
                "target": CombatParticipantSerializer(target).data,
                "session": CombatSessionSerializer(fresh_session).data
            }, status=status.HTTP_200_OK)

        # Wisdom (Medicine) check vs DC 10
        wis_mod = healer.get_ability_modifier('WIS')
        prof_bonus = 0
        if healer.character:
            cp = healer.character.proficiencies.filter(proficiency_type='skill', skill_name__iexact='medicine').first()
            if cp:
                base_prof = healer.character.proficiency_bonus or 2
                prof_mult = 2 if getattr(cp, 'proficiency_level', 'proficient') == 'expertise' else 1
                prof_bonus = base_prof * prof_mult

        other_mod = 0
        guidance_str = ""
        if hasattr(healer, 'has_buff') and healer.has_buff('guidance'):
            g_val = random.randint(1, 4)
            other_mod += g_val
            guidance_str = f" [Guidance (+{g_val})]"

        manual_roll = data.get('manual_roll') or data.get('roll')
        if manual_roll is not None:
            try:
                roll = int(manual_roll)
            except (ValueError, TypeError):
                roll, _ = roll_d20()
        else:
            roll, _ = roll_d20()

        total = roll + wis_mod + prof_bonus + other_mod
        dc = 10
        success = (total >= dc)

        if not is_dm_override:
            healer.action_used = True
            healer.save(update_fields=['action_used'])

        mod_sign = f"+{wis_mod + prof_bonus + other_mod}" if (wis_mod + prof_bonus + other_mod) >= 0 else f"{wis_mod + prof_bonus + other_mod}"
        if success:
            target.stabilize()
            desc = (
                f"🩺 {healer.get_name()} administers first aid to {target.get_name()} "
                f"(Medicine DC {dc}: rolled {roll} {mod_sign} = {total}{guidance_str}) - Success! "
                f"{target.get_name()} is stabilized at 0 HP."
            )
        else:
            desc = (
                f"🩺 {healer.get_name()} attempts first aid on {target.get_name()} "
                f"(Medicine DC {dc}: rolled {roll} {mod_sign} = {total}{guidance_str}) - Failed."
            )

        CombatAction.objects.create(
            combat_session=session,
            actor=healer,
            target=target,
            action_type='skill_check',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc
        )

        fresh_session = CombatSession.objects.prefetch_related('participants', 'participants__conditions', 'actions').get(id=session.id)
        return Response({
            "success": success,
            "roll": roll,
            "total": total,
            "dc": dc,
            "message": desc,
            "healer": CombatParticipantSerializer(healer).data,
            "target": CombatParticipantSerializer(target).data,
            "session": CombatSessionSerializer(fresh_session).data
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def command_summon(self, request, pk=None):
        """Command a summoned minion or persistent spell object (e.g. Spiritual Weapon, Flaming Sphere, Animate Dead, Familiar)."""
        session = self.get_object()
        if session.status != 'active':
            return Response({"error": "Combat is not active"}, status=status.HTTP_400_BAD_REQUEST)

        data = request.data
        caster_id = data.get('caster_id') or data.get('actor_id')
        summon_id = data.get('summon_id')
        command_type = data.get('command_type') or data.get('action_type') or 'attack'
        target_id = data.get('target_id')
        dest_x = data.get('destination_x') if data.get('destination_x') is not None else data.get('x')
        dest_y = data.get('destination_y') if data.get('destination_y') is not None else data.get('y')
        attack_index = data.get('attack_index', 0)
        manual_roll = data.get('manual_roll') or data.get('roll')
        is_dm_override = data.get('dm_override', False)

        if not caster_id or not summon_id:
            return Response({"error": "Both caster_id and summon_id are required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            caster = session.participants.get(pk=caster_id)
            summon = session.participants.get(pk=summon_id)
        except CombatParticipant.DoesNotExist:
            return Response({"error": "Caster or summon participant not found in combat."}, status=status.HTTP_404_NOT_FOUND)

        target = None
        if target_id:
            try:
                target = session.participants.get(pk=target_id)
            except CombatParticipant.DoesNotExist:
                return Response({"error": "Target participant not found in combat."}, status=status.HTTP_404_NOT_FOUND)

        from combat.summoning import command_summon_action
        result = command_summon_action(
            session=session,
            caster=caster,
            summon=summon,
            command_type=command_type,
            target=target,
            dest_x=dest_x,
            dest_y=dest_y,
            attack_index=attack_index,
            manual_roll=manual_roll,
            is_dm_override=is_dm_override
        )

        if not result.get('success'):
            return Response({"error": result.get('error', 'Command failed.')}, status=status.HTTP_400_BAD_REQUEST)

        fresh_session = CombatSession.objects.prefetch_related('participants', 'participants__conditions', 'actions').get(id=session.id)
        return Response({
            "success": True,
            "message": result.get('message', ''),
            "command_result": result,
            "caster": CombatParticipantSerializer(caster).data,
            "summon": CombatParticipantSerializer(summon).data,
            "target": CombatParticipantSerializer(target).data if target else None,
            "session": CombatSessionSerializer(fresh_session).data
        }, status=status.HTTP_200_OK)


