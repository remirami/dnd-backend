"""
The spells of monsters: which ones a stat block gives, which one is worth casting now, and the casting.

Monsters cast through the same endpoint code as players (CombatSessionViewSet.cast_spell), so their
spells follow the same rules: saves, upcasting, concentration, lasting effects and areas.
"""
import logging
import math
import random
import re
from collections import namedtuple
from functools import lru_cache
from types import SimpleNamespace

from combat import lasting_spells
from combat.condition_effects import is_condition_immune
from combat.spell_rules import SPELL_RULES, scale_upcast_spell_damage
from combat.spell_walls import barrier_between, direction, in_wall

logger = logging.getLogger(__name__)

# action: the stat block's action that casts it. cost: 'action', 'bonus', 'reaction' or 'legendary'.
# once: a legendary action that can't be repeated before the monster's next turn. twice: cast two times
MonsterSpell = namedtuple('MonsterSpell', 'name level action cost recharges on_itself once twice')
Plan = namedtuple('Plan', 'spell value targets x y')

SPELLCASTING = 'spellcasting'
# Older and homemade stat blocks only name their spells in the text, without daily uses
PREPARED = 'prepared spells'
# How often a day these monsters can use an action that isn't Spellcasting. The stat blocks that the
# game imports leave this out
DAILY_USES = {
    ('archmage', 'misty step'): 3, ('archmage', 'protective magic'): 3,
    ('cloaker', 'phantasms'): 1,
    ('couatl', 'divine aid'): 2,
    ('cultist fanatic', 'spiritual weapon'): 2,
    ('deva', 'divine aid'): 2,
    ('dust mephit', 'sleep'): 1,
    ('ice mephit', 'fog cloud'): 1,
    ('mage', 'misty step'): 3, ('mage', 'protective magic'): 3,
    ('planetar', 'divine aid'): 2,
    ('priest', 'divine aid'): 3,
    ('priest acolyte', 'divine aid'): 1,
    ('solar', 'divine aid'): 3,
    ('unicorn', "unicorn's blessing"): 3,
}

# What a spell is worth that does more than damage, compared to the damage of the monster's own attacks
CONTROL = {
    'charm monster': 0.6, 'charm person': 0.6, 'command': 0.5, 'confusion': 0.8, 'dominate monster': 0.9,
    'dominate person': 0.9, 'entangle': 0.7, 'faerie fire': 0.5, 'fear': 0.9, 'hold monster': 1.4,
    'hold person': 1.4, 'hypnotic pattern': 1.2, 'sleep': 1.0, 'slow': 0.9, 'telekinesis': 0.8, 'web': 0.8,
    'banishment': 1.2, 'polymorph': 1.2, 'maze': 1.3, 'bane': 0.5, 'blindness/deafness': 0.8,
}
# Spells that go on hurting: how much more they are worth than their first damage
GOES_ON = {
    'spirit guardians': 2.5, 'moonbeam': 2.0, 'insect plague': 2.0, 'wall of fire': 1.8, 'phantasmal killer': 1.6,
    'cloudkill': 2.0, 'call lightning': 1.6, 'sunbeam': 1.5,
}
ONLY_HUMANOIDS = {'hold person', 'charm person', 'dominate person'}
HIDES = {'fog cloud', 'darkness'}
MOST_TARGETS = {'chain lightning': 4}
# Not in the rules, but for balance: after a devastating spell, a monster casts no other for two whole rounds
COOLDOWN_ROUNDS = 3
DEVASTATING_DAMAGE = 20  # on average, to one target
AFRAID = 0.5  # with less than this share of its hit points, a monster hides and allies heal it


def _uses(participant):
    if not isinstance(participant.feature_uses, dict):
        participant.feature_uses = {}
    return participant.feature_uses


# ---------------------------------------------------------------------------
# What the stat block says
# ---------------------------------------------------------------------------

