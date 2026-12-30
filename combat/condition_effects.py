"""
Condition Auto-Application and Effects System

Handles automatic condition application from spells/abilities and condition effects on stats.
"""

from bestiary.models import Condition

# Mapping of spells/abilities to conditions they apply
SPELL_CONDITION_MAP = {
    # Spells
    'Hold Person': 'paralyzed',
    'Hold Monster': 'paralyzed',
    'Sleep': 'unconscious',
    'Charm Person': 'charmed',
    'Charm Monster': 'charmed',
    'Frightful Presence': 'frightened',
    'Cause Fear': 'frightened',
    'Blindness/Deafness': 'blinded',
    'Blind': 'blinded',
    'Deaf': 'deafened',
    'Stunning Strike': 'stunned',
    'Stun': 'stunned',
    'Poison': 'poisoned',
    'Grapple': 'grappled',
    'Restrain': 'restrained',
    'Prone': 'prone',
    'Grease': 'prone',
    'Invisibility': 'invisible',
    'Greater Invisibility': 'invisible',
    'Petrify': 'petrified',
    'Flesh to Stone': 'restrained',
    'Exhaustion': 'exhaustion',
    'Banishment': 'incapacitated',
    'Dominate Monster': 'charmed',
    'Eyebite': 'frightened',
    'Power Word Stun': 'stunned',
    'Suggestion': 'charmed',
    'Mass Suggestion': 'charmed',
    
    # Abilities
    'Uncanny Dodge': None,  # No condition, just damage reduction
    'Evasion': None,
    'Cunning Action': None,
}


# Condition effects on stats and abilities
CONDITION_EFFECTS = {
    'blinded': {
        'description': 'Cannot see and automatically fails any ability check that requires sight',
        'attack_disadvantage': True,
        'attack_advantage_against': True,  # Attacks against blinded creature have advantage
        'sight_checks_fail': True,
    },
    'charmed': {
        'description': 'Cannot attack the charmer or target the charmer with harmful abilities',
        'cannot_attack_charmer': True,
    },
    'deafened': {
        'description': 'Cannot hear and automatically fails any ability check that requires hearing',
        'hearing_checks_fail': True,
    },
    'frightened': {
        'description': 'Has disadvantage on ability checks and attack rolls while source is in line of sight',
        'ability_check_disadvantage': True,
        'attack_disadvantage': True,
        'cannot_move_closer': True,
    },
    'grappled': {
        'description': 'Speed becomes 0, cannot benefit from any bonus to speed',
        'speed': 0,
        'speed_bonus_ignored': True,
    },
    'incapacitated': {
        'description': 'Cannot take actions or reactions',
        'cannot_take_actions': True,
        'cannot_take_reactions': True,
    },
    'invisible': {
        'description': 'Cannot be seen without special senses',
        'attack_advantage': True,
        'attack_disadvantage_against': True,  # Attacks against invisible creature have disadvantage
    },
    'paralyzed': {
        'description': 'Cannot move or speak, automatically fails STR/DEX saves, attacks against have advantage',
        'speed': 0,
        'cannot_take_actions': True,
        'str_dex_saves_fail': True,
        'attack_advantage_against': True,
        'critical_hit_on_melee': True,
    },
    'petrified': {
        'description': 'Turned to stone, weight increases, cannot move or speak, resistant to all damage',
        'speed': 0,
        'cannot_take_actions': True,
        'damage_resistance': 'all',
        'attack_advantage_against': True,
    },
    'poisoned': {
        'description': 'Has disadvantage on attack rolls and ability checks',
        'attack_disadvantage': True,
        'ability_check_disadvantage': True,
    },
    'prone': {
        'description': 'Melee attacks have advantage, ranged attacks have disadvantage',
        'melee_attack_advantage_against': True,
        'ranged_attack_disadvantage_against': True,
        'standing_up_required': True,
    },
    'restrained': {
        'description': 'Speed becomes 0, attack rolls have disadvantage, attacks against have advantage',
        'speed': 0,
        'attack_disadvantage': True,
        'attack_advantage_against': True,
    },
    'stunned': {
        'description': 'Cannot take actions or reactions, automatically fails STR/DEX saves, attacks against have advantage',
        'cannot_take_actions': True,
        'cannot_take_reactions': True,
        'str_dex_saves_fail': True,
        'attack_advantage_against': True,
    },
    'unconscious': {
        'description': 'Cannot move or speak, automatically fails STR/DEX saves, attacks against have advantage, critical hit on melee',
        'speed': 0,
        'cannot_take_actions': True,
        'str_dex_saves_fail': True,
        'attack_advantage_against': True,
        'critical_hit_on_melee': True,
    },
    'exhaustion': {
        'description': 'Levels of exhaustion have cumulative effects',
        'levels': {
            1: {'ability_check_disadvantage': True},
            2: {'speed_multiplier': 0.5},
            3: {'attack_disadvantage': True, 'save_disadvantage': True},
            4: {'hp_max_multiplier': 0.5},
            5: {'speed': 0},
            6: {'death': True},
        }
    },
}


