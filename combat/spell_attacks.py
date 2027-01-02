"""Attack rolls for spells such as Fire Bolt: whether they hit, and how much each hit adds."""
import random
import re

from combat import magic_gear
from combat.condition_effects import evaluate_attack_roll_conditions, is_auto_critical
from combat.environmental_effects import calculate_cover_ac_bonus, get_lighting_attack_modifier
from combat.srd_casting import casting_weapon, spellcasting_modifier, true_strike_is_ranged
from combat.srd_class_features import attack_advantage, is_elusive, is_quarry, missed, spell_dc_bonus, sundering_bonus
from combat.utils import calculate_attack_roll, calculate_damage, roll_d20

# Spells whose attack is made by what they summon
MADE_BY_THE_SUMMON = {'spiritual weapon'}


def attack_kind(caster, rule, spell_name):
    """'melee' or 'ranged' for a spell that needs an attack roll, otherwise None."""
    if spell_name in MADE_BY_THE_SUMMON:
        return None
    if spell_name == 'true strike':
        return 'ranged' if true_strike_is_ranged(caster) else 'melee'
    if not rule.get('requires_attack_roll'):
        return None
    if rule.get('attack'):
        return rule['attack']
    return 'melee' if 'touch' in str(rule.get('range', '')).lower() else 'ranged'


def split_attacks(spell_name, formula, slot_level):
    """How many separate attacks the spell makes, and the dice of each."""
    dice = re.match(r'(\d+)d(\d+)', formula or '')
    if spell_name == 'eldritch blast' and dice:
        return int(dice[1]), f'1d{dice[2]}'
    if spell_name == 'scorching ray':
        return 3 + max(0, int(slot_level or 2) - 2), '2d6'
    return 1, formula


def share_attacks(count, targets):
    """Deal the attacks out over the targets in turn. A single attack is made against every target."""
    if count == 1:
        return {t.pk: 1 for t in targets}
    shares = {t.pk: 0 for t in targets}
    order = list(shares)
    for number in range(count):
        shares[order[number % len(order)]] += 1
    return shares


def critical_dice(formula):
    """The extra damage of a critical hit: the dice again, without the modifier."""
    dice = re.match(r'\d+d\d+', formula or '')
    return calculate_damage(dice[0], 0, False)[0] if dice else 0


def _attack_bonus(caster, spell_name):
    """(ability modifier, proficiency bonus, other bonuses)"""
    if getattr(caster, 'item_attack_bonus', None) is not None:
        return caster.item_attack_bonus, 0, 0
    if caster.character:
        weapon_bonus = magic_gear.spell_attack_bonus(caster)
        if spell_name == 'true strike':
            weapon_bonus += caster.get_magic_item_bonuses(casting_weapon(caster))['to_hit']
        return spellcasting_modifier(caster), caster.character.proficiency_bonus, weapon_bonus
    enemy = caster.resolve_enemy()
    bonus = getattr(getattr(enemy, 'stats', None), 'spell_attack_bonus', None)
    if bonus is not None:
        return bonus, 0, 0
    return spellcasting_modifier(caster), 2, 0


def _has_places(caster, target):
    return any((caster.position_x, caster.position_y, target.position_x, target.position_y))