def _rule(name):
    rule = SPELL_RULES.get(name.lower()) or {}
    return rule if rule.get('srd') else {}


@lru_cache
def _names(any_case):
    names = sorted({_rule(name).get('name', '') for name in SPELL_RULES} - {''}, key=len, reverse=True)
    pattern = rf"\b({'|'.join(map(re.escape, names))})\b(?! Speed)(?: spell)?(?: \(level (\d) version\))?"
    return re.compile(pattern, re.IGNORECASE if any_case else 0)


def _named_in(text, any_case=False):
    """(name, level or None) for each spell in a text such as 'casts Fear or Command (level 2 version)'."""
    return [(_rule(m[1])['name'], int(m[2]) if m[2] else None) for m in _names(any_case).finditer(text)]


def spells_of(enemy):
    """Every spell that the monster's actions let it cast."""
    if not enemy:
        return []
    spells = []
    for entry in enemy.spells.prefetch_related('slots'):
        rule, slot = _rule(entry.name), next(iter(entry.slots.all()), None)
        if rule:
            spells.append(MonsterSpell(
                entry.name, max(rule['base_level'], slot.level if slot else 0), SPELLCASTING, 'action',
                False, False, False, False))
    text = next((a.description for a in enemy.actions.all() if a.name.lower() == SPELLCASTING), '')
    if not spells:
        spells = [
            MonsterSpell(name, level or _rule(name)['base_level'], PREPARED, 'action', False, False, False, False)
            for name, level in dict(_named_in(text, any_case=True)).items()]
    levels = {name: level for name, level in _named_in(text) if level}
    spells = [s._replace(level=levels.get(s.name, s.level)) for s in spells]
    for action in enemy.actions.filter(attack_type='utility').exclude(name__iexact=SPELLCASTING):
        cast = re.search(r"\b(?:casts?|to cast)\b([^.]*)\.((?: It can replace[^.]*\.)?)", action.description)
        if not cast or 'ethereal' in action.description.lower():
            continue
        cost = {'bonus_action': 'bonus', 'legendary_action': 'legendary'}.get(action.action_type, action.action_type)
        # Leave out 'using the same spellcasting ability as...'
        named = re.split(r', (?:requiring|using)\b', cast[1])[0] + cast[2]
        # '...twice. It can replace one Fireball with...' names the same spell again
        for name, level in {name: level for name, level in reversed(_named_in(named))}.items():
            spells.append(MonsterSpell(
                name, level or _rule(name)['base_level'], action.name, cost, action.has_recharge,
                'on itself' in cast[1], "can't take this action again" in action.description,
                bool(re.search(r'\btwice\b', cast[1]))))
    return spells


def save_dc(participant):
    """The spell save DC in the monster's stat block, or None."""
    enemy = participant.resolve_enemy()
    if not enemy:
        return None
    stated = getattr(getattr(enemy, 'stats', None), 'spell_save_dc', None)
    if stated:
        return stated
    for action in enemy.actions.filter(description__icontains='spell save DC'):
        found = re.search(r'spell save DC (\d+)', action.description, re.IGNORECASE)
        if found:
            return int(found[1])
    return None


def can_cast(participant, spell):
    """Whether it has the spell left. Whether it makes sense now is another question."""
    if participant.has_buff('Befuddlement') or lasting_spells.is_silenced(participant):
        return False
    if spell.recharges and not (participant.recharge_state or {}).get(spell.action, True):
        return False
    uses = _uses(participant)
    if spell.once and spell.action in uses.get('legendary_spent', []):
        return False
    if spell.action == SPELLCASTING:
        return participant.can_cast_enemy_spell(spell.name)
    if spell.action == PREPARED:
        return not spell.level or uses.get('last_spell') != spell.name
    enemy = participant.resolve_enemy()
    limit = DAILY_USES.get((enemy.name.lower(), spell.action.lower().replace('’', "'")))
    return limit is None or uses.get('actions_used_today', {}).get(spell.action, 0) < limit