def get_condition_for_spell(spell_name):
    """Get the condition that a spell applies"""
    if not spell_name:
        return None
    clean = str(spell_name).strip().lower()
    from combat.spell_rules import SPELL_RULES
    rule = SPELL_RULES.get(clean) or {}
    if rule.get('srd') and rule.get('condition'):
        return rule['condition']
    for k, v in SPELL_CONDITION_MAP.items():
        if k.lower() == clean:
            return v
    return rule.get('condition')



def get_condition_effects(condition_name):
    """Get the effects of a condition"""
    return CONDITION_EFFECTS.get(condition_name, {})


def apply_condition_effects(participant, condition_name):
    """
    Apply condition effects to a participant's stats.
    Returns a dict of stat modifications.
    """
    effects = get_condition_effects(condition_name)
    if not effects:
        return {}
    
    modifications = {}
    
    # Speed modifications
    if 'speed' in effects:
        modifications['speed'] = effects['speed']
    elif 'speed_multiplier' in effects:
        base_speed = getattr(participant, 'speed', 30)
        modifications['speed'] = int(base_speed * effects['speed_multiplier'])
    
    # Attack modifications
    if effects.get('attack_disadvantage'):
        modifications['attack_disadvantage'] = True
    if effects.get('attack_advantage'):
        modifications['attack_advantage'] = True
    
    # Ability check modifications
    if effects.get('ability_check_disadvantage'):
        modifications['ability_check_disadvantage'] = True
    
    # Save modifications
    if effects.get('save_disadvantage'):
        modifications['save_disadvantage'] = True
    if effects.get('str_dex_saves_fail'):
        modifications['str_dex_saves_fail'] = True
    
    # Action restrictions
    if effects.get('cannot_take_actions'):
        modifications['cannot_take_actions'] = True
    if effects.get('cannot_take_reactions'):
        modifications['cannot_take_reactions'] = True
    
    return modifications

def is_condition_immune(participant, condition_name, is_magical: bool = True):
    """
    Check if a combat participant is immune to a given condition.
    
    - Enemies: Queries EnemyConditionImmunity.
    - Characters: Checks racial traits (e.g. Elf/Half-Elf Fey Ancestry immunity to sleep)
      and character features/immunities.
    Returns True if the participant is immune, False otherwise.
    """
    if not participant or not condition_name:
        return False
    
    clean_cond = str(condition_name).strip().lower()

    # Elf / Half-Elf Fey Ancestry: magic can't put you to sleep
    if clean_cond in ['unconscious', 'sleep'] and is_magical:
        if getattr(participant, 'has_fey_ancestry', lambda: False)():
            return True

    # Protection from Evil and Good: immune to charmed and frightened
    if clean_cond in ['charmed', 'frightened']:
        if hasattr(participant, 'has_buff') and (participant.has_buff('protection from evil and good') or participant.has_buff('protection from undead')):
            return True

    from combat.spell_walls import is_animated_object
    if is_animated_object(participant) and clean_cond in (
            'charmed', 'exhaustion', 'frightened', 'paralyzed', 'poisoned'):
        return True
    if clean_cond == 'charmed' and hasattr(participant, 'has_buff') and participant.has_buff('mind blank'):
        return True

    from combat.srd_class_features import is_immune_to
    if is_immune_to(participant, clean_cond):
        return True

    from combat.potions import is_gaseous
    if clean_cond == 'prone' and is_gaseous(participant):
        return True

    # Heroism: immune to frightened
    if clean_cond in ['frightened']:
        if hasattr(participant, 'has_buff') and participant.has_buff('heroism'):
            return True

    # Paladin Aura of Courage: immune to frightened
    if clean_cond in ['frightened']:
        from combat.high_tier_passives import is_protected_by_aura_of_courage
        if is_protected_by_aura_of_courage(participant):
            return True

    # Circle of the Land Druid (Nature's Ward): immune to poisoned condition
    if clean_cond in ['poisoned', 'poison']:
        if getattr(participant, 'has_natures_ward', lambda: False)():
            return True

    # Protection from Poison: immune to poisoned condition
    if clean_cond in ['poisoned', 'poison']:
        if hasattr(participant, 'has_buff') and participant.has_buff('protection from poison'):
            return True

    # Freedom of Movement: immune to paralyzed and restrained
    if clean_cond in ['paralyzed', 'restrained']:
        if hasattr(participant, 'has_buff') and participant.has_buff('freedom of movement'):
            return True


    # Practice and gauntlet monsters have no encounter entry; resolve_enemy finds them by name
    enemy = participant.resolve_enemy() if hasattr(participant, 'resolve_enemy') else None
    if enemy:
        return enemy.condition_immunities.filter(condition__name__iexact=clean_cond).exists()
    return False


