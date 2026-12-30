"""
Spells that keep creatures, attacks or spells on one side: walls, and the Antilife Shell.

A wall stands straight along the tiles of the battlefield. Its spell data holds 'toward', the direction
that points away from its caster's side, and 'wall', its length in feet. The website draws it from the same data.
"""
import random

from bestiary.models import Condition
from combat.utils import calculate_damage

COLUMNS, ROWS = 10, 8
BARRIERS = ('wall of force', 'prismatic wall', 'antilife shell')
PRISMATIC_DAMAGE = ('fire', 'acid', 'lightning', 'poison', 'cold')


def direction(caster, x, y, choice=None):
    """Which way a wall at (x, y) faces: 'across' the caster's line of sight, or 'along' it."""
    dx, dy = x - caster.position_x, y - caster.position_y
    faces_sideways = abs(dx) >= abs(dy)
    if choice == 'along':
        faces_sideways = not faces_sideways
    if faces_sideways:
        return [1 if dx >= 0 else -1, 0]
    return [0, 1 if dy >= 0 else -1]


def in_wall(center, toward, length, x, y, beyond=0, before=0):
    """Whether a tile is in the wall, or up to `beyond` feet behind it or `before` feet in front of it."""
    dx, dy = x - center[0], y - center[1]
    depth = dx * toward[0] + dy * toward[1]
    return abs(dx * toward[1] - dy * toward[0]) <= length / 2 and -before <= depth <= beyond


def _barriers(session):
    from combat.lasting_spells import _areas
    return _areas(session).filter(spell__name__in=BARRIERS).select_related('caster')


def _is_living(creature):
    return (creature.get_creature_type() or '').lower() not in ('construct', 'undead')


def blocked_cells(session, mover, willing=True):
    """The (column, row) tiles that spells keep the mover out of. `willing` is False if something pushes it."""
    from combat.lasting_spells import _covers, _is_in
    cells = set()
    for area in _barriers(session):
        name = area.spell['name']
        if name == 'antilife shell' and (mover.pk == area.caster_id or not _is_living(mover)):
            continue
        # It can be walked through, but no monster is foolish enough
        if name == 'prismatic wall' and not (
                willing and mover.participant_type == 'enemy' != area.caster.participant_type):
            continue
        if _is_in(area, mover):
            continue
        cells |= {(c, r) for c in range(COLUMNS) for r in range(ROWS) if _covers(area, c * 5, r * 5)}
    return cells