def _spend(participant, spell):
    """Count one use of the action. The casting itself counts the daily spells of Spellcasting."""
    uses = _uses(participant)
    if spell.recharges:
        participant.recharge_state = {**(participant.recharge_state or {}), spell.action: False}
    if spell.once:
        uses['legendary_spent'] = [*uses.get('legendary_spent', []), spell.action]
    if spell.action != SPELLCASTING:
        used = uses.setdefault('actions_used_today', {})
        used[spell.action] = used.get(spell.action, 0) + 1


def _is_limited(participant, spell):
    if spell.action != SPELLCASTING:
        return spell.recharges
    return participant.resolve_enemy().spells.filter(name__iexact=spell.name, slots__isnull=False).exists()


# ---------------------------------------------------------------------------
# What is worth casting
# ---------------------------------------------------------------------------

def mean(formula):
    """The average of dice such as '2d6+3 fire + 1d8 cold'."""
    text = re.sub(r'\s', '', str(formula or ''))
    total = sum(int(count) * (int(sides) + 1) / 2 for count, sides in re.findall(r'(\d+)d(\d+)', text))
    return total + sum(int(sign + number) for sign, number in re.findall(r'([+-])(\d+)(?!\d|d)', text))


def _has_map(*creatures):
    return any(c.position_x or c.position_y for c in creatures)


def _range(rule):
    text = str(rule.get('range') or '').lower()
    if text.startswith('touch'):
        return 5
    number = re.match(r'(\d+)', text)
    return int(number[1]) if number else 0


def _area(name, rule):
    """(shape, size, whether it starts at the caster), or None."""
    from_caster = str(rule.get('range') or '').lower().startswith('self')
    if rule.get('area'):
        return rule['area']['shape'], rule['area']['size'], from_caster
    lasting = lasting_spells.AREAS.get(name)
    if lasting:
        return ('cube' if lasting.get('square') else 'sphere'), lasting['radius'], bool(lasting.get('follows'))
    return None


def _in_area(shape, size, origin, aim, creature):
    dx, dy = creature.position_x - origin[0], creature.position_y - origin[1]
    if shape in ('cone', 'line'):
        distance, length = math.hypot(dx, dy), math.hypot(aim[0] - origin[0], aim[1] - origin[1])
        if not distance or not length or distance > size:
            return False
        along = (dx * (aim[0] - origin[0]) + dy * (aim[1] - origin[1])) / length
        beside = math.sqrt(max(0, distance ** 2 - along ** 2))
        return along > 0 and beside <= (along / 2 if shape == 'cone' else 2.5)
    if shape == 'wall':
        return in_wall(aim, origin, size, creature.position_x, creature.position_y)
    if shape == 'cube':
        return max(abs(dx), abs(dy)) <= size / 2
    return math.hypot(dx, dy) <= size


def _best_area(caster, foes, friends, name, rule):
    """(foes that the spell would catch, x, y), without catching an ally. The caster itself is never hurt."""
    shape, size, from_caster = _area(name, rule)
    if not _has_map(caster, *foes):
        return foes[:3], None, None
    here = (caster.position_x, caster.position_y)
    best = ([], None, None)
    if from_caster and shape in ('sphere', 'cube', 'cylinder'):
        reach = size
        caught = [t for t in foes if caster.get_distance_to(t) <= reach]
        near = [t for t in friends if t.pk != caster.pk and caster.get_distance_to(t) <= reach]
        # Spirit Guardians only harms foes; a Thunderwave harms everyone
        return (caught if name in lasting_spells.AREAS or not near else []), *here
    steps = (0,) if from_caster else (0, -10, 10, -5, 5)
    limit = _range(rule)
    for foe in foes:
        for dx in steps:
            for dy in steps:
                aim = (foe.position_x + dx, foe.position_y + dy)
                if not from_caster and (max(abs(aim[0] - here[0]), abs(aim[1] - here[1])) > limit
                                        or not (0 <= aim[0] <= 45 and 0 <= aim[1] <= 35)):
                    continue
                origin = here if from_caster else aim
                if shape == 'wall':
                    origin = direction(caster, *aim)  # the way it faces
                caught = [t for t in foes if _in_area(shape, size, origin, aim, t)]
                if len(caught) <= len(best[0]):
                    continue
                if name not in HIDES and any(
                        _in_area(shape, size, origin, aim, t) for t in friends if t.pk != caster.pk):
                    continue
                best = (caught, *aim)
    return best


