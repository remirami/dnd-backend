"""
SRD 5.2 5e / SRD 5.2 Summoning & Persistent Minion / Token Spells Engine

Supports:
- Persistent Spell Objects:
    * Spiritual Weapon (2nd level Evocation, bonus action attack/move, force damage)
    * Flaming Sphere (2nd level Conjuration, concentration, 2d6 fire DEX save ram/adjacent burn)
- Minion Summons:
    * Animate Dead (3rd level Necromancy, Skeleton/Zombie minion)
    * Find Familiar (1st level Conjuration, Owl/Cat/Bat/Raven helper)
"""

import re
from bestiary.models import Condition
from combat.models import CombatAction, CombatParticipant
from combat.utils import calculate_damage, roll_d20


SUMMONABLE_SPELLS = {
    'spiritual weapon': {
        'spell_type': 'spell_object',
        'name': 'Spiritual Weapon',
        'range': 60,
        'speed': 20,
        'duration_rounds': 10,  # 1 minute
        'requires_concentration': True,
        'default_hp': 999,
        'default_ac': 999,
        'attack_type': 'melee_spell',
        'reach': 5,
        'damage_formula': '1d8',
        'damage_type': 'force',
        'is_bonus_action_command': True,
        'description': 'A floating, spectral weapon of faith that attacks with a bonus action dealing 1d8 + spellcasting mod force damage.',
    },
    'flaming sphere': {
        'spell_type': 'spell_object',
        'name': 'Flaming Sphere',
        'range': 60,
        'speed': 30,
        'duration_rounds': 10,  # 1 minute
        'requires_concentration': True,
        'default_hp': 999,
        'default_ac': 999,
        'damage_formula': '2d6',
        'damage_type': 'fire',
        'save_type': 'DEX',
        'half_on_save': True,
        'is_bonus_action_command': True,
        'description': 'A 5-ft sphere of fire that rams targets (2d6 fire, DEX save) and burns creatures ending their turn adjacent.',
    },
    'animate dead': {
        'spell_type': 'minion',
        'name': 'Animate Dead',
        'range': 10,
        'duration_rounds': 14400,  # 24 hours
        'requires_concentration': False,
        'default_creature': 'skeleton',
        'is_bonus_action_command': True,
        'choices': {
            'skeleton': {
                'name': 'Skeleton',
                'hp': 13,
                'ac': 13,
                'speed': 30,
                'creature_type': 'undead',
                'attacks': [
                    {'name': 'Shortsword', 'bonus': 4, 'damage': '1d6+2', 'damage_type': 'piercing', 'range': 5},
                    {'name': 'Shortbow', 'bonus': 4, 'damage': '1d6+2', 'damage_type': 'piercing', 'range': 80},
                ],
            },
            'zombie': {
                'name': 'Zombie',
                'hp': 22,
                'ac': 8,
                'speed': 20,
                'creature_type': 'undead',
                'undead_fortitude': True,
                'attacks': [
                    {'name': 'Slam', 'bonus': 3, 'damage': '1d6+1', 'damage_type': 'bludgeoning', 'range': 5},
                ],
            },
        },
    },
    'giant insect': {
        'spell_type': 'minion',
        'name': 'Giant Insect',
        'range': 60,
        'duration_rounds': 100,
        'requires_concentration': True,
        'default_creature': 'spider',
        'is_bonus_action_command': False,  # it obeys without costing an action
        'choices': {
            kind: {
                'name': f'Giant {kind.title()}', 'hp': 30, 'ac': 11, 'speed': 40, 'can_fly': kind == 'wasp',
                'creature_type': 'beast',
                'attacks': [
                    {'name': 'Poison Jab', 'bonus': 6, 'damage': '1d6+3', 'damage_type': 'piercing', 'range': 10}],
            } for kind in ('spider', 'centipede', 'wasp')
        },
    },
    'animate objects': {
        'spell_type': 'minion',
        'name': 'Animate Objects',
        'range': 120,
        'duration_rounds': 10,
        'requires_concentration': True,
        'default_creature': 'small',
        'is_bonus_action_command': True,  # one Bonus Action commands all of them
        'choices': {
            size: {'name': name, 'hp': hp, 'ac': 15, 'speed': 30, 'creature_type': 'construct', 'size': letter}
            for size, name, hp, letter in (
                ('small', 'Animated Object', 10, 'M'), ('large', 'Large Animated Object', 20, 'L'),
                ('huge', 'Huge Animated Object', 40, 'H'))
        },
    },
    'find familiar': {
        'spell_type': 'minion',
        'name': 'Find Familiar',
        'range': 10,
        'duration_rounds': 14400,
        'requires_concentration': False,
        'default_creature': 'owl',
        'is_bonus_action_command': False,
        'choices': {
            'owl': {
                'name': 'Familiar (Owl)',
                'hp': 1,
                'ac': 11,
                'speed': 60,
                'can_fly': True,
                'flyby': True,
                'creature_type': 'celestial',
            },
            'cat': {
                'name': 'Familiar (Cat)',
                'hp': 2,
                'ac': 12,
                'speed': 40,
                'creature_type': 'fey',
            },
            'bat': {
                'name': 'Familiar (Bat)',
                'hp': 1,
                'ac': 12,
                'speed': 30,
                'can_fly': True,
                'creature_type': 'fiend',
            },
            'raven': {
                'name': 'Familiar (Raven)',
                'hp': 1,
                'ac': 12,
                'speed': 50,
                'can_fly': True,
                'creature_type': 'fey',
            },
        },
    },
}


