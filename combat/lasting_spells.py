"""
Spell effects that go on after the spell is cast (SRD 5.2.1).

An effect on a creature is a dict in its `feature_uses['spell_effects']`. A spell that stays in a place
is an EnvironmentalEffect with a `caster` and a `spell`. Both end with the caster's concentration,
if the spell needs it.

Where the rules let a creature free itself with an action (such as from a Web), it gets a save at the
end of its turn instead, as it does against monsters' webs.
"""
import math

from bestiary.models import Condition
from combat.srd_class_features import damage_share, roll_save
from combat.utils import calculate_damage

ROUNDS_IN_A_MINUTE = 10

# What a spell keeps doing to a creature it affected. Its condition comes from the spell's own data.
#   save       'end': the creature saves at the end of its turns, and success ends the spell on it
#   ability    the save's ability, if it isn't the spell's own
#   also       more conditions that it gives
#   on_damage  'ends' or 'save': what happens when the creature takes damage
#   burn       (dice, more dice per slot level, type) at the start of each of its turns
#   later      the same, once, at the end of its next turn
#   on_fail    the same, each time it fails the save
#   counts     it takes three successes or three failures; the value is the condition after three failures
#   no_sight   it only saves when it can't see the caster
#   caster_turn  ends when the caster's next turn starts
#   heal       hit points at the start of each of its turns
EFFECTS = {
    'acid arrow': {'later': ('2d4', 1, 'acid')},
    'animal friendship': {'on_damage': 'ends'},
    'bane': {},
    'befuddlement': {},
    'black tentacles': {'save': 'end'},
    'blindness/deafness': {'save': 'end'},
    'charm monster': {'on_damage': 'ends'},
    'charm person': {'on_damage': 'ends'},
    'compulsion': {'save': 'end'},
    'contagion': {'save': 'end', 'also': ('poisoned',), 'counts': 'poisoned'},
    'dominate beast': {'on_damage': 'save'},
    'dominate monster': {'on_damage': 'save'},
    'dominate person': {'on_damage': 'save'},
    'ensnaring strike': {'save': 'end', 'burn': ('1d6', 1, 'piercing')},
    'entangle': {'save': 'end'},
    'faerie fire': {},
    'fear': {'save': 'end', 'no_sight': True},
    'flesh to stone': {'save': 'end', 'counts': 'petrified'},
    'hideous laughter': {'save': 'end', 'also': ('incapacitated',), 'on_damage': 'save'},
    'hold monster': {'save': 'end'},
    'hold person': {'save': 'end'},
    'hypnotic pattern': {'also': ('incapacitated',), 'on_damage': 'ends'},
    'irresistible dance': {'save': 'end'},
    'mass suggestion': {'on_damage': 'ends'},
    'phantasmal killer': {'save': 'end', 'on_fail': ('4d10', 1, 'psychic')},
    'regenerate': {'heal': 1},
    'searing smite': {'save': 'end', 'ability': 'CON', 'burn': ('1d6', 1, 'fire')},
    'shining smite': {},
    'sleep': {'also': ('unconscious',)},
    'slow': {'save': 'end'},
    'suggestion': {'on_damage': 'ends'},
    'sunbeam': {'caster_turn': True},
    'vitriolic sphere': {'later': ('5d4', 0, 'acid')},
    'weird': {'save': 'end', 'on_fail': ('5d10', 0, 'psychic')},
}
EFFECTS['blindness'] = EFFECTS['blindness/deafness']
# These give a condition for as long as they last even though they don't need concentration
_WITHOUT_CONCENTRATION = {'blindness/deafness', 'charm monster', 'charm person', 'animal friendship',
                          'mass suggestion', 'contagion'}

