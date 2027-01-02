"""
Class features of SRD 5.2 characters that add something to attacks, spells and turns.

Characters with the 2014 rules never have any of these: `has` is False for them.
"""
import random
import re

from django.utils import timezone

from combat.turn_effects import until_next_turn
from combat.utils import calculate_saving_throw, roll_d20

MINUTE = 10  # rounds

# Cunning Strike effects: (Sneak Attack dice they cost, the feature that gives them)
CUNNING_STRIKES = {
    'poison': (1, 'Cunning Strike'),
    'trip': (1, 'Cunning Strike'),
    'withdraw': (1, 'Cunning Strike'),
    'daze': (2, 'Devious Strikes'),
    'obscure': (3, 'Devious Strikes'),
    'knock out': (6, 'Devious Strikes'),
}
BRUTAL_STRIKES = {
    'forceful blow': 'Brutal Strike',
    'hamstring blow': 'Brutal Strike',
    'staggering blow': 'Improved Brutal Strike',
    'sundering blow': 'Improved Brutal Strike',
}
# Uses that come back with a long rest: {what feature_uses counts: feature}
LONG_REST_USES = (
    'innate_sorcery_used', 'tireless_used', 'natures_veil_used', 'intimidating_presence_used', 'overchannel_used',
    'persistent_rage_used', 'uncanny_metabolism_used', 'dark_luck_used', 'hurl_used', 'holy_nimbus_used',
)
SHORT_REST_USES = ('stroke_of_luck_used', 'fiendish_resilience_used')
# What ends when the character's next turn starts
TURN_FLAGS = (
    'used_this_turn', 'steady_aim', 'steadied', 'free_movement', 'stroke_of_luck_ready', 'eldritch_smite_ready',
    'quivering_palm_ready', 'hurl_ready', 'legendary_spent',
)

# Where a caster keeps the creature that it marked or cursed
QUARRY_KEYS = {"hunter's mark": 'hunters_mark_target_id', 'hex': 'hex_target_id'}


def is_quarry(attacker, target, spell):
    """Whether the attacker's mark or curse is on this target. One without a target counts for all."""
    marked = (attacker.feature_uses or {}).get(QUARRY_KEYS[spell])
    return marked is None or marked == target.id


class FeatureError(Exception):
    """Why a feature can't be used now, in words for the player."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def has(participant, feature):
    return bool(
        participant and participant.character and participant.uses_srd_5_2()
        and participant._has_character_feature(feature, exact=True))


def chose(participant, feature, option):
    from combat.subclasses import _chosen_option
    return has(participant, feature) and _chosen_option(participant, feature) == option


def _level(participant):
    return participant.character.level or 1


def _uses(participant):
    if not isinstance(participant.feature_uses, dict):
        participant.feature_uses = {}
    return participant.feature_uses


def _save_uses(participant):
    participant.save(update_fields=['feature_uses'])


def _first_time_this_turn(participant, what):
    used = _uses(participant).setdefault('used_this_turn', [])
    if what in used:
        return False
    used.append(what)
    _save_uses(participant)
    return True


def _lasts(participant, key):
    """Whether an effect that runs for some rounds is still on. The conscious mind has to hold it."""
    until = (participant.feature_uses or {}).get(key)
    return bool(until) and participant.combat_session.current_round < until and not participant.is_incapacitated()


def _dice(count, sides, critical=False):
    return sum(random.randint(1, sides) for _ in range(count * (2 if critical else 1)))


def highest_roll(formula):
    """The most a formula such as 2d8+3 can give."""
    dice = re.match(r'\s*(\d+)d(\d+)\s*([+-]\s*\d+)?', formula or '')
    if not dice:
        return 0
    return int(dice[1]) * int(dice[2]) + int((dice[3] or '0').replace(' ', ''))


def best_type(target, types):
    """The damage type, of those the attacker may choose from, that the target resists least."""
    return max(types, key=lambda name: target._resist_damage(20, name)[0])


def takes_staggered(target):
    """Staggering Blow: disadvantage on the next saving throw."""
    if not (target.feature_uses or {}).get('staggering_blow'):
        return False
    target.feature_uses.pop('staggering_blow')
    _save_uses(target)
    return True


def roll_save(target, ability, dc, magic=False, helped=False):
    """
    Whether the target makes its saving throw, and a note for the log. `magic`: it's against a spell.
    `helped`: something else gives advantage on this one.
    """
    from combat.condition_effects import is_auto_fail_save
    if is_auto_fail_save(target, ability):
        return False, f'automatically failed the {ability} save'
    from combat.lasting_spells import save_hindered
    from combat.srd_class_triggers import rescue_save, save_advantage
    hindered = takes_staggered(target) or save_hindered(target, ability)
    helped = helped or save_advantage(target, ability, magic=magic)
    roll, _ = roll_d20(
        advantage=helped and not hindered, disadvantage=hindered and not helped, lucky=target.has_lucky_trait())
    other = target.get_aura_of_protection_bonus() + target.get_magic_item_bonuses().get('to_saves', 0)
    other += random.randint(1, 4) if target.has_buff('bless') else 0
    other -= random.randint(1, 4) if target.has_buff('bane') else 0
    total, _ = calculate_saving_throw(
        roll, target.get_save_modifier(ability), 0, False, other_modifiers=other,
        exhaustion_level=target.get_exhaustion_level())
    total, _ = rescue_save(target, ability, roll, total, dc)
    saved, note = total >= dc, ''
    if not saved:
        resisted, saved, _ = target.check_legendary_resistance(ability, dc, total)
        note = ' with Legendary Resistance' if resisted and saved else ''
    return saved, f"{'made' if saved else 'failed'} the {ability} save ({total} vs DC {dc}){note}"


def give_condition(session, target, name, source, repeat_save=None, until_damage=False, last_round=None):
    """
    Give a condition that ends with a save at the end of the target's turn (`repeat_save` is
    (ability, dc)), with damage, or after `last_round`. Returns False if the target is immune.
    """
    from bestiary.models import Condition
    from combat.models import ConditionApplication

    condition = Condition.objects.filter(name__iexact=name).first() or Condition.objects.create(name=name)
    if not target.apply_condition(condition):
        return False
    target.condition_applications.filter(condition=condition, removed_at__isnull=True).update(
        removed_at=timezone.now(), removal_reason='replaced')
    uses = _uses(target)
    uses.setdefault('save_ends', {}).pop(name, None)
    if repeat_save:
        uses['save_ends'][name] = {'ability': repeat_save[0], 'dc': repeat_save[1], 'source': source}
    if until_damage:
        uses['until_damage'] = sorted({*uses.get('until_damage', []), name})
    if last_round:
        ConditionApplication.objects.create(
            participant=target, condition=condition, applied_round=session.current_round,
            applied_turn=session.current_turn_index, duration_type='round',
            duration_rounds=max(1, last_round - session.current_round), expires_at_round=last_round,
            source_type='ability', source_name=source)
    _save_uses(target)
    return True


def end_condition(target, name):
    """End a condition early, whatever would have ended it otherwise."""
    for condition in list(target.conditions.filter(name__iexact=name)):
        target.conditions.remove(condition)
        target.condition_applications.filter(condition=condition, removed_at__isnull=True).update(
            removed_at=timezone.now(), removal_reason='ended')
    _uses(target).get('save_ends', {}).pop(name.lower(), None)
    _save_uses(target)


def slots_left(participant):
    """{level: unspent spell slots}"""
    stats = participant.character.stats
    spent = stats.expended_spell_slots or {}
    left = {int(level): int(most) - int(spent.get(level, 0)) for level, most in (stats.spell_slots or {}).items()}
    return {level: count for level, count in left.items() if count > 0}


def spend_slot(participant, level):
    stats = participant.character.stats
    spent = stats.expended_spell_slots or {}
    stats.expended_spell_slots = {**spent, str(level): int(spent.get(str(level), 0)) + 1}
    stats.save(update_fields=['expended_spell_slots'])


def spend_highest_slot(participant):
    """Spend a warlock's Pact Magic slot. Returns its level, or 0 without one."""
    level = max(slots_left(participant), default=0)
    if level:
        spend_slot(participant, min(level, 5))
    return min(level, 5)