def auto_apply_condition_from_spell(participant, spell_name):
    """
    Automatically apply condition from a spell.
    Checks condition immunity before applying.
    Returns the Condition model instance if applied, None otherwise.
    Sets participant.last_condition_immune to condition_name if immune.
    """
    if hasattr(participant, 'last_condition_immune'):
        participant.last_condition_immune = None
    condition_name = get_condition_for_spell(spell_name)
    if not condition_name:
        return None
    
    # Check condition immunity before applying
    if is_condition_immune(participant, condition_name):
        participant.last_condition_immune = condition_name
        return None
    
    condition = Condition.objects.filter(name__iexact=condition_name).first()
    if condition:
        participant.conditions.add(condition)
        participant.save()
        return condition
    return None


def should_remove_condition(participant, condition_name, reason=''):
    """
    Check if a condition should be removed.
    Reasons: 'end_of_turn', 'end_of_spell', 'saving_throw_success', 'damage_taken'
    """
    # Some conditions are removed on specific triggers
    removal_triggers = {
        'charmed': ['end_of_spell', 'saving_throw_success'],
        'frightened': ['end_of_spell', 'saving_throw_success'],
        'stunned': ['end_of_turn', 'saving_throw_success'],
        'paralyzed': ['end_of_spell', 'saving_throw_success'],
        'unconscious': ['healed', 'damage_taken'],  # Healed = regain HP, damage = death saves
    }
    
    triggers = removal_triggers.get(condition_name, [])
    return reason in triggers


def calculate_effective_speed(participant, base_speed):
    """Calculate effective speed considering conditions and buffs"""
    speed = base_speed
    
    # Check for speed-affecting conditions
    if participant.conditions.filter(name='grappled').exists() or participant.conditions.filter(name='restrained').exists() or participant.conditions.filter(name='paralyzed').exists() or participant.conditions.filter(name='unconscious').exists() or participant.conditions.filter(name='petrified').exists():
        speed = 0
    
    # 2024 Cumulative Exhaustion: -5 ft per exhaustion level
    ex_level = getattr(participant, 'get_exhaustion_level', lambda: 0)()
    if ex_level > 0:
        speed = max(0, speed - (5 * ex_level))

    # Haste buff: walking speed is doubled
    if hasattr(participant, 'has_buff') and participant.has_buff('haste'):
        speed = speed * 2
    
    return speed


def has_attack_disadvantage(participant):
    """Check if participant has disadvantage on attacks due to conditions"""
    conditions = participant.conditions.all()
    condition_names = [c.name for c in conditions]
    
    disadvantage_conditions = ['blinded', 'frightened', 'poisoned', 'restrained', 'prone']
    return any(name in condition_names for name in disadvantage_conditions)


def has_attack_advantage_against(participant):
    """Check if attacks against participant have advantage due to conditions"""
    conditions = participant.conditions.all()
    condition_names = [c.name for c in conditions]
    
    advantage_conditions = ['blinded', 'paralyzed', 'prone', 'restrained', 'stunned', 'unconscious']
    return any(name in condition_names for name in advantage_conditions)