def _advantage(session, caster, target, ranged, near):
    """What gives this attack advantage, and what gives it disadvantage."""
    helps, hinders = [], []
    # Being prone or helpless matters by distance, not by the kind of attack
    advantage, disadvantage, reasons = evaluate_attack_roll_conditions(caster, target, is_melee=near)
    if advantage:
        helps += reasons
    if disadvantage:
        hinders += reasons
    uses = caster.feature_uses or {}
    if uses.get('vex_target_id') == target.pk:
        helps.append('Vex')
        uses.pop('vex_target_id')
        caster.save(update_fields=['feature_uses'])
    if caster.strikes_first():
        helps.append('Ambush Instincts')
        uses = caster.feature_uses
    if uses.get('sapped'):
        hinders.append('Sap')
        uses.pop('sapped')
        caster.save(update_fields=['feature_uses'])
    if (target.feature_uses or {}).get('dodge_active') and not target.is_incapacitated():
        hinders.append('Target is dodging')
    if magic_gear.hampers_spell_attacks(target):
        hinders.append('Spellguard Shield')
    if ranged and _has_places(caster, target):
        foes = session.participants.filter(is_active=True, current_hp__gt=0).exclude(
            participant_type=caster.participant_type)
        if any(caster.is_adjacent_to(foe) and not foe.is_incapacitated() for foe in foes):
            hinders.append('Enemy within 5 ft')
    lighting = getattr(getattr(caster, 'position', None), 'current_lighting', None)
    if lighting:
        stats = getattr(caster.character, 'stats', None)
        effect = get_lighting_attack_modifier(
            lighting, bool(stats and stats.darkvision), caster.has_devils_sight())
        if effect == 'disadvantage':
            hinders.append('Darkness')
        elif effect == 'advantage':
            helps.append('Illuminated')
    helps += attack_advantage(caster, target)
    if caster.is_sorcerer() and spell_dc_bonus(caster):
        helps.append('Innate Sorcery')
    if is_elusive(target):
        helps = []
    return helps, hinders


def _cover_bonus(session, caster, target, ranged):
    if not ranged:
        return 0
    bonus = 0
    if _has_places(caster, target):
        from combat.battlefield import get_attack_cover
        bonus = get_attack_cover(
            session.id, caster.position_x, caster.position_y, target.position_x, target.position_y,
            target_size_tiles=target.get_size_dimensions()['tiles'],
        ).get('cover_bonus', 0)
    cover = getattr(getattr(target, 'position', None), 'current_cover', None)
    return max(bonus, calculate_cover_ac_bonus(cover)) if cover else bonus


def sanctuary_stops(session, attacker, target):
    """Whether Sanctuary wards the target: the attacker fails its Wisdom save. Returns a note, or None."""
    if not target.has_buff('sanctuary') or attacker.is_incapacitated():
        return None
    dc = 13
    warded_by = (target.get_buff('sanctuary') or {}).get('caster_id')
    guardian = session.participants.filter(id=warded_by).first() if warded_by else None
    if guardian:
        dc = guardian.get_spell_save_dc() or 13
    total = roll_d20()[0] + attacker.get_ability_modifier('WIS')
    if total >= dc:
        return None
    return f"🛡️ Sanctuary: Failed WIS save ({total} vs DC {dc}) — attack thwarted!"


def shield_deflects(session, attacker, target, attack_total, target_ac):
    """Cast Shield as a reaction if the target can and its +5 AC would turn this hit into a miss."""
    if attack_total >= target_ac + 5 or not target.can_use_reaction() or target.is_incapacitated():
        return False
    from combat.monster_spells import shield_ready, spend_reaction_spell
    spell = shield_ready(target)
    if spell:
        has_shield = True
        spend_reaction_spell(target, spell)
    elif target.participant_type == 'enemy':
        spell_uses = target.spell_uses_remaining or {}
        has_shield = (
            spell_uses.get('Shield', 0) > 0 or spell_uses.get('shield', 0) > 0
            or target.has_trait('shield_spell') or target.has_trait('shield'))
        if not has_shield:
            enemy = target.resolve_enemy()
            has_shield = bool(enemy) and (
                enemy.actions.filter(name__iexact='shield').exists()
                or enemy.abilities.filter(name__icontains='shield').exists())
    else:
        has_shield = bool((target.feature_uses or {}).get('can_cast_shield'))
    if not has_shield:
        return False

    from combat.models import CombatAction
    target.use_reaction()
    if not isinstance(target.feature_uses, dict):
        target.feature_uses = {}
    target.feature_uses['shield_spell_active'] = True
    target.save(update_fields=['reaction_used', 'feature_uses'])
    CombatAction.objects.create(
        combat_session=session, actor=target, action_type='reaction', attack_name='Shield', is_reaction=True,
        round_number=session.current_round, turn_number=session.current_turn_index,
        description=(
            f"⚡ {target.get_name()} casts Shield as a reaction! The shimmering magical barrier (+5 AC) "
            f"deflects {attacker.get_name()}'s attack!"),
    )
    return True


