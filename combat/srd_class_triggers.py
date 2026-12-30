"""
SRD 5.2 class features that happen on their own: when a fight or a turn starts, when a roll
fails, when a hit lands. Those that take an action are in srd_class_features.
"""
import random

from combat.srd_class_features import (
    _dice, _first_time_this_turn, _foes, _lasts, _level, _save_uses, _uses, best_type, chose, end_condition,
    give_condition, give_free_movement, has, roll_save, spend_highest_slot,
)
from combat.turn_effects import until_next_turn
from combat.utils import calculate_attack_roll, calculate_damage, roll_d20

PHYSICAL = ('bludgeoning', 'piercing', 'slashing')


def _log(session, actor, text, **more):
    from combat.models import CombatAction
    CombatAction.objects.create(**{
        'combat_session': session, 'actor': actor, 'action_type': 'feature', 'round_number': session.current_round,
        'turn_number': session.current_turn_index, 'description': text, **more})


def _within(one, other, feet):
    return not _have_places(one, other) or one.get_distance_to(other) <= feet


def _have_places(one, other):
    return any((one.position_x, one.position_y, other.position_x, other.position_y))


def in_aura(paladin, creature):
    return paladin.pk == creature.pk or _within(paladin, creature, 30 if _level(paladin) >= 18 else 10)


# ---------------------------------------------------------------------------
# Initiative and turns
# ---------------------------------------------------------------------------

def initiative_advantage(participant):
    from combat.magic_gear import is_alert
    return has(participant, 'Feral Instinct') or has(participant, 'Remarkable Athlete') or is_alert(participant)


def on_initiative(participant):
    """What a character gets back when it rolls initiative. Returns the names of the features."""
    if not participant.character or not participant.uses_srd_5_2():
        return []
    uses, gained = _uses(participant), []

    def refill(feature, key, left, new):
        if has(participant, feature) and left < new:
            uses[key] = new
            gained.append(feature)

    if not uses.get('persistent_rage_used') and participant.get_rage_uses_remaining() == 0:
        refill('Persistent Rage', 'rage_uses_remaining', 0, participant.get_max_rage_uses())
        if gained:
            uses['persistent_rage_used'] = 1
    refill('Superior Inspiration', 'bardic_inspiration_uses_remaining',
           participant.get_bardic_inspiration_uses_remaining(), 2)
    refill('Archdruid', 'wild_shape_uses_remaining', participant.get_wild_shape_uses_remaining(), 1)

    focus, most = participant.get_ki_pool_remaining(), participant.get_ki_pool_max()
    # It works once per long rest, so it waits until at least half of the points are gone
    if has(participant, 'Uncanny Metabolism') and not uses.get('uncanny_metabolism_used') and focus * 2 <= most:
        uses['uncanny_metabolism_used'] = 1
        uses['ki_pool_remaining'] = most
        participant.heal(_level(participant) + calculate_damage(participant.get_martial_arts_die())[0])
        gained.append('Uncanny Metabolism')
    else:
        refill('Perfect Focus', 'ki_pool_remaining', focus, 4)
    if gained:
        _save_uses(participant)
    return gained


def start_turn(participant):
    """Called when the creature's turn starts, after its actions are reset."""
    if has(participant, 'Heroic Warrior') and not _uses(participant).get('heroic_inspiration'):
        participant.feature_uses['heroic_inspiration'] = True
        _save_uses(participant)
    session = participant.combat_session
    if participant.participant_type != 'enemy' or participant.current_hp <= 0:
        return
    for paladin in session.participants.filter(participant_type='character', is_active=True, current_hp__gt=0):
        if has(paladin, 'Holy Nimbus') and _lasts(paladin, 'holy_nimbus') and in_aura(paladin, participant):
            damage = paladin.get_ability_modifier('CHA') + paladin.character.proficiency_bonus
            participant.take_damage(max(1, damage), damage_type='radiant')
            _log(session, paladin, (
                f"☀️ Holy Nimbus of {paladin.get_name()} burns {participant.get_name()} for "
                f"{participant.last_damage_dealt} radiant damage.{participant.resistance_note()}"), target=participant)
            return


def end_turn(session, participant):
    """Self-Restoration ends one condition at the end of the monk's turn."""
    if not has(participant, 'Self-Restoration'):
        return
    for name in ('frightened', 'charmed', 'poisoned'):
        if participant.has_condition(name):
            end_condition(participant, name)
            _log(session, participant, f'✨ Self-Restoration: {participant.get_name()} is no longer {name}.')
            return