def is_summoning_spell(spell_name: str) -> bool:
    """Return True if spell name matches a recognized summoning or persistent minion/token spell."""
    if not spell_name:
        return False
    return spell_name.strip().lower() in SUMMONABLE_SPELLS


def get_summon_definition(spell_name: str) -> dict:
    """Retrieve the summon configuration dictionary for a spell."""
    if not spell_name:
        return {}
    return SUMMONABLE_SPELLS.get(spell_name.strip().lower(), {})


def spawn_summon(session, caster, spell_name: str, position_x=None, position_y=None, creature_choice=None, spell_level=None, one_of_several=None) -> CombatParticipant:
    """
    Spawns a summoned minion or persistent spell object on the combat grid.
    Registers the entity as a CombatParticipant linked to the caster.
    """
    clean_name = spell_name.strip().lower()
    spell_def = SUMMONABLE_SPELLS.get(clean_name)
    if not spell_def:
        raise ValueError(f"Unknown summoning spell: {spell_name}")
    if clean_name == 'animate objects' and not one_of_several:
        return _animate_objects(session, caster, position_x, position_y, creature_choice, spell_level)

    spell_type = spell_def['spell_type']
    duration_rounds = spell_def.get('duration_rounds', 10)
    requires_concentration = spell_def.get('requires_concentration', False)

    # Resolve position (clamp to battlefield grid [0, 45] x [0, 35])
    caster_x = caster.position_x if caster.position_x is not None else 10
    caster_y = caster.position_y if caster.position_y is not None else 10

    if position_x is None:
        target_x = max(0, min(45, caster_x + 5))
    else:
        target_x = max(0, min(45, int(position_x)))

    if position_y is None:
        target_y = max(0, min(35, caster_y))
    else:
        target_y = max(0, min(35, int(position_y)))

    # Determine stats and token identity
    attacks = []
    creature_info = {}
    speed = spell_def.get('speed', 30)

    if spell_type == 'spell_object':
        token_name = f"{spell_def['name']} ({caster.get_name()})"
        hp = spell_def['default_hp']
        ac = spell_def['default_ac']
        speed = spell_def.get('speed', 20)
    else:
        choices = spell_def.get('choices', {})
        choice_key = (creature_choice or spell_def.get('default_creature', '')).strip().lower()
        if choice_key not in choices and choices:
            choice_key = list(choices.keys())[0]

        creature_info = choices.get(choice_key, {})
        base_name = creature_info.get('name', 'Summoned Minion')
        token_name = f"{base_name} ({caster.get_name()})"
        hp = creature_info.get('hp', 10)
        ac = creature_info.get('ac', 10)
        speed = creature_info.get('speed', 30)
        attacks = creature_info.get('attacks', [])

    # Calculate upcasting bonuses
    base_level = 2 if clean_name in ('spiritual weapon', 'flaming sphere') else (3 if clean_name == 'animate dead' else (5 if 'elemental' in clean_name else 1))
    cast_lvl = int(spell_level) if spell_level else base_level
    upcast_levels = max(0, cast_lvl - base_level)

    if clean_name == 'giant insect':  # its stat block grows with the slot
        cast_lvl = int(spell_level or 4)
        upcast_levels = cast_lvl - 4
        hp, ac = 30 + 10 * upcast_levels, 11 + cast_lvl
        attacks = [{**attacks[0], 'damage': f'1d6+{3 + cast_lvl}'}]

    if one_of_several:
        token_name = f"{base_name} {one_of_several} ({caster.get_name()})"
        cast_lvl = int(spell_level or 5)
        attacks = [_object_slam(caster, creature_info['size'], cast_lvl)]

    # Upcasting damage calculations
    damage_formula = spell_def.get('damage_formula', '1d8')
    if clean_name == 'spiritual weapon' and upcast_levels >= 1:
        extra_dice = upcast_levels
        damage_formula = f"{1 + extra_dice}d8"
    elif clean_name == 'flaming sphere' and upcast_levels >= 1:
        damage_formula = f"{2 + upcast_levels}d6"

    # Initiative: Acts immediately after caster (or caster.initiative - 0.1)
    init_val = max(1, int(caster.initiative) - 1) if caster.initiative else 10

    # Build feature_uses dictionary
    feature_uses = {
        'is_summon': True,
        'summon_type': spell_type,
        'summoned_by': caster.id,
        'caster_id': caster.id,
        'caster_name': caster.get_name(),
        'spell_name': spell_def['name'],
        'spell_level': cast_lvl,
        'duration_rounds': duration_rounds,
        'remaining_rounds': duration_rounds,
        'requires_concentration': requires_concentration,
        'speed': speed,
        'attacks': attacks,
        'damage_formula': damage_formula,
        'damage_type': spell_def.get('damage_type', 'force'),
        'is_bonus_action_command': spell_def.get('is_bonus_action_command', True),
        'creature_type': creature_info.get('creature_type') or spell_def.get('creature_type', 'construct' if spell_type == 'spell_object' else 'beast'),
    }

    if creature_info.get('size'):
        feature_uses['size'] = creature_info['size']
    if one_of_several:
        feature_uses['acts_with_summoner'] = True

    summon_participant = CombatParticipant.objects.create(
        combat_session=session,
        participant_type=caster.participant_type,  # Ally of caster
        character=None,
        encounter_enemy=None,
        name=token_name,
        initiative=init_val,
        current_hp=hp,
        max_hp=hp,
        armor_class=ac,
        position_x=target_x,
        position_y=target_y,
        is_active=True,
        feature_uses=feature_uses,
    )

    if requires_concentration:
        caster.is_concentrating = True
        caster.concentration_spell = spell_def['name']
        caster.save(update_fields=['is_concentrating', 'concentration_spell'])

    # Create combat action log entry
    desc = f"✨ {caster.get_name()} summons {summon_participant.get_name()} at ({target_x} ft, {target_y} ft) using {spell_def['name']}."
    CombatAction.objects.create(
        combat_session=session,
        actor=caster,
        target=summon_participant,
        action_type='spell',
        attack_name=spell_def['name'],
        round_number=session.current_round,
        turn_number=session.current_turn_index,
        description=desc,
    )

    return summon_participant


