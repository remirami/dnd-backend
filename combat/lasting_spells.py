"""
Spell effects that go on after the spell is cast (SRD 5.2.1).

An effect on a creature is a dict in its `feature_uses['spell_effects']`. A spell that stays in a place
is an EnvironmentalEffect with a `caster` and a `spell`. Both end with the caster's concentration,
if the spell needs it.

Where the rules let a creature free itself with an action (such as from a Web), it gets a save at the
end of its turn instead, as it does against monsters' webs.
"""
import math
import random

from bestiary.models import Condition
from combat import spell_walls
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
#   caster_end  ends when the caster's next turn ends
#   torments   (dice, more dice per slot level, type) at the start of each of the caster's turns
#   heal       hit points at the start of each of its turns
#   away       it is where nothing reaches it, and it reaches nothing; the value is for the log
#   idle       it is there, but doesn't fight; the value is for the log
#   held       its speed is 0
#   falls      (dice) it falls when the spell ends
#   foes       it only does this to the caster's foes
EFFECTS = {
    'acid arrow': {'later': ('2d4', 1, 'acid')},
    'animal friendship': {'on_damage': 'ends'},
    'bane': {},
    'banishment': {'away': 'is banished to another plane'},
    'befuddlement': {},
    'bestow curse': {},
    'black tentacles': {'save': 'end'},
    'blindness/deafness': {'save': 'end'},
    'calm emotions': {'on_damage': 'ends', 'idle': 'is calm and does not fight', 'foes': True},
    'charm monster': {'on_damage': 'ends'},
    'charm person': {'on_damage': 'ends'},
    'compulsion': {'save': 'end'},
    'confusion': {'save': 'end'},
    'conjure fey': {'caster_turn': True},
    'contagion': {'save': 'end', 'also': ('poisoned',), 'counts': 'poisoned'},
    'dominate beast': {'on_damage': 'save'},
    'dominate monster': {'on_damage': 'save'},
    'dominate person': {'on_damage': 'save'},
    'ensnaring strike': {'save': 'end', 'burn': ('1d6', 1, 'piercing')},
    'entangle': {'save': 'end'},
    'faerie fire': {},
    'fear': {'save': 'end', 'no_sight': True},
    'flesh to stone': {'save': 'end', 'counts': 'petrified'},
    'forcecage': {'held': True},
    'heat metal': {'caster_turn': True},
    'hideous laughter': {'save': 'end', 'also': ('incapacitated',), 'on_damage': 'save'},
    'hold monster': {'save': 'end'},
    'hold person': {'save': 'end'},
    'hypnotic pattern': {'also': ('incapacitated',), 'on_damage': 'ends'},
    'irresistible dance': {'save': 'end'},
    'levitate': {'held': True, 'foes': True},
    'mass suggestion': {'on_damage': 'ends'},
    'maze': {'away': 'is lost in a maze'},
    'phantasmal force': {'save': 'end', 'torments': ('2d8', 0, 'psychic')},
    'phantasmal killer': {'save': 'end', 'on_fail': ('4d10', 1, 'psychic')},
    'polymorph': {'on_damage': 'ends', 'idle': 'is a harmless animal', 'foes': True},
    'ray of enfeeblement': {'save': 'end'},
    'regenerate': {'heal': 1},
    'resilient sphere': {'away': 'is enclosed in a sphere'},
    'reverse gravity': {'held': True, 'falls': '10d6'},
    'searing smite': {'save': 'end', 'ability': 'CON', 'burn': ('1d6', 1, 'fire')},
    'shining smite': {},
    'sleep': {'also': ('unconscious',)},
    'slow': {'save': 'end'},
    'suggestion': {'on_damage': 'ends'},
    'sunbeam': {'caster_turn': True},
    'telekinesis': {'caster_end': True},
    'true polymorph': {'on_damage': 'ends', 'idle': 'is a harmless animal', 'foes': True},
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
#   foes    it only affects the caster's foes
#   follows the same, and it surrounds the caster
#   drifts  how far it moves away at the start of the caster's turns
#   moves   how far the caster can move it by using the spell again
#   on_cast it affects those in it as soon as it appears, by itself
#   heals   (dice, more dice per slot level) for the caster's side, instead of harm
#   wall    its length: it stands straight, and `radius` is half of it
#   beyond  how far from its far side a wall still harms those who end their turn there
#   difficult  it is difficult terrain; all areas of the 'terrain' type are
#   flat    a fixed amount of damage, and the total after which the spell is over
AREAS = {
    'black tentacles': {'row': ('terrain', 'thick_vegetation'), 'radius': 10, 'square': True, 'when': 'end', 'enter': True},
    'antilife shell': {'row': ('hazard', 'shell'), 'radius': 10, 'follows': True},
    'aura of life': {'row': ('hazard', 'celestial'), 'radius': 30, 'follows': True},
    'blade barrier': {
        'row': ('hazard', 'blades'), 'radius': 50, 'wall': 100, 'when': 'end', 'enter': True, 'difficult': True},
    'cloudkill': {'row': ('hazard', 'cloudkill'), 'radius': 20, 'when': 'end', 'enter': True, 'drifts': 10},
    'conjure animals': {
        'row': ('hazard', 'spirits'), 'radius': 10, 'when': 'end', 'enter': True, 'foes': True, 'moves': 30},
    'conjure celestial': {
        'row': ('hazard', 'celestial'), 'radius': 10, 'when': 'end', 'enter': True, 'moves': 30, 'on_cast': True,
        'heals': ('4d12', 1)},
    # A spirit of 10 by 10 feet, and the 5 feet around it
    'conjure elemental': {'row': ('hazard', 'spirits'), 'radius': 10, 'square': True, 'when': 'start', 'foes': True},
    'conjure minor elementals': {'row': ('hazard', 'spirits'), 'radius': 15, 'follows': True},
    'conjure woodland beings': {
        'row': ('hazard', 'spirits'), 'radius': 10, 'when': 'end', 'enter': True, 'follows': True,
        'save': 'WIS', 'damage': ('5d8', 1, 'force')},
    # A bead that explodes when the spell ends
    'delayed blast fireball': {'row': ('hazard', 'bead'), 'radius': 20},
    'earthquake': {'row': ('terrain', 'rubble'), 'radius': 100},
    'entangle': {'row': ('terrain', 'thick_vegetation'), 'radius': 10, 'square': True},
    'faithful hound': {'row': ('hazard', 'spirits'), 'radius': 5, 'square': True, 'foes': True},
    'globe of invulnerability': {'row': ('hazard', 'globe'), 'radius': 10},
    'grease': {'row': ('terrain', 'mud'), 'radius': 5, 'square': True, 'when': 'end', 'enter': True},
    'gust of wind': {
        'row': ('hazard', 'wind'), 'radius': 60, 'line': 5, 'when': 'end', 'follows': True, 'pushes': 15},
    'guardian of faith': {
        'row': ('hazard', 'spirits'), 'radius': 10, 'when': 'start', 'enter': True, 'foes': True, 'flat': (20, 60)},
    'holy aura': {'row': ('hazard', 'celestial'), 'radius': 30, 'follows': True},
    'incendiary cloud': {'row': ('hazard', 'fire_cloud'), 'radius': 20, 'when': 'end', 'enter': True, 'drifts': 10},
    'insect plague': {'row': ('hazard', 'insects'), 'radius': 20, 'when': 'end', 'enter': True, 'difficult': True},
    'moonbeam': {'row': ('hazard', 'moonbeam'), 'radius': 5, 'when': 'end', 'enter': True},
    'prismatic wall': {'row': ('hazard', 'prismatic'), 'radius': 45, 'wall': 90, 'enter': True, 'foes': True},
    'silence': {'row': ('hazard', 'silence'), 'radius': 20},
    'sleet storm': {'row': ('terrain', 'ice'), 'radius': 20, 'when': 'start', 'enter': True},
    'spike growth': {'row': ('hazard', 'spike_growth'), 'radius': 20, 'difficult': True},
    'spirit guardians': {'row': ('hazard', 'spirits'), 'radius': 15, 'when': 'end', 'enter': True, 'follows': True},
    'stinking cloud': {'row': ('hazard', 'poison_gas'), 'radius': 20, 'when': 'start'},
    'storm of vengeance': {'row': ('hazard', 'storm'), 'radius': 300},
    # Whoever goes through it meets the frigid air of a broken wall
    'wall of force': {'row': ('hazard', 'force_wall'), 'radius': 50, 'wall': 100},
    'wall of ice': {
        'row': ('hazard', 'ice_wall'), 'radius': 50, 'wall': 100, 'enter': True, 'save': 'CON',
        'damage': ('5d6', 1, 'cold')},
    'wall of thorns': {
        'row': ('terrain', 'thick_vegetation'), 'radius': 30, 'wall': 60, 'when': 'end', 'enter': True,
        'damage': ('7d8', 1, 'slashing')},
    'wall of fire': {
        'row': ('hazard', 'wall_of_fire'), 'radius': 30, 'wall': 60, 'beyond': 10, 'when': 'end', 'enter': True,
        'no_save': True},
    'web': {'row': ('terrain', 'thick_vegetation'), 'radius': 10, 'square': True, 'when': 'start', 'enter': True},
    'wind wall': {'row': ('hazard', 'wind'), 'radius': 25, 'wall': 50},
}
# Casting these does nothing yet to the creatures in the area: that comes on their turn, or from the area itself
NOTHING_WHEN_CAST = {
    'conjure animals', 'conjure celestial', 'conjure elemental', 'delayed blast fireball', 'guardian of faith', 'sleet storm',
    'stinking cloud', 'web', 'antilife shell', 'aura of life', 'prismatic wall', 'wall of force'}

# Spells whose effect can be repeated on later turns without another slot, and what that takes
REPEATABLE = {
    'arcane hand': 'bonus', 'arcane sword': 'bonus', 'call lightning': 'action', 'conjure animals': 'free', 'conjure celestial': 'free',
    'conjure fey': 'bonus', "dragon's breath": 'action', 'eyebite': 'action', 'flame blade': 'action',
    'gust of wind': 'bonus', 'heat metal': 'bonus',
    'moonbeam': 'action', 'sunbeam': 'action', 'telekinesis': 'action', 'vampiric touch': 'action',
}
# Casting these is a Bonus Action that gives a new kind of action, which can be used in the same turn
GIVE_AN_ACTION = {"dragon's breath", 'flame blade'}
# The other ways to use a spell, instead of what its data says it does
_OTHER_CHOICES = {
    ('arcane hand', 'push'): {'save_type': 'STR'},
    ('arcane hand', 'grasp'): {'save_type': 'DEX'},
}
# Creatures that wear or hold nothing made of metal
_WITHOUT_METAL = {'beast', 'dragon', 'elemental', 'ooze', 'plant'}
ELEMENTS = ('acid', 'cold', 'fire', 'lightning')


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


def needs_concentration(spell_name, spell_level):
    if _clean(spell_name) == 'bestow curse' and (spell_level or 0) >= 5:
        return False
    return bool(_rule(spell_name).get('requires_concentration'))


def add_effect(session, caster, target, spell_name, spell_level, dc, condition=None, choice=None):
    """
    Remember what the spell keeps doing to a creature that it just affected. Call it once the attack
    has hit or the save has failed. `condition` is the condition that the spell gave.
    Returns the effect, or None if nothing about it lasts.
    """
    name, rule = _clean(spell_name), _rule(spell_name)
    settings = EFFECTS.get(name)
    concentration = needs_concentration(name, spell_level)
    if settings is None and not (condition and concentration):
        return None
    if target.current_hp <= 0:
        return None
    settings = settings or {}
    if settings.get('foes') and target.participant_type == caster.participant_type:
        return None
    if name == 'calm emotions' and not (target.character or target.get_creature_type() == 'humanoid'):
        return None
    if not condition and getattr(target, 'last_condition_immune', None) and not (
            settings.get('on_fail') or settings.get('away')):
        return None
    levels = (spell_level or 0) - (rule.get('base_level') or 0)
    effect = {
        'spell': name, 'name': rule.get('name') or spell_name, 'caster': caster.pk, 'dc': dc,
        'concentration': concentration and not settings.get('later'),
        'conditions': [condition.name.lower()] if condition else [], 'round': session.current_round,
        'until': session.current_round + ROUNDS_IN_A_MINUTE if _lasts_a_minute(name) else None,
    }
    if name == 'bestow curse':
        choices = [c['value'] for c in rule['choices']]
        effect['choice'] = choice if choice in choices else choices[0]
        if levels > 0:
            effect['until'] = None  # longer than any fight
        if effect['choice'] == 'turns':
            effect['ability'] = 'WIS'
    if name == 'telekinesis':  # it holds one creature at a time
        for other in session.participants.exclude(pk=target.pk):
            for held in [e for e in effects_on(other) if e['spell'] == name and e['caster'] == caster.pk]:
                _take_off(other, held)
    for extra in settings.get('also', ()):
        if extra not in effect['conditions'] and name != 'sleep':
            found = Condition.objects.filter(name__iexact=extra).first() or Condition.objects.create(name=extra)
            if not target.apply_condition(found):
                continue
        if extra not in effect['conditions']:
            effect['conditions'].append(extra)
    if settings.get('save') or settings.get('on_damage') == 'save':
        effect['ability'] = settings.get('ability') or rule.get('save_type')
    for key in ('save', 'on_damage', 'counts', 'no_sight', 'caster_turn', 'caster_end', 'heal', 'away', 'idle', 'held', 'falls'):
        if key in settings:
            effect[key] = settings[key]
    for key in ('burn', 'later', 'on_fail', 'torments'):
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
    if effect.get('falls') and creature.current_hp > 0:
        text = _hurt(creature, calculate_damage(effect['falls'])[0], 'bludgeoning')
        found = Condition.objects.filter(name__iexact='prone').first()
        if found and creature.current_hp > 0:
            creature.apply_condition(found)
        _log(creature.combat_session, creature, f"{creature.get_name()} falls as {effect['name']} ends and {text}.",
             damage=creature.last_damage_dealt)


def _in_force(creature, effect, casters, session):
    """Whether an effect is still there: not dispelled, not over, and the caster still concentrates."""
    if effect.get('gaseous') and creature.current_hp <= 0:
        return False
    if effect['until'] and session.current_round > effect['until']:
        return False
    if effect['concentration'] and not _still_concentrating(casters.get(effect['caster']), effect['spell']):
        return False
    if effect['conditions'] and not (effect.get('on_fail') or effect.get('away')):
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
            _end_area(session, area)


def _end_area(session, area):
    area.is_active = False
    area.save(update_fields=['is_active'])
    if area.spell['name'] != 'delayed blast fireball':
        return
    spell, rule = area.spell, _rule('delayed blast fireball')
    levels = spell['level'] - rule['base_level'] + spell.get('more', 0)
    amount = calculate_damage(_dice(rule['damage'], 1, levels))[0]
    _log(session, area.caster, f"The bead of {area.caster.get_name()}'s {spell['title']} explodes.")
    for creature in session.participants.filter(is_active=True):
        if not _can_affect(area, creature) or (_has_map(session) and not _is_in(area, creature)):
            continue
        saved, text = roll_save(creature, 'DEX', spell['dc'], magic=True)
        hurt = _hurt(creature, int(amount * damage_share(creature, 'DEX', saved, True)), 'fire')
        _log(session, area.caster, f'{creature.get_name()} {text} and {hurt}.', target=creature,
             damage=creature.last_damage_dealt)


def end_for_caster(caster):
    """The caster stopped concentrating: end what depended on it."""
    for creature in caster.combat_session.participants.all():
        for effect in list(effects_on(creature)):
            if effect['caster'] == caster.pk and effect['concentration']:
                _take_off(creature, effect)
    for area in _spell_places(caster.combat_session).filter(caster=caster):
        if area.spell['concentration']:
            _end_area(caster.combat_session, area)


def on_damage(creature):
    """Damage ends some spells, and gives another save against others. Call it before the damage can knock it out."""
    for effect in list(effects_on(creature)):
        if effect['spell'] == 'calm emotions':
            # Seeing its allies hurt ends it for the others too
            for other in creature.combat_session.participants.filter(
                    participant_type=creature.participant_type).exclude(pk=creature.pk):
                for calm in [e for e in effects_on(other) if e['spell'] == 'calm emotions']:
                    _take_off(other, calm)
        if effect.get('on_damage') == 'ends':
            _take_off(creature, effect)
        elif effect.get('on_damage') == 'save':
            saved, text = roll_save(creature, effect['ability'], effect['dc'], magic=True)
            if saved:
                _take_off(creature, effect)
            _log(creature.combat_session, creature,
                 f"{creature.get_name()} {text} as it takes damage: {effect['name']} {'ends' if saved else 'goes on'}.")


def is_hidden(creature):
    """Whether it's invisible in a way that ends when it attacks, deals damage or casts a spell."""
    return creature.has_buff('invisibility') or affected_by(creature, 'potion of invisibility')


def reveal(creature):
    """The creature attacked or cast a spell: end its invisibility, unless it's of a kind that stays."""
    if not is_hidden(creature):
        return
    session = creature.combat_session
    spell = creature.get_buff('invisibility') or {}
    creature.remove_buff('invisibility')
    for effect in [e for e in effects_on(creature) if e['spell'] in ('invisibility', 'potion of invisibility')]:
        _take_off(creature, effect)
    still = creature.has_buff('greater invisibility') or any('invisible' in e['conditions'] for e in effects_on(creature)) \
        or creature.condition_applications.filter(condition__name__iexact='invisible', removed_at__isnull=True).exists()
    if not still:
        creature.conditions.remove(*creature.conditions.filter(name__iexact='invisible'))
    _log(session, creature, f'{creature.get_name()} is no longer invisible.' if not still else
         f"{creature.get_name()}'s Invisibility ends.")
    # Nothing is left to concentrate on once it has ended for everyone
    caster = creature if spell.get('caster_id') == creature.pk else session.participants.filter(pk=spell.get('caster_id')).first()
    if caster and caster.is_concentrating and _clean(caster.concentration_spell) == 'invisibility' and not any(
            other.has_buff('invisibility') for other in session.participants.exclude(pk=creature.pk)):
        lose_concentration(caster)


def _save_against(session, creature, effect):
    saved, text = roll_save(
        creature, effect['ability'], effect['dc'], magic=True,
        helped='poisoned' in effect['conditions'] and creature.resists_being_poisoned())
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
    for effect in [e for e in effects_on(target) if not e.get('potion') and not e.get('mundane')]:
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


def is_held(creature):
    """Whether a spell keeps it from moving."""
    return any(effect.get('held') or effect.get('away') for effect in effects_on(creature))


def away(creature):
    """Why nothing reaches the creature, such as 'is lost in a maze'. None if it can be reached."""
    return next((effect['away'] for effect in effects_on(creature) if effect.get('away')), None)


def stays_out(creature):
    """Why the creature takes no part in the fight for now, or None."""
    return away(creature) or next((effect['idle'] for effect in effects_on(creature) if effect.get('idle')), None)


def charmers_of(creature):
    """The ids of those who charmed the creature with a spell. It can't harm them."""
    return {effect['caster'] for effect in effects_on(creature)
            if 'charmed' in [name.lower() for name in effect.get('conditions') or []]}


def halves_speed(creature):
    """Slow, and an enemy's Spirit Guardians or minor elementals."""
    if affected_by(creature, 'slow'):
        return True
    session = creature.combat_session
    # A creature's speed is asked for often, so look for the spirits once per turn
    now = (session.current_round, session.current_turn_index)
    if getattr(session, '_spirits_at', None) != now:
        session._spirits = list(_areas(session).filter(
            spell__name__in=['spirit guardians', 'conjure minor elementals']).select_related('caster'))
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


def start_area(session, caster, spell_name, spell_level, dc, x, y, targets=(), damage_type=None, choice=None):
    """
    Put the spell on the battlefield, or move it there if the caster repeats it. `targets` already
    saved against it this turn. Returns the area, or None if the spell doesn't stay anywhere.
    """
    from combat.models import EnvironmentalEffect

    name, rule = _clean(spell_name), _rule(spell_name)
    settings = AREAS.get(name)
    if not settings:
        return None
    aim = (x, y)
    if settings.get('follows'):
        x, y = caster.position_x, caster.position_y
    concentration = bool(rule.get('requires_concentration'))
    area = _areas(session).filter(caster=caster, spell__name=name).first() if concentration else None
    if area and settings.get('moves'):
        path = straight_path(*_center(area), x, y)[:settings['moves'] // 5 + 1]
        _carry_along(session, area, path)
        return area
    if area is None:
        kind, detail = settings['row']
        area = EnvironmentalEffect(combat_session=session, effect_type=kind, caster=caster)
        if kind == 'terrain':
            area.terrain_type, area.cover_area_radius = detail, settings['radius']
        else:
            area.hazard_type, area.hazard_area_radius = detail, settings['radius']
    area.spell = {
        'name': name, 'title': rule['name'], 'level': spell_level or rule['base_level'], 'dc': dc,
        'concentration': concentration, 'round': session.current_round, 'type': damage_type,
        'until': session.current_round + ROUNDS_IN_A_MINUTE if _lasts_a_minute(name) else None,
    }
    _place(area, x, y)
    area.description = f"{rule['name']}, cast by {caster.get_name()}"
    if settings.get('line'):
        area.spell['toward'] = _direction(caster, *aim)
    if settings.get('wall'):
        area.spell['toward'] = spell_walls.direction(caster, x, y, choice)
        area.spell['wall'] = settings['wall']
    area.save()
    for target in targets:
        _had_its_turn(session, area, target)
    if name == 'wall of force':
        spell_walls.make_room(session, area)
    if settings.get('on_cast') and _has_map(session):
        _strike_all(session, area)
    return area


def _covers(area, x, y, beyond=False):
    """Whether the area covers a tile. `beyond` adds the space next to a Wall of Fire that it heats."""
    center_x, center_y = _center(area)
    settings = AREAS[area.spell['name']]
    if settings.get('wall'):
        return spell_walls.in_wall(
            (center_x, center_y), area.spell.get('toward') or [1, 0], settings['wall'], x, y,
            settings.get('beyond', 0) if beyond else 0)
    if settings.get('line'):
        to_x, to_y = area.spell['toward']
        along = (x - center_x) * to_x + (y - center_y) * to_y
        beside = abs((y - center_y) * to_x - (x - center_x) * to_y)
        return 0 < along <= settings['radius'] and beside <= settings['line']
    dx, dy = abs(x - center_x), abs(y - center_y)
    if settings.get('square'):
        return max(dx, dy) <= settings['radius']
    return math.hypot(dx, dy) <= settings['radius'] + 1  # as the website draws it


def _is_in(area, creature, at=None, beyond=False):
    """Whether any part of the creature is in the area, now or if it stood `at` a place."""
    dx, dy = (at[0] - creature.position_x, at[1] - creature.position_y) if at else (0, 0)
    return any(_covers(area, x + dx, y + dy, beyond) for x, y in creature.get_occupied_cells())


def _can_affect(area, creature):
    settings = AREAS[area.spell['name']]
    if settings.get('heals') and creature.participant_type == area.caster.participant_type:
        return not creature.is_spell_object() and not creature.is_dead()
    if creature.pk == area.caster_id or creature.is_spell_object() or creature.current_hp <= 0:
        return False
    if settings.get('follows') or settings.get('foes'):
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
    if spell['name'] == 'prismatic wall':
        spell_walls.pass_layers(session, area, creature)
        return
    if settings.get('heals') and creature.participant_type == area.caster.participant_type:
        _heal_in(session, area, creature)
        return
    if spell['name'] == 'conjure elemental' and any(
            affected_by(p, 'conjure elemental') for p in session.participants.all()):
        return  # the spirit holds one creature at a time
    ability = settings.get('save') or rule.get('save_type')
    line = f"{creature.get_name()} {'enters' if by_entering else 'is in'} {spell['title']}"
    if settings.get('no_save'):
        saved = False
    else:
        saved, text = roll_save(creature, ability, spell['dc'], magic=True)
        line += f', {text}'
    damage = settings.get('damage') or (
        (rule['damage'], rule.get('upcast_dice') or 0, rule['damage_type']) if rule.get('damage') else None)
    if damage:
        dice, more, damage_type = damage
        damage_type = spell.get('type') or damage_type
        share = 1 if settings.get('no_save') else damage_share(
            creature, ability, saved, bool(settings.get('damage')) or rule.get('half_on_save'))
        amount = calculate_damage(_dice(dice, more, spell['level'] - rule['base_level']))[0]
        line += f' and {_hurt(creature, int(amount * share), damage_type)}'
    elif settings.get('flat'):
        amount, limit = settings['flat']
        share = damage_share(creature, ability, saved, True)
        line += f" and {_hurt(creature, int(amount * share), 'radiant')}"
        spell['dealt'] = spell.get('dealt', 0) + creature.last_damage_dealt
        if spell['dealt'] >= limit:
            area.is_active = False
            line += f". The {spell['title']} has dealt {limit} damage and vanishes"
        area.save(update_fields=['spell', 'is_active'])
    if not saved and settings.get('pushes'):
        line += push(session, creature, area.spell['toward'], settings['pushes'])
    if not saved and creature.current_hp > 0:
        line += _condition_of_area(session, area, creature, rule)
    _log(session, creature, f'{line}.', damage=creature.last_damage_dealt if damage else None)


def _heal_in(session, area, creature):
    from combat.spell_rules import can_heal_target
    from combat.srd_casting import spellcasting_modifier
    if creature.current_hp >= creature.max_hp or not can_heal_target(creature, area.spell['name']):
        return
    dice, more = AREAS[area.spell['name']]['heals']
    levels = area.spell['level'] - _rule(area.spell['name'])['base_level']
    before = creature.current_hp
    creature.heal(max(1, calculate_damage(_dice(dice, more, levels))[0] + spellcasting_modifier(area.caster)))
    _log(session, creature,
         f"{creature.get_name()} regains {creature.current_hp - before} HP in {area.spell['title']}.")


def _strike_all(session, area):
    """The area affects everyone in it at once."""
    for creature in session.participants.filter(is_active=True):
        if _can_affect(area, creature) and _is_in(area, creature):
            _strike(session, area, creature)


def _condition_of_area(session, area, creature, rule):
    from combat.condition_effects import auto_apply_condition_from_spell
    name = area.spell['name']
    if not rule.get('condition'):
        return ''
    condition = auto_apply_condition_from_spell(creature, name)
    if name in ('earthquake', 'sleet storm') and creature.is_concentrating:
        lose_concentration(creature)
    if not condition:
        return f" (immune to {rule['condition']})"
    if name == 'stinking cloud':
        _uses(creature)['retching'] = True
        _lose_actions(creature, 'retches in the Stinking Cloud and cannot take actions')
        return ' and is poisoned: it can\'t take an action this turn'
    if condition.name.lower() != 'prone':
        caster = area.caster
        effect = add_effect(session, caster, creature, name, area.spell['level'], area.spell['dc'], condition)
        if name == 'conjure elemental' and effect:
            # It saves at the start of its turns, and is hurt again when it fails
            levels = area.spell['level'] - rule['base_level']
            effect.update(save='start', ability='DEX', on_fail=[
                _dice('4d8', 0, levels), area.spell.get('type') or rule['damage_type']])
            _save(creature)
    return f' and is {condition.name.lower()}'


def _direction(caster, x, y):
    dx, dy = x - caster.position_x, y - caster.position_y
    distance = math.hypot(dx, dy)
    return [round(dx / distance, 4), round(dy / distance, 4)] if distance else [1, 0]


def push(session, creature, toward, feet, force=False):
    """Move the creature in a straight line until something stops it. Returns the words for the log."""
    from combat.battlefield import is_tile_solid
    if not _has_map(session):
        return ''
    taken = {tuple(cell) for p in session.participants.filter(is_active=True, current_hp__gt=0).exclude(pk=creature.pk)
             if not p.is_spell_object() for cell in p.get_occupied_cells()}
    cells = [(x - creature.position_x, y - creature.position_y) for x, y in creature.get_occupied_cells()]
    path = [(creature.position_x, creature.position_y)]
    walls = set() if force else spell_walls.blocked_cells(session, creature, willing=False)
    for step in range(1, feet // 5 + 1):
        x, y = (start + round(part * step) * 5 for start, part in zip(path[0], toward))
        if any(not (0 <= x + cx <= 45 and 0 <= y + cy <= 35) or (x + cx, y + cy) in taken
               or ((x + cx) // 5, (y + cy) // 5) in walls
               or is_tile_solid(session.pk, (x + cx) // 5, (y + cy) // 5) for cx, cy in cells):
            break
        path.append((x, y))
    if path[-1] == path[0]:
        return ' but has nowhere to be pushed'
    moved = max(abs(path[-1][0] - path[0][0]), abs(path[-1][1] - path[0][1]))
    creature.position_x, creature.position_y = path[-1]
    creature.save(update_fields=['position_x', 'position_y'])
    if not force:
        after_move(session, creature, path)
    return f' and is pushed {moved} ft away'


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
        elif settings.get('enter') and not inside[0] and any(inside) and area.is_active:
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
    others = [p for p in session.participants.filter(is_active=True) if _can_affect(area, p)]
    before = {p.pk for p in others if _is_in(area, p)}
    if area.spell['name'] == 'antilife shell':
        before = {p.pk for p in session.participants.filter(is_active=True) if _is_in(area, p)}
        _place(area, *path[-1])
        area.save()
        spell_walls.shell_moved(session, area, before)
        return
    reached = set()
    for x, y in path[1:]:
        _place(area, x, y)
        reached |= {p.pk for p in others if _is_in(area, p)}
    area.save()
    if not AREAS[area.spell['name']].get('enter'):
        return  # it does nothing by itself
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
        if AREAS[area.spell['name']].get('when') == when and _is_in(area, creature, beyond=True):
            _strike(session, area, creature)


def start_turn(session, creature):
    """Called when the creature's turn starts, after its actions are reset."""
    clear_ended(session)
    creature.refresh_from_db()
    for other in session.participants.exclude(pk=creature.pk):
        for effect in list(effects_on(other)):
            if effect['caster'] != creature.pk:
                continue
            if effect.get('violet'):
                spell_walls.violet(session, other, effect)
            elif effect.get('caster_turn'):
                _take_off(other, effect)
            elif effect.get('torments') and other.current_hp > 0:
                dice, damage_type = effect['torments']
                text = _hurt(other, calculate_damage(dice)[0], damage_type)
                _log(session, creature, f"{other.get_name()} {text} from {effect['name']}.", target=other,
                     damage=other.last_damage_dealt)
        if _uses(other).get('weakened_by') == creature.pk:
            other.feature_uses.pop('weakened_by')
            _save(other)
    if _has_map(session):
        for area in _areas(session).filter(caster=creature).select_related('caster'):
            if AREAS[area.spell['name']].get('drifts'):
                _drift(session, area, creature)
            elif area.spell['name'] == 'storm of vengeance':
                _storm(session, area, creature)
            elif area.spell['name'] == 'faithful hound':
                _hound(session, area, creature)
        creature.refresh_from_db()
    if creature.current_hp <= 0 and in_aura_of_life(creature):
        creature.heal(1)
        _log(session, creature, f'{creature.get_name()} regains 1 HP in the Aura of Life.')
    if creature.current_hp <= 0:
        return
    if _has_map(session):
        spell_walls.dazzle(session, creature)
    for effect in list(effects_on(creature)):
        if effect.get('away') or effect.get('idle'):
            _lose_actions(creature, effect.get('away') or effect['idle'], may_move=False)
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
        if effect.get('net') and creature.current_hp > 0:
            from combat import supplies
            supplies.struggle(session, creature, effect)
        if effect['spell'] == 'confusion' and creature.current_hp > 0:
            _confused(session, creature)
        if effect.get('save') == 'start' and creature.current_hp > 0:
            _save_against(session, creature, effect)
            for area in _areas_named(session, effect['spell']):
                _had_its_turn(session, area, creature)  # freed, it isn't caught again at once
        if effect.get('choice') == 'turns' and creature.current_hp > 0:
            saved, text = roll_save(creature, 'WIS', effect['dc'], magic=True)
            if not saved:
                _lose_actions(creature, 'is cursed and can only dodge')
                _uses(creature)['dodge_active'] = True
                _save(creature)
            _log(session, creature,
                 f"{creature.get_name()} {text} against {effect['name']}{'' if saved else ' and can only dodge this turn'}.")
        if creature.current_hp <= 0:
            return
    _in_areas(session, creature, 'start')


def _lose_actions(creature, why, may_move=True):
    """The creature can't act this turn. `why` is for the log of a monster's turn."""
    uses = _uses(creature)
    uses['loses_turn'] = why
    if not may_move:
        uses['steadied'] = True
    creature.action_used = creature.bonus_action_used = True
    creature.attacks_remaining = 0
    creature.save(update_fields=['feature_uses', 'action_used', 'bonus_action_used', 'attacks_remaining'])


def _confused(session, creature):
    """Confusion: 1d10 decides what the creature does with its turn."""
    creature.bonus_action_used = creature.reaction_used = True
    creature.save(update_fields=['bonus_action_used', 'reaction_used'])
    if creature.is_incapacitated():
        return
    roll = random.randint(1, 10)
    line = f'{creature.get_name()} is confused (rolled {roll}) and '
    if roll == 1:
        _log(session, creature, line + 'wanders off.')
        _wander(session, creature)
        _lose_actions(creature, 'is confused and wanders off', may_move=False)
    elif roll <= 6:
        _log(session, creature, line + 'does nothing.')
        _lose_actions(creature, 'is confused and does nothing', may_move=False)
    elif roll <= 8:
        near = [p for p in session.participants.filter(is_active=True, current_hp__gt=0).exclude(pk=creature.pk)
                if not p.is_spell_object() and creature.get_distance_to(p) <= creature.get_reach()]
        if near and _has_map(session):
            victim = random.choice(near)
            _log(session, creature, line + f'attacks {victim.get_name()}.')
            _attack_wildly(session, creature, victim)
            creature.refresh_from_db()
        else:
            _log(session, creature, line + 'finds nobody to attack.')
        _lose_actions(creature, 'is confused and does nothing else', may_move=False)
    else:
        _log(session, creature, line + 'keeps its wits this turn, but can\'t take Bonus Actions or Reactions.')


def _wander(session, creature):
    dx, dy = random.choice([(0, -5), (5, 0), (0, 5), (-5, 0)])
    path = [(creature.position_x, creature.position_y)]
    if not _has_map(session) or creature.has_condition('grappled') or creature.has_condition('restrained'):
        return
    taken = {cell for p in session.participants.filter(is_active=True, current_hp__gt=0).exclude(pk=creature.pk)
             if not p.is_spell_object() for cell in map(tuple, p.get_occupied_cells())}
    cells = [(x - creature.position_x, y - creature.position_y) for x, y in creature.get_occupied_cells()]
    for _ in range(creature.speed // 5):
        x, y = path[-1][0] + dx, path[-1][1] + dy
        covered = [(x + cx, y + cy) for cx, cy in cells]
        if any(not (0 <= cx <= 45 and 0 <= cy <= 35) or (cx, cy) in taken for cx, cy in covered):
            break
        path.append((x, y))
    if len(path) > 1:
        creature.position_x, creature.position_y = path[-1]
        creature.save(update_fields=['position_x', 'position_y'])
        after_move(session, creature, path)


def _attack_wildly(session, creature, victim):
    """One melee attack against whoever is near."""
    if creature.character:
        from combat.srd_class_triggers import strike
        strike(session, creature, victim, 'Confusion')
        return
    from combat.combat_ai import _execute_attack, _get_enemy_attacks, _is_attack_melee
    enemy = creature.resolve_enemy()
    attacks = [a for a in _get_enemy_attacks(creature, enemy) if _is_attack_melee(a, creature.get_reach())]
    if attacks:
        _execute_attack(session, creature, victim, attacks[0])


def _storm(session, area, caster):
    """Storm of Vengeance: something else falls from the sky each turn."""
    turn = session.current_round - area.spell['round'] + 1
    under = [p for p in session.participants.filter(is_active=True, current_hp__gt=0)
             if p.pk != caster.pk and not p.is_spell_object()]
    name, dice, damage_type = {
        2: ('Acid rain', '4d6', 'acid'), 3: ('Lightning', '10d6', 'lightning'), 4: ('Hail', '2d6', 'bludgeoning'),
    }.get(turn, ('Freezing rain', '1d6', 'cold'))
    if turn < 2:
        return
    if turn == 3:  # six bolts, at the caster's choice
        under = [p for p in under if p.participant_type != caster.participant_type][:6]
    amount = calculate_damage(dice)[0]
    for creature in under:
        share, text = 1, ''
        if turn == 3:
            saved, text = roll_save(creature, 'DEX', area.spell['dc'], magic=True)
            share, text = damage_share(creature, 'DEX', saved, True), f' {text} and'
        hurt = _hurt(creature, int(amount * share), damage_type)
        _log(session, caster, f'{name} from the Storm of Vengeance: {creature.get_name()}{text} {hurt}.',
             target=creature, damage=creature.last_damage_dealt)


def _hound(session, area, caster):
    """Faithful Hound: it bites one enemy next to it."""
    near = [p for p in session.participants.filter(is_active=True, current_hp__gt=0)
            if _can_affect(area, p) and _is_in(area, p)]
    if near:
        victim = near[0]
        saved, text = roll_save(victim, 'DEX', area.spell['dc'], magic=True)
        hurt = 'avoids the bite' if saved else _hurt(victim, calculate_damage('4d8')[0], 'force')
        _log(session, caster, f"{caster.get_name()}'s Faithful Hound bites: {victim.get_name()} {text} and {hurt}.",
             target=victim, damage=None if saved else victim.last_damage_dealt)


def end_turn(session, creature):
    """Called when the creature's turn ends."""
    clear_ended(session)
    creature.refresh_from_db()
    if _uses(creature).pop('retching', False):
        _save(creature)
        if not any('poisoned' in e['conditions'] for e in effects_on(creature)):
            creature.conditions.remove(*creature.conditions.filter(name__iexact='poisoned'))
    if _uses(creature).pop('loses_turn', None):
        _save(creature)
    for other in session.participants.all():
        for effect in list(effects_on(other)):
            if (effect.get('caster_end') and effect['caster'] == creature.pk
                    and session.current_round > effect['round']):
                _take_off(other, effect)
    for bead in _areas(session).filter(caster=creature, spell__name='delayed blast fireball'):
        bead.spell['more'] = bead.spell.get('more', 0) + 1
        bead.save(update_fields=['spell'])
    for area in _areas(session).filter(caster=creature, spell__name='earthquake').select_related('caster'):
        _strike_all(session, area)
    if creature.current_hp <= 0:
        return
    for effect in list(effects_on(creature)):
        if effect.get('later'):
            _take_off(creature, effect)
            dice, damage_type = effect['later']
            text = _hurt(creature, calculate_damage(dice)[0], damage_type)
            _log(session, creature, f"{creature.get_name()} {text} from {effect['name']}.",
                 damage=creature.last_damage_dealt)
        elif effect['spell'] == 'maze':
            _seek_the_way_out(session, creature, effect)
        elif effect.get('save') == 'end' and effect['spell'] != 'searing smite':
            if not (effect.get('no_sight') and _sees_caster(session, creature, effect)):
                _save_against(session, creature, effect)
        if creature.current_hp <= 0:
            return
    _in_areas(session, creature, 'end')
    _flaming_spheres(session, creature)


def _seek_the_way_out(session, creature, effect):
    from combat.utils import roll_d20
    total = roll_d20()[0] + creature.get_ability_modifier('INT')
    out = total >= 20
    if out:
        _take_off(creature, effect)
        lose_concentration(session.participants.get(pk=effect['caster']))
    _log(session, creature, f"{creature.get_name()} looks for the way out of the maze ({total} vs DC 20) and "
         f"{'escapes' if out else 'stays lost'}.")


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

def remember_cast(session, caster, spell_name, spell_level, target=None):
    """Call it when the caster starts concentrating on a spell."""
    _uses(caster)['concentration_cast'] = {
        'spell': _clean(spell_name), 'level': spell_level, 'round': session.current_round,
        'target': target.pk if target else None}
    _save(caster)


def repeatable_spell(caster):
    """
    The spell that the caster can use again without a slot, or None. The dict has 'spell', 'level', 'round',
    in 'cost' what it takes ('action', 'bonus' or 'free'), and in 'ready' whether that is possible this turn.
    """
    cast = _uses(caster).get('concentration_cast')
    if cast and cast['spell'] in REPEATABLE and _still_concentrating(caster, cast['spell']):
        now = caster.combat_session.current_round
        ready = (now > cast['round'] or cast['spell'] in GIVE_AN_ACTION) and cast.get('moved') != now
        return {**cast, 'cost': REPEATABLE[cast['spell']], 'ready': ready}
    return None


def is_repeat(session, caster, spell_name, spell_level):
    """Whether this cast repeats the spell that the caster concentrates on. A higher slot casts it anew."""
    cast = repeatable_spell(caster)
    if not cast or cast['spell'] != _clean(spell_name) or (spell_level or 0) > (cast['level'] or 0):
        return False
    return cast['ready'] or bool(cast.get('moved'))  # cant_cast refuses to move it twice


def rule_for_choice(rule, spell_name, choice):
    """The rule of a spell that works in the way that its caster chose."""
    other = _OTHER_CHOICES.get((_clean(spell_name), choice))
    if not other:
        return rule
    return {**rule, 'damage': None, 'attack': None, 'requires_attack_roll': False, 'half_on_save': False, **other}


def special_effect(session, caster, target, spell_name, choice, spell_level, dc):
    """What some spells do besides damage and conditions, once they affected the target. Returns a note for the log."""
    from combat.srd_casting import spellcasting_modifier
    name = _clean(spell_name)
    toward = _direction(target, 2 * target.position_x - caster.position_x, 2 * target.position_y - caster.position_y)
    if name == 'gust of wind' and target.current_hp > 0:
        return push(session, target, toward, AREAS[name]['pushes']).strip()
    if name == 'arcane hand' and choice == 'push':
        return push(session, target, toward, 5 + 5 * max(0, spellcasting_modifier(caster))).strip()
    if name == 'arcane hand' and choice == 'grasp':
        grappled = Condition.objects.filter(name__iexact='grappled').first() or Condition.objects.create(name='grappled')
        if not target.apply_condition(grappled):
            return "can't be grappled"
        effect = add_effect(session, caster, target, name, spell_level, dc, grappled)
        effect.update(save='end', ability='STR')
        _save(target)
        return 'grappled by the hand'
    if name == 'calm emotions' and target.participant_type == caster.participant_type:
        target.conditions.remove(*target.conditions.filter(name__in=['charmed', 'Charmed', 'frightened', 'Frightened']))
        return 'calm: no longer charmed or frightened'
    return ''


def shielded_from(session, caster, spell_level, targets):
    """The targets that a Globe of Invulnerability keeps this spell from."""
    if (spell_level or 0) > 5:
        return []
    globes = [area for area in _areas_named(session, 'globe of invulnerability') if not _is_in(area, caster)]
    return [t for t in targets if any(_is_in(area, t) for area in globes)]


def share_of_bond(target, amount):
    """Warding Bond: its caster takes the same damage, unless they are too far apart."""
    bond = target.get_buff('warding bond')
    caster = target.combat_session.participants.filter(pk=bond.get('caster_id')).first() if bond else None
    if not caster:
        return
    if caster.current_hp <= 0 or target.get_distance_to(caster) > 60:
        target.remove_buff('Warding Bond')
        return
    caster.take_damage(amount)
    _log(target.combat_session, caster,
         f'{caster.get_name()} takes {caster.last_damage_dealt} damage through the Warding Bond.')
    if caster.current_hp <= 0:
        target.remove_buff('Warding Bond')


def cant_cast(session, caster, target, spell_name, repeating, subtle=False):
    """Why a lasting spell, or this one itself, makes the cast impossible. None if it doesn't."""
    from spells.srd_spells import srd_spell
    name = _clean(spell_name)
    verbal = 'V' in ((srd_spell(name) or {}).get('components') or 'V')
    if verbal and not repeating and not subtle and is_silenced(caster):
        return f"{caster.get_name()} is in the area of Silence and can't cast a spell with a verbal component."
    gone = target and target.pk != caster.pk and away(target)
    if gone:
        return f'{target.get_name()} {gone} and can\'t be reached.'
    if name == 'heat metal' and target and target.participant_type == 'enemy' and (
            target.get_creature_type() or '').lower() in _WITHOUT_METAL:
        return f'{target.get_name()} wears and holds nothing made of metal.'
    cast = repeatable_spell(caster)
    if repeating and name == 'heat metal' and target and target.pk != cast.get('target'):
        return 'Heat Metal only burns the creature whose metal is already hot.'
    if repeating and cast['cost'] == 'free':
        if cast.get('moved') == session.current_round:
            return f"{caster.get_name()} has already moved {_rule(name)['name']} this turn."
        _uses(caster)['concentration_cast']['moved'] = session.current_round
        _save(caster)
    return None


# ---------------------------------------------------------------------------
# What lasting spells do to attacks, saves and damage
# ---------------------------------------------------------------------------

def _areas_named(session, name):
    return _areas(session).filter(spell__name=name).select_related('caster')


def is_silenced(creature):
    """Whether the creature is entirely inside the area of a Silence spell."""
    return any(all(_covers(area, x, y) for x, y in creature.get_occupied_cells())
               for area in _areas_named(creature.combat_session, 'silence'))


def _shot_through(area, attacker, target):
    from combat.battlefield import get_line_tiles
    start, end = ((p.position_x // 5, p.position_y // 5) for p in (attacker, target))
    return any(_covers(area, c * 5, r * 5) for c, r in [start, *get_line_tiles(*start, *end), end])


def in_aura_of_life(creature):
    return any(area.caster.participant_type == creature.participant_type and _is_in(area, creature)
               for area in _areas_named(creature.combat_session, 'aura of life'))


def protection_from(creature, damage_type):
    """('immunity' or 'resistance', the spell that gives it), or None."""
    if damage_type == 'thunder' and is_silenced(creature):
        return 'immunity', 'Silence'
    if damage_type == 'psychic' and creature.has_buff('mind blank'):
        return 'immunity', 'Mind Blank'
    if damage_type in ('poison', 'psychic') and spell_walls.is_animated_object(creature):
        return 'immunity', 'Animated Object'
    if damage_type == 'necrotic' and in_aura_of_life(creature):
        return 'resistance', 'Aura of Life'
    return None


def is_difficult(area, x, y):
    """Whether the area of a spell makes the tile difficult terrain."""
    settings = AREAS[area.spell['name']]
    return bool(area.effect_type == 'terrain' or settings.get('difficult')) and _covers(area, x, y)


def _in_holy_aura(creature):
    return any(area.caster.participant_type == creature.participant_type and _is_in(area, creature)
               for area in _areas_named(creature.combat_session, 'holy aura'))


def save_helped(creature, ability):
    """Whether a lasting spell or a potion gives the creature advantage on this kind of save."""
    from combat.potions import is_gaseous
    ability = (ability or '').upper()
    return (
        (ability == 'DEX' and creature.has_buff('haste'))
        or (ability == 'STR' and creature.has_buff('enlarge/reduce'))
        or (ability in ('STR', 'DEX', 'CON') and is_gaseous(creature))
        or _in_holy_aura(creature))


def save_hindered(creature, ability):
    """Whether a lasting spell gives it disadvantage on this kind of save."""
    ability = (ability or '').upper()
    return any(
        (effect.get('size') == 'smaller' and ability == 'STR') or effect.get('choice') == ability
        or (effect['spell'] == 'ray of enfeeblement' and ability == 'STR') or ability in effect.get('weakens', ())
        for effect in effects_on(creature))


def attack_hindered(attacker, target, is_melee):
    """What gives the attacker disadvantage, as reasons. Uses up what only counts for one attack."""
    reasons = []
    if affected_by(attacker, 'heat metal'):
        reasons.append('Burned by hot metal')
    for effect in effects_on(attacker):
        if effect.get('choice') == 'attacks' and effect['caster'] == target.pk:
            reasons.append('Cursed by its target')
        if effect['spell'] == 'ray of enfeeblement' and is_melee and (
                attacker.get_ability_modifier('STR') >= attacker.get_ability_modifier('DEX')):
            reasons.append('Enfeebled')
    if _uses(attacker).pop('weakened_by', None):
        _save(attacker)
        reasons.append('Weakened by a ray')
    if not is_melee and any(
            _shot_through(area, attacker, target) for area in _areas_named(attacker.combat_session, 'wind wall')):
        reasons.append('Shot through a Wind Wall')
    if _in_holy_aura(target):
        reasons.append('Target is in a Holy Aura')
    return reasons


def damage_lost(attacker):
    """What Ray of Enfeeblement and shrinking take off a damage roll."""
    from combat.potions import size_change
    lost = random.randint(1, 8) if affected_by(attacker, 'ray of enfeeblement') else 0
    return lost + (random.randint(1, 4) if size_change(attacker) == 'smaller' else 0)


def damage_added(attacker, target, critical):
    """What the attacker's own lasting spells add to a hit, as (amount, type, name)."""
    added = []
    if any(e.get('choice') == 'damage' and e['caster'] == attacker.pk for e in effects_on(target)):
        added.append((calculate_damage('1d8', 0, critical)[0], 'necrotic', 'Bestow Curse'))
    if attacker.is_concentrating:
        area = _areas_named(attacker.combat_session, 'conjure minor elementals').filter(caster=attacker).first()
        if area and _is_in(area, target):
            # The attacker chooses the type, so take the one that hurts most
            damage_type = max(ELEMENTS, key=lambda one: target._resist_damage(20, one)[0])
            dice = _dice('2d8', 1, area.spell['level'] - 4)
            added.append((calculate_damage(dice, 0, critical)[0], damage_type, 'Minor Elementals'))
    return added


def holy_aura_blinds(session, attacker, target, is_melee):
    """A Fiend or an Undead that hits someone in a Holy Aura can be blinded. Returns a note for the log."""
    if not is_melee or not (attacker.is_fiend() or attacker.is_undead()):
        return ''
    for area in _areas_named(session, 'holy aura'):
        if area.caster.participant_type == target.participant_type and _is_in(area, target):
            saved, text = roll_save(attacker, 'CON', area.spell['dc'], magic=True)
            if not saved:
                from combat.srd_class_features import give_condition
                if give_condition(session, attacker, 'blinded', target.get_name(), last_round=session.current_round + 1):
                    text += ' and is blinded'
            return f'Holy Aura: {attacker.get_name()} {text}.'
    return ''