def roll_spell_attack(session, caster, target, kind, spell_name):
    """Roll one spell attack against the target's Armor Class."""
    ranged = kind == 'ranged'
    near = caster.get_distance_to(target) <= 5 if _has_places(caster, target) else not ranged
    helps, hinders = _advantage(session, caster, target, ranged, near)
    advantage, disadvantage = bool(helps) and not hinders, bool(hinders) and not helps
    roll, roll_note = roll_d20(
        advantage=advantage, disadvantage=disadvantage, lucky=caster.has_lucky_trait())

    ability, proficiency, other = _attack_bonus(caster, spell_name)
    notes = helps if advantage else hinders if disadvantage else []
    if caster.has_buff('bless'):
        bless = random.randint(1, 4)
        other += bless
        notes = notes + [f'Bless +{bless}']
    if caster.has_buff('bane'):
        bane = random.randint(1, 4)
        other -= bane
        notes = notes + [f'Bane -{bane}']
    sundering = sundering_bonus(caster, target)
    if sundering:
        other += sundering
        notes = notes + [f'Sundering Blow +{sundering}']
    total, _ = calculate_attack_roll(
        roll, ability, proficiency, True, other, exhaustion_level=caster.get_exhaustion_level())

    cover = _cover_bonus(session, caster, target, ranged)
    if cover <= 2 and magic_gear.ignores_half_cover(caster):
        cover = 0
    armor_class = target.calculate_effective_ac(cover_bonus=cover)
    armor_class += magic_gear.ranged_armor(target, ranged)
    critical = roll == 20
    hit = critical or (roll != 1 and total >= armor_class)
    if hit:
        warded = sanctuary_stops(session, caster, target)
        if warded:
            hit, notes = False, notes + [warded]
    if hit and is_auto_critical(caster, target, is_melee=near):
        critical = True
    if hit and not critical and shield_deflects(session, caster, target, total, armor_class):
        hit = False
        armor_class += 5
        notes = notes + ['Shield']
    if critical and magic_gear.softens_criticals(target):
        critical = False
        if hit:
            notes = notes + ['Adamantine Armor: no critical hit']
    if not hit:
        missed(caster, target)
    note = f"{'' if not notes else ' (' + ', '.join(notes) + ')'}"
    return {
        'roll': roll, 'modifier': total - roll, 'total': total, 'ac': armor_class,
        'hit': hit, 'critical': hit and critical,
        'advantage': advantage, 'disadvantage': disadvantage,
        'text': f"{total} vs AC {armor_class} - {'CRITICAL HIT' if hit and critical else 'HIT' if hit else 'MISS'}{note}",
        'dice': roll_note,
    }


def curse_damage(caster, target, critical):
    """What Hex, Hunter's Mark and spells such as Bestow Curse add to every attack roll that hits."""
    from combat.lasting_spells import damage_added
    parts = damage_added(caster, target, critical)
    for spell, damage_type in (('hex', 'necrotic'), ("hunter's mark", 'force')):
        if caster.has_buff(spell) and is_quarry(caster, target, spell):
            # Foe Slayer (Ranger level 20)
            character = caster.character
            foe_slayer = (spell == "hunter's mark" and caster.uses_srd_5_2() and character.level >= 20
                          and caster.is_ranger())
            parts.append((calculate_damage('1d10' if foe_slayer else '1d6', 0, critical)[0], damage_type, spell.title().replace("'S", "'s")))
    return parts