def crosses(cells, path, tiles=1):
    """Whether a creature that is `tiles` wide goes through one of the cells on its path."""
    return bool(cells) and any(
        (x // 5 + ox, y // 5 + oy) in cells for x, y in path for ox in range(tiles) for oy in range(tiles))


def barrier_between(attacker, target, is_melee=False):
    """The name of the spell that keeps the attacker's attack or spell from the target, or None."""
    from combat.battlefield import get_line_tiles
    from combat.lasting_spells import _covers, _has_map, _is_in
    if attacker.pk == target.pk:
        return None
    session = attacker.combat_session
    areas = list(_barriers(session))
    if not areas or not _has_map(session):
        return None
    start = (attacker.position_x // 5, attacker.position_y // 5)
    ends = [(x // 5, y // 5) for x, y in target.get_occupied_cells()]
    for area in areas:
        if area.spell['name'] == 'antilife shell':
            if (is_melee and attacker.pk != area.caster_id and _is_living(attacker)
                    and attacker.get_distance_to(target) <= 5  # further away it has Reach, which gets through
                    and _is_in(area, attacker) != _is_in(area, target)):
                return area.spell['title']
        elif all(any(_covers(area, c * 5, r * 5) for c, r in [*get_line_tiles(*start, *end), end]) for end in ends):
            return area.spell['title']
    return None


def creature_in_the_way(session, caster, x, y, choice, length):
    """Why a Prismatic Wall can't stand there, or None. By the rules the spell would be wasted."""
    toward = direction(caster, x, y, choice)
    for creature in session.participants.filter(is_active=True, current_hp__gt=0):
        if not creature.is_spell_object() and any(
                in_wall((x, y), toward, length, *cell) for cell in creature.get_occupied_cells()):
            return f"The Prismatic Wall can't stand in the space of {creature.get_name()}. Aim it at free tiles."
    return None


def make_room(session, area):
    """A Wall of Force doesn't stand in a creature: it pushes it to one side."""
    from combat.lasting_spells import _is_in, push
    toward = area.spell['toward']
    for creature in session.participants.filter(is_active=True, current_hp__gt=0):
        for way in (toward, [-part for part in toward]):
            if not creature.is_spell_object() and _is_in(area, creature):
                push(session, creature, way, 5 * creature.get_size_dimensions()['tiles'], force=True)


def shell_moved(session, area, before):
    """An Antilife Shell ends when its caster forces it onto a creature. `before` are the ids of those inside."""
    from combat.lasting_spells import _is_in, _log, lose_concentration
    for creature in session.participants.filter(is_active=True, current_hp__gt=0).exclude(pk=area.caster_id):
        if creature.pk not in before and not creature.is_spell_object() and _is_living(creature) and _is_in(area, creature):
            _log(session, area.caster, f'The Antilife Shell reaches {creature.get_name()} and ends.')
            lose_concentration(area.caster)
            return


# ---------------------------------------------------------------------------
# Prismatic Wall
# ---------------------------------------------------------------------------

def _give(session, area, creature, condition, layer, **more):
    """A condition from the Prismatic Wall. Each layer counts by itself."""
    from combat.lasting_spells import _save, _uses, effects_on
    found = Condition.objects.filter(name__iexact=condition).first() or Condition.objects.create(name=condition)
    if not creature.apply_condition(found):
        return False
    name = f'prismatic wall ({layer})'
    _uses(creature)['spell_effects'] = [e for e in effects_on(creature) if e['spell'] != name] + [{
        'spell': name, 'name': 'Prismatic Wall', 'caster': area.caster_id, 'dc': area.spell['dc'],
        'concentration': False, 'conditions': [condition], 'round': session.current_round, 'until': None, **more}]
    _save(creature)
    return True


def dazzle(session, creature):
    """Whoever starts its turn within 20 feet of the wall can be blinded for a minute."""
    from combat.lasting_spells import _areas_named, _can_affect, _center, _log, roll_save
    for area in _areas_named(session, 'prismatic wall'):
        if creature.has_condition('blinded') or not _can_affect(area, creature) or not any(
                in_wall(_center(area), area.spell['toward'], area.spell['wall'] + 40, x, y, 20, 20)
                for x, y in creature.get_occupied_cells()):
            continue
        saved, text = roll_save(creature, 'CON', area.spell['dc'], magic=True)
        blinded = not saved and _give(session, area, creature, 'blinded', 'light', until=session.current_round + 10)
        _log(session, creature, f"{creature.get_name()} {text} against the light of the Prismatic Wall"
             f"{' and is blinded' if blinded else ''}.")


def pass_layers(session, area, creature):
    """The seven layers of the wall, one after the other."""
    from combat.lasting_spells import _hurt, _log, damage_share, roll_save
    dc, total = area.spell['dc'], 0
    for damage_type in PRISMATIC_DAMAGE:
        saved, _ = roll_save(creature, 'DEX', dc, magic=True)
        amount = calculate_damage('12d6')[0]
        _hurt(creature, int(amount * damage_share(creature, 'DEX', saved, True)), damage_type)
        total += creature.last_damage_dealt
        if creature.current_hp <= 0:
            break
    line = f'{creature.get_name()} goes through the layers of the Prismatic Wall and takes {total} damage'
    if creature.current_hp > 0:
        if not roll_save(creature, 'DEX', dc, magic=True)[0] and _give(
                session, area, creature, 'restrained', 'indigo', save='end', ability='CON', counts='petrified'):
            line += ', is restrained'
        if not roll_save(creature, 'DEX', dc, magic=True)[0] and _give(session, area, creature, 'blinded', 'violet', violet=True):
            line += ', is blinded'
    _log(session, creature, f'{line}.', damage=total)


def violet(session, creature, effect):
    """At the start of the caster's turn, a creature that the violet layer blinded sees again or is gone."""
    from combat.lasting_spells import _log, _save, _take_off, _uses, effects_on, roll_save
    saved, text = roll_save(creature, 'WIS', effect['dc'], magic=True)
    _take_off(creature, effect)
    line = f'{creature.get_name()} {text} against the violet layer'
    if saved:
        _log(session, creature, f'{line} and sees again.')
        return
    _log(session, creature, f'{line} and vanishes to another plane.')
    if creature.character:
        _uses(creature)['spell_effects'] = [*effects_on(creature), {
            **effect, 'spell': 'prismatic wall (gone)', 'conditions': [], 'violet': False, 'away': 'is on another plane'}]
        _save(creature)
    else:
        creature.current_hp, creature.is_active = 0, False
        creature.save(update_fields=['current_hp', 'is_active'])


# ---------------------------------------------------------------------------
# Animate Objects
# ---------------------------------------------------------------------------

def is_animated_object(creature):
    return (getattr(creature, 'feature_uses', None) or {}).get('spell_name') == 'Animate Objects'


def objects_to_animate(modifier, size):
    """How many objects of a size the caster can animate: a Large one counts as two, a Huge one as three."""
    return max(1, max(1, modifier) // {'large': 2, 'huge': 3}.get(size, 1))


def free_tile(session, x, y, tiles=1, ignore=None, only=None):
    """The free place nearest to (x, y), or None."""
    from combat.battlefield import is_tile_solid
    taken = {tuple(cell) for p in session.participants.filter(is_active=True, current_hp__gt=0).exclude(
        pk=getattr(ignore, 'pk', None)) for cell in p.get_occupied_cells()}
    places = [(c * 5, r * 5) for c in range(COLUMNS - tiles + 1) for r in range(ROWS - tiles + 1)]
    random.shuffle(places)
    places = [p for p in places if all(
        (p[0] + ox * 5, p[1] + oy * 5) not in taken and not is_tile_solid(session.pk, p[0] // 5 + ox, p[1] // 5 + oy)
        for ox in range(tiles) for oy in range(tiles)) and (only is None or only(p))]
    return min(places, key=lambda p: max(abs(p[0] - x), abs(p[1] - y)), default=None)