# Spells that stay in a place. Distances are in feet from the centre.
#   row     how the battlefield shows it: effect type and kind
#   when    'start' or 'end' of a creature's turn in the area
#   enter   whether walking into it counts too
#   follows it surrounds the caster, and only affects the caster's foes
#   drifts  how far it moves away at the start of the caster's turns
AREAS = {
    'black tentacles': {'row': ('terrain', 'thick_vegetation'), 'radius': 10, 'square': True, 'when': 'end', 'enter': True},
    'cloudkill': {'row': ('hazard', 'cloudkill'), 'radius': 20, 'when': 'end', 'enter': True, 'drifts': 10},
    'conjure woodland beings': {
        'row': ('hazard', 'spirits'), 'radius': 10, 'when': 'end', 'enter': True, 'follows': True,
        'save': 'WIS', 'damage': ('5d8', 1, 'force')},
    'entangle': {'row': ('terrain', 'thick_vegetation'), 'radius': 10, 'square': True},
    'grease': {'row': ('terrain', 'mud'), 'radius': 5, 'square': True, 'when': 'end', 'enter': True},
    'incendiary cloud': {'row': ('hazard', 'fire_cloud'), 'radius': 20, 'when': 'end', 'enter': True, 'drifts': 10},
    'insect plague': {'row': ('hazard', 'insects'), 'radius': 20, 'when': 'end', 'enter': True},
    'moonbeam': {'row': ('hazard', 'moonbeam'), 'radius': 5, 'when': 'end', 'enter': True},
    'sleet storm': {'row': ('terrain', 'ice'), 'radius': 20, 'when': 'start', 'enter': True},
    'spike growth': {'row': ('hazard', 'spike_growth'), 'radius': 20},
    'spirit guardians': {'row': ('hazard', 'spirits'), 'radius': 15, 'when': 'end', 'enter': True, 'follows': True},
    'stinking cloud': {'row': ('hazard', 'poison_gas'), 'radius': 20, 'when': 'start'},
    'wall of fire': {'row': ('hazard', 'wall_of_fire'), 'radius': 15, 'when': 'end', 'enter': True, 'no_save': True},
    'web': {'row': ('terrain', 'thick_vegetation'), 'radius': 10, 'square': True, 'when': 'start', 'enter': True},
}
# By the rules nothing happens to the creatures in the area until their turn
NOTHING_WHEN_CAST = {'sleet storm', 'stinking cloud', 'web'}

# Spells whose effect can be repeated on later turns without another slot
REPEATABLE = {'arcane sword', 'call lightning', 'eyebite', 'moonbeam', 'sunbeam', 'vampiric touch'}


def _clean(spell_name):
    return str(spell_name or '').strip().lower()


def _rule(spell_name):
    from combat.spell_rules import SPELL_RULES
    return SPELL_RULES.get(_clean(spell_name)) or {}


def _uses(participant):
    if not isinstance(participant.feature_uses, dict):
        participant.feature_uses = {}
    return participant.feature_uses


def _save(participant):
    participant.save(update_fields=['feature_uses'])


def _log(session, actor, text, target=None, damage=None):
    from combat.models import CombatAction
    CombatAction.objects.create(
        combat_session=session, actor=actor, target=target, action_type='other', damage_amount=damage,
        round_number=session.current_round, turn_number=session.current_turn_index, description=text)


def _dice(dice, more_per_level, levels):
    count, sides = dice.split('d')
    return f'{int(count) + more_per_level * max(0, levels)}d{sides}'


def _hurt(creature, amount, damage_type):
    """Deal damage. Returns the words for the log."""
    if amount <= 0:
        creature.last_damage_dealt = 0
        return 'takes no damage'
    creature.take_damage(amount, damage_type=damage_type)
    return f'takes {creature.last_damage_dealt} {damage_type} damage{creature.resistance_note()}'


def _still_concentrating(caster, spell_name):
    return bool(caster and caster.is_concentrating and caster.current_hp > 0
                and _clean(caster.concentration_spell) == spell_name)


# ---------------------------------------------------------------------------
# Effects on a creature
# ---------------------------------------------------------------------------

def effects_on(creature):
    uses = creature.feature_uses
    return uses.get('spell_effects', []) if isinstance(uses, dict) else []


def affected_by(creature, spell_name):
    return any(effect['spell'] == spell_name for effect in effects_on(creature))