def _in_reach(caster, foes, rule):
    if not _has_map(caster, *foes):
        return foes
    limit = _range(rule)
    touches = limit <= 5
    if touches:
        limit = caster.get_reach()
    return [t for t in foes if caster.get_distance_to(t) <= limit and (
        t.participant_type == caster.participant_type or not _behind_cover(caster, t, touches))]


def _behind_cover(caster, target, touches):
    from combat.battlefield import get_attack_cover
    return get_attack_cover(
        caster.combat_session_id, caster.position_x, caster.position_y, target.position_x, target.position_y,
        is_melee=touches, target_size_tiles=target.get_size_dimensions()['tiles']).get('has_total_cover')


def _resists(target, name, rule):
    """Whether the spell would do nothing to the target."""
    condition = rule.get('condition')
    if condition and (is_condition_immune(target, condition) or target.has_condition(condition)):
        return True
    if name in ONLY_HUMANOIDS and not (target.character or target.get_creature_type() == 'humanoid'):
        return True
    return target.is_incapacitated() or lasting_spells.affected_by(target, name)


def _damage(name, rule, level):
    """The average damage to one target, before saves."""
    more = lambda formula: scale_upcast_spell_damage(name, formula, rule['base_level'], level)  # noqa: E731
    if name == 'magic missile':
        return 3.5 * (2 + level)
    if name == 'scorching ray':
        return 7 * (1 + level)
    amount = mean(more(rule['damage'])) if rule.get('damage') else 0
    return amount + mean(rule.get('damage2')) + (0.5 * mean(rule['burst']) if rule.get('burst') else 0)


def is_devastating(spell):
    """Whether it can turn the fight by itself: much damage, or a hero out of the fight."""
    name, rule = spell.name.lower(), _rule(spell.name)
    if name in ('power word kill', 'power word stun'):
        return True
    return rule.get('base_level', 0) >= 3 and (
        _damage(name, rule, spell.level) >= DEVASTATING_DAMAGE or CONTROL.get(name, 0) >= 1)


def _on_cooldown(session, caster, spell):
    return session.current_round < _uses(caster).get('big_spell_ready', 0) and is_devastating(spell)