def evaluate_attack_roll_conditions(attacker, target, is_melee=True):
    """
    Evaluates both attacker and target conditions and active buffs for attack rolls according to SRD 5.2 5e rules.
    Returns: (advantage, disadvantage, reasons)
    """
    advantage = False
    disadvantage = False
    reasons = []

    atk_conds = set(attacker.get_condition_names() if hasattr(attacker, 'get_condition_names') else [c.name.lower() for c in attacker.conditions.all()])
    tgt_conds = set(target.get_condition_names() if hasattr(target, 'get_condition_names') else [c.name.lower() for c in target.conditions.all()])

    # Attacker conditions
    if 'blinded' in atk_conds:
        disadvantage = True
        reasons.append("Attacker is blinded")
    if 'poisoned' in atk_conds:
        disadvantage = True
        reasons.append("Attacker is poisoned")
    if 'frightened' in atk_conds:
        disadvantage = True
        reasons.append("Attacker is frightened")
    if 'restrained' in atk_conds:
        disadvantage = True
        reasons.append("Attacker is restrained")
    if 'prone' in atk_conds:
        disadvantage = True
        reasons.append("Attacker is prone")
    if 'invisible' in atk_conds:
        advantage = True
        reasons.append("Attacker is invisible")

    # Target conditions
    for cond in ['blinded', 'paralyzed', 'restrained', 'stunned', 'unconscious']:
        if cond in tgt_conds:
            advantage = True
            reasons.append(f"Target is {cond}")
            break

    if 'prone' in tgt_conds:
        if is_melee:
            advantage = True
            reasons.append("Target is prone (melee advantage)")
        else:
            disadvantage = True
            reasons.append("Target is prone (ranged disadvantage)")

    if 'invisible' in tgt_conds:
        disadvantage = True
        reasons.append("Target is invisible")

    # Target active buff: Protection from Evil and Good
    # (Attacks against target by aberrations, celestials, elementals, fey, fiends, and undead have disadvantage)
    if hasattr(target, 'has_buff') and (target.has_buff('protection from evil and good') or target.has_buff('protection from undead')):
        attacker_type = attacker.get_creature_type()
        protected_types = {'aberration', 'celestial', 'elemental', 'fey', 'fiend', 'undead'}
        if attacker_type in protected_types:
            disadvantage = True
            reasons.append(f"Target has Protection from Evil and Good (vs {attacker_type})")

    # Guiding Bolt: the next attack roll against the target, by anyone, has advantage
    uses = target.feature_uses if isinstance(target.feature_uses, dict) else {}
    if 'guided_until_round' in uses:
        if target.combat_session.current_round <= uses.pop('guided_until_round'):
            advantage = True
            reasons.append("Advantage from Guiding Bolt")
        target.save(update_fields=['feature_uses'])
    if uses.pop('staggered', False):
        advantage = True
        reasons.append("Target staggered by Stunning Strike")
        target.save(update_fields=['feature_uses'])

    for spell in ('faerie fire', 'shining smite'):
        if target.has_buff(spell):
            advantage = True
            reasons.append(f"Target glows from {spell.title()}")
    if attacker.has_buff('phantasmal killer'):
        disadvantage = True
        reasons.append("Attacker sees its nightmares (Phantasmal Killer)")

    from combat.lasting_spells import attack_hindered
    hindered = attack_hindered(attacker, target, is_melee)
    if hindered:
        disadvantage = True
        reasons += hindered

    # Target active buff: Blur (attacks against target have disadvantage)
    if hasattr(target, 'has_buff') and target.has_buff('blur'):
        disadvantage = True
        reasons.append("Target has Blur (disadvantage on attacks)")

    return advantage, disadvantage, reasons


def is_auto_critical(attacker, target, is_melee=True):
    """
    In SRD 5.2 5e, any attack that hits a paralyzed or unconscious creature is an automatic
    critical hit if the attacker is within 5 feet (melee).
    """
    if not is_melee:
        return False
    tgt_conds = set(target.get_condition_names() if hasattr(target, 'get_condition_names') else [c.name.lower() for c in target.conditions.all()])
    return bool(tgt_conds.intersection({'paralyzed', 'unconscious'}))


def is_auto_fail_save(target, ability_name):
    """
    Paralyzed, stunned, unconscious, and petrified creatures automatically fail
    Strength and Dexterity saving throws.
    """
    if str(ability_name).upper() not in ['STR', 'DEX']:
        return False
    tgt_conds = set(target.get_condition_names() if hasattr(target, 'get_condition_names') else [c.name.lower() for c in target.conditions.all()])
    return bool(tgt_conds.intersection({'paralyzed', 'stunned', 'unconscious', 'petrified'}))