def add_effect(session, caster, target, spell_name, spell_level, dc, condition=None):
    """
    Remember what the spell keeps doing to a creature that it just affected. Call it once the attack
    has hit or the save has failed. `condition` is the condition that the spell gave.
    Returns the effect, or None if nothing about it lasts.
    """
    name, rule = _clean(spell_name), _rule(spell_name)
    settings = EFFECTS.get(name)
    concentration = bool(rule.get('requires_concentration'))
    if settings is None and not (condition and concentration):
        return None
    if target.current_hp <= 0:
        return None
    settings = settings or {}
    if not condition and getattr(target, 'last_condition_immune', None) and not settings.get('on_fail'):
        return None
    levels = (spell_level or 0) - (rule.get('base_level') or 0)
    effect = {
        'spell': name, 'name': rule.get('name') or spell_name, 'caster': caster.pk, 'dc': dc,
        'concentration': concentration and not settings.get('later'),
        'conditions': [condition.name.lower()] if condition else [],
        'until': session.current_round + ROUNDS_IN_A_MINUTE if _lasts_a_minute(name) else None,
    }
    for extra in settings.get('also', ()):
        if extra not in effect['conditions'] and name != 'sleep':
            found = Condition.objects.filter(name__iexact=extra).first() or Condition.objects.create(name=extra)
            if not target.apply_condition(found):
                continue
        if extra not in effect['conditions']:
            effect['conditions'].append(extra)
    if settings.get('save') or settings.get('on_damage') == 'save':
        effect['ability'] = settings.get('ability') or rule.get('save_type')
    for key in ('save', 'on_damage', 'counts', 'no_sight', 'caster_turn', 'heal'):
        if key in settings:
            effect[key] = settings[key]
    for key in ('burn', 'later', 'on_fail'):
        if key in settings:
            dice, more, damage_type = settings[key]
            effect[key] = [_dice(dice, more, levels), damage_type]
    uses = _uses(target)
    # The same spell doesn't add up: the new one counts
    uses['spell_effects'] = [e for e in effects_on(target) if e['spell'] != name] + [effect]
    _save(target)
    return effect


def _lasts_a_minute(name):
    from spells.srd_spells import load_srd_spells
    if not _minute_spells:
        _minute_spells.update(
            s['name'].lower() for s in load_srd_spells() if s['duration'].endswith('1 minute'))
    return name in _minute_spells


_minute_spells = set()


def gives_condition_for_long(spell_name):
    """Whether `add_effect` decides how long the spell's condition lasts."""
    name = _clean(spell_name)
    return bool(_rule(name).get('requires_concentration')) or name in _WITHOUT_CONCENTRATION


def _take_off(creature, effect):
    """End an effect: take away its conditions, unless something else gives them too."""
    uses = _uses(creature)
    left = [e for e in effects_on(creature) if e is not effect and e != effect]
    uses['spell_effects'] = left
    saves = uses.get('save_ends', {})
    if effect['spell'] == 'sleep':
        uses.pop('magically_asleep', None)
        saves.pop('incapacitated', None)
    for name in effect['conditions']:
        # Falling down isn't undone, and at 0 hit points it isn't the spell that keeps it unconscious
        if name == 'prone' or name in saves or any(name in e['conditions'] for e in left):
            continue
        if name == 'unconscious' and creature.current_hp <= 0:
            continue
        creature.conditions.remove(*creature.conditions.filter(name__iexact=name))
    _save(creature)


def _in_force(creature, effect, casters, session):
    """Whether an effect is still there: not dispelled, not over, and the caster still concentrates."""
    if effect['until'] and session.current_round > effect['until']:
        return False
    if effect['concentration'] and not _still_concentrating(casters.get(effect['caster']), effect['spell']):
        return False
    if effect['conditions'] and not effect.get('on_fail'):
        # Something else, such as Lesser Restoration, ended all of its conditions
        return creature.conditions.filter(name__in=[
            form for name in effect['conditions'] for form in (name, name.capitalize())]).exists()
    return True


def clear_ended(session):
    """Take away the effects and areas that are over."""
    creatures = list(session.participants.all())
    casters = {p.pk: p for p in creatures}
    for creature in creatures:
        for effect in list(effects_on(creature)):
            if not _in_force(creature, effect, casters, session):
                _take_off(creature, effect)
    for area in _spell_places(session):
        spell = area.spell
        over = spell.get('until') and session.current_round > spell['until']
        if over or (spell['concentration'] and not _still_concentrating(casters.get(area.caster_id), spell['name'])):
            area.is_active = False
            area.save(update_fields=['is_active'])


def end_for_caster(caster):
    """The caster stopped concentrating: end what depended on it."""
    for creature in caster.combat_session.participants.all():
        for effect in list(effects_on(creature)):
            if effect['caster'] == caster.pk and effect['concentration']:
                _take_off(creature, effect)
    for area in _spell_places(caster.combat_session).filter(caster=caster):
        if area.spell['concentration']:
            area.is_active = False
            area.save(update_fields=['is_active'])


