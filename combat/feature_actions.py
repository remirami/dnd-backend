"""
Class features and racial traits that a player uses in combat, such as Rage or Second Wind.

FeatureUse plays out one use for the `use_feature` endpoint, with a method for each feature. FEATURES at
the end of this file says which name calls which method. Features that are simpler to describe are in
srd_class_features.ACTIONS, and those come first.
"""
import random

from rest_framework import status
from rest_framework.response import Response

from bestiary.models import Condition
from combat import srd_class_features as class_features
from combat.class_resources import by_level
from combat.models import CombatAction, CombatParticipant
from combat.serializers import CombatActionSerializer
from combat.spell_rules import remove_caster_concentration_buffs
from combat.subclasses import (
    activate_elemental_affinity_resistance,
    resolve_cutting_words,
    resolve_lands_aid,
    resolve_natural_recovery,
    resolve_peerless_skill,
    resolve_wholeness_of_body,
    toggle_dragon_wings,
)
from combat.turn_effects import until_next_turn
from combat.utils import calculate_saving_throw, roll_d20


def _spends_focus(request):
    """Whether a monk wants the version of a feature that costs a Focus Point (the default)"""
    return str(request.data.get('use_focus', True)).lower() not in ('false', '0')


class FeatureUse:
    """One use of a feature, from checking the request to the answer for the website"""

    def __init__(self, request, session):
        self.request = request
        self.session = session

    def resolve(self):
        response = self._prepare()
        if response is not None:
            return response
        for words, method in FEATURES:
            if any(word in self.clean_name for word in words):
                return method(self)
        return self._refuse(f"Feature '{self.feature_name}' not yet supported for active combat trigger.")

    @staticmethod
    def _refuse(message, code=status.HTTP_400_BAD_REQUEST):
        return Response({"error": message}, status=code)

    def _log(self, name, description, target=None, **values):
        """Write the feature to the combat log. The target is the one who uses it, unless another is given."""
        return CombatAction.objects.create(
            combat_session=self.session, actor=self.actor, target=target or self.actor, action_type='feature',
            attack_name=name, hit=True, round_number=self.session.current_round,
            turn_number=self.session.current_turn_index, description=description, **values)

    def _prepare(self):
        """Find who uses which feature on whom, and use it right here if ACTIONS has it"""
        if self.session.status != 'active':
            return self._refuse("Combat is not active")

        participant_id = self.request.data.get('participant_id') or self.request.data.get('actor_id')
        self.target_id = self.request.data.get('target_id')
        self.feature_name = self.request.data.get('feature_name', '')

        try:
            self.actor = self.session.participants.get(id=participant_id)
        except CombatParticipant.DoesNotExist:
            return self._refuse("Participant not found", status.HTTP_404_NOT_FOUND)

        if not self.actor.character:
            return self._refuse("Only player characters can use class features.")

        # Target defaults to actor
        if not self.target_id or int(self.target_id) == self.actor.id:
            self.target = self.actor
        else:
            try:
                self.target = self.session.participants.get(id=self.target_id)
            except CombatParticipant.DoesNotExist:
                self.target = self.actor

        self.clean_name = self.feature_name.strip().lower()

        try:
            used = class_features.use_action(self.session, self.actor, self.target, self.clean_name, self.request.data)
        except class_features.FeatureError as error:
            return self._refuse(str(error))
        if used:
            message, extra = used
            combat_action = CombatAction.objects.create(
                combat_session=self.session, actor=self.actor, target=self.target, action_type='feature',
                attack_name=class_features.ACTIONS[self.clean_name].name, hit=True,
                damage_amount=extra.get('damage') or extra.get('actual_healed'),
                round_number=self.session.current_round, turn_number=self.session.current_turn_index, description=message)
            return Response({"message": message, **extra, "action": CombatActionSerializer(combat_action).data})
        return None

    def _lay_on_hands(self):
        """Paladin: heal or cure poison from a pool of Hit Points"""
        if self.target.participant_type == 'enemy':
            return self._refuse("Cannot use beneficial features on a hostile enemy.")
        # A bonus action in SRD 5.2, an action in the 2014 rules
        try:
            class_features._spend(self.actor, 'bonus action' if self.actor.uses_srd_5_2() else 'action')
        except class_features.FeatureError as error:
            return self._refuse(str(error))

        pool = self.actor.get_lay_on_hands_pool()
        if pool <= 0:
            return self._refuse("Lay on Hands pool is completely depleted.")

        cure_poison = self.request.data.get('cure_poison', False)
        if cure_poison:
            if pool < 5:
                return self._refuse("Neutralizing poison requires 5 points from Lay on Hands pool.")
            # Remove Poisoned condition if present
            poison_cond = self.target.conditions.filter(name__iexact='Poisoned').first()
            if poison_cond:
                self.target.conditions.remove(poison_cond)

            self.actor.feature_uses['lay_on_hands_pool'] = pool - 5
            self.actor.save(update_fields=['feature_uses', 'action_used', 'attacks_remaining', 'bonus_action_used'])

            desc = f"{self.actor.get_name()} channels Lay on Hands upon {self.target.get_name()}, cleansing poisons and toxins. ({self.actor.feature_uses['lay_on_hands_pool']} HP left in pool)"
            combat_action = self._log('Lay on Hands (Cure Poison)', desc, target=self.target)
            return Response({
                "message": desc,
                "remaining_pool": self.actor.feature_uses['lay_on_hands_pool'],
                "action": CombatActionSerializer(combat_action).data
            })
        else:
            amount = int(self.request.data.get('amount', 1))
            if amount <= 0 or amount > pool:
                return self._refuse(f"Invalid amount. Available pool: {pool} HP")

            if self.target.current_hp <= 0 and self.target.death_save_failures >= 3:
                return self._refuse("Target is deceased. Lay on Hands cannot revive the dead.")

            old_hp = self.target.current_hp
            self.target.heal(amount)
            actual_healed = self.target.current_hp - old_hp

            new_pool = pool - amount
            self.actor.feature_uses['lay_on_hands_pool'] = new_pool
            self.actor.save(update_fields=['feature_uses', 'action_used', 'attacks_remaining', 'bonus_action_used'])

            desc = (
                f"{self.actor.get_name()} uses Lay on Hands on themselves, restoring {amount} HP ({new_pool} HP left in pool)."
                if self.actor.id == self.target.id else
                f"{self.actor.get_name()} lays hands upon {self.target.get_name()}, restoring {amount} HP ({new_pool} HP left in pool)."
            )
            combat_action = self._log('Lay on Hands', desc, target=self.target, damage_amount=amount)
            return Response({
                "message": desc,
                "healed_amount": amount,
                "actual_healed": actual_healed,
                "target_hp": self.target.current_hp,
                "remaining_pool": new_pool,
                "action": CombatActionSerializer(combat_action).data
            })

    def _second_wind(self):
        """Fighter: heal as a bonus action"""
        if self.actor.bonus_action_used:
            return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")
        remaining_sw = self.actor.get_second_wind_uses_remaining() if self.actor.is_fighter() else int(
            not self.actor.feature_uses.get('second_wind_used', False))
        if remaining_sw <= 0:
            return self._refuse("Second Wind has already been used (regains after short/long rest).")

        fighter_level = self.actor.character.level or 1
        heal_amount = random.randint(1, 10) + fighter_level
        self.actor.heal(heal_amount)

        self.actor.bonus_action_used = True
        self.actor.feature_uses['second_wind_uses_remaining'] = remaining_sw - 1
        self.actor.feature_uses['second_wind_used'] = remaining_sw <= 1
        self.actor.save(update_fields=['bonus_action_used', 'feature_uses'])

        desc = f"{self.actor.get_name()} draws upon Second Wind, recovering {heal_amount} HP."
        if class_features.has(self.actor, 'Tactical Shift'):
            desc += f" Tactical Shift: they can move {class_features.give_free_movement(self.actor)} ft without provoking opportunity attacks."
        combat_action = self._log('Second Wind', desc, damage_amount=heal_amount)
        return Response({
            "message": desc,
            "healed_amount": heal_amount,
            "target_hp": self.actor.current_hp,
            "action": CombatActionSerializer(combat_action).data
        })

    def _rage(self):
        """Barbarian: start or end a Rage"""
        is_end = ('end' in self.clean_name) or bool(self.request.data.get('end_rage', False))
        if is_end:
            if not self.actor.is_raging():
                return self._refuse(f"{self.actor.get_name()} is not currently raging.")
            self.actor.feature_uses['is_raging'] = False
            self.actor.save(update_fields=['feature_uses'])
            desc = f"{self.actor.get_name()} calms their battle fury and ceases raging."
            combat_action = self._log('End Rage', desc)
            return Response({
                "message": desc,
                "is_raging": False,
                "remaining_uses": self.actor.get_rage_uses_remaining(),
                "action": CombatActionSerializer(combat_action).data
            })
        else:
            if self.actor.is_raging():
                return self._refuse(f"{self.actor.get_name()} is already raging!")
            remaining = self.actor.get_rage_uses_remaining()
            if remaining <= 0:
                return self._refuse(f"No Rage uses remaining (0/{self.actor.get_max_rage_uses()}). Regained after a long rest.")
            if self.actor.bonus_action_used:
                return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")

            equipped_armor = self.actor.get_equipped_armor()
            if equipped_armor and equipped_armor.armor_type == 'heavy':
                return self._refuse("Cannot enter Rage while wearing Heavy Armor.")

            self.actor.feature_uses['is_raging'] = True
            if self.actor.get_max_rage_uses() < 900:  # Not unlimited
                self.actor.feature_uses['rage_uses_remaining'] = remaining - 1
            self.actor.bonus_action_used = True
            update_fields = ['feature_uses', 'bonus_action_used']
            if self.actor.is_concentrating:
                self.actor.is_concentrating = False
                self.actor.concentration_spell = ""
                update_fields.extend(['is_concentrating', 'concentration_spell'])
            self.actor.save(update_fields=update_fields)
            if 'is_concentrating' in update_fields:
                remove_caster_concentration_buffs(self.actor)
                self.actor.refresh_from_db(fields=['feature_uses'])

            rage_bonus = self.actor.get_rage_damage_bonus()
            rem = self.actor.get_rage_uses_remaining()
            rem_str = "Unlimited" if rem >= 900 else f"{rem} left"
            desc = f"🔥 {self.actor.get_name()} roars and enters a primal Rage! Resistance to Bludgeoning, Piercing, and Slashing damage; +{rage_bonus} melee damage with Strength. ({rem_str})"
            ended = class_features.end_conditions_of_rage(self.actor)
            if ended:
                desc += f" Mindless Rage: no longer {' or '.join(ended)}."
            if class_features.has(self.actor, 'Instinctive Pounce'):
                feet = self.actor.speed // 2 // 5 * 5
                self.actor.movement_used -= feet
                self.actor.save(update_fields=['movement_used'])
                desc += f" Instinctive Pounce: {feet} ft of extra movement."
            combat_action = self._log('Rage', desc)
            return Response({
                "message": desc,
                "is_raging": True,
                "remaining_uses": self.actor.get_rage_uses_remaining(),
                "action": CombatActionSerializer(combat_action).data
            })

    def _reckless_attack(self):
        """Barbarian: advantage now, for enemies too until the next turn"""
        char_lvl = (self.actor.character.level or 1) if self.actor.character else 1
        if not self.actor.has_reckless_attack() and not (self.actor.is_barbarian() and char_lvl >= 2):
            return self._refuse("Reckless Attack requires Barbarian level 2+.")
        if self.actor.feature_uses.get('reckless_attack_active', False):
            return self._refuse("Reckless Attack is already active for this turn.")

        self.actor.feature_uses['reckless_attack_active'] = True
        self.actor.save(update_fields=['feature_uses'])
        desc = f"⚡ {self.actor.get_name()} attacks Recklessly! Gained advantage on Strength melee attacks this turn, but incoming attacks have advantage until next turn."
        combat_action = self._log('Reckless Attack', desc)
        return Response({
            "message": desc,
            "reckless_attack_active": True,
            "action": CombatActionSerializer(combat_action).data
        })

    def _action_surge(self):
        """Fighter: one more action"""
        char_lvl = (self.actor.character.level or 1) if self.actor.character else 1
        if not self.actor.is_fighter() and not any('action surge' in f.name.lower() for f in (self.actor.character.features.all() if self.actor.character else [])):
            return self._refuse("Action Surge requires Fighter level 2+.")
        if char_lvl < 2 and not any('action surge' in f.name.lower() for f in (self.actor.character.features.all() if self.actor.character else [])):
            return self._refuse("Action Surge requires Fighter level 2+.")
        if self.actor.feature_uses.get('action_surge_used', False):
            return self._refuse("Action Surge has already been used (regains after short/long rest).")

        self.actor.action_used = False
        self.actor.attacks_remaining = self.actor._calculate_attacks_per_action()
        self.actor.feature_uses['action_surge_used'] = True
        self.actor.save(update_fields=['action_used', 'attacks_remaining', 'feature_uses'])

        desc = f"⚡ {self.actor.get_name()} pushes beyond their limits with Action Surge! Gained an additional Action this turn."
        combat_action = self._log('Action Surge', desc)
        return Response({
            "message": desc,
            "action_used": False,
            "attacks_remaining": self.actor.attacks_remaining,
            "action": CombatActionSerializer(combat_action).data
        })

    def _cunning_action(self):
        """Rogue: Dash, Disengage or Hide as a bonus action"""
        char_lvl = (self.actor.character.level or 1) if self.actor.character else 1
        if not self.actor.is_rogue() and not any('cunning action' in f.name.lower() for f in (self.actor.character.features.all() if self.actor.character else [])):
            return self._refuse("Cunning Action requires Rogue level 2+.")
        if char_lvl < 2 and not any('cunning action' in f.name.lower() for f in (self.actor.character.features.all() if self.actor.character else [])):
            return self._refuse("Cunning Action requires Rogue level 2+.")
        if self.actor.bonus_action_used:
            return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")

        subaction = self.request.data.get('subaction', 'dash').lower().strip()
        allowed_subactions = ['dash', 'disengage', 'hide']
        is_thief = hasattr(self.actor, 'is_thief') and self.actor.is_thief()
        if is_thief:
            allowed_subactions.extend(['use an object', 'fast hands', 'sleight of hand', 'thieves tools'])

        if subaction not in allowed_subactions:
            opts = "Dash, Disengage, or Hide" + (", Use an Object, or Sleight of Hand" if is_thief else "")
            return self._refuse(f"Invalid Cunning Action '{subaction}'. Must be {opts}.")

        self.actor.bonus_action_used = True
        extra_desc = ""
        if subaction == 'dash':
            self.actor.movement_used = max(0, self.actor.movement_used - self.actor.speed)
            extra_desc = f"{self.actor.get_name()} takes Cunning Action: Dash, gaining additional movement for this turn!"
        elif subaction == 'disengage':
            self.actor.feature_uses['disengaged'] = True
            extra_desc = f"{self.actor.get_name()} takes Cunning Action: Disengage. Movement will not provoke opportunity attacks this turn!"
        elif subaction == 'hide':
            stealth_mod = self.actor.get_ability_modifier('DEX')
            h_roll, h_breakdown = roll_d20()
            h_total = h_roll + stealth_mod
            self.actor.feature_uses['hidden'] = True
            extra_desc = f"{self.actor.get_name()} takes Cunning Action: Hide! Stealth roll: {h_breakdown} + {stealth_mod} = {h_total}."
        elif subaction in ['use an object', 'fast hands']:
            extra_desc = f"{self.actor.get_name()} takes Cunning Action: Fast Hands to manipulate an object or item as a bonus action!"
        elif subaction in ['sleight of hand', 'thieves tools']:
            extra_desc = f"{self.actor.get_name()} takes Cunning Action: Fast Hands ({subaction.title()})!"

        self.actor.save(update_fields=['bonus_action_used', 'movement_used', 'feature_uses'])
        combat_action = self._log(f"Cunning Action: {subaction.capitalize()}", extra_desc)
        return Response({
            "message": extra_desc,
            "bonus_action_used": True,
            "action": CombatActionSerializer(combat_action).data
        })

    def _turn_undead(self):
        """Cleric: frighten undead nearby, or destroy or sear them"""
        char_lvl = (self.actor.character.level or 1) if self.actor.character else 1
        if not self.actor.is_cleric() and not any('turn undead' in f.name.lower() for f in (self.actor.character.features.all() if self.actor.character else [])):
            return self._refuse("Turn Undead requires Cleric level 2+.")
        if char_lvl < 2 and not any('turn undead' in f.name.lower() for f in (self.actor.character.features.all() if self.actor.character else [])):
            return self._refuse("Turn Undead requires Cleric level 2+.")

        if self.actor.action_used or self.actor.attacks_remaining <= 0:
            return self._refuse(f"{self.actor.get_name()} has already used their action this turn.")

        remaining_cd = self.actor.get_channel_divinity_uses_remaining()
        if remaining_cd <= 0:
            return self._refuse("No Channel Divinity uses remaining (regains after short or long rest).")

        spell_dc = self.actor.get_spell_save_dc('WIS')
        has_actor_pos = (self.actor.position_x is not None and self.actor.position_y is not None and (self.actor.position_x != 0 or self.actor.position_y != 0))

        enemies = self.session.participants.filter(
            participant_type='enemy',
            is_active=True,
            current_hp__gt=0
        )
        undead_in_range = []
        for e in enemies:
            if not e.is_undead():
                continue
            if has_actor_pos and e.position_x is not None and e.position_y is not None:
                dist = self.actor.get_distance_to(e)
                if dist <= 30:
                    undead_in_range.append(e)
            else:
                undead_in_range.append(e)

        srd_5_2 = self.actor.uses_srd_5_2()
        # Destroy Undead was replaced by Sear Undead in the SRD 5.2
        destroy_threshold = by_level(char_lvl, {5: 0.5, 8: 1.0, 11: 2.0, 14: 3.0, 17: 4.0}) if not srd_5_2 else 0
        sear_damage = 0
        if srd_5_2 and char_lvl >= 5:
            sear_damage = sum(random.randint(1, 8) for _ in range(max(1, self.actor.get_ability_modifier('WIS'))))

        results = []
        turned_count = 0
        destroyed_count = 0
        saved_count = 0
        frightened_cond, _ = Condition.objects.get_or_create(name='frightened')

        for u in undead_in_range:
            wis_mod = u.get_save_modifier('WIS')
            r, _ = roll_d20()
            save_total = r + wis_mod
            cr_val = u.get_challenge_rating_value()

            if save_total < spell_dc:
                if sear_damage:
                    u.take_damage(sear_damage, damage_type='radiant')
                    u.refresh_from_db()
                    if u.current_hp <= 0:
                        destroyed_count += 1
                        results.append(f"💀 {u.get_name()} failed save ({r}+{wis_mod}={save_total} vs DC {spell_dc}) and is destroyed by Sear Undead ({sear_damage} radiant damage)!")
                        continue
                if destroy_threshold and cr_val <= destroy_threshold:
                    u.current_hp = 0
                    u.is_active = False
                    u.save(update_fields=['current_hp', 'is_active'])
                    destroyed_count += 1
                    results.append(f"💀 {u.get_name()} (CR {cr_val}) failed save ({r}+{wis_mod}={save_total} vs DC {spell_dc}) and is OBLITERATED by Destroy Undead!")
                else:
                    frightened = u.apply_condition(frightened_cond)
                    if not isinstance(u.feature_uses, dict):
                        u.feature_uses = {}
                    u.feature_uses['is_turned'] = True
                    u.feature_uses['turned_by'] = self.actor.id
                    if srd_5_2 and not u.conditions.filter(name__iexact='incapacitated').exists():
                        incapacitated, _ = Condition.objects.get_or_create(name='incapacitated')
                        u.feature_uses['turned_incapacitated'] = bool(u.apply_condition(incapacitated))
                    u.save(update_fields=['feature_uses'])
                    turned_count += 1
                    results.append(f"⚡ {u.get_name()} failed save ({r}+{wis_mod}={save_total} vs DC {spell_dc}) and is TURNED (" + ("Frightened for 1 min or until damaged" if frightened else "but immune to Frightened") + ")!"
                                   + (f" Sear Undead: {sear_damage} radiant damage." if sear_damage else ""))
            else:
                saved_count += 1
                results.append(f"🛡️ {u.get_name()} succeeded save ({r}+{wis_mod}={save_total} vs DC {spell_dc}) and resists.")

        self.actor.feature_uses['channel_divinity_uses_remaining'] = remaining_cd - 1
        self.actor.action_used = True
        self.actor.attacks_remaining = 0
        self.actor.save(update_fields=['feature_uses', 'action_used', 'attacks_remaining'])

        summary_header = f"✨ {self.actor.get_name()} presents their holy symbol and invokes Channel Divinity: Turn Undead (DC {spell_dc})! "
        if not undead_in_range:
            desc = summary_header + "No undead within 30 feet to censure."
        else:
            desc = summary_header + f"{destroyed_count} destroyed, {turned_count} turned, {saved_count} resisted.\n" + "\n".join(results)

        combat_action = self._log('Channel Divinity: Turn Undead', desc)
        return Response({
            "message": desc,
            "destroyed_count": destroyed_count,
            "turned_count": turned_count,
            "saved_count": saved_count,
            "results": results,
            "remaining_uses": self.actor.feature_uses['channel_divinity_uses_remaining'],
            "action": CombatActionSerializer(combat_action).data
        })

    def _preserve_life(self):
        """Life Cleric: share out healing"""
        char_lvl = (self.actor.character.level or 1) if self.actor.character else 1
        if self.actor.action_used or self.actor.attacks_remaining <= 0:
            return self._refuse(f"{self.actor.get_name()} has already used their action this turn.")

        remaining_cd = self.actor.get_channel_divinity_uses_remaining()
        if remaining_cd <= 0:
            return self._refuse("No Channel Divinity uses remaining.")

        pool = 5 * char_lvl
        self.target_id = self.request.data.get('target_id') or self.actor.id
        amount = int(self.request.data.get('amount') or pool)
        amount = max(1, min(amount, pool))

        target_participant = self.session.participants.filter(id=self.target_id).first() or self.actor
        if target_participant.participant_type == 'enemy':
            return self._refuse("Cannot heal a hostile enemy.")

        half_max = target_participant.max_hp // 2
        if target_participant.current_hp >= half_max:
            return self._refuse(f"Preserve Life cannot heal a creature above half their maximum HP ({half_max} HP).")

        healable = half_max - target_participant.current_hp
        actual_heal = min(amount, healable)
        target_participant.heal(actual_heal)

        self.actor.feature_uses['channel_divinity_uses_remaining'] = remaining_cd - 1
        self.actor.action_used = True
        self.actor.attacks_remaining = 0
        self.actor.save(update_fields=['feature_uses', 'action_used', 'attacks_remaining'])

        desc = f"✨ {self.actor.get_name()} invokes Channel Divinity: Preserve Life upon {target_participant.get_name()}, restoring {actual_heal} HP (now {target_participant.current_hp}/{target_participant.max_hp} HP)."
        combat_action = self._log('Channel Divinity: Preserve Life', desc, target=target_participant, damage_amount=actual_heal)
        return Response({
            "message": desc,
            "healed_amount": actual_heal,
            "target_hp": target_participant.current_hp,
            "remaining_uses": self.actor.feature_uses['channel_divinity_uses_remaining'],
            "action": CombatActionSerializer(combat_action).data
        })

    def _sacred_weapon(self):
        """Devotion Paladin: add Charisma to attack rolls"""
        # In the SRD 5.2 it's part of the Attack action, and doesn't use it up
        free = self.actor.uses_srd_5_2()
        if self.actor.action_used or self.actor.attacks_remaining <= 0:
            return self._refuse(f"{self.actor.get_name()} has already used their action this turn.")

        remaining_cd = self.actor.get_channel_divinity_uses_remaining()
        if remaining_cd <= 0:
            return self._refuse("No Channel Divinity uses remaining.")

        cha_mod = max(1, self.actor.get_ability_modifier('CHA'))
        self.actor.feature_uses['sacred_weapon_active'] = True
        self.actor.feature_uses['sacred_weapon_bonus'] = cha_mod
        self.actor.feature_uses['channel_divinity_uses_remaining'] = remaining_cd - 1
        if not free:
            self.actor.action_used = True
            self.actor.attacks_remaining = 0
        self.actor.save(update_fields=['feature_uses', 'action_used', 'attacks_remaining'])

        desc = f"⚔️ {self.actor.get_name()} imbues their weapon with holy light using Sacred Weapon! Gained +{cha_mod} to attack rolls for 1 minute."
        combat_action = self._log('Channel Divinity: Sacred Weapon', desc)
        return Response({
            "message": desc,
            "sacred_weapon_active": True,
            "attack_bonus": cha_mod,
            "remaining_uses": self.actor.feature_uses['channel_divinity_uses_remaining'],
            "action": CombatActionSerializer(combat_action).data
        })

    def _turn_the_unholy(self):
        """Devotion Paladin: frighten fiends and undead nearby"""
        if self.actor.uses_srd_5_2() and not self.actor._has_character_feature('turn the unholy'):
            return self._refuse("Turn the Unholy isn't part of the SRD 5.2 rules.")
        if self.actor.action_used or self.actor.attacks_remaining <= 0:
            return self._refuse(f"{self.actor.get_name()} has already used their action this turn.")

        remaining_cd = self.actor.get_channel_divinity_uses_remaining()
        if remaining_cd <= 0:
            return self._refuse("No Channel Divinity uses remaining.")

        spell_dc = self.actor.get_spell_save_dc('CHA')
        has_actor_pos = (self.actor.position_x is not None and self.actor.position_y is not None and (self.actor.position_x != 0 or self.actor.position_y != 0))

        enemies = self.session.participants.filter(
            participant_type='enemy',
            is_active=True,
            current_hp__gt=0
        )
        targets_in_range = []
        for e in enemies:
            if not (e.is_undead() or e.is_fiend()):
                continue
            if has_actor_pos and e.position_x is not None and e.position_y is not None:
                dist = self.actor.get_distance_to(e)
                if dist <= 30:
                    targets_in_range.append(e)
            else:
                targets_in_range.append(e)

        results = []
        turned_count = 0
        saved_count = 0
        frightened_cond, _ = Condition.objects.get_or_create(name='frightened')

        for t in targets_in_range:
            wis_mod = t.get_save_modifier('WIS')
            r, _ = roll_d20()
            save_total = r + wis_mod

            if save_total < spell_dc:
                frightened = t.apply_condition(frightened_cond)
                if not isinstance(t.feature_uses, dict):
                    t.feature_uses = {}
                t.feature_uses['is_turned'] = True
                t.feature_uses['turned_by'] = self.actor.id
                t.save(update_fields=['feature_uses'])
                turned_count += 1
                results.append(f"⚡ {t.get_name()} failed save ({r}+{wis_mod}={save_total} vs DC {spell_dc}) and is TURNED" + ("!" if frightened else " (but immune to Frightened)!"))
            else:
                saved_count += 1
                results.append(f"🛡️ {t.get_name()} succeeded save ({r}+{wis_mod}={save_total} vs DC {spell_dc}) and resists.")

        self.actor.feature_uses['channel_divinity_uses_remaining'] = remaining_cd - 1
        self.actor.action_used = True
        self.actor.attacks_remaining = 0
        self.actor.save(update_fields=['feature_uses', 'action_used', 'attacks_remaining'])

        desc = f"✨ {self.actor.get_name()} invokes Turn the Unholy (DC {spell_dc})! {turned_count} turned, {saved_count} resisted.\n" + "\n".join(results)
        combat_action = self._log('Channel Divinity: Turn the Unholy', desc)
        return Response({
            "message": desc,
            "turned_count": turned_count,
            "saved_count": saved_count,
            "remaining_uses": self.actor.feature_uses['channel_divinity_uses_remaining'],
            "action": CombatActionSerializer(combat_action).data
        })

    def _bardic_inspiration(self):
        """Bard: give an ally a die to add to a roll"""
        if self.actor.bonus_action_used:
            return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")

        remaining_bi = self.actor.get_bardic_inspiration_uses_remaining()
        if remaining_bi <= 0:
            return self._refuse("No Bardic Inspiration uses remaining (regains after long rest, or short rest at level 5+).")

        if not self.target_id or int(self.target_id) == self.actor.id:
            return self._refuse("Bardic Inspiration must target an ally other than yourself.")

        try:
            target_ally = self.session.participants.get(id=self.target_id)
        except CombatParticipant.DoesNotExist:
            return self._refuse("Target ally not found.", status.HTTP_404_NOT_FOUND)

        if target_ally.participant_type == 'enemy':
            return self._refuse("Cannot inspire a hostile enemy.")

        die_size = self.actor.get_bardic_inspiration_die_size()
        if not isinstance(target_ally.feature_uses, dict):
            target_ally.feature_uses = {}
        target_ally.feature_uses['has_bardic_inspiration'] = die_size
        target_ally.save(update_fields=['feature_uses'])

        self.actor.feature_uses['bardic_inspiration_uses_remaining'] = remaining_bi - 1
        self.actor.bonus_action_used = True
        self.actor.save(update_fields=['feature_uses', 'bonus_action_used'])

        desc = f"🎵 {self.actor.get_name()} inspires {target_ally.get_name()} with words of encouragement! {target_ally.get_name()} gains a {die_size} Bardic Inspiration die."
        combat_action = self._log('Bardic Inspiration', desc, target=target_ally)
        return Response({
            "message": desc,
            "die_size": die_size,
            "target_id": target_ally.id,
            "remaining_uses": self.actor.feature_uses['bardic_inspiration_uses_remaining'],
            "action": CombatActionSerializer(combat_action).data
        })

    def _flurry_of_blows(self):
        """Monk: extra unarmed strikes for a Focus Point"""
        if self.actor.bonus_action_used:
            return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")
        ki = self.actor.get_ki_pool_remaining()
        ki_name = 'Focus Point' if self.actor.uses_srd_5_2() else 'Ki point'
        if ki < 1:
            return self._refuse(f"Not enough {ki_name}s (requires 1).")

        self.actor.feature_uses['ki_pool_remaining'] = ki - 1
        self.actor.bonus_action_used = True
        strikes = 3 if self.actor.uses_srd_5_2() and self.actor.character.level >= 10 else 2
        self.actor.attacks_remaining += strikes
        if hasattr(self.actor, 'is_open_hand_monk') and self.actor.is_open_hand_monk():
            self.actor.feature_uses['open_hand_flurry_attacks_remaining'] = strikes
        self.actor.save(update_fields=['feature_uses', 'bonus_action_used', 'attacks_remaining'])

        desc = f"🥋 {self.actor.get_name()} spends 1 {ki_name} to unleash a Flurry of Blows! Gained {strikes} bonus unarmed strikes this turn."
        combat_action = self._log('Ki: Flurry of Blows', desc)
        return Response({
            "message": desc,
            "attacks_remaining": self.actor.attacks_remaining,
            "remaining_ki": self.actor.feature_uses['ki_pool_remaining'],
            "action": CombatActionSerializer(combat_action).data
        })

    def _martial_arts(self):
        """Monk: an unarmed strike as a bonus action"""
        if self.actor.bonus_action_used:
            return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")
        self.actor.bonus_action_used = True
        self.actor.attacks_remaining += 1
        self.actor.save(update_fields=['bonus_action_used', 'attacks_remaining'])

        desc = f"🥋 {self.actor.get_name()} uses Martial Arts to make a bonus unarmed strike this turn!"
        combat_action = self._log('Martial Arts: Bonus Strike', desc)
        return Response({
            "message": desc,
            "attacks_remaining": self.actor.attacks_remaining,
            "action": CombatActionSerializer(combat_action).data
        })

    def _patient_defense(self):
        """Monk: Dodge or Disengage as a bonus action"""
        if self.actor.bonus_action_used:
            return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")
        ki = self.actor.get_ki_pool_remaining()
        ki_name = 'Focus Point' if self.actor.uses_srd_5_2() else 'Ki point'
        # SRD 5.2: Disengage for free, or spend a Focus Point to Dodge as well
        srd_5_2 = self.actor.uses_srd_5_2()
        use_focus = not srd_5_2 or (ki >= 1 and _spends_focus(self.request))
        if use_focus and ki < 1:
            return self._refuse(f"Not enough {ki_name}s (requires 1).")

        self.actor.feature_uses['ki_pool_remaining'] = ki - 1 if use_focus else ki
        if use_focus:
            self.actor.feature_uses['dodge_active'] = True
        self.actor.bonus_action_used = True
        shield = 0
        if srd_5_2:
            self.actor.feature_uses['disengaged'] = True
            if use_focus and self.actor.character.level >= 10:  # Heightened Focus
                sides = int(self.actor.get_martial_arts_die().split('d')[1])
                shield = random.randint(1, sides) + random.randint(1, sides)
                self.actor.temporary_hp = max(self.actor.temporary_hp or 0, shield)
        self.actor.save(update_fields=['feature_uses', 'bonus_action_used'])

        if not srd_5_2:
            desc = f"🥋 {self.actor.get_name()} spends 1 {ki_name} for Patient Defense, taking the Dodge action as a bonus action! Attacks against them have disadvantage."
        elif use_focus:
            desc = f"🥋 {self.actor.get_name()} spends 1 {ki_name} for Patient Defense, taking the Disengage and Dodge actions! Attacks against them have disadvantage."
            if shield:
                desc += f" Gained {shield} temporary HP."
        else:
            desc = f"🥋 {self.actor.get_name()} uses Patient Defense to Disengage! Movement will not provoke opportunity attacks."
        combat_action = self._log('Ki: Patient Defense', desc)
        return Response({
            "message": desc,
            "dodge_active": use_focus,
            "remaining_ki": self.actor.feature_uses['ki_pool_remaining'],
            "action": CombatActionSerializer(combat_action).data
        })

    def _step_of_the_wind(self):
        """Monk: Dash or Disengage as a bonus action"""
        if self.actor.bonus_action_used:
            return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")
        ki = self.actor.get_ki_pool_remaining()
        ki_name = 'Focus Point' if self.actor.uses_srd_5_2() else 'Ki point'
        # SRD 5.2: Dash for free, or spend a Focus Point to Disengage as well
        srd_5_2 = self.actor.uses_srd_5_2()
        use_focus = not srd_5_2 or (ki >= 1 and _spends_focus(self.request))
        if use_focus and ki < 1:
            return self._refuse(f"Not enough {ki_name}s (requires 1).")

        subaction = self.request.data.get('subaction', 'disengage').lower()
        self.actor.feature_uses['ki_pool_remaining'] = ki - 1 if use_focus else ki
        self.actor.bonus_action_used = True
        if srd_5_2:
            subaction = 'dash'
            self.actor.movement_used = max(0, self.actor.movement_used - self.actor.speed)
            if use_focus:
                self.actor.feature_uses['disengaged'] = True
                desc = f"🥋 {self.actor.get_name()} spends 1 {ki_name} for Step of the Wind, taking the Disengage and Dash actions! Jump distance doubled."
            else:
                desc = f"🥋 {self.actor.get_name()} uses Step of the Wind to Dash! Movement increased."
        elif subaction == 'dash':
            self.actor.movement_used = max(0, self.actor.movement_used - self.actor.speed)
            desc = f"🥋 {self.actor.get_name()} spends 1 {ki_name} for Step of the Wind: Dash! Movement increased and jump distance doubled."
        else:
            self.actor.feature_uses['disengaged'] = True
            desc = f"🥋 {self.actor.get_name()} spends 1 {ki_name} for Step of the Wind: Disengage! Movement will not provoke opportunity attacks."

        self.actor.save(update_fields=['feature_uses', 'bonus_action_used', 'movement_used'])
        combat_action = self._log(f'Ki: Step of the Wind ({subaction.capitalize()})', desc)
        return Response({
            "message": desc,
            "subaction": subaction,
            "remaining_ki": self.actor.feature_uses['ki_pool_remaining'],
            "action": CombatActionSerializer(combat_action).data
        })

    def _stunning_strike(self):
        """Monk: stun a creature for a Focus Point"""
        char_lvl = (self.actor.character.level or 1) if self.actor.character else 1
        if char_lvl < 5 and not any('stunning strike' in f.name.lower() for f in (self.actor.character.features.all() if self.actor.character else [])):
            return self._refuse("Stunning Strike requires Monk level 5+.")
        ki = self.actor.get_ki_pool_remaining()
        ki_name = 'Focus Point' if self.actor.uses_srd_5_2() else 'Ki point'
        if ki < 1:
            return self._refuse(f"Not enough {ki_name}s (requires 1).")

        if self.actor.uses_srd_5_2() and self.actor.feature_uses.get('stunning_strike_used_this_turn'):
            return self._refuse("Stunning Strike can only be used once per turn.")

        if not self.target_id or int(self.target_id) == self.actor.id:
            return self._refuse("Stunning Strike requires a target creature.")
        try:
            target_creature = self.session.participants.get(id=self.target_id)
        except CombatParticipant.DoesNotExist:
            return self._refuse("Target creature not found.", status.HTTP_404_NOT_FOUND)

        ki_dc = self.actor.get_spell_save_dc('WIS')
        con_mod = target_creature.get_save_modifier('CON')
        r, _ = roll_d20()
        total_save = r + con_mod

        self.actor.feature_uses['ki_pool_remaining'] = ki - 1
        self.actor.feature_uses['stunning_strike_used_this_turn'] = True
        self.actor.save(update_fields=['feature_uses'])

        stunned_cond, _ = Condition.objects.get_or_create(name='stunned')
        already_stunned = target_creature.conditions.filter(name__iexact='stunned').exists()
        if total_save < ki_dc and not target_creature.apply_condition(stunned_cond):
            desc = f"🛡️ {self.actor.get_name()} attempts Stunning Strike, but {target_creature.get_name()} is immune to being stunned!"
            stun_success = False
        elif total_save < ki_dc:
            if not already_stunned:
                until_next_turn(self.actor, target_creature, condition='stunned')
            desc = f"⚡ {self.actor.get_name()} lands a Stunning Strike! {target_creature.get_name()} failed CON save ({r}+{con_mod}={total_save} vs DC {ki_dc}) and is STUNNED until {self.actor.get_name()}'s next turn!"
            stun_success = True
        else:
            desc = f"🛡️ {self.actor.get_name()} attempts Stunning Strike, but {target_creature.get_name()} resisted with CON save ({r}+{con_mod}={total_save} vs DC {ki_dc})."
            stun_success = False
            if self.actor.uses_srd_5_2():
                until_next_turn(self.actor, target_creature, {
                    'slowed_speed_reduction': (target_creature.speed or 0) // 2, 'staggered': True})
                desc += f" Until {self.actor.get_name()}'s next turn, its speed is halved and the next attack against it has advantage."

        combat_action = CombatAction.objects.create(
            combat_session=self.session,
            actor=self.actor,
            target=target_creature,
            action_type='feature',
            attack_name='Stunning Strike',
            hit=stun_success,
            round_number=self.session.current_round,
            turn_number=self.session.current_turn_index,
            description=desc
        )
        return Response({
            "message": desc,
            "stun_success": stun_success,
            "roll": r,
            "save_total": total_save,
            "dc": ki_dc,
            "remaining_ki": self.actor.feature_uses['ki_pool_remaining'],
            "action": CombatActionSerializer(combat_action).data
        })

    def _wholeness_of_body(self):
        """Open Hand Monk: heal yourself"""
        if not getattr(self.actor, 'is_open_hand_monk', lambda: False)():
            return self._refuse("Wholeness of Body requires Warrior of the Open Hand subclass.")
        is_2024 = bool(self.actor.character and getattr(self.actor.character, 'ruleset_version', '') == '2024')
        if is_2024:
            if self.actor.bonus_action_used:
                return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")
        else:
            if self.actor.action_used or self.actor.attacks_remaining <= 0:
                return self._refuse(f"{self.actor.get_name()} has already used their action this turn.")

        max_uses = max(1, self.actor.get_ability_modifier('WIS')) if is_2024 else 1
        cur_uses = self.actor.feature_uses.get('wholeness_of_body_uses', 0) if self.actor.feature_uses else 0
        if cur_uses >= max_uses:
            return self._refuse(f"No uses of Wholeness of Body remaining ({cur_uses}/{max_uses} used).")

        healed, desc = resolve_wholeness_of_body(self.actor)
        if not isinstance(self.actor.feature_uses, dict):
            self.actor.feature_uses = {}
        self.actor.feature_uses['wholeness_of_body_uses'] = cur_uses + 1

        if is_2024:
            self.actor.bonus_action_used = True
            self.actor.save(update_fields=['bonus_action_used', 'feature_uses'])
        else:
            self.actor.action_used = True
            self.actor.attacks_remaining = 0
            self.actor.save(update_fields=['action_used', 'attacks_remaining', 'feature_uses'])

        combat_action = self._log('Wholeness of Body', desc, damage_amount=healed)
        return Response({
            "message": desc,
            "healed": healed,
            "current_hp": self.actor.current_hp,
            "max_hp": self.actor.max_hp,
            "remaining_uses": max_uses - (cur_uses + 1),
            "action": CombatActionSerializer(combat_action).data
        })

    def _wild_shape(self):
        """Druid: take the form of a beast, or return from it"""
        char_lvl = (self.actor.character.level or 1) if self.actor.character else 1
        if char_lvl < 2 and not any('wild shape' in f.name.lower() for f in (self.actor.character.features.all() if self.actor.character else [])):
            return self._refuse("Wild Shape requires Druid level 2+.")

        is_end = ('end' in self.clean_name) or bool(self.request.data.get('end_wild_shape') or self.request.data.get('revert'))
        is_active = bool(self.actor.feature_uses.get('wild_shaped', False))
        srd_5_2 = self.actor.uses_srd_5_2()
        if srd_5_2 and self.actor.bonus_action_used:
            return self._refuse(f"{self.actor.get_name()} has already used their bonus action this turn.")

        if is_end:
            if not is_active:
                return self._refuse(f"{self.actor.get_name()} is not currently Wild Shaped.")
            orig_hp = self.actor.feature_uses.get('pre_wild_shape_hp', self.actor.current_hp)
            orig_max_hp = self.actor.feature_uses.get('pre_wild_shape_max_hp', self.actor.max_hp)
            orig_ac = self.actor.feature_uses.get('pre_wild_shape_ac', self.actor.armor_class)
            beast_name = self.actor.feature_uses.get('wild_shape_beast', 'Beast')

            if srd_5_2:
                self.actor.bonus_action_used = True
            self.actor.current_hp = orig_hp
            self.actor.max_hp = orig_max_hp
            self.actor.armor_class = orig_ac
            self.actor.feature_uses['wild_shaped'] = False
            self.actor.feature_uses['wild_shape_beast'] = None
            self.actor.save(update_fields=['current_hp', 'max_hp', 'armor_class', 'feature_uses', 'bonus_action_used'])

            desc = f"🌿 {self.actor.get_name()} sheds their {beast_name} form and reverts to normal humanoid shape ({orig_hp}/{orig_max_hp} HP, AC {orig_ac})."
            combat_action = self._log('End Wild Shape', desc)
            return Response({
                "message": desc,
                "wild_shaped": False,
                "remaining_uses": self.actor.get_wild_shape_uses_remaining(),
                "action": CombatActionSerializer(combat_action).data
            })
        else:
            if is_active:
                return self._refuse(f"{self.actor.get_name()} is already Wild Shaped as a {self.actor.feature_uses.get('wild_shape_beast')}.")
            rem_uses = self.actor.get_wild_shape_uses_remaining()
            if rem_uses <= 0:
                return self._refuse("No Wild Shape uses remaining (regains after short or long rest).")

            beast_choice = self.request.data.get('beast_name', 'Wolf').strip()
            beast_stats = {
                'wolf': {'name': 'Wolf', 'hp': 11, 'ac': 13, 'speed': 40},
                'brown bear': {'name': 'Brown Bear', 'hp': 34, 'ac': 11, 'speed': 40},
                'dire wolf': {'name': 'Dire Wolf', 'hp': 37, 'ac': 14, 'speed': 50},
                'panther': {'name': 'Panther', 'hp': 13, 'ac': 12, 'speed': 50},
            }
            b = beast_stats.get(beast_choice.lower(), beast_stats['wolf'])
            if srd_5_2 and char_lvl < 8 and b['name'] in ('Brown Bear', 'Dire Wolf'):
                return self._refuse(f"A {b['name']} (CR 1) requires Druid level 8+.")

            if srd_5_2:  # The druid's own Hit Points stay
                self.actor.feature_uses.pop('pre_wild_shape_hp', None)
                self.actor.feature_uses.pop('pre_wild_shape_max_hp', None)
            else:
                self.actor.feature_uses['pre_wild_shape_hp'] = self.actor.current_hp
                self.actor.feature_uses['pre_wild_shape_max_hp'] = self.actor.max_hp
            self.actor.feature_uses['pre_wild_shape_ac'] = self.actor.armor_class
            self.actor.feature_uses['wild_shaped'] = True
            self.actor.feature_uses['wild_shape_beast'] = b['name']
            self.actor.feature_uses['wild_shape_uses_remaining'] = rem_uses - 1

            self.actor.armor_class = b['ac']
            if srd_5_2:
                # A bonus action. The druid keeps their Hit Points and gets temporary ones
                self.actor.temporary_hp = max(self.actor.temporary_hp or 0, char_lvl)
                self.actor.bonus_action_used = True
                gained = f"{char_lvl} temporary HP"
            else:
                self.actor.current_hp = b['hp']
                self.actor.max_hp = b['hp']
                self.actor.action_used = True
                self.actor.attacks_remaining = 0
                gained = f"{b['hp']} Beast HP"
            self.actor.save(update_fields=[
                'current_hp', 'max_hp', 'armor_class', 'feature_uses',
                'action_used', 'bonus_action_used', 'attacks_remaining'])

            desc = f"🐾 {self.actor.get_name()} magically transforms into a {b['name']}! (Gained {gained}, AC {b['ac']})"
            combat_action = self._log(f"Wild Shape: {b['name']}", desc)
            return Response({
                "message": desc,
                "wild_shaped": True,
                "beast": b,
                "remaining_uses": self.actor.feature_uses['wild_shape_uses_remaining'],
                "action": CombatActionSerializer(combat_action).data
            })

    def _indomitable(self):
        """Fighter: roll a failed save again"""
        char_lvl = (self.actor.character.level or 1) if self.actor.character else 1
        if char_lvl < 9 and not any('indomitable' in f.name.lower() for f in (self.actor.character.features.all() if self.actor.character else [])):
            return self._refuse("Indomitable requires Fighter level 9+.")
        max_uses = 1 if char_lvl < 13 else (2 if char_lvl < 17 else 3)
        used_count = self.actor.feature_uses.get('indomitable_used_count', 0)
        if used_count >= max_uses:
            return self._refuse(f"No Indomitable uses remaining ({used_count}/{max_uses} used, regains on long rest).")

        save_type = self.request.data.get('save_type', 'CON').upper()
        r, _ = roll_d20()
        save_mod = self.actor.get_ability_modifier(save_type)
        prof_bonus = self.actor.character.proficiency_bonus if self.actor.character else 2
        prof = self.actor.is_proficient_in_save(save_type)
        is_2024 = bool(self.actor.character and getattr(self.actor.character, 'ruleset_version', '') == '2024')
        fighter_bonus = char_lvl if is_2024 else 0
        aura_bonus = getattr(self.actor, 'get_aura_of_protection_bonus', lambda: 0)()
        magic_saves_bonus = self.actor.get_magic_item_bonuses().get('to_saves', 0) if hasattr(self.actor, 'get_magic_item_bonuses') else 0
        actor_exhaustion = getattr(self.actor, 'get_exhaustion_level', lambda: 0)()
        new_total, breakdown = calculate_saving_throw(
            r, save_mod, prof_bonus, prof,
            other_modifiers=fighter_bonus + aura_bonus + magic_saves_bonus,
            exhaustion_level=actor_exhaustion
        )

        self.actor.feature_uses['indomitable_used_count'] = used_count + 1
        self.actor.save(update_fields=['feature_uses'])

        bonus_str = f" (including +{fighter_bonus} Fighter level bonus)" if fighter_bonus > 0 else ""
        desc = f"🛡️ {self.actor.get_name()} draws upon Indomitable to reroll their {save_type} save! New result: {new_total}{bonus_str} ({max_uses - (used_count + 1)} uses left)."
        combat_action = self._log('Indomitable (Save Reroll)', desc)
        return Response({
            "message": desc,
            "new_roll": r,
            "save_total": new_total,
            "remaining_uses": max_uses - (used_count + 1),
            "action": CombatActionSerializer(combat_action).data
        })

    def _arcane_recovery(self):
        """Wizard: get spell slots back"""
        if not self.actor.has_arcane_recovery():
            return self._refuse("Arcane Recovery is a Wizard class feature.")
        if self.actor.action_used or self.actor.attacks_remaining <= 0:
            return self._refuse(f"{self.actor.get_name()} has already used their action this turn.")
        if self.actor.is_arcane_recovery_used():
            return self._refuse("Arcane Recovery can only be used once per day (already expended).")

        stats = getattr(self.actor.character, 'stats', None)
        if not stats or not stats.spell_slots:
            return self._refuse(f"{self.actor.get_name()} has no spell slots to recover.")

        expended = dict(stats.expended_spell_slots or {})
        max_recoverable_levels = self.actor.get_arcane_recovery_max_levels()
        recovered_slots = self.request.data.get('recovered_slots')
        recovered_details = []

        if recovered_slots and isinstance(recovered_slots, dict):
            # User specified exact slots to recover (e.g. {"1": 2} or {"2": 1})
            total_levels = 0
            for lvl_str, count in recovered_slots.items():
                try:
                    lvl = int(lvl_str)
                    cnt = int(count)
                except (ValueError, TypeError):
                    continue
                if cnt <= 0:
                    continue
                if lvl >= 6:
                    return self._refuse("Arcane Recovery cannot recover spell slots of 6th level or higher.")
                if lvl < 1:
                    return self._refuse("Invalid spell slot level.")
                exp_count = int(expended.get(str(lvl), 0))
                if cnt > exp_count:
                    return self._refuse(f"Cannot recover {cnt} level {lvl} slots (only {exp_count} currently expended).")
                total_levels += lvl * cnt

            if total_levels == 0:
                return self._refuse("No spell slots chosen for recovery.")
            if total_levels > max_recoverable_levels:
                return self._refuse(f"Combined spell slot levels ({total_levels}) exceed Arcane Recovery limit ({max_recoverable_levels} levels).")

            for lvl_str, count in recovered_slots.items():
                cnt = int(count)
                if cnt > 0:
                    lvl = int(lvl_str)
                    expended[str(lvl)] = max(0, int(expended.get(str(lvl), 0)) - cnt)
                    recovered_details.append(f"{cnt}x Level {lvl}")
        else:
            # Auto-recovery: prioritize highest eligible slots (1..5)
            remaining_levels = max_recoverable_levels
            max_slot_key = max([int(k) for k in stats.spell_slots.keys()] or [1])
            for lvl in range(min(5, max_slot_key), 0, -1):
                lvl_str = str(lvl)
                exp_count = int(expended.get(lvl_str, 0))
                recovered_for_lvl = 0
                while exp_count > 0 and remaining_levels >= lvl:
                    exp_count -= 1
                    remaining_levels -= lvl
                    recovered_for_lvl += 1
                if recovered_for_lvl > 0:
                    expended[lvl_str] = exp_count
                    recovered_details.append(f"{recovered_for_lvl}x Level {lvl}")

            if not recovered_details:
                return self._refuse("All spell slots (levels 1-5) are already at full capacity.")

        stats.expended_spell_slots = expended
        stats.save(update_fields=['expended_spell_slots'])

        if not isinstance(self.actor.feature_uses, dict):
            self.actor.feature_uses = {}
        self.actor.feature_uses['arcane_recovery_used'] = True
        self.actor.action_used = True
        self.actor.attacks_remaining = 0
        self.actor.save(update_fields=['feature_uses', 'action_used', 'attacks_remaining'])

        details_str = ", ".join(recovered_details)
        desc = f"🔮 {self.actor.get_name()} channels Arcane Recovery, drawing upon magical study to restore {details_str} spell slot(s)! (Expended for today)"
        combat_action = self._log('Arcane Recovery', desc)
        return Response({
            "message": desc,
            "recovered": details_str,
            "expended_spell_slots": stats.expended_spell_slots,
            "action": CombatActionSerializer(combat_action).data
        })

    def _natural_recovery(self):
        """Land Druid: get spell slots back"""
        if not self.actor.is_land_druid():
            return self._refuse(f"{self.actor.get_name()} is not a Circle of the Land Druid.")

        slots_to_rec = self.request.data.get('recovered_slots')
        res = resolve_natural_recovery(self.actor, slots_to_recover=slots_to_rec)
        if not res.get('success'):
            return self._refuse(res.get('message'))

        self.actor.action_used = True
        self.actor.attacks_remaining = 0
        self.actor.save(update_fields=['action_used', 'attacks_remaining'])

        desc = res.get('annotation')
        combat_action = self._log('Natural Recovery', desc)
        return Response({
            "message": desc,
            "recovered": res.get('recovered'),
            "action": CombatActionSerializer(combat_action).data
        })

    def _lands_aid(self):
        """Land Druid: harm foes and heal an ally in an area"""
        if not self.actor.is_land_druid():
            return self._refuse(f"{self.actor.get_name()} is not a Circle of the Land Druid.")

        tx = self.request.data.get('target_x', self.actor.position_x or 0)
        ty = self.request.data.get('target_y', self.actor.position_y or 0)
        heal_target_id = self.request.data.get('heal_target_id')
        heal_p = self.session.participants.filter(id=heal_target_id).first() if heal_target_id else None

        res = resolve_lands_aid(self.session, self.actor, int(tx), int(ty), heal_target=heal_p)
        if not res.get('success'):
            return self._refuse(res.get('message'))

        desc = res.get('annotation')
        combat_action = self._log("Land's Aid", desc, damage_amount=res.get('damage_base', 0))
        return Response({
            "message": desc,
            "targets_hit": res.get('targets_hit', []),
            "healed_amount": res.get('healed_amount', 0),
            "healed_target": res.get('healed_target'),
            "action": CombatActionSerializer(combat_action).data
        })

    def _elemental_affinity(self):
        """Draconic Sorcerer: resistance to the dragon's damage type"""
        if not self.actor.is_draconic_sorcerer():
            return self._refuse(f"{self.actor.get_name()} is not a Draconic Sorcerer.")

        res = activate_elemental_affinity_resistance(self.actor)
        if not res.get('success'):
            return self._refuse(res.get('message'))

        desc = res.get('annotation')
        combat_action = self._log('Elemental Affinity Resistance', desc)
        return Response({
            "message": desc,
            "damage_type": res.get('damage_type'),
            "remaining_sorcery_points": res.get('remaining_sorcery_points'),
            "action": CombatActionSerializer(combat_action).data
        })

    def _dragon_wings(self):
        """Draconic Sorcerer: grow or fold wings"""
        if not self.actor.is_draconic_sorcerer():
            return self._refuse(f"{self.actor.get_name()} is not a Draconic Sorcerer.")

        manifest = bool(self.request.data.get('manifest', True))
        res = toggle_dragon_wings(self.actor, manifest=manifest)
        if not res.get('success'):
            return self._refuse(res.get('message'))

        self.actor.bonus_action_used = True
        self.actor.save(update_fields=['bonus_action_used'])

        desc = res.get('annotation')
        combat_action = self._log('Dragon Wings', desc)
        return Response({
            "message": desc,
            "manifested": res.get('manifested'),
            "fly_speed": res.get('fly_speed', 0),
            "action": CombatActionSerializer(combat_action).data
        })

    def _cutting_words(self):
        """Lore Bard: lower a roll of an enemy"""
        if not self.actor.is_lore_bard():
            return self._refuse(f"{self.actor.get_name()} is not a College of Lore Bard.")

        roll_type = self.request.data.get('roll_type', 'attack')
        roll_val = int(self.request.data.get('roll_value', 15))
        res = resolve_cutting_words(self.session, self.actor, self.target, roll_type=roll_type, roll_value=roll_val)
        if not res.get('success'):
            return self._refuse(res.get('message'))

        desc = res.get('annotation')
        combat_action = CombatAction.objects.create(
            combat_session=self.session,
            actor=self.actor,
            target=self.target,
            action_type='reaction',
            attack_name='Cutting Words',
            is_reaction=True,
            round_number=self.session.current_round,
            turn_number=self.session.current_turn_index,
            description=desc
        )
        return Response({
            "message": desc,
            "reduction": res.get('reduction'),
            "modified_value": res.get('modified_value'),
            "remaining_uses": res.get('remaining_uses'),
            "action": CombatActionSerializer(combat_action).data
        })

    def _peerless_skill(self):
        """Lore Bard: add Bardic Inspiration to your own check"""
        if not self.actor.is_lore_bard():
            return self._refuse(f"{self.actor.get_name()} is not a College of Lore Bard.")

        check_tot = int(self.request.data.get('check_total', 10))
        new_tot, annot = resolve_peerless_skill(self.actor, check_tot)

        combat_action = self._log('Peerless Skill', annot)
        return Response({
            "message": annot,
            "original_total": check_tot,
            "new_total": new_tot,
            "action": CombatActionSerializer(combat_action).data
        })


# What the name of a feature has to contain, and what plays it out. The first match counts
FEATURES = (
    (('lay on hands',), FeatureUse._lay_on_hands),
    (('second wind',), FeatureUse._second_wind),
    (('rage',), FeatureUse._rage),
    (('reckless attack',), FeatureUse._reckless_attack),
    (('action surge',), FeatureUse._action_surge),
    (('cunning action',), FeatureUse._cunning_action),
    (('turn undead',), FeatureUse._turn_undead),
    (('preserve life',), FeatureUse._preserve_life),
    (('sacred weapon',), FeatureUse._sacred_weapon),
    (('turn the unholy',), FeatureUse._turn_the_unholy),
    (('bardic inspiration',), FeatureUse._bardic_inspiration),
    (('flurry of blows',), FeatureUse._flurry_of_blows),
    (('martial arts', 'bonus unarmed strike'), FeatureUse._martial_arts),
    (('patient defense',), FeatureUse._patient_defense),
    (('step of the wind',), FeatureUse._step_of_the_wind),
    (('stunning strike',), FeatureUse._stunning_strike),
    (('wholeness of body',), FeatureUse._wholeness_of_body),
    (('wild shape',), FeatureUse._wild_shape),
    (('indomitable',), FeatureUse._indomitable),
    (('arcane recovery',), FeatureUse._arcane_recovery),
    (('natural recovery',), FeatureUse._natural_recovery),
    (("land's aid", 'lands aid'), FeatureUse._lands_aid),
    (('elemental affinity',), FeatureUse._elemental_affinity),
    (('dragon wings',), FeatureUse._dragon_wings),
    (('cutting words',), FeatureUse._cutting_words),
    (('peerless skill',), FeatureUse._peerless_skill),
)