def end_on_damage(target):
    """Damage ends conditions such as those of Knock Out and Abjure Foes."""
    names = (target.feature_uses or {}).pop('until_damage', None)
    if not names:
        return
    for condition in list(target.conditions.filter(name__in=names)):
        target.conditions.remove(condition)
        target.condition_applications.filter(condition=condition, removed_at__isnull=True).update(
            removed_at=timezone.now(), removal_reason='damage')
        target.feature_uses.get('save_ends', {}).pop(condition.name.lower(), None)
    target.feature_uses.pop('abjured', None)
    _save_uses(target)


def push(session, source, target, feet):
    """Push the target straight away from the source, until something is in the way. Returns the feet moved."""
    from combat.battlefield import is_tile_solid

    dx, dy = target.position_x - source.position_x, target.position_y - source.position_y
    if not dx and not dy:
        dx = 1
    step_x = 0 if abs(dy) > abs(dx) * 1.5 else (dx > 0) - (dx < 0)
    step_y = 0 if abs(dx) > abs(dy) * 1.5 else (dy > 0) - (dy < 0)
    tiles = target.get_size_dimensions()['tiles']
    others = list(session.participants.filter(is_active=True, current_hp__gt=0).exclude(pk=target.pk))
    start = target.position_x, target.position_y

    def free():
        for x in range(target.position_x, target.position_x + tiles * 5, 5):
            for y in range(target.position_y, target.position_y + tiles * 5, 5):
                if not (0 <= x <= 45 and 0 <= y <= 35) or is_tile_solid(session.id, x // 5, y // 5):
                    return False
        return all(target.get_distance_to(other) > 0 for other in others)

    moved = 0
    while moved < feet:
        before = target.position_x, target.position_y
        target.position_x += step_x * 5
        target.position_y += step_y * 5
        if not free():
            target.position_x, target.position_y = before
            break
        moved += 5
    if (target.position_x, target.position_y) != start:
        target.save(update_fields=['position_x', 'position_y'])
    return moved


def give_free_movement(participant):
    """Movement of up to half the speed that doesn't provoke opportunity attacks."""
    feet = participant.speed // 2 // 5 * 5
    _uses(participant)['free_movement'] = feet
    _save_uses(participant)
    return feet


# ---------------------------------------------------------------------------
# Attack rolls
# ---------------------------------------------------------------------------

def attack_advantage(attacker, target):
    """What gives this attack advantage. What helps only one attack is used up by it."""
    uses = attacker.feature_uses or {}
    reasons = []
    if uses.get('steady_aim'):
        uses.pop('steady_aim')
        _save_uses(attacker)
        reasons.append('Steady Aim')
    studied = uses.get('studied')
    if studied and studied['target'] == target.pk:
        uses.pop('studied')
        _save_uses(attacker)
        if attacker.combat_session.current_round <= studied['until']:
            reasons.append('Studied Attacks')
    if has(attacker, 'Precise Hunter') and attacker.has_buff("hunter's mark"):
        if is_quarry(attacker, target, "hunter's mark"):
            reasons.append('Precise Hunter')
    return reasons


def is_elusive(target):
    """No attack roll can have advantage against an Elusive rogue."""
    return has(target, 'Elusive') and not target.is_incapacitated()


def sundering_bonus(attacker, target):
    """Sundering Blow: +5 for the next attack roll that someone else makes against the target."""
    uses = target.feature_uses or {}
    if uses.get('sundered_by') in (None, attacker.pk):
        return 0
    uses.pop('sundered_by')
    _save_uses(target)
    return 5


def missed(attacker, target):
    if has(attacker, 'Studied Attacks'):
        _uses(attacker)['studied'] = {'target': target.pk, 'until': attacker.combat_session.current_round + 1}
        _save_uses(attacker)


# ---------------------------------------------------------------------------
# Extra damage and effects of a hit
# ---------------------------------------------------------------------------

def extra_hit_damage(attacker, target, critical, melee, ability):
    """
    [(amount, damage type, note)] that a weapon or unarmed hit deals on top. No type means the
    type of the attack itself.
    """
    extra = []
    if melee and attacker.character and attacker.uses_srd_5_2():
        from combat.srd_class_triggers import pact_weapon_damage
        extra += pact_weapon_damage(attacker, target, critical)
    if melee and has(attacker, 'Radiant Strikes'):
        extra.append((_dice(1, 8, critical), 'radiant', 'Radiant Strikes'))
    uses = attacker.feature_uses or {}
    if (ability == 'STR' and uses.get('reckless_attack_active') and attacker.is_raging()
            and has(attacker, 'Frenzy') and _first_time_this_turn(attacker, 'frenzy')):
        extra.append((_dice(attacker.get_rage_damage_bonus(), 6, critical), None, 'Frenzy'))
    for feature, option, improved, types in (
        ('Blessed Strikes', 'divine strike', 'Improved Blessed Strikes', ('radiant', 'necrotic')),
        ('Elemental Fury', 'primal strike', 'Improved Elemental Fury', ('cold', 'fire', 'lightning', 'thunder')),
    ):
        if chose(attacker, feature, option) and _first_time_this_turn(attacker, option):
            dice = 2 if has(attacker, improved) else 1
            extra.append((_dice(dice, 8, critical), best_type(target, types), option.title()))
    return extra


def _requested(data, key, choices, attacker, most):
    wanted = data.get(key) or []
    if isinstance(wanted, str):
        wanted = [wanted]
    wanted = list(dict.fromkeys(str(name).strip().lower() for name in wanted))
    label = key.replace('_', ' ').title()
    for name in wanted:
        if name not in choices:
            raise FeatureError(f'{name.title()} is not a {label} effect.')
        feature = choices[name][1] if isinstance(choices[name], tuple) else choices[name]
        if not has(attacker, feature):
            raise FeatureError(f"{attacker.get_name()} doesn't have {feature}.")
    if len(wanted) > most:
        raise FeatureError(f'{attacker.get_name()} can use {most} {label} effect{"s" if most > 1 else ""} at a time.')
    return wanted


def requested_cunning_strikes(attacker, data):
    wanted = _requested(
        data, 'cunning_strike', CUNNING_STRIKES, attacker, 2 if has(attacker, 'Improved Cunning Strike') else 1)
    dice = (_level(attacker) + 1) // 2 if wanted else 0
    if wanted and sum(CUNNING_STRIKES[name][0] for name in wanted) > dice:
        raise FeatureError(f'Those effects cost more than the {dice}d6 of Sneak Attack.')
    return wanted


def requested_brutal_strikes(attacker, data, ability):
    # Level 17 allows two different effects
    improved = has(attacker, 'Improved Brutal Strike') and _level(attacker) >= 17
    wanted = _requested(data, 'brutal_strike', BRUTAL_STRIKES, attacker, 2 if improved else 1)
    if wanted:
        if not (attacker.feature_uses or {}).get('reckless_attack_active'):
            raise FeatureError('Use Reckless Attack before a Brutal Strike.')
        if ability != 'STR':
            raise FeatureError('A Brutal Strike needs a Strength-based attack.')
        if 'brutal strike' in attacker.feature_uses.get('used_this_turn', []):
            raise FeatureError('Brutal Strike has already been used this turn.')
    return wanted


def brutal_strike_damage(attacker, critical):
    return _dice(2 if _level(attacker) >= 17 else 1, 10, critical)


def start_brutal_strike(attacker):
    _first_time_this_turn(attacker, 'brutal strike')


def brutal_strike_effects(session, attacker, target, effects):
    notes = []
    for effect in effects:
        if effect == 'forceful blow':
            pushed = push(session, attacker, target, 15)
            notes.append(
                f'Forceful Blow: pushed {pushed} ft, and {attacker.get_name()} can move '
                f'{give_free_movement(attacker)} ft without provoking opportunity attacks')
        elif effect == 'hamstring blow':
            until_next_turn(attacker, target, {'hamstrung': 15})
            notes.append('Hamstring Blow: 15 ft slower')
        elif effect == 'staggering blow':
            until_next_turn(attacker, target, {'staggering_blow': True, 'no_opportunity_attacks': True})
            notes.append('Staggering Blow: its next save is harder, and it makes no opportunity attacks')
        elif effect == 'sundering blow':
            until_next_turn(attacker, target, {'sundered_by': attacker.pk})
            notes.append("Sundering Blow: +5 for the next ally's attack on it")
    return notes


def cunning_strike_effects(session, attacker, target, effects):
    from combat.monster_effects import _last_round_of_next_turn

    dc = 8 + attacker.get_ability_modifier('DEX') + attacker.character.proficiency_bonus
    notes = []
    for effect in effects:
        if effect == 'withdraw':
            notes.append(f'Withdraw: can move {give_free_movement(attacker)} ft without provoking opportunity attacks')
            continue
        if target.current_hp <= 0:
            continue
        if effect == 'trip' and target.get_size() not in ('T', 'S', 'M', 'L'):
            notes.append('Trip: the target is too big')
            continue
        ability = 'DEX' if effect in ('trip', 'obscure') else 'CON'
        saved, note = roll_save(target, ability, dc)
        result = note
        if not saved:
            applied = True
            if effect == 'poison':
                applied = give_condition(session, target, 'poisoned', 'Cunning Strike', repeat_save=('CON', dc))
            elif effect == 'trip':
                applied = give_condition(session, target, 'prone', 'Cunning Strike')
            elif effect == 'obscure':
                applied = give_condition(
                    session, target, 'blinded', 'Cunning Strike', last_round=_last_round_of_next_turn(session, target))
            elif effect == 'knock out':
                applied = give_condition(
                    session, target, 'unconscious', 'Cunning Strike', repeat_save=('CON', dc), until_damage=True)
                if applied:
                    give_condition(session, target, 'prone', 'Cunning Strike')
            elif effect == 'daze':
                _uses(target)['dazed'] = True
                _save_uses(target)
            outcome = {
                'poison': 'Poisoned', 'trip': 'Prone', 'obscure': 'Blinded', 'knock out': 'Unconscious',
                'daze': 'Dazed',
            }[effect]
            result += f' and is {outcome}' if applied else f' but is immune to being {outcome}'
        notes.append(f'{effect.title()}: {result}')
    return notes


# ---------------------------------------------------------------------------
# Defences
# ---------------------------------------------------------------------------

def save_proficiency(participant, ability):
    return has(participant, 'Disciplined Survivor') or (
        ability in ('WIS', 'CHA') and has(participant, 'Slippery Mind'))


def damage_share(target, ability, saved, half_on_save):
    """How much of an effect's damage the target takes after its save: 1, 0.5 or 0."""
    if half_on_save and ability == 'DEX' and has(target, 'Evasion') and not target.is_incapacitated():
        return 0 if saved else 0.5
    if not saved:
        return 1
    return 0.5 if half_on_save else 0


def is_immune_to(participant, condition):
    """Conditions that a class feature keeps away."""
    if condition in ('charmed', 'frightened') and participant.is_raging() and has(participant, 'Mindless Rage'):
        return True
    if condition != 'charmed' or participant.participant_type != 'character':
        return False
    from combat.high_tier_passives import get_participant_distance, is_conscious
    for ally in participant.combat_session.participants.filter(participant_type='character', is_active=True):
        if has(ally, 'Aura of Devotion') and is_conscious(ally):
            if ally.pk == participant.pk or get_participant_distance(ally, participant) <= (
                    30 if _level(ally) >= 18 else 10):
                return True
    return False


def end_conditions_of_rage(participant):
    """Mindless Rage ends Charmed and Frightened. Returns their names."""
    if not has(participant, 'Mindless Rage'):
        return []
    ended = [c for c in participant.conditions.all() if c.name.lower() in ('charmed', 'frightened')]
    participant.conditions.remove(*ended)
    return [c.name for c in ended]


def resists(participant, damage_type):
    """The feature that gives resistance to this damage, or None."""
    if damage_type != 'force' and has(participant, 'Superior Defense') and _lasts(participant, 'superior_defense'):
        return 'Superior Defense'
    from combat.srd_class_triggers import resists as resists_for_now
    return resists_for_now(participant, damage_type)


def keeps_concentration(participant):
    """Relentless Hunter: damage can't break concentration on Hunter's Mark."""
    return (participant.concentration_spell or '').lower() == "hunter's mark" and has(participant, 'Relentless Hunter')


def react_to_hit(target, parts):
    """
    Uncanny Dodge, Deflect Attacks or Superior Hunter's Defense against a monster's hit, used on the first hit while the
    reaction is there. Returns the damage parts that are left and a note, or (parts, '').
    """
    if not target.can_use_reaction() or target.is_incapacitated():
        return parts, ''
    total = sum(amount for amount, _ in parts)
    if has(target, 'Uncanny Dodge'):
        name, less = 'Uncanny Dodge', total - total // 2
    elif has(target, 'Deflect Attacks') and (has(target, 'Deflect Energy') or any(
            damage_type in ('bludgeoning', 'piercing', 'slashing') for _, damage_type in parts)):
        name = 'Deflect Attacks'
        less = random.randint(1, 10) + target.get_ability_modifier('DEX') + _level(target)
    else:
        from combat.srd_class_triggers import hunters_defense
        return parts, hunters_defense(target, parts)
    less = max(0, min(less, total))
    left, remaining = less, []
    for amount, damage_type in parts:
        taken = min(amount, left)
        left -= taken
        remaining.append((amount - taken, damage_type))
    target.use_reaction()
    return remaining, f'⚡ {target.get_name()} uses {name}: {less} less damage.'


def is_limited(participant):
    """Whether the creature can only move or act on its turn, not both (Daze, Abjure Foes)."""
    uses = participant.feature_uses or {}
    return bool(uses.get('dazed') or (uses.get('abjured') and participant.has_condition('Frightened')))


# ---------------------------------------------------------------------------
# Spells
# ---------------------------------------------------------------------------

class SpellFeatures:
    """What the caster's class features change about one spell."""

    def __init__(self, caster, spell, slot_level, is_cantrip, is_healing, targets, overchannel=False):
        self.caster = caster
        self.is_healing = is_healing
        self.slot_level = 0 if is_cantrip else int(slot_level or getattr(spell, 'level', 0) or 0)
        self.is_cantrip = is_cantrip
        evocation = getattr(spell, 'school', '') == 'evocation'
        wizard = caster.is_wizard()
        self.potent_cantrip = is_cantrip and has(caster, 'Potent Cantrip')
        self.overchannel = bool(overchannel)
        if overchannel and not (
                has(caster, 'Overchannel') and wizard and not is_healing and 1 <= self.slot_level <= 5):
            raise FeatureError('Overchannel works on Wizard spells that deal damage, with a level 1-5 slot.')
        self.maximum = self.overchannel or (is_healing and has(caster, 'Supreme Healing'))

        self.bonus, self.bonus_name = 0, ''
        if is_cantrip and not is_healing and (
                chose(caster, 'Blessed Strikes', 'potent spellcasting')
                or chose(caster, 'Elemental Fury', 'potent spellcasting')):
            self.bonus, self.bonus_name = caster.get_ability_modifier('WIS'), 'Potent Spellcasting'
        elif evocation and wizard and not is_healing and has(caster, 'Empowered Evocation'):
            self.bonus, self.bonus_name = caster.get_ability_modifier('INT'), 'Empowered Evocation'
        self.bonus = max(0, self.bonus)

        self.sculpted = set()
        if evocation and has(caster, 'Sculpt Spells'):
            allies = [t.pk for t in targets if t.pk != caster.pk and t.participant_type == caster.participant_type]
            self.sculpted = set(allies[:1 + self.slot_level])

    def roll(self, formula, rolled):
        """`rolled`, or the highest roll if this spell doesn't leave it to the dice."""
        return highest_roll(formula) if self.maximum and highest_roll(formula) else rolled

    def after(self, damaged, healed_others):
        """What happens to the caster once the spell is done. Returns notes for the log."""
        caster, notes = self.caster, []
        if self.overchannel:
            # The first one since the last long rest is free
            used = _uses(caster).get('overchannel_used', 0)
            caster.feature_uses['overchannel_used'] = used + 1
            _save_uses(caster)
            if used:
                damage = _dice((used + 1) * self.slot_level, 12)
                caster.take_damage(damage)
                notes.append(f'{caster.get_name()} takes {damage} necrotic damage from Overchannel')
        if healed_others and self.slot_level and has(caster, 'Blessed Healer'):
            before = caster.current_hp
            caster.heal(2 + self.slot_level)
            if caster.current_hp > before:
                notes.append(f'Blessed Healer: {caster.get_name()} regains {caster.current_hp - before} HP')
        if damaged and self.is_cantrip and self.bonus_name == 'Potent Spellcasting' and has(
                caster, 'Improved Blessed Strikes'):
            points = 2 * caster.get_ability_modifier('WIS')
            if points > caster.temporary_hp:
                caster.temporary_hp = points
                caster.save(update_fields=['feature_uses'])
                notes.append(f'Improved Blessed Strikes: {caster.get_name()} gains {points} temporary HP')
        return notes


def spell_dc_bonus(caster):
    return 1 if has(caster, 'Innate Sorcery') and _lasts(caster, 'innate_sorcery_until') else 0


# ---------------------------------------------------------------------------
# Features that take an action
# ---------------------------------------------------------------------------

def _spend(actor, cost):
    if cost == 'action':
        if actor.action_used or actor.attacks_remaining <= 0:
            raise FeatureError(f'{actor.get_name()} has already used their action this turn.')
        actor.action_used, actor.attacks_remaining = True, 0
    elif cost == 'bonus action':
        if actor.bonus_action_used:
            raise FeatureError(f'{actor.get_name()} has already used their bonus action this turn.')
        actor.bonus_action_used = True


def _foes(session, actor, feet):
    foes = session.participants.filter(is_active=True, current_hp__gt=0).exclude(
        participant_type=actor.participant_type)
    near = [f for f in foes if not f.is_spell_object() and actor.get_distance_to(f) <= feet]
    return sorted(near, key=actor.get_distance_to)


def _divine_spark(session, actor, target, data):
    if target.pk == actor.pk:
        raise FeatureError('Divine Spark needs another creature as its target.')
    if actor.get_distance_to(target) > 30:
        raise FeatureError(f'{target.get_name()} is more than 30 feet away.')
    level = _level(actor)
    dice = 1 + (level >= 7) + (level >= 13) + (level >= 18)
    modifier = actor.get_ability_modifier('WIS')
    mode = str(data.get('mode') or ('damage' if target.participant_type == 'enemy' else 'heal')).lower()
    if mode == 'heal':
        amount = max(0, (dice * 8 if has(actor, 'Supreme Healing') else _dice(dice, 8)) + modifier)
        before = target.current_hp
        target.heal(amount)
        healed = target.current_hp - before
        return f'restores {healed} HP to {target.get_name()} with Divine Spark', {'actual_healed': healed}
    if target.current_hp <= 0:
        raise FeatureError(f'{target.get_name()} is already down.')
    amount = max(0, _dice(dice, 8) + modifier)
    damage_type = best_type(target, ('radiant', 'necrotic'))
    saved, note = roll_save(target, 'CON', actor.get_spell_save_dc('WIS'))
    target.take_damage(amount // 2 if saved else amount, damage_type=damage_type)
    dealt = target.last_damage_dealt
    return (
        f'strikes {target.get_name()} with Divine Spark: it {note} and takes {dealt} {damage_type} damage'
        f'{target.resistance_note()}'), {'damage': dealt}


def _innate_sorcery(session, actor, target, data):
    if _lasts(actor, 'innate_sorcery_until'):
        raise FeatureError('Innate Sorcery is already active.')
    actor.feature_uses['innate_sorcery_until'] = session.current_round + MINUTE
    return 'unleashes Innate Sorcery: for 1 minute their spell save DC is 1 higher and their spell attacks have advantage', {}


def _steady_aim(session, actor, target, data):
    if actor.movement_used > 0:
        raise FeatureError('Steady Aim only works if you haven\'t moved this turn.')
    actor.feature_uses.update(steady_aim=True, steadied=True)
    return "takes Steady Aim: advantage on their next attack this turn, but they can't move", {}


def _frighten(session, actor, foes, dc, source, **ends):
    results = []
    for foe in foes:
        saved, note = roll_save(foe, 'WIS', dc)
        if not saved:
            applied = give_condition(session, foe, 'frightened', source, **ends)
            note += ' and is Frightened' if applied else ' but is immune to being Frightened'
            if applied and source == 'Abjure Foes':
                _uses(foe)['abjured'] = True
                _save_uses(foe)
        results.append(f'{foe.get_name()} {note}')
    return '; '.join(results)


def _abjure_foes(session, actor, target, data):
    foes = _foes(session, actor, 60)[:max(1, actor.get_ability_modifier('CHA'))]
    if not foes:
        raise FeatureError('There is no enemy within 60 feet.')
    return 'uses Abjure Foes: ' + _frighten(
        session, actor, foes, actor.get_spell_save_dc('CHA'), 'Abjure Foes',
        until_damage=True, last_round=session.current_round + MINUTE), {}


def _intimidating_presence(session, actor, target, data):
    foes = _foes(session, actor, 30)
    if not foes:
        raise FeatureError('There is no enemy within 30 feet.')
    dc = 8 + actor.get_ability_modifier('STR') + actor.character.proficiency_bonus
    return 'uses Intimidating Presence: ' + _frighten(
        session, actor, foes, dc, 'Intimidating Presence', repeat_save=('WIS', dc)), {}


def _tireless(session, actor, target, data):
    points = max(1, random.randint(1, 8) + actor.get_ability_modifier('WIS'))
    if points > actor.temporary_hp:  # temporary hit points don't add up
        actor.temporary_hp = points
    return f'is Tireless and has {actor.temporary_hp} temporary HP', {}


def _natures_veil(session, actor, target, data):
    give_condition(session, actor, 'invisible', "Nature's Veil", last_round=session.current_round + 1)
    return "uses Nature's Veil and is Invisible until the end of their next turn", {}


def _superior_defense(session, actor, target, data):
    if _lasts(actor, 'superior_defense'):
        raise FeatureError('Superior Defense is already active.')
    actor.feature_uses['superior_defense'] = session.current_round + MINUTE
    return 'uses Superior Defense: resistance to all damage except force for 1 minute', {}


def _ready(key, text):
    """A feature that waits for the next attack this turn. The attack pays for it."""
    def run(session, actor, target, data):
        if actor.feature_uses.get(key):
            raise FeatureError('That is already prepared for your next attack.')
        actor.feature_uses[key] = True
        return text, {}
    return run


def _holy_nimbus(session, actor, target, data):
    if _lasts(actor, 'holy_nimbus'):
        raise FeatureError('Holy Nimbus is already active.')
    actor.feature_uses['holy_nimbus'] = session.current_round + 10 * MINUTE
    return 'fills their aura with a Holy Nimbus: enemies that start their turn in it take radiant damage', {}


def _quivering_palm(session, actor, target, data):
    if data.get('mode') != 'release':
        if actor.get_ki_pool_remaining() < 4:
            raise FeatureError('Quivering Palm needs 4 Focus Points.')
        return _ready('quivering_palm_ready', 'prepares Quivering Palm for their next unarmed hit this turn')(
            session, actor, target, data)
    victim = session.participants.filter(pk=actor.feature_uses.get('quivering_palm'), is_active=True).first()
    if not victim or victim.current_hp <= 0:
        raise FeatureError('Nobody has your vibrations in their body.')
    _spend(actor, 'action')
    del actor.feature_uses['quivering_palm']
    damage = _dice(10, 12)
    saved, note = roll_save(victim, 'CON', 8 + actor.get_ability_modifier('WIS') + actor.character.proficiency_bonus)
    victim.take_damage(damage // 2 if saved else damage, damage_type='force')
    return (
        f'ends the vibrations of Quivering Palm in {victim.get_name()}: it {note} and takes '
        f'{victim.last_damage_dealt} force damage{victim.resistance_note()}'), {'damage': victim.last_damage_dealt}


def _tactical_master(session, actor, target, data):
    mode = str(data.get('mode') or '').lower()
    if mode not in ('push', 'sap', 'slow', 'normal'):
        raise FeatureError('Choose Push, Sap, Slow or Normal.')
    actor.feature_uses['tactical_master'] = '' if mode == 'normal' else mode.title()
    if mode == 'normal':
        return "uses each weapon's own mastery again", {}
    return f'fights with the {mode.title()} mastery, whatever the weapon', {}


ENERGY_TYPES = (
    'Acid', 'Bludgeoning', 'Cold', 'Fire', 'Lightning', 'Necrotic', 'Piercing', 'Poison', 'Psychic', 'Radiant',
    'Slashing', 'Thunder',
)


def _fiendish_resilience(session, actor, target, data):
    mode = str(data.get('mode') or '').lower()
    if mode.title() not in ENERGY_TYPES:
        raise FeatureError('Choose a damage type.')
    actor.feature_uses['fiendish_resilience'] = mode
    return f'has resistance to {mode} damage from Fiendish Resilience', {}


def _fiendish_vigor(session, actor, target, data):
    actor.temporary_hp = max(actor.temporary_hp, 12)  # False Life: 2d4 + 4, always the highest roll
    return f'casts False Life with Fiendish Vigor and has {actor.temporary_hp} temporary HP', {}


RESTORABLE = ('paralyzed', 'stunned', 'blinded', 'frightened', 'charmed', 'deafened')


def _restoring_touch(session, actor, target, data):
    if target.participant_type != actor.participant_type:
        raise FeatureError('Restoring Touch helps an ally.')
    if actor.get_distance_to(target) > 5:
        raise FeatureError(f'{target.get_name()} is more than 5 feet away.')
    pool = actor.get_lay_on_hands_pool()
    ended = [name for name in RESTORABLE if target.has_condition(name)][:pool // 5]
    if not ended:
        raise FeatureError(f'{target.get_name()} has no condition that Restoring Touch can end.')
    for name in ended:
        end_condition(target, name)
    actor.feature_uses['lay_on_hands_pool'] = pool - 5 * len(ended)
    return f"uses Restoring Touch: {target.get_name()} is no longer {' or '.join(ended)}", {}


def _wild_resurgence(session, actor, target, data):
    if actor.get_wild_shape_uses_remaining() > 0:
        raise FeatureError('Wild Resurgence only works without any uses of Wild Shape left.')
    slots = slots_left(actor)
    if not slots:
        raise FeatureError('Wild Resurgence needs a spell slot.')
    if not _first_time_this_turn(actor, 'wild resurgence'):
        raise FeatureError('Wild Resurgence works once per turn.')
    spend_slot(actor, min(slots))
    actor.feature_uses['wild_shape_uses_remaining'] = 1
    return f'spends a level {min(slots)} spell slot on a use of Wild Shape', {}


def _wisdom_uses(actor):
    return max(1, actor.get_ability_modifier('WIS'))


class _Action:
    def __init__(self, name, run, cost, text, feature=None, uses=None, target='self', modes=()):
        self.name, self.run, self.cost, self.text = name, run, cost, text
        self.feature = feature or name
        self.uses = uses  # (feature_uses key that counts what was used, how many there are)
        self.target, self.modes = target, modes


ACTIONS = {action.name.lower(): action for action in (
    _Action('Divine Spark', _divine_spark, 'action', 'Within 30 ft: heal a creature, or damage it (Constitution save for half).',
            feature='Channel Divinity', target='any', modes=('Damage', 'Heal')),
    _Action('Innate Sorcery', _innate_sorcery, 'bonus action',
            'For 1 minute: spell save DC +1 and advantage on your spell attacks.', uses=('innate_sorcery_used', lambda a: 2)),
    _Action('Steady Aim', _steady_aim, 'bonus action',
            "Advantage on your next attack this turn. Only if you haven't moved, and you can't move afterwards."),
    _Action('Abjure Foes', _abjure_foes, 'action',
            'The nearest enemies within 60 ft make a Wisdom save or are Frightened until they take damage.'),
    _Action('Intimidating Presence', _intimidating_presence, 'bonus action',
            'Enemies within 30 ft make a Wisdom save or are Frightened. Used up, it takes a use of Rage instead.',
            uses=('intimidating_presence_used', lambda a: 1)),
    _Action('Tireless', _tireless, 'action', 'Gain 1d8 + Wisdom modifier temporary hit points.',
            uses=('tireless_used', _wisdom_uses)),
    _Action("Nature's Veil", _natures_veil, 'bonus action', 'Be Invisible until the end of your next turn.',
            uses=('natures_veil_used', _wisdom_uses)),
    _Action('Superior Defense', _superior_defense, 'no action',
            'For 3 Focus Points: resistance to all damage except force for 1 minute.'),
    _Action('Holy Nimbus', _holy_nimbus, 'bonus action',
            'For 10 minutes, enemies that start their turn in your aura take radiant damage, and you have advantage on '
            'saves against Fiends and Undead. Used up, it takes a level 5 spell slot instead.',
            uses=('holy_nimbus_used', lambda a: 1)),
    _Action('Restoring Touch', _restoring_touch, 'bonus action',
            'For 5 points of Lay on Hands each, end Blinded, Charmed, Deafened, Frightened, Paralyzed or Stunned on a '
            'creature within 5 ft.', target='any'),
    _Action('Stroke of Luck', _ready('stroke_of_luck_ready', 'trusts their luck: a miss this turn becomes a 20'),
            'no action', 'If your next attack this turn misses, the roll becomes a 20. Otherwise it saves you when you '
            'fail a saving throw.', uses=('stroke_of_luck_used', lambda a: 1)),
    _Action('Quivering Palm', _quivering_palm, 'no action',
            'Prepare: your next unarmed hit this turn costs 4 Focus Points and starts vibrations. Release (takes your '
            'action): 10d12 force damage, Constitution save for half.', modes=('Prepare', 'Release')),
    _Action('Tactical Master', _tactical_master, 'no action',
            "Use Push, Sap or Slow instead of your weapon's own mastery, until you change it.",
            modes=('Push', 'Sap', 'Slow', 'Normal')),
    _Action('Hurl Through Hell', _ready('hurl_ready', 'prepares to hurl the next creature they hit through hell'),
            'no action', 'The next creature you hit this turn makes a Charisma save or takes 8d10 psychic damage and is '
            'Incapacitated. Used up, it takes a spell slot instead.', uses=('hurl_used', lambda a: 1)),
    _Action('Eldritch Smite', _ready('eldritch_smite_ready', 'prepares an Eldritch Smite for their next melee hit'),
            'no action', 'Your next melee hit this turn spends a spell slot for 1d8 force damage, plus 1d8 per slot '
            'level, and knocks the target prone.'),
    _Action('Fiendish Vigor', _fiendish_vigor, 'action', 'Cast False Life without a slot: 12 temporary hit points.'),
    _Action('Fiendish Resilience', _fiendish_resilience, 'no action',
            'Choose a damage type to resist. You can change it after a rest.',
            uses=('fiendish_resilience_used', lambda a: 1), modes=ENERGY_TYPES),
    _Action('Wild Resurgence', _wild_resurgence, 'no action',
            'Without any uses of Wild Shape left, turn your lowest spell slot into one.'),
)}
INVOCATIONS = ('Eldritch Smite', 'Fiendish Vigor')


def _available(actor, action):
    if action.name == 'Divine Spark':
        return actor.is_cleric() and has(actor, action.feature)
    if action.name in INVOCATIONS:
        from combat.feats_and_invocations import has_eldritch_invocation
        return actor.is_warlock() and actor.uses_srd_5_2() and has_eldritch_invocation(actor, action.name)
    return has(actor, action.feature)


def _resource(actor, action):
    """(uses left, most uses, what pays when they're gone)"""
    if action.name in ('Divine Spark', 'Abjure Foes'):
        return actor.get_channel_divinity_uses_remaining(), actor.get_channel_divinity_max_uses(), None
    if action.name == 'Superior Defense':
        return actor.get_ki_pool_remaining() // 3, actor.get_ki_pool_max() // 3, None
    if action.name == 'Restoring Touch':
        return actor.get_lay_on_hands_pool() // 5, _level(actor), None
    if action.name == 'Eldritch Smite':
        return sum(slots_left(actor).values()), None, None
    if not action.uses:
        return None, None, None
    key, maximum = action.uses
    most = maximum(actor)
    left = max(0, most - (actor.feature_uses or {}).get(key, 0))
    instead = None
    if action.name == 'Intimidating Presence' and actor.get_rage_uses_remaining() > 0:
        instead = 'rage'
    elif action.name == 'Innate Sorcery' and has(actor, 'Sorcery Incarnate') and actor.get_sorcery_points()['current'] >= 2:
        instead = 'sorcery points'
    elif action.name == 'Holy Nimbus' and slots_left(actor).get(5):
        instead = 'spell slot'
    elif action.name == 'Hurl Through Hell' and slots_left(actor):
        instead = 'the hit'
    return left, most, instead


def _pay(actor, action, left, instead):
    uses = actor.feature_uses
    if action.name in ('Divine Spark', 'Abjure Foes'):
        uses['channel_divinity_uses_remaining'] = left - 1
    elif action.name == 'Superior Defense':
        uses['ki_pool_remaining'] = actor.get_ki_pool_remaining() - 3
    elif action.name in ('Stroke of Luck', 'Hurl Through Hell', 'Restoring Touch', 'Eldritch Smite'):
        pass  # paid when it happens
    elif action.uses and left:
        uses[action.uses[0]] = uses.get(action.uses[0], 0) + 1
    elif instead == 'rage':
        uses['rage_uses_remaining'] = actor.get_rage_uses_remaining() - 1
    elif instead == 'sorcery points':
        actor.spend_sorcery_points(2)
    elif instead == 'spell slot':
        spend_slot(actor, 5)


def use_action(session, actor, target, name, data):
    """
    Use one of ACTIONS. Returns (message, extra response data), or None if `name` isn't one of
    them. Raises FeatureError if it can't be used now.
    """
    action = ACTIONS.get(name.strip().lower())
    if not action:
        return None
    if not _available(actor, action):
        raise FeatureError(f"{actor.get_name()} doesn't have {action.name}.")
    if session.get_current_participant() != actor:
        raise FeatureError(f"It is not {actor.get_name()}'s turn.")
    if actor.is_incapacitated() or not actor.is_active:
        raise FeatureError(f"{actor.get_name()} can't act now.")
    left, _, instead = _resource(actor, action)
    if left == 0 and not instead:
        raise FeatureError(f'{actor.get_name()} has no uses of {action.name} left.')
    _uses(actor)
    _spend(actor, action.cost)
    message, extra = action.run(session, actor, target, data)
    _pay(actor, action, left, instead)
    actor.save(update_fields=['feature_uses', 'action_used', 'attacks_remaining', 'bonus_action_used'])
    return f'✨ {actor.get_name()} {message}.', extra


def describe(participant):
    """What the website needs to offer these features to the player."""
    actions = []
    for action in ACTIONS.values():
        if _available(participant, action):
            left, most, instead = _resource(participant, action)
            actions.append({
                'name': action.name, 'cost': action.cost, 'description': action.text, 'target': action.target,
                'modes': list(action.modes), 'uses': left, 'max_uses': most,
                'available': left != 0 or bool(instead),
            })
    dice = (_level(participant) + 1) // 2
    return {
        'class_actions': actions,
        'cunning_strikes': [
            {'name': name.title(), 'cost': cost} for name, (cost, feature) in CUNNING_STRIKES.items()
            if has(participant, feature) and cost <= dice],
        'cunning_strike_limit': 2 if has(participant, 'Improved Cunning Strike') else 1,
        'brutal_strikes': [
            {'name': name.title()} for name, feature in BRUTAL_STRIKES.items() if has(participant, feature)],
        'brutal_strike_limit': 2 if has(participant, 'Improved Brutal Strike') and _level(participant) >= 17 else 1,
        'can_overchannel': has(participant, 'Overchannel'),
        'overchannel_used': (participant.feature_uses or {}).get('overchannel_used', 0),
    }