def _object_slam(caster, size, level):
    """The attack of an animated object, from its SRD 5.2.1 stat block."""
    dice = {'M': (1, 4), 'L': (2, 6), 'H': (2, 12)}[size]
    modifier = _casting_modifier(caster)
    from combat.spell_attacks import _attack_bonus
    return {
        'name': 'Slam', 'bonus': sum(_attack_bonus(caster, 'animate objects')), 'damage_type': 'force', 'range': 5,
        'damage': f"{dice[0] + max(0, level - 5)}d{dice[1]}+{3 + (modifier if size != 'M' else 0)}"}


def _casting_modifier(caster):
    from combat.srd_casting import spellcasting_modifier
    return spellcasting_modifier(caster)


def _animate_objects(session, caster, x, y, choice, spell_level):
    """All the objects of one casting. Returns the first."""
    from combat.spell_walls import free_tile, objects_to_animate
    size = choice if choice in ('small', 'large', 'huge') else 'small'
    tiles = {'small': 1, 'large': 2, 'huge': 3}[size]
    near = (caster.position_x if x is None else int(x), caster.position_y if y is None else int(y))
    first = None
    for number in range(1, objects_to_animate(_casting_modifier(caster), size) + 1):
        place = free_tile(session, *near, tiles)
        if place is None:
            break  # the battlefield is full
        made = spawn_summon(session, caster, 'animate objects', *place, size, spell_level, one_of_several=number)
        first = first or made
    return first