def on_damage(creature):
    """Damage ends some spells, and gives another save against others. Call it before the damage can knock it out."""
    for effect in list(effects_on(creature)):
        if effect.get('on_damage') == 'ends':
            _take_off(creature, effect)
        elif effect.get('on_damage') == 'save':
            saved, text = roll_save(creature, effect['ability'], effect['dc'])
            if saved:
                _take_off(creature, effect)
            _log(creature.combat_session, creature,
                 f"{creature.get_name()} {text} as it takes damage: {effect['name']} {'ends' if saved else 'goes on'}.")


def _save_against(session, creature, effect):
    saved, text = roll_save(creature, effect['ability'], effect['dc'])
    line = f"{creature.get_name()} {text} against {effect['name']}"
    if effect.get('counts'):
        key = 'successes' if saved else 'failures'
        effect[key] = effect.get(key, 0) + 1
        line += f" ({effect.get('successes', 0)} successes, {effect.get('failures', 0)} failures)"
        if effect.get('failures', 0) >= 3:
            effect.pop('save')
            becomes = effect['counts']
            if becomes not in effect['conditions']:
                found = Condition.objects.filter(name__iexact=becomes).first() or Condition.objects.create(name=becomes)
                if creature.apply_condition(found):
                    for name in effect['conditions']:
                        creature.conditions.remove(*creature.conditions.filter(name__iexact=name))
                    effect['conditions'] = [becomes]
            line += f' and stays {becomes}'
        saved = effect.get('successes', 0) >= 3
        _save(creature)
    if saved:
        _take_off(creature, effect)
        line += ': the spell ends on it'
    elif effect.get('on_fail'):
        dice, damage_type = effect['on_fail']
        line += f' and {_hurt(creature, calculate_damage(dice)[0], damage_type)}'
    _log(session, creature, f'{line}.')


def _sees_caster(session, creature, effect):
    from combat.battlefield import check_line_of_sight
    caster = session.participants.filter(pk=effect['caster']).first()
    return bool(caster) and check_line_of_sight(
        session.pk, creature.position_x, creature.position_y, caster.position_x, caster.position_y)


def dispel(target, slot_level, ability_modifier):
    """Dispel Magic on a creature: end the spells on it. Returns their names and the lines for the log."""
    from combat.utils import roll_d20
    ended, lines = [], []
    for effect in list(effects_on(target)):
        level = _rule(effect['spell']).get('base_level') or 1
        total = None if slot_level >= level else roll_d20()[0] + ability_modifier
        if total is None or total >= 10 + level:
            _take_off(target, effect)
            ended.append(effect['name'])
        checked = '' if total is None else f' (check {total} vs DC {10 + level})'
        lines.append(f"{'Dispelled' if effect['name'] in ended else 'Failed to dispel'} {effect['name']}{checked}")
    return ended, lines


# ---------------------------------------------------------------------------
# Areas
# ---------------------------------------------------------------------------

def _areas(session):
    return session.environmental_effects.filter(is_active=True, spell__name__in=list(AREAS))


def _spell_places(session):
    """All that spells put on the battlefield, including those that do nothing by themselves, such as fog."""
    return session.environmental_effects.filter(is_active=True, caster__isnull=False, spell__isnull=False)


def halves_speed(creature):
    """Slow, and an enemy's Spirit Guardians."""
    if affected_by(creature, 'slow'):
        return True
    session = creature.combat_session
    # A creature's speed is asked for often, so look for the spirits once per turn
    now = (session.current_round, session.current_turn_index)
    if getattr(session, '_spirits_at', None) != now:
        session._spirits = list(_areas(session).filter(spell__name='spirit guardians').select_related('caster'))
        session._spirits_at = now
    return any(_can_affect(area, creature) and _is_in(area, creature) for area in session._spirits)


def _center(area):
    if area.effect_type == 'terrain':
        return area.cover_area_x, area.cover_area_y
    return area.hazard_area_x, area.hazard_area_y


def _place(area, x, y):
    if area.effect_type == 'terrain':
        area.cover_area_x, area.cover_area_y = x, y
    else:
        area.hazard_area_x, area.hazard_area_y = x, y


