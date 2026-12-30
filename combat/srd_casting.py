"""How the SRD 5.2.1 spells that work in their own way are cast in combat."""
import random

from combat.condition_effects import auto_apply_condition_from_spell, is_condition_immune
from combat.reaction_spells import get_spellcasting_ability
from combat.utils import calculate_damage


def cast_settings(rule, slot_level, caster_level, requested_type=''):
    """The save, damage and healing of an SRD 5.2.1 spell, scaled to its slot or the caster's level."""
    from combat.spell_rules import scale_cantrip_damage, scale_upcast_spell_damage

    level = rule['base_level']
    extra = max(0, int(slot_level or level) - level)

    def scale(formula):
        if level == 0:
            return scale_cantrip_damage(formula, caster_level)
        return scale_upcast_spell_damage(rule['name'], formula, level, slot_level or level)

    settings = {
        'save_type': rule.get('save_type', ''),
        'half_on_save': rule.get('half_on_save', False),
        'is_healing': rule.get('is_healing', False),
        'damage_string': '',
        'damage_type': rule.get('damage_type'),
        'damage2': None,
        'hit_damage': None,
    }
    if rule.get('healing'):
        settings['damage_string'] = scale(rule['healing'])
    elif rule.get('damage'):
        settings['damage_string'] = scale(rule['damage'])
    if rule.get('damage_types'):
        choice = (requested_type or '').strip().lower()
        types = rule['damage_types']
        if rule.get('random_damage_type'):
            choice = random.choice(types)
        settings['damage_type'] = choice if choice in types else types[0]
    if rule.get('damage2'):
        dice, sides = rule['damage2'].split('d')
        dice = int(dice) + extra * rule.get('upcast_dice2', 0)
        settings['damage2'] = (f'{dice}d{sides}', rule['damage2_type'])
    if rule.get('burst'):
        # Such as Ice Knife: the shard hits one creature, then everyone near it saves against the burst
        settings['hit_damage'] = (settings['damage_string'], settings['damage_type'])
        dice, sides = rule['burst'].split('d')
        settings['damage_string'] = f"{int(dice) + extra * rule.get('burst_upcast_dice', 0)}d{sides}"
        settings['damage_type'] = rule['burst_type']
        settings['save_type'] = rule['burst_save']
    return settings


def spellcasting_modifier(caster):
    return caster.get_ability_modifier(get_spellcasting_ability(caster))


def _cantrip_tier(caster):
    from combat.spell_rules import get_cantrip_multiplier
    return get_cantrip_multiplier(caster.character.level if caster.character else 1)


def casting_weapon(caster):
    return caster.get_equipped_weapon('main_hand') or caster.get_equipped_weapon('two_handed')


def true_strike_is_ranged(caster):
    return (getattr(casting_weapon(caster), 'range_normal', None) or 0) > 5


def special_range(caster, spell_name):
    """The range of the two cantrips whose range isn't fixed."""
    if spell_name == 'true strike':
        return f'{casting_weapon(caster).range_normal} feet' if true_strike_is_ranged(caster) else 'Touch'
    # Spare the Dying: 15 feet, doubled with each cantrip upgrade
    from combat.subclasses import _get_subclass_name, _has_feature_named
    distance = 15 * 2 ** (_cantrip_tier(caster) - 1)
    if 'grave' in _get_subclass_name(caster) or _has_feature_named(caster, 'circle of mortality'):
        distance = max(30, distance)
    return f'{distance} feet'


def true_strike_damage(caster, caster_level):
    """A weapon attack with the spellcasting modifier, and extra radiant dice at higher levels."""
    from combat.spell_rules import get_cantrip_multiplier
    dice = getattr(casting_weapon(caster), 'damage_dice', '') or '1d4'
    extra = get_cantrip_multiplier(caster_level) - 1
    return {
        'damage_string': f'{dice}{spellcasting_modifier(caster):+d}',
        'damage_type': 'radiant',
        'damage2': (f'{extra}d6', 'radiant') if extra else None,
    }


def caught_in_burst(session, center, radius, targets):
    """Living creatures within `radius` feet of `center` that aren't targets yet."""
    chosen = {t.pk for t in targets} | {center.pk}
    others = session.participants.filter(is_active=True, current_hp__gt=0).exclude(pk__in=chosen)
    return [p for p in others if not p.is_spell_object() and p.get_distance_to(center) <= radius]


def smite_problem(session, caster, targets, rule, spell_name):
    """Why the caster can't smite now, or None. A smite follows a hit in the same turn."""
    if not targets:
        return f'{spell_name} needs a target that you just hit.'
    from django.db.models import Q

    from combat.models import CombatAction
    hits = CombatAction.objects.filter(
        Q(action_type='attack') | Q(attack_name__iexact='True Strike'),
        combat_session=session, actor=caster, hit=True,
        round_number=session.current_round, turn_number=session.current_turn_index,
    )
    missed = [t for t in targets if not hits.filter(target=t).exists()]
    if missed:
        return f'{spell_name} is cast right after you hit. Attack {missed[0].get_name()} first.'
    return None


def smite_bonus(target, spell_name):
    """Divine Smite does 1d8 more to fiends and undead."""
    if spell_name.lower() == 'divine smite' and (target.is_undead() or target.is_fiend()):
        return calculate_damage('1d8', 0, False)[0]
    return 0


def cure_conditions(target, spell_name):
    """End the conditions that a healing spell also ends. Returns their names."""
    cured = {
        'heal': ('blinded', 'deafened', 'poisoned'),
        'mass heal': ('blinded', 'deafened', 'poisoned'),
        'power word heal': ('charmed', 'frightened', 'paralyzed', 'poisoned', 'stunned'),
    }.get(spell_name.lower(), ())
    active = [c for c in target.conditions.all() if c.name.lower() in cured]
    target.conditions.remove(*active)
    return [c.name for c in active]


def put_to_sleep(target, dc):
    """
    Sleep: the target is incapacitated, and falls unconscious if it fails a second save at the end of
    its next turn. Returns the condition, or None if it can't be put to sleep.
    """
    if is_condition_immune(target, 'exhaustion') or is_condition_immune(target, 'unconscious'):
        target.last_condition_immune = 'sleep'
        return None
    condition = auto_apply_condition_from_spell(target, 'Sleep')
    if condition:
        if not isinstance(target.feature_uses, dict):
            target.feature_uses = {}
        target.feature_uses.setdefault('save_ends', {})[condition.name.lower()] = {
            'dc': dc, 'ability': 'WIS', 'source': 'Sleep', 'becomes': 'unconscious',
        }
        target.feature_uses['magically_asleep'] = True
        target.save(update_fields=['feature_uses'])
    return condition


def wake_up(target):
    """Taking damage ends Sleep. Call this before the damage can knock the target out."""
    uses = target.feature_uses
    if not isinstance(uses, dict) or not uses.pop('magically_asleep', False):
        return
    uses.get('save_ends', {}).pop('incapacitated', None)
    target.conditions.remove(*target.conditions.filter(name__in=['incapacitated', 'unconscious']))
    target.save(update_fields=['feature_uses'])