def _objects_attack(session, caster, target, spell_name, is_dm_override):
    """Every animated object goes to the target, if it can get there, and slams it."""
    from combat.lasting_spells import after_move, straight_path
    from combat.spell_walls import blocked_cells, crosses, free_tile
    objects = [p for p in session.participants.filter(is_active=True, current_hp__gt=0)
               if (p.feature_uses or {}).get('spell_name') == spell_name
               and p.feature_uses.get('summoned_by') == caster.pk]
    messages, damage, hits, went = [], 0, 0, 0
    for one in objects:
        target.refresh_from_db()
        one.refresh_from_db()
        if target.current_hp <= 0 or not target.is_active:
            break
        if one.is_incapacitated():
            continue
        tiles = one.get_size_dimensions()['tiles']
        if one.get_distance_to(target) > 5:
            place = _tile_beside(session, one, target, tiles, free_tile)
            speed = 0 if one.has_condition('restrained') or one.has_condition('grappled') else one.feature_uses['speed']
            start = (one.position_x, one.position_y)
            if not place or max(abs(place[0] - start[0]), abs(place[1] - start[1])) > speed or crosses(
                    blocked_cells(session, one), straight_path(*start, *place), tiles):
                continue
            one.position_x, one.position_y = place
            one.save(update_fields=['position_x', 'position_y'])
            after_move(session, one, straight_path(*start, *place))
            one.refresh_from_db()
            if one.current_hp <= 0:
                continue
        result = command_summon_action(session, caster, one, 'attack', target=target, is_dm_override=True)
        if result.get('success'):
            went += 1
            hits += bool(result['hit'])
            damage += result['damage']
            messages.append(result['message'])
    if not went:
        return {'success': False, 'error': f"No animated object can reach {target.get_name()}."}
    if not is_dm_override:
        caster.bonus_action_used = True
        caster.save(update_fields=['bonus_action_used'])
    return {'success': True, 'hit': hits > 0, 'damage': damage,
            'message': f"{hits} of {went} animated objects hit {target.get_name()} for {damage} damage."}


def _tile_beside(session, creature, target, tiles, free_tile):
    """The free place next to the target that is nearest to the creature, or None."""
    cells = target.get_occupied_cells()

    def is_beside(place):
        return min(max(abs(place[0] + ox * 5 - x), abs(place[1] + oy * 5 - y))
                   for ox in range(tiles) for oy in range(tiles) for x, y in cells) == 5
    return free_tile(session, creature.position_x, creature.position_y, tiles, ignore=creature, only=is_beside)