def speed_bonus(participant):
    """Feet of speed from class features."""
    if not participant.character or not participant.uses_srd_5_2():
        return 0
    armor = participant.get_equipped_armor()
    level, bonus = _level(participant), 0
    if not armor or armor.armor_type != 'heavy':
        bonus += 10 * has(participant, 'Fast Movement') + 10 * has(participant, 'Roving')
    if not armor and has(participant, 'Unarmored Movement') and not participant.get_equipped_shield():
        bonus += 10 + 5 * sum(level >= step for step in (6, 10, 14, 18))
    return bonus


# ---------------------------------------------------------------------------
# Saving throws and failed rolls
# ---------------------------------------------------------------------------

def save_advantage(target, ability, source=None, magic=False, breath=False):
    """
    Whether a class feature, a spell or an item gives advantage on this save. `source` is the creature
    that forces it, `magic` says that it's against a spell, and `breath` against a dragon's breath.
    """
    from combat.lasting_spells import save_helped
    from combat.magic_gear import helps_save
    if save_helped(target, ability) or helps_save(target, magic, breath):
        return True
    if not target.character or not target.uses_srd_5_2():
        return False
    if ability == 'DEX' and has(target, 'Danger Sense') and not target.is_incapacitated():
        return True
    if ability == 'STR' and target.is_raging():
        return True
    return bool(
        source and (source.is_fiend() or source.is_undead())
        and has(target, 'Holy Nimbus') and _lasts(target, 'holy_nimbus'))


def rescue_save(target, ability, roll, total, dc, conditions=()):
    """
    Turn a failed save into a success with a feature that can do it, and only then use it up.
    `conditions` are the ones that the save is against. Returns the new total and a note.
    """
    if total >= dc or not target.character:
        return total, ''
    name = target.get_name()
    if has(target, "Dark One's Own Luck") and dc - total <= 10:
        used = _uses(target).get('dark_luck_used', 0)
        if used < max(1, target.get_ability_modifier('CHA')):
            target.feature_uses['dark_luck_used'] = used + 1
            _save_uses(target)
            luck = random.randint(1, 10)
            total += luck
            if total >= dc:
                return total, f"{name}: Dark One's Own Luck adds {luck}"
    if has(target, 'Stroke of Luck') and not _uses(target).get('stroke_of_luck_used') and total - roll + 20 >= dc:
        target.feature_uses['stroke_of_luck_used'] = 1
        target.feature_uses.pop('stroke_of_luck_ready', None)
        _save_uses(target)
        return total - roll + 20, f'{name}: Stroke of Luck turns the roll into a 20'
    if {c.lower() for c in conditions} & {'charmed', 'frightened'}:
        for bard in target.combat_session.participants.filter(
                participant_type='character', is_active=True, current_hp__gt=0):
            if has(bard, 'Countercharm') and bard.can_use_reaction() and not bard.is_incapacitated() and _within(
                    bard, target, 30):
                bard.use_reaction()
                if bard.pk == target.pk:
                    target.reaction_used = True
                new, _ = roll_d20(advantage=True)
                return total - roll + new, f'{bard.get_name()} uses Countercharm: {name} rolls the save again'
    return total, ''


def second_chance(attacker):
    """After a miss: (new d20 roll, name of the feature), or None."""
    uses = attacker.feature_uses or {}
    if uses.get('stroke_of_luck_ready'):
        del uses['stroke_of_luck_ready']
        uses['stroke_of_luck_used'] = 1
        _save_uses(attacker)
        return 20, 'Stroke of Luck'
    if uses.get('heroic_inspiration'):
        del uses['heroic_inspiration']
        _save_uses(attacker)
        return roll_d20()[0], 'Heroic Inspiration'
    return None


# ---------------------------------------------------------------------------
# The character's own attacks
# ---------------------------------------------------------------------------