def start_area(session, caster, spell_name, spell_level, dc, x, y, targets=()):
    """
    Put the spell on the battlefield, or move it there if the caster repeats it. `targets` already
    saved against it this turn. Returns the area, or None if the spell doesn't stay anywhere.
    """
    from combat.models import EnvironmentalEffect

    name, rule = _clean(spell_name), _rule(spell_name)
    settings = AREAS.get(name)
    if not settings:
        return None
    if settings.get('follows'):
        x, y = caster.position_x, caster.position_y
    concentration = bool(rule.get('requires_concentration'))
    area = _areas(session).filter(caster=caster, spell__name=name).first() if concentration else None
    if area is None:
        kind, detail = settings['row']
        area = EnvironmentalEffect(combat_session=session, effect_type=kind, caster=caster)
        if kind == 'terrain':
            area.terrain_type, area.cover_area_radius = detail, settings['radius']
        else:
            area.hazard_type, area.hazard_area_radius = detail, settings['radius']
    area.spell = {
        'name': name, 'title': rule['name'], 'level': spell_level or rule['base_level'], 'dc': dc,
        'concentration': concentration,
        'until': session.current_round + ROUNDS_IN_A_MINUTE if _lasts_a_minute(name) else None,
    }
    _place(area, x, y)
    area.description = f"{rule['name']}, cast by {caster.get_name()}"
    area.save()
    for target in targets:
        _had_its_turn(session, area, target)
    return area


def _covers(area, x, y):
    center_x, center_y = _center(area)
    settings = AREAS[area.spell['name']]
    dx, dy = abs(x - center_x), abs(y - center_y)
    if settings.get('square'):
        return max(dx, dy) <= settings['radius']
    return math.hypot(dx, dy) <= settings['radius'] + 1  # as the website draws it


def _is_in(area, creature, at=None):
    """Whether any part of the creature is in the area, now or if it stood `at` a place."""
    dx, dy = (at[0] - creature.position_x, at[1] - creature.position_y) if at else (0, 0)
    return any(_covers(area, x + dx, y + dy) for x, y in creature.get_occupied_cells())


def _can_affect(area, creature):
    if creature.pk == area.caster_id or creature.is_spell_object() or creature.current_hp <= 0:
        return False
    if AREAS[area.spell['name']].get('follows'):
        return creature.participant_type != area.caster.participant_type
    return True


def _had_its_turn(session, area, creature):
    """Mark that the area affected the creature this turn. Returns whether it already had."""
    turn = [session.current_round, session.current_turn_index]
    turns = _uses(creature).setdefault('area_turns', {})
    before = turns.get(str(area.pk)) == turn
    if not before:
        turns[str(area.pk)] = turn
        _save(creature)
    return before


def _strike(session, area, creature, by_entering=False):
    """What the area does to a creature that enters it, or that starts or ends its turn there."""
    if not _can_affect(area, creature) or _had_its_turn(session, area, creature):
        return
    spell = area.spell
    settings, rule = AREAS[spell['name']], _rule(spell['name'])
    ability = settings.get('save') or rule.get('save_type')
    line = f"{creature.get_name()} {'enters' if by_entering else 'is in'} {spell['title']}"
    if settings.get('no_save'):
        saved = False
    else:
        saved, text = roll_save(creature, ability, spell['dc'])
        line += f', {text}'
    damage = settings.get('damage') or (
        (rule['damage'], rule.get('upcast_dice') or 0, rule['damage_type']) if rule.get('damage') else None)
    if damage:
        dice, more, damage_type = damage
        share = 1 if settings.get('no_save') else damage_share(
            creature, ability, saved, bool(settings.get('damage')) or rule.get('half_on_save'))
        amount = calculate_damage(_dice(dice, more, spell['level'] - rule['base_level']))[0]
        line += f' and {_hurt(creature, int(amount * share), damage_type)}'
    if not saved and creature.current_hp > 0:
        line += _condition_of_area(session, area, creature, rule)
    _log(session, creature, f'{line}.', damage=creature.last_damage_dealt if damage else None)


def _condition_of_area(session, area, creature, rule):
    from combat.condition_effects import auto_apply_condition_from_spell
    name = area.spell['name']
    if not rule.get('condition'):
        return ''
    condition = auto_apply_condition_from_spell(creature, name)
    if name == 'sleet storm' and creature.is_concentrating:
        lose_concentration(creature)
    if not condition:
        return f" (immune to {rule['condition']})"
    if name == 'stinking cloud':
        _uses(creature)['retching'] = True
        creature.action_used = creature.bonus_action_used = True
        creature.attacks_remaining = 0
        creature.save(update_fields=['feature_uses', 'action_used', 'bonus_action_used', 'attacks_remaining'])
        return ' and is poisoned: it can\'t take an action this turn'
    if condition.name.lower() != 'prone':
        caster = area.caster
        add_effect(session, caster, creature, name, area.spell['level'], area.spell['dc'], condition)
    return f' and is {condition.name.lower()}'