def command_summon_action(session, caster, summon: CombatParticipant, command_type: str, target: CombatParticipant = None, dest_x=None, dest_y=None, attack_index: int = 0, manual_roll=None, is_dm_override: bool = False) -> dict:
    """
    Executes a player command to move, attack, or trigger an ability on a summoned minion or spell object.
    Consumes the caster's Bonus Action (or Action if free command).
    """
    if not summon or not summon.is_active:
        return {'success': False, 'error': "Summon is inactive or not found."}

    feat_uses = summon.feature_uses or {}
    summoner_id = feat_uses.get('summoned_by') or feat_uses.get('caster_id')
    if not is_dm_override and summoner_id != caster.id:
        return {'success': False, 'error': f"{caster.get_name()} does not control this summon."}

    if not caster.is_active or caster.current_hp <= 0:
        return {'success': False, 'error': f"{caster.get_name()} is unconscious or defeated and cannot command summons."}

    if caster.is_incapacitated():
        return {'success': False, 'error': f"{caster.get_name()} is {caster.get_incapacitating_condition()} and cannot take actions."}

    current = session.get_current_participant()
    if not is_dm_override and current != caster:
        return {'success': False, 'error': f"It is not {caster.get_name()}'s turn."}

    is_ba = feat_uses.get('is_bonus_action_command', True)
    if is_ba and not is_dm_override:
        if caster.bonus_action_used:
            return {'success': False, 'error': f"{caster.get_name()} has already used their bonus action this turn."}

    clean_cmd = (command_type or '').strip().lower()
    spell_name = feat_uses.get('spell_name', 'Summon')
    if spell_name == 'Animate Objects' and clean_cmd in ('attack', 'strike') and target and not (
            is_dm_override and summon.get_distance_to(target) <= 5):
        return _objects_attack(session, caster, target, spell_name, is_dm_override)
    if spell_name == 'Animate Objects' and clean_cmd == 'dismiss':
        from combat.lasting_spells import lose_concentration
        lose_concentration(caster)
        return {'success': True, 'message': f"{caster.get_name()} lets go of the animated objects."}
    summon_speed = feat_uses.get('speed', 30)

    # 1. DISMISS COMMAND
    if clean_cmd == 'dismiss':
        summon.is_active = False
        summon.current_hp = 0
        summon.save(update_fields=['is_active', 'current_hp'])

        if feat_uses.get('requires_concentration') and caster.is_concentrating and caster.concentration_spell.lower() == spell_name.lower():
            caster.is_concentrating = False
            caster.concentration_spell = ""
            caster.save(update_fields=['is_concentrating', 'concentration_spell'])

        if is_ba and not is_dm_override:
            caster.bonus_action_used = True
            caster.save(update_fields=['bonus_action_used'])

        desc = f"✨ {caster.get_name()} dismisses {summon.get_name()}."
        CombatAction.objects.create(
            combat_session=session,
            actor=caster,
            target=summon,
            action_type='special',
            attack_name='Dismiss Summon',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc,
        )
        return {'success': True, 'message': desc}

    # 2. MOVE COMMAND
    if clean_cmd == 'move':
        if dest_x is None or dest_y is None:
            return {'success': False, 'error': "Destination coordinates (dest_x, dest_y) are required to move."}

        nx = max(0, min(45, int(dest_x)))
        ny = max(0, min(35, int(dest_y)))

        cur_x = summon.position_x or 0
        cur_y = summon.position_y or 0
        dist = max(abs(nx - cur_x), abs(ny - cur_y))

        if dist > summon_speed:
            return {'success': False, 'error': f"{summon.get_name()} can only move up to {summon_speed} ft (attempted {dist} ft)."}

        summon.position_x = nx
        summon.position_y = ny
        summon.save(update_fields=['position_x', 'position_y'])

        if is_ba and not is_dm_override:
            caster.bonus_action_used = True
            caster.save(update_fields=['bonus_action_used'])

        desc = f"🏃 {caster.get_name()} commands {summon.get_name()} to move {dist} ft to ({nx} ft, {ny} ft)."
        CombatAction.objects.create(
            combat_session=session,
            actor=caster,
            target=summon,
            action_type='move',
            attack_name='Command Move',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc,
        )
        return {'success': True, 'message': desc, 'distance': dist, 'position': [nx, ny]}

    # 3. ATTACK COMMAND (e.g. Spiritual Weapon or Minion)
    if clean_cmd in ('attack', 'strike'):
        if not target:
            return {'success': False, 'error': "A target is required for an attack command."}
        if target.is_dead():
            return {'success': False, 'error': f"{target.get_name()} is dead and cannot be attacked."}

        # Check distance between summon and target
        dist = summon.get_distance_to(target)
        from combat.spell_walls import barrier_between
        barrier = barrier_between(summon, target, dist <= 5)
        if barrier:
            return {'success': False, 'error': f"{barrier} is between {summon.get_name()} and {target.get_name()}."}

        # Spiritual Weapon melee spell attack
        if 'spiritual weapon' in spell_name.lower():
            if dist > 5:
                return {'success': False, 'error': f"Spiritual Weapon must be within 5 ft of {target.get_name()} to attack (currently {dist} ft away). Move it closer first!"}

            # Spell attack roll: d20 + caster's spellcasting mod + proficiency
            ability = 'WIS'
            if caster.character and caster.character.character_class:
                primary = getattr(caster.character.character_class, 'primary_ability', 'WIS')
                if primary in ('INT', 'WIS', 'CHA'):
                    ability = primary
            ability_mod = caster.get_ability_modifier(ability)
            prof = caster.character.proficiency_bonus if (caster.character and caster.character.proficiency_bonus) else 2
            spell_atk_bonus = ability_mod + prof

            if manual_roll is not None:
                try:
                    d20 = int(manual_roll)
                except (ValueError, TypeError):
                    d20, _ = roll_d20()
            else:
                d20, _ = roll_d20()

            is_crit = (d20 == 20)
            is_fumble = (d20 == 1)
            total_atk = d20 + spell_atk_bonus
            effective_ac = target.calculate_effective_ac() if hasattr(target, 'calculate_effective_ac') else target.armor_class

            hit = (is_crit or (total_atk >= effective_ac)) and not is_fumble
            damage_str = feat_uses.get('damage_formula', '1d8')

            if hit:
                # Upcasting or standard dice roll
                dmg_val, _ = calculate_damage(damage_str, ability_mod, is_crit)
                dmg_val = max(1, dmg_val)
                target.take_damage(dmg_val, damage_type='force', is_critical=is_crit)
                dmg_val = target.last_damage_dealt
                desc = (
                    f"⚔️ {caster.get_name()}'s Spiritual Weapon strikes {target.get_name()}! "
                    f"(Attack: {d20}+{spell_atk_bonus} = {total_atk} vs AC {effective_ac}) - HIT! "
                    f"Deals {dmg_val} force damage.{target.resistance_note()}"
                )
            else:
                dmg_val = 0
                desc = (
                    f"⚔️ {caster.get_name()}'s Spiritual Weapon attacks {target.get_name()} "
                    f"(Attack: {d20}+{spell_atk_bonus} = {total_atk} vs AC {effective_ac}) - MISSED."
                )

            if is_ba and not is_dm_override:
                caster.bonus_action_used = True
                caster.save(update_fields=['bonus_action_used'])

            CombatAction.objects.create(
                combat_session=session,
                actor=summon,
                target=target,
                action_type='attack',
                attack_name='Spiritual Weapon Strike',
                attack_roll=d20,
                attack_total=total_atk,
                damage_amount=dmg_val if hit else 0,
                hit=hit,
                critical=is_crit,
                round_number=session.current_round,
                turn_number=session.current_turn_index,
                description=desc,
            )
            return {'success': True, 'hit': hit, 'damage': dmg_val, 'message': desc}

        # Minion creature attack (Skeleton, Zombie, Elemental, Dire Wolf)
        attacks = feat_uses.get('attacks', [])
        if not attacks:
            return {'success': False, 'error': f"{summon.get_name()} has no attacks configured."}

        atk_idx = min(len(attacks) - 1, max(0, int(attack_index)))
        atk_data = attacks[atk_idx]
        atk_reach = atk_data.get('range', 5)

        if dist > atk_reach:
            return {'success': False, 'error': f"{summon.get_name()} is {dist} ft away from {target.get_name()} (reach/range is {atk_reach} ft)."}

        atk_bonus = atk_data.get('bonus', 4)
        if manual_roll is not None:
            try:
                d20 = int(manual_roll)
            except (ValueError, TypeError):
                d20, _ = roll_d20()
        else:
            d20, _ = roll_d20()

        is_crit = (d20 == 20)
        is_fumble = (d20 == 1)
        total_atk = d20 + atk_bonus
        effective_ac = target.calculate_effective_ac() if hasattr(target, 'calculate_effective_ac') else target.armor_class

        hit = (is_crit or (total_atk >= effective_ac)) and not is_fumble
        if hit:
            dmg_formula = atk_data.get('damage', '1d6+2')
            dtype = atk_data.get('damage_type', 'piercing')
            m_parts = re.match(r'(\d+d\d+)(?:([+-]\d+))?', dmg_formula.replace(" ", ""))
            dice_part = m_parts.group(1) if m_parts else '1d6'
            flat_part = int(m_parts.group(2)) if m_parts and m_parts.group(2) else 0

            dmg_val, _ = calculate_damage(dice_part, flat_part, is_crit)
            dmg_val = max(1, dmg_val)
            target.take_damage(dmg_val, damage_type=dtype, is_critical=is_crit)
            dmg_val = target.last_damage_dealt
            resisted = target.resistance_note()

            effect_str = ""
            prone_dc = atk_data.get('prone_dc')
            if prone_dc and not target.has_condition('prone'):
                target_str_mod = target.get_save_modifier('STR')
                t_roll, _ = roll_d20()
                if (t_roll + target_str_mod) < prone_dc:
                    prone_cond, _ = Condition.objects.get_or_create(name='Prone')
                    if target.apply_condition(prone_cond):
                        effect_str = f" [Knocked Prone! (DC {prone_dc} STR save failed)]"

            desc = (
                f"⚔️ {summon.get_name()} attacks {target.get_name()} with {atk_data.get('name', 'Attack')}! "
                f"(Attack: {d20}+{atk_bonus} = {total_atk} vs AC {effective_ac}) - HIT! "
                f"Deals {dmg_val} {dtype} damage.{resisted}{effect_str}"
            )
        else:
            dmg_val = 0
            desc = (
                f"⚔️ {summon.get_name()} attacks {target.get_name()} with {atk_data.get('name', 'Attack')} "
                f"(Attack: {d20}+{atk_bonus} = {total_atk} vs AC {effective_ac}) - MISSED."
            )

        if is_ba and not is_dm_override:
            caster.bonus_action_used = True
            caster.save(update_fields=['bonus_action_used'])

        CombatAction.objects.create(
            combat_session=session,
            actor=summon,
            target=target,
            action_type='attack',
            attack_name=atk_data.get('name', 'Attack'),
            attack_roll=d20,
            attack_total=total_atk,
            damage_amount=dmg_val if hit else 0,
            hit=hit,
            critical=is_crit,
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc,
        )
        return {'success': True, 'hit': hit, 'damage': dmg_val, 'message': desc}

    # 4. RAM / BURN COMMAND (Flaming Sphere)
    if clean_cmd in ('ram', 'burn'):
        if not target:
            return {'success': False, 'error': "A target is required for the Flaming Sphere ram command."}
        if target.is_dead():
            return {'success': False, 'error': f"{target.get_name()} is dead and cannot be rammed."}

        # Check distance between sphere and target (sphere can move up to 30 ft during ram)
        dist = summon.get_distance_to(target)
        if dist > summon_speed:
            return {'success': False, 'error': f"Flaming Sphere can only move up to {summon_speed} ft to ram (target is {dist} ft away)."}

        # Move sphere adjacent to target
        summon.position_x = target.position_x
        summon.position_y = target.position_y
        summon.save(update_fields=['position_x', 'position_y'])

        # Calculate Spell Save DC
        ability = 'WIS'
        if caster.character and caster.character.character_class:
            primary = getattr(caster.character.character_class, 'primary_ability', 'WIS')
            if primary in ('INT', 'WIS', 'CHA'):
                ability = primary
        ability_mod = caster.get_ability_modifier(ability)
        prof = caster.character.proficiency_bonus if (caster.character and caster.character.proficiency_bonus) else 2
        save_dc = 8 + ability_mod + prof

        # Target DEX Save
        dex_mod = target.get_save_modifier('DEX')
        save_roll, _ = roll_d20()
        save_total = save_roll + dex_mod
        saved = (save_total >= save_dc)

        dmg_formula = feat_uses.get('damage_formula', '2d6')
        raw_damage, _ = calculate_damage(dmg_formula, 0, False)
        final_damage = (raw_damage // 2) if saved else raw_damage
        final_damage = max(1, final_damage)

        target.take_damage(final_damage, damage_type='fire')

        save_status = f"Saved (half damage) ({save_roll}+{dex_mod} = {save_total} vs DC {save_dc})" if saved else f"Failed Save ({save_roll}+{dex_mod} = {save_total} vs DC {save_dc})"
        desc = (
            f"☄️ {caster.get_name()} rams Flaming Sphere into {target.get_name()}! "
            f"DEX Save: {save_status}. Deals {final_damage} fire damage."
        )

        if is_ba and not is_dm_override:
            caster.bonus_action_used = True
            caster.save(update_fields=['bonus_action_used'])

        CombatAction.objects.create(
            combat_session=session,
            actor=summon,
            target=target,
            action_type='spell',
            attack_name='Flaming Sphere Ram',
            damage_amount=final_damage,
            save_type='DEX',
            save_dc=save_dc,
            save_roll=save_roll,
            save_success=saved,
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc,
        )
        return {'success': True, 'saved': saved, 'damage': final_damage, 'message': desc}

    # 5. HELP COMMAND (Familiar)
    if clean_cmd == 'help':
        if not target:
            return {'success': False, 'error': "A target is required for the Help command."}

        # Familiar moves adjacent to target and distracts it
        summon.position_x = target.position_x
        summon.position_y = target.position_y
        summon.save(update_fields=['position_x', 'position_y'])

        # Mark target as distracted by familiar (granting advantage to next attack)
        if not isinstance(target.feature_uses, dict):
            target.feature_uses = {}
        target.feature_uses['distracted_by_familiar'] = True
        target.save(update_fields=['feature_uses'])

        desc = f"🦉 {summon.get_name()} flits around {target.get_name()}, distracting them! The next attack against {target.get_name()} has Advantage."
        CombatAction.objects.create(
            combat_session=session,
            actor=summon,
            target=target,
            action_type='special',
            attack_name='Help Action',
            round_number=session.current_round,
            turn_number=session.current_turn_index,
            description=desc,
        )
        return {'success': True, 'message': desc}

    return {'success': False, 'error': f"Unknown command type: {command_type}"}


def dismiss_concentration_summons_by_caster(caster):
    """Dismisses any active summoned creatures or persistent tokens requiring concentration from this caster."""
    if not caster or not caster.combat_session_id:
        return
    summons = caster.combat_session.participants.filter(
        is_active=True
    ).exclude(id=caster.id)

    for p in summons:
        fu = p.feature_uses or {}
        if fu.get('is_summon') and fu.get('requires_concentration'):
            if fu.get('summoned_by') == caster.id or fu.get('caster_id') == caster.id:
                p.is_active = False
                p.current_hp = 0
                p.save(update_fields=['is_active', 'current_hp'])
                CombatAction.objects.create(
                    combat_session=caster.combat_session,
                    actor=caster,
                    target=p,
                    action_type='special',
                    attack_name='Dismiss Concentration Summon',
                    round_number=caster.combat_session.current_round,
                    turn_number=caster.combat_session.current_turn_index,
                    description=f"✨ Concentration ended: {p.get_name()} vanished from the battlefield.",
                )


def decrement_summon_durations(session):
    """
    Decrements duration on all active summons in the session at the start of each round.
    If remaining_rounds <= 0, summon expires and is marked inactive.
    """
    for p in session.participants.filter(is_active=True):
        fu = p.feature_uses or {}
        if fu.get('is_summon'):
            rem = fu.get('remaining_rounds', 10) - 1
            fu['remaining_rounds'] = rem
            if rem <= 0:
                p.is_active = False
                p.current_hp = 0
                p.save(update_fields=['is_active', 'current_hp', 'feature_uses'])
                CombatAction.objects.create(
                    combat_session=session,
                    actor=p,
                    action_type='special',
                    attack_name='Summon Expired',
                    round_number=session.current_round,
                    turn_number=session.current_turn_index,
                    description=f"⏳ {p.get_name()} duration has expired and it vanished from combat.",
                )
            else:
                p.save(update_fields=['feature_uses'])