def _harm(session, caster, foes, friends, spell, power):
    """A plan for a spell against the foes, or None."""
    name, rule = spell.name.lower(), _rule(spell.name)
    foes = [t for t in foes if not lasting_spells.away(t)]
    if not foes:
        return None
    if name in ('power word kill', 'power word stun'):
        limit, near = (100 if name.endswith('kill') else 150), _in_reach(caster, foes, rule)
        easy = [t for t in near if t.current_hp <= limit and not t.has_condition('stunned')]
        if easy:
            target = max(easy, key=lambda t: t.current_hp)
            return Plan(spell, 1000 if name.endswith('kill') else 1.5 * power, [target], None, None)
        if name.endswith('stun') or not near:
            return None
        return Plan(spell, 78, near[:1], None, None)
    if name == 'dispel magic':
        blessed = [t for t in _in_reach(caster, foes, rule) if any(
            not buff.get('potion') for buff in t.get_active_buffs())]
        return Plan(spell, 0.4 * power, blessed[:1], None, None) if blessed else None
    if name in HIDES:
        if caster.current_hp >= AFRAID * caster.max_hp:
            return None
        _, x, y = _best_area(caster, foes, friends, name, rule)
        return Plan(spell, 0.5 * power, [], x, y) if x is not None else None

    damage = _damage(name, rule, spell.level)
    weight = CONTROL.get(name)
    if not damage and not weight:
        return None
    x = y = None
    if _area(name, rule):
        targets, x, y = _best_area(caster, foes, friends, name, rule)
    else:
        # The weakest foe for damage, the healthiest one to be put out of the fight
        targets = sorted(_in_reach(caster, foes, rule), key=lambda t: t.current_hp, reverse=bool(weight))
        if not damage:
            targets = [t for t in targets if not _resists(t, name, rule)]
        more = spell.level - rule['base_level'] if name.startswith(('hold ', 'command', 'charm ')) else 0
        targets = targets[:MOST_TARGETS.get(name, 1 + more)]
    worth_it = targets if damage else [t for t in targets if not _resists(t, name, rule)]
    if not worth_it:
        return None
    if damage:
        chance = 0.75 if rule.get('half_on_save') else 0.65 if rule.get('attack') else 0.55
        value = sum(min(damage * chance, t.current_hp) for t in worth_it) * GOES_ON.get(name, 1)
        value += 0.3 * power if rule.get('condition') else 0
    else:
        value = weight * power * (1 + 0.5 * (len(worth_it) - 1))
    return Plan(spell, value, targets, x, y)


def _help(session, caster, foes, friends, spell, power):
    """A plan for a spell on itself or an ally, or None."""
    name, rule = spell.name.lower(), _rule(spell.name)
    friends = [f for f in friends if not f.is_spell_object()]
    if spell.on_itself or name == 'mirror image':
        friends = [caster]
    elif 'blessing' in spell.action.lower():
        friends = [f for f in friends if f.pk != caster.pk]
    if rule.get('healing'):
        heals = mean(scale_upcast_spell_damage(name, rule['healing'], rule['base_level'], spell.level))
        hurt = [f for f in _in_reach(caster, friends, rule)
                if f.current_hp < AFRAID * f.max_hp and f.max_hp - f.current_hp >= heals]
        if hurt:
            return Plan(spell, 1.2 * heals, [min(hurt, key=lambda f: f.current_hp / f.max_hp)], None, None)
    elif name == 'bless':
        near = [f for f in _in_reach(caster, friends, rule) if not f.has_buff('bless')][:2 + spell.level]
        if near:
            return Plan(spell, 0.25 * power * len(near), near, None, None)
    elif name == 'mirror image' and not caster.has_buff('mirror image'):
        return Plan(spell, 0.6 * power, [caster], None, None)
    elif name == 'invisibility' and not caster.has_condition('invisible'):
        if spell.cost != 'action' or caster.current_hp < AFRAID * caster.max_hp:
            return Plan(spell, 0.5 * power, [caster], None, None)
    elif name == 'lesser restoration':
        for friend in _in_reach(caster, friends, rule):
            if any(friend.has_condition(c) for c in ('blinded', 'deafened', 'paralyzed', 'poisoned')):
                return Plan(spell, 0.7 * power, [friend], None, None)
    elif name == 'sanctuary':
        weak = [f for f in _in_reach(caster, friends, rule)
                if f.pk != caster.pk and f.current_hp < AFRAID * f.max_hp and not f.has_buff('sanctuary')]
        if weak:
            return Plan(spell, 0.4 * power, weak[:1], None, None)
    return None


FRIENDLY = {
    'bless', 'mirror image', 'invisibility', 'lesser restoration', 'sanctuary', 'cure wounds', 'healing word',
    'mass cure wounds', 'mass healing word', 'heal', 'mass heal',
}