def strike(session, attacker, target, feature, reaction=False):
    """One extra attack with the character's weapon or fist, outside its Attack action. Returns a note."""
    from combat.condition_effects import evaluate_attack_roll_conditions, is_auto_critical
    from combat.srd_class_features import attack_advantage, is_elusive

    weapon = attacker.get_equipped_weapon('main_hand')
    melee = not weapon or 'ranged' not in (weapon.weapon_type or '')
    monk = not weapon and attacker.is_monk()
    dexterous = not melee or monk or (weapon and weapon.finesse)
    ability = 'STR'
    if dexterous and (not melee or attacker.get_ability_modifier('DEX') > attacker.get_ability_modifier('STR')):
        ability = 'DEX'
    modifier = attacker.get_ability_modifier(ability)
    magic = attacker.get_magic_item_bonuses(weapon)

    advantage, disadvantage, _ = evaluate_attack_roll_conditions(attacker, target, is_melee=melee)
    advantage = (advantage or bool(attack_advantage(attacker, target))) and not is_elusive(target)
    roll, _ = roll_d20(advantage=advantage and not disadvantage, disadvantage=disadvantage and not advantage,
                       lucky=attacker.has_lucky_trait())
    total, _ = calculate_attack_roll(
        roll, modifier, attacker.character.proficiency_bonus, True, magic['to_hit'],
        exhaustion_level=attacker.get_exhaustion_level())
    armor_class = target.calculate_effective_ac()
    critical = roll >= attacker.get_critical_threshold()
    hit = critical or (roll != 1 and total >= armor_class)
    damage = 0
    if hit:
        critical = critical or is_auto_critical(attacker, target, is_melee=melee)
        dice = weapon.damage_dice if weapon else attacker.get_martial_arts_die() if monk else '1d1'
        bonus = modifier + magic['to_damage']
        if melee and ability == 'STR':
            bonus += attacker.get_rage_damage_bonus()
        damage = max(0, calculate_damage(dice, bonus, critical)[0])
        target.take_damage(
            damage, damage_type=weapon.damage_type if weapon else 'bludgeoning', is_critical=critical)
        damage = target.last_damage_dealt
    outcome = f'hits for {damage} damage{target.resistance_note()}' if hit else 'misses'
    note = f'{feature}: {attacker.get_name()} strikes {target.get_name()} ({total} vs AC {armor_class}) and {outcome}'
    _log(session, attacker, f'⚔️ {note}.', target=target, attack_name=feature, attack_roll=roll, attack_total=total,
         hit=hit, critical=critical and hit, damage_amount=damage if hit else None, is_reaction=reaction)
    return note


def horde_breaker(session, attacker, target, melee):
    """Hunter: once per turn, a second attack on a creature next to the first one. Returns notes."""
    if not chose(attacker, "Hunter's Prey", 'horde breaker') or session.get_current_participant() != attacker:
        return []
    from combat.models import CombatAction
    attacked = set(CombatAction.objects.filter(
        combat_session=session, actor=attacker, action_type='attack', round_number=session.current_round,
    ).values_list('target_id', flat=True))
    for foe in _foes(session, attacker, attacker.get_reach() if melee else 150):
        if foe.pk != target.pk and foe.pk not in attacked and target.get_distance_to(foe) <= 5:
            if not _first_time_this_turn(attacker, 'horde breaker'):
                return []
            return [strike(session, attacker, foe, 'Horde Breaker')]
    return []


def pact_weapon_damage(attacker, target, critical):
    """What a warlock's pact weapon deals on top: [(amount, damage type, note)]."""
    from combat.feats_and_invocations import has_eldritch_invocation
    if not attacker.is_warlock() or not has_eldritch_invocation(attacker, 'pact of the blade'):
        return []
    extra, uses = [], _uses(attacker)
    if has_eldritch_invocation(attacker, 'lifedrinker') and _first_time_this_turn(attacker, 'lifedrinker'):
        note = 'Lifedrinker'
        stats = attacker.character.stats
        if attacker.current_hp * 2 <= attacker.max_hp and stats.hit_dice_used < _level(attacker):
            stats.hit_dice_used += 1
            stats.save(update_fields=['hit_dice_used'])
            healed = max(1, _dice(1, 8) + attacker.get_ability_modifier('CON'))
            attacker.heal(healed)
            note += f', regains {healed} HP'
        extra.append((_dice(1, 6, critical), best_type(target, ('necrotic', 'psychic', 'radiant')), note))
    if uses.pop('eldritch_smite_ready', None):
        slot = spend_highest_slot(attacker)
        if slot:
            note = 'Eldritch Smite'
            if target.get_size() != 'G' and give_condition(attacker.combat_session, target, 'prone', note):
                note += ', knocked prone'
            extra.append((_dice(1 + slot, 8, critical), 'force', note))
        _save_uses(attacker)
    return extra