def lose_concentration(creature):
    from combat.spell_rules import remove_caster_concentration_buffs
    creature.is_concentrating = False
    creature.concentration_spell = ''
    creature.save(update_fields=['is_concentrating', 'concentration_spell'])
    remove_caster_concentration_buffs(creature)


def straight_path(x, y, to_x, to_y):
    """The tiles from one place to another, for movement that didn't record its path."""
    steps = max(abs(to_x - x), abs(to_y - y)) // 5
    return [(x + round((to_x - x) * i / steps / 5) * 5, y + round((to_y - y) * i / steps / 5) * 5)
            for i in range(steps + 1)] if steps else [(x, y)]


def after_move(session, mover, path):
    """
    A creature walked along `path`, from where it stood to where it is now: apply the areas it went
    into, and those that surround it and moved with it. It can be stopped or knocked out on the way.
    """
    if len(path) < 2:
        return
    start = path[0]
    clear_ended(session)
    for area in _areas(session).select_related('caster'):
        settings = AREAS[area.spell['name']]
        if settings.get('follows') and area.caster_id == mover.pk:
            _carry_along(session, area, path)
            continue
        if not _can_affect(area, mover):
            continue
        inside = [_is_in(area, mover, at=place) for place in path]
        if area.spell['name'] == 'spike growth':
            steps = sum(inside[1:])
            if steps:
                text = _hurt(mover, calculate_damage(f'{2 * steps}d4')[0], 'piercing')
                _log(session, mover, f'{mover.get_name()} walks {5 * steps} ft through Spike Growth and {text}.',
                     damage=mover.last_damage_dealt)
        elif settings.get('enter') and not inside[0] and any(inside):
            _strike(session, area, mover, by_entering=True)
            if mover.current_hp <= 0 or mover.has_condition('restrained'):
                _stop_at(session, mover, path[inside.index(True)], start)
    mover.combat_session = session


def _stop_at(session, mover, place, start):
    """The creature got no further than `place`, if there's room for it."""
    taken = session.participants.filter(
        position_x=place[0], position_y=place[1], is_active=True, current_hp__gt=0).exclude(pk=mover.pk).exists()
    if taken or place == start:
        return
    mover.position_x, mover.position_y = place
    mover.save(update_fields=['position_x', 'position_y'])


def _carry_along(session, area, path):
    """The area moved with its caster: it affects those it reached on the way."""
    others = [p for p in session.participants.filter(is_active=True, current_hp__gt=0) if _can_affect(area, p)]
    before = {p.pk for p in others if _is_in(area, p)}
    reached = set()
    for x, y in path[1:]:
        _place(area, x, y)
        reached |= {p.pk for p in others if _is_in(area, p)}
    area.save()
    for creature in others:
        if creature.pk in reached - before:
            _strike(session, area, creature, by_entering=True)


def _drift(session, area, caster):
    """A cloud moves away from its caster, and affects those it moves over."""
    x, y = _center(area)
    dx, dy = x - caster.position_x, y - caster.position_y
    distance = math.hypot(dx, dy)
    feet = AREAS[area.spell['name']]['drifts']
    others = [p for p in session.participants.filter(is_active=True, current_hp__gt=0) if _can_affect(area, p)]
    before = {p.pk for p in others if _is_in(area, p)}
    _place(area, *(
        round((place + feet * (part / distance if distance else sideways)) / 5) * 5
        for place, part, sideways in ((x, dx, 1), (y, dy, 0))))
    area.save()
    _log(session, caster, f"{area.spell['title']} drifts {feet} ft away from {caster.get_name()}.")
    for creature in others:
        if creature.pk not in before and _is_in(area, creature):
            _strike(session, area, creature, by_entering=True)


# ---------------------------------------------------------------------------
# Turns
# ---------------------------------------------------------------------------

def _has_map(session):
    """Fights without a battlefield have everyone at the same spot, so areas would reach them all."""
    return session.participants.exclude(position_x=0, position_y=0).exists()


def _in_areas(session, creature, when):
    if not _has_map(session):
        return
    for area in _areas(session).select_related('caster'):
        if AREAS[area.spell['name']].get('when') == when and _is_in(area, creature):
            _strike(session, area, creature)