def plan_spell(session, caster, foes, cost, power, only=None):
    """
    The spell most worth casting now for 'action', 'bonus' or 'legendary', or None. `power` is the
    damage that the monster's own attacks would do. `only` limits it to these lowercase names.
    """
    friends = list(session.participants.filter(
        participant_type=caster.participant_type, is_active=True, current_hp__gt=0))
    friends = [caster if f.pk == caster.pk else f for f in friends if not f.is_spell_object()]
    foes = [t for t in foes if t.current_hp > 0 and t.is_active and not barrier_between(caster, t)]
    last = _uses(caster).get('last_spell')
    plans = []
    for spell in spells_of(caster.resolve_enemy()):
        name = spell.name.lower()
        if spell.cost != cost or name in ('misty step', 'spiritual weapon') or (only and name not in only):
            continue
        again = lasting_spells.is_repeat(session, caster, name, spell.level)
        if not again:
            if not can_cast(caster, spell) or _on_cooldown(session, caster, spell):
                continue
            if caster.is_concentrating and lasting_spells.needs_concentration(name, spell.level):
                continue
        plan = (_help if name in FRIENDLY else _harm)(session, caster, foes, friends, spell, max(power, 8))
        if plan:
            value = plan.value * random.uniform(0.8, 1.2)
            value *= 1.6 if _is_limited(caster, spell) else 1  # there is no tomorrow to save them for
            value *= 0.7 if last == spell.name else 1
            plans.append(plan._replace(value=value))
    return max(plans, key=lambda plan: plan.value, default=None)


# ---------------------------------------------------------------------------
# The casting
# ---------------------------------------------------------------------------

def _through_the_endpoint(session, data, from_stat_block):
    """Cast as the endpoint does, without building the answer for the website."""
    from combat.models import CombatSession
    from combat.views import CombatSessionViewSet

    class Caster(CombatSessionViewSet):
        def get_object(self):
            return session

        def get_queryset(self):
            return CombatSession.objects.all()

        def get_serializer(self, *args, **kwargs):
            return SimpleNamespace(data=None)

    request = SimpleNamespace(data=data, user=session.created_by, from_stat_block=from_stat_block)
    return Caster().cast_spell(request, pk=session.pk)


def cast(session, caster, plan):
    """
    Cast the planned spell. Only its own cost is spent: a legendary action leaves the turn's action
    alone. Returns the entry for the website's list of actions, or None if it couldn't be cast.
    """
    from combat.models import CombatParticipant
    spell = plan.spell
    economy = ('action_used', 'bonus_action_used', 'attacks_remaining')
    before = {field: getattr(caster, field) for field in economy}
    repeated = lasting_spells.is_repeat(session, caster, spell.name.lower(), spell.level)
    caster.save()
    CombatParticipant.objects.filter(pk=caster.pk).update(
        action_used=False, bonus_action_used=False, attacks_remaining=1)
    newest = session.actions.order_by('-pk').values_list('pk', flat=True).first() or 0
    targets = [t.pk for t in plan.targets]
    if spell.name.lower() == 'magic missile':
        targets = targets[:1] * (2 + spell.level)
    data = {
        'caster_id': caster.pk, 'spell_name': spell.name, 'spell_level': spell.level, 'target_ids': targets,
        'save_dc': caster.get_spell_save_dc(), 'dm_override': True,
    }
    if plan.x is not None:
        data.update(area_x=plan.x, area_y=plan.y)
    response = _through_the_endpoint(session, data, from_stat_block=spell.action != SPELLCASTING)
    caster.refresh_from_db()
    for field, value in before.items():
        setattr(caster, field, value)
    if response.status_code != 200:
        logger.debug('%s could not cast %s: %s', caster.get_name(), spell.name, response.data)
        caster.save(update_fields=economy)
        return None

    _spend(caster, spell)
    _uses(caster)['last_spell'] = spell.name
    if is_devastating(spell) and not repeated:
        _uses(caster)['big_spell_ready'] = session.current_round + COOLDOWN_ROUNDS
    if spell.cost == 'action':
        caster.action_used, caster.attacks_remaining = True, 0
    elif spell.cost == 'bonus':
        caster.bonus_action_used = True
    caster.save(update_fields=[*economy, 'feature_uses', 'recharge_state'])
    for target in plan.targets:
        if target is not caster:
            target.refresh_from_db()
    told = session.actions.filter(pk__gt=newest).order_by('pk').values_list('description', flat=True)
    return {
        'type': 'special_action', 'attacker': caster.get_name(), 'action_name': spell.name, 'spell': True,
        'message': ' '.join(dict.fromkeys(told)) or str(response.data.get('message', '')),
    }