def after_hit(session, attacker, target, critical, unarmed):
    """Effects of a hit once its damage is dealt. Returns notes."""
    if not attacker.character or not attacker.uses_srd_5_2():
        return []
    notes, uses = [], _uses(attacker)
    if critical and has(attacker, 'Remarkable Athlete'):
        notes.append(
            f'Remarkable Athlete: can move {give_free_movement(attacker)} ft without provoking opportunity attacks')
    if target.current_hp <= 0:
        return notes

    if unarmed and uses.get('quivering_palm_ready'):
        del uses['quivering_palm_ready']
        if attacker.get_ki_pool_remaining() >= 4:
            uses['ki_pool_remaining'] = attacker.get_ki_pool_remaining() - 4
            uses['quivering_palm'] = target.pk
            notes.append(f'Quivering Palm: vibrations start in {target.get_name()}')
        _save_uses(attacker)

    if uses.get('hurl_ready'):
        del uses['hurl_ready']
        paid = not uses.get('hurl_used') or spend_highest_slot(attacker)
        uses['hurl_used'] = 1
        _save_uses(attacker)
        if paid:
            saved, note = roll_save(target, 'CHA', attacker.get_spell_save_dc('CHA'))
            if not saved:
                if not target.is_fiend():
                    target.take_damage(_dice(8, 10), damage_type='psychic')
                    note += f', takes {target.last_damage_dealt} psychic damage'
                if target.current_hp > 0 and give_condition(
                        session, target, 'incapacitated', 'Hurl Through Hell', last_round=session.current_round + 1):
                    note += ' and is Incapacitated'
            notes.append(f'Hurl Through Hell: {target.get_name()} {note}')
    return notes


def smite_of_protection(session, paladin):
    """Divine Smite gives half cover to everyone in the paladin's aura until the paladin's next turn."""
    if not has(paladin, 'Smite of Protection'):
        return ''
    for ally in session.participants.filter(participant_type='character', is_active=True):
        if in_aura(paladin, ally):
            who = paladin if ally.pk == paladin.pk else ally
            until_next_turn(paladin, who, {'smite_of_protection': True})
    return 'Smite of Protection: allies in the aura have half cover'


# ---------------------------------------------------------------------------
# Attacks against the character
# ---------------------------------------------------------------------------

def evades_opportunity_attacks(target):
    return chose(target, 'Defensive Tactics', 'escape the horde')


def _this_turn(session):
    return [session.current_round, session.current_turn_index]


def hampers(session, attacker, target):
    """Multiattack Defense: disadvantage for a creature that already hit the ranger this turn."""
    return (target.feature_uses or {}).get('multiattack_defense') == [attacker.pk, *_this_turn(session)]


def was_hit(session, attacker, target, in_melee):
    """Call this after a monster's hit. Returns a note for the log."""
    if not target.character or target.current_hp <= 0:
        return ''
    if chose(target, 'Defensive Tactics', 'multiattack defense'):
        _uses(target)['multiattack_defense'] = [attacker.pk, *_this_turn(session)]
        _save_uses(target)
    if (has(target, 'Retaliation') and attacker.current_hp > 0 and target.can_use_reaction()
            and not target.is_incapacitated() and _within(target, attacker, 5)
            and (in_melee or _have_places(target, attacker))):
        weapon = target.get_equipped_weapon('main_hand')
        if weapon and 'ranged' in (weapon.weapon_type or ''):
            return ''
        target.use_reaction()
        return '⚡ ' + strike(session, target, attacker, 'Retaliation', reaction=True) + '.'
    return ''


def hunters_defense(target, parts):
    """Superior Hunter's Defense: a reaction for resistance to the hit's main damage type. Returns a note."""
    amount, damage_type = max(parts, key=lambda part: part[0])
    damage_type = target._damage_type_name(damage_type)
    if not has(target, "Superior Hunter's Defense") or not damage_type or target._resist_damage(20, damage_type)[0] < 20:
        return ''
    _uses(target)['hunters_defense'] = [damage_type, *_this_turn(target.combat_session)]
    target.use_reaction()
    _save_uses(target)
    return f"⚡ {target.get_name()} uses Superior Hunter's Defense: resistance to {damage_type} this turn."


def resists(participant, damage_type):
    """The feature that gives resistance to this damage, or None."""
    uses = participant.feature_uses or {}
    if damage_type and uses.get('fiendish_resilience') == damage_type and has(participant, 'Fiendish Resilience'):
        return 'Fiendish Resilience'
    defense = uses.get('hunters_defense')
    if defense and defense == [damage_type, *_this_turn(participant.combat_session)]:
        return "Superior Hunter's Defense"
    return None