def start_turn(session, creature):
    """Called when the creature's turn starts, after its actions are reset."""
    clear_ended(session)
    creature.refresh_from_db()
    for other in session.participants.exclude(pk=creature.pk):
        for effect in list(effects_on(other)):
            if effect.get('caster_turn') and effect['caster'] == creature.pk:
                _take_off(other, effect)
    if _has_map(session):
        for area in _areas(session).filter(caster=creature).select_related('caster'):
            if AREAS[area.spell['name']].get('drifts'):
                _drift(session, area, creature)
    if creature.current_hp <= 0:
        return
    for effect in list(effects_on(creature)):
        if effect.get('heal') and creature.current_hp < creature.max_hp:
            creature.heal(effect['heal'])
            _log(session, creature, f"{creature.get_name()} regains {effect['heal']} HP from {effect['name']}.")
        if effect.get('burn'):
            dice, damage_type = effect['burn']
            text = _hurt(creature, calculate_damage(dice)[0], damage_type)
            _log(session, creature, f"{creature.get_name()} {text} from {effect['name']}.",
                 damage=creature.last_damage_dealt)
            # Searing Smite is the one that allows its save right after the damage
            if effect['spell'] == 'searing smite' and creature.current_hp > 0:
                _save_against(session, creature, effect)
        if creature.current_hp <= 0:
            return
    _in_areas(session, creature, 'start')


def end_turn(session, creature):
    """Called when the creature's turn ends."""
    clear_ended(session)
    creature.refresh_from_db()
    if _uses(creature).pop('retching', False):
        _save(creature)
        if not any('poisoned' in e['conditions'] for e in effects_on(creature)):
            creature.conditions.remove(*creature.conditions.filter(name__iexact='poisoned'))
    if creature.current_hp <= 0:
        return
    for effect in list(effects_on(creature)):
        if effect.get('later'):
            _take_off(creature, effect)
            dice, damage_type = effect['later']
            text = _hurt(creature, calculate_damage(dice)[0], damage_type)
            _log(session, creature, f"{creature.get_name()} {text} from {effect['name']}.",
                 damage=creature.last_damage_dealt)
        elif effect.get('save') and effect['spell'] != 'searing smite':
            if not (effect.get('no_sight') and _sees_caster(session, creature, effect)):
                _save_against(session, creature, effect)
        if creature.current_hp <= 0:
            return
    _in_areas(session, creature, 'end')
    _flaming_spheres(session, creature)


def _flaming_spheres(session, creature):
    """A creature that ends its turn within 5 feet of a Flaming Sphere burns."""
    for sphere in session.participants.filter(is_active=True, current_hp__gt=0).exclude(pk=creature.pk):
        uses = sphere.feature_uses or {}
        if _clean(uses.get('spell_name')) != 'flaming sphere' or sphere.get_distance_to(creature) > 5:
            continue
        caster = session.participants.filter(pk=uses.get('summoned_by') or uses.get('caster_id')).first()
        if not caster or caster.pk == creature.pk or creature.is_spell_object():
            continue
        saved, text = roll_save(creature, 'DEX', caster.get_spell_save_dc() or 13)
        amount = calculate_damage(uses.get('damage_formula') or '2d6')[0]
        hurt = _hurt(creature, int(amount * damage_share(creature, 'DEX', saved, True)), 'fire')
        _log(session, creature, f'{creature.get_name()} is next to a Flaming Sphere, {text} and {hurt}.',
             damage=creature.last_damage_dealt)


# ---------------------------------------------------------------------------
# Using a spell again
# ---------------------------------------------------------------------------

def remember_cast(session, caster, spell_name, spell_level):
    """Call it when the caster starts concentrating on a spell."""
    _uses(caster)['concentration_cast'] = {
        'spell': _clean(spell_name), 'level': spell_level, 'round': session.current_round}
    _save(caster)


def repeatable_spell(caster):
    """The spell that the caster can use again without a slot, as {'spell', 'level', 'round'}, or None."""
    cast = _uses(caster).get('concentration_cast')
    if cast and cast['spell'] in REPEATABLE and _still_concentrating(caster, cast['spell']):
        return cast
    return None


def is_repeat(session, caster, spell_name, spell_level):
    """Whether this cast repeats the spell that the caster concentrates on. A higher slot casts it anew."""
    cast = repeatable_spell(caster)
    return bool(cast and cast['spell'] == _clean(spell_name) and session.current_round > cast['round']
                and (spell_level or 0) <= (cast['level'] or 0))