def cast_action(session, caster, foes, plan):
    """Cast a spell with an action, or two if the action casts twice."""
    entries = [cast(session, caster, plan)]
    if entries[0] and plan.spell.twice:
        # The Pit Fiend: Fireball twice, or once together with Hold Monster or Wall of Fire
        spell = next(s for s in spells_of(caster.resolve_enemy())
                     if s.action == plan.spell.action and s.name == 'Fireball')
        friends = session.participants.filter(
            participant_type=caster.participant_type, is_active=True, current_hp__gt=0)
        again = _harm(session, caster, [t for t in foes if t.current_hp > 0], friends, spell, 8)
        if again:
            entries.append(cast(session, caster, again))
    return [entry for entry in entries if entry]


def replaces_an_attack(enemy):
    """The lowercase names of the spells that the Multiattack can cast in place of one attack."""
    text = getattr(getattr(enemy, 'multiattack', None), 'description', '') or ''
    found = re.search(r'replace (?:one|any|an) attacks? with a use of Spellcasting to cast ([^.]*)', text)
    return {name.lower() for name, _ in _named_in(found[1])} if found else set()


# ---------------------------------------------------------------------------
# Bonus actions
# ---------------------------------------------------------------------------

def bonus_spell(session, caster, foes, power):
    """Use the bonus action for a spell if there is a good one. Returns the entries for the log."""
    if caster.bonus_action_used or not foes:
        return []
    entry = _weapon_of_spirit(session, caster, foes) or _misty_step(session, caster, foes)
    if not entry:
        plan = plan_spell(session, caster, foes, 'bonus', power)
        entry = cast(session, caster, plan) if plan else None
    return [entry] if entry else []


def _find(caster, name, cost):
    return next((s for s in spells_of(caster.resolve_enemy())
                 if s.name.lower() == name and s.cost == cost and can_cast(caster, s)), None)


def _weapon_of_spirit(session, caster, foes):
    """Spiritual Weapon: call it, or move it and strike with it."""
    from combat.summoning import command_summon_action
    weapon = next((p for p in session.participants.filter(is_active=True) if p.is_spell_object()
                   and (p.feature_uses or {}).get('summoned_by') == caster.pk), None)
    if weapon is None:
        spell = _find(caster, 'spiritual weapon', 'bonus')
        near = _in_reach(caster, foes, _rule('spiritual weapon')) if spell and not caster.is_concentrating else []
        return cast(session, caster, Plan(spell, 0, near[:1], None, None)) if near else None
    foe = min(foes, key=weapon.get_distance_to)
    speed = (weapon.feature_uses or {}).get('speed', 20)
    if weapon.get_distance_to(foe) > 5:
        path = lasting_spells.straight_path(
            weapon.position_x, weapon.position_y, foe.position_x, foe.position_y)[:speed // 5 + 1]
        weapon.position_x, weapon.position_y = path[-1]
        weapon.save(update_fields=['position_x', 'position_y'])
    done = command_summon_action(session, caster, weapon, 'attack', target=foe, is_dm_override=True)
    caster.bonus_action_used = True
    caster.save(update_fields=['bonus_action_used'])
    foe.refresh_from_db()
    if not done.get('success'):
        return None
    return {'type': 'special_action', 'attacker': caster.get_name(), 'action_name': 'Spiritual Weapon',
            'message': done['message']}


def _misty_step(session, caster, foes):
    """Get away from a foe next to it, or, for a creature that fights up close, get next to one."""
    from combat.battlefield import is_tile_solid
    from combat.combat_ai import _determine_archetype
    from combat.models import CombatAction
    spell = _find(caster, 'misty step', 'bonus')
    if not spell or not _has_map(caster, *foes) or caster.grappled_by_id:
        return None
    nearest = min(caster.get_distance_to(t) for t in foes)
    flees = _determine_archetype(caster) in ('caster', 'sniper') and caster.resolve_enemy().size not in ('H', 'G')
    if flees and nearest > 5 or not flees and nearest <= caster.get_reach() + caster.speed:
        return None
    start = caster.position_x, caster.position_y
    body = [(x - start[0], y - start[1]) for x, y in caster.get_occupied_cells()]
    taken = {tuple(cell) for p in session.participants.filter(is_active=True, current_hp__gt=0).exclude(pk=caster.pk)
             if not p.is_spell_object() for cell in p.get_occupied_cells()}

    def free(x, y):
        return all(0 <= x + dx <= 45 and 0 <= y + dy <= 35 and (x + dx, y + dy) not in taken
                   and not is_tile_solid(session.pk, (x + dx) // 5, (y + dy) // 5) for dx, dy in body)

    def nearest_foe(place):
        return min(max(abs(t.position_x - place[0]), abs(t.position_y - place[1])) for t in foes)

    places = [(x, y) for x in range(max(0, start[0] - 30), min(45, start[0] + 30) + 1, 5)
              for y in range(max(0, start[1] - 30), min(35, start[1] + 30) + 1, 5) if free(x, y)]
    if not places:
        return None
    best = (max if flees else min)(places, key=nearest_foe)
    if best == start or (nearest_foe(best) <= 5 if flees else nearest_foe(best) >= nearest):
        return None
    caster.position_x, caster.position_y = best
    caster.bonus_action_used = True
    _spend(caster, spell)
    caster.save(update_fields=['position_x', 'position_y', 'bonus_action_used', 'feature_uses'])
    text = f"✨ {caster.get_name()} casts Misty Step and appears {'out of reach' if flees else 'next to its prey'}."
    CombatAction.objects.create(
        combat_session=session, actor=caster, action_type='spell', attack_name='Misty Step',
        round_number=session.current_round, turn_number=session.current_turn_index, description=text)
    return {'type': 'special_action', 'attacker': caster.get_name(), 'action_name': 'Misty Step', 'message': text}


# ---------------------------------------------------------------------------
# Reactions
# ---------------------------------------------------------------------------

def _ready_to_react(monster, name):
    if monster.participant_type != 'enemy' or not monster.can_use_reaction() or monster.is_incapacitated() \
            or lasting_spells.stays_out(monster):
        return None
    return _find(monster, name, 'reaction')


def shield_ready(monster):
    """The monster's Shield spell if it can cast it now, or None."""
    return _ready_to_react(monster, 'shield')


def spend_reaction_spell(monster, spell):
    _spend(monster, spell)
    monster.save(update_fields=['feature_uses'])


def counterspell(session, caster, spell_level):
    """The monster that answers a hero's spell with Counterspell, or None. It lets weak spells pass."""
    if caster.participant_type != 'character' or (spell_level or 0) < 3:
        return None
    for monster in session.participants.filter(participant_type='enemy', is_active=True, current_hp__gt=0):
        spell = _ready_to_react(monster, 'counterspell')
        if spell and not monster.has_condition('blinded') and not caster.has_condition('invisible') \
                and (not _has_map(monster, caster) or monster.get_distance_to(caster) <= 60):
            spend_reaction_spell(monster, spell)
            return {'participant_id': monster.pk, 'slot_level': 3}
    return None
