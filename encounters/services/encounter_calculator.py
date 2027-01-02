"""
Encounter calculator: suggests monsters for a party and rates a fight, with the XP budgets of SRD 5.2.1
(Gameplay Toolbox, Combat Encounters). It knows nothing about fights that are being played, so that any
page can use it.
"""
import json
import random
from functools import lru_cache
from pathlib import Path

from django.conf import settings

from bestiary.models import Enemy
from campaigns.utils import CR_TO_XP
from encounters.services.monster_groups import GROUPS, NOT_SUGGESTED

DIFFICULTIES = ('low', 'moderate', 'high')
# XP budget per character: low, moderate, high
XP_BUDGETS = {
    1: (50, 75, 100), 2: (100, 150, 200), 3: (150, 225, 400), 4: (250, 375, 500), 5: (500, 750, 1100),
    6: (600, 1000, 1400), 7: (750, 1300, 1700), 8: (1000, 1700, 2100), 9: (1300, 2000, 2600),
    10: (1600, 2300, 3100), 11: (1900, 2900, 4100), 12: (2200, 3700, 4700), 13: (2600, 4200, 5400),
    14: (2900, 4900, 6200), 15: (3300, 5400, 7800), 16: (3800, 6100, 9800), 17: (4500, 7200, 11700),
    18: (5000, 8700, 14200), 19: (5500, 10700, 17200), 20: (6400, 13200, 22000),
}
STYLES = {
    'boss': 'One boss',
    'boss_and_helpers': 'Boss with helpers',
    'group': 'Small group',
    'horde': 'Many monsters',
}
MAX_MONSTERS = 10


class Monster:
    """What the calculator needs to know about a monster."""

    def __init__(self, enemy):
        self.enemy, self.name, self.type = enemy, enemy.name, enemy.creature_type
        self.rating = enemy.challenge_rating
        self.xp, self.cr = xp_of(self.rating), cr_value(self.rating)
        self.is_legendary = enemy.name in _official()['legendary']


def cr_value(rating):
    top, _, bottom = str(rating).partition('/')
    return int(top) / int(bottom or 1)


def xp_of(rating):
    """The XP for a challenge rating, or None if it isn't one."""
    # CR 0 is worth 0 or 10 XP. Count the 10, so that a crowd of them isn't free
    return 10 if str(rating) == '0' else CR_TO_XP.get(str(rating))


@lru_cache(maxsize=1)
def _official():
    path = Path(settings.BASE_DIR) / 'bestiary' / 'data' / 'srd_5_2_monsters.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    monsters = data if isinstance(data, list) else data['monsters']
    return {
        'names': {m['name'] for m in monsters},
        'legendary': {m['name'] for m in monsters if m.get('legendary_actions_per_round')},
    }


def budgets(levels):
    return {name: sum(XP_BUDGETS[level][i] for level in levels) for i, name in enumerate(DIFFICULTIES)}


def difficulty_of(xp, levels):
    """'trivial', 'low', 'moderate', 'high', or 'beyond_high' for more than the rules plan for."""
    limits = budgets(levels)
    if xp * 2 <= limits['low']:
        return 'trivial'
    return next((name for name in DIFFICULTIES if xp <= limits[name]), 'beyond_high')


def party_level(levels):
    return sum(levels) / len(levels)


def rate(levels, ratings):
    """How hard monsters with these challenge ratings are for heroes of these levels."""
    known = [r for r in ratings if xp_of(r) is not None]
    xp = sum(xp_of(r) for r in known)
    return {
        'budgets': budgets(levels),
        'total_xp': xp,
        'difficulty': difficulty_of(xp, levels) if known else None,
        'unrated': len(ratings) - len(known),
        'above_level': sorted({str(r) for r in known if cr_value(r) > party_level(levels)}, key=cr_value),
        'many_monsters': len(ratings) > 2 * len(levels),
    }


def _highest_cr(level, is_boss):
    """A creature above the party's level may take a hero out in one action, so only bosses are, a little."""
    if not is_boss:
        return level
    return level + (3 if level >= 5 else 2 if level >= 3 else 1)


def _monsters(level, creature_type):
    enemies = Enemy.objects.filter(name__in=_official()['names'] - NOT_SUGGESTED, stats__isnull=False)
    if creature_type:
        enemies = enemies.filter(creature_type=creature_type)
    else:
        # Good creatures are rarely enemies
        enemies = enemies.exclude(alignment__in=['LG', 'NG', 'CG'])
    monsters = {}
    for enemy in enemies.exclude(challenge_rating='0').order_by('pk'):
        if xp_of(enemy.challenge_rating) and cr_value(enemy.challenge_rating) <= _highest_cr(level, True):
            monsters.setdefault(enemy.name, Monster(enemy))
    return monsters


def _counts(style, heroes):
    """The fewest and most monsters for a style. More than two per hero is swingy, so that's the limit."""
    most = min(MAX_MONSTERS, max(2, 2 * heroes))
    return {
        'boss': (1, 1),
        'boss_and_helpers': (2, most),
        'group': (2, max(2, min(heroes, most))),
        'horde': (min(heroes + 1, most), most),
    }[style]


def _pairs(style, group, level):
    """(one kind, another kind or None) that can make up a fight of this style."""
    ordinary = [m for m in group if m.cr <= _highest_cr(level, False) and not m.is_legendary]
    if style == 'boss_and_helpers':
        return [(boss, helper) for boss in group for helper in ordinary if helper.xp * 2 <= boss.xp]
    return [(a, b) for a in ordinary for b in [None, *ordinary] if b is None or a.xp > b.xp]


def _fights(style, group, level, heroes, low, high):
    """Every fight of this style from one group of monsters that costs more than low and at most high."""
    fewest, most = _counts(style, heroes)
    if style == 'boss':
        return [[(m, 1)] for m in group if low < m.xp <= high]
    fights = []
    for lead, other in _pairs(style, group, level):
        if other is None:
            fights += [[(lead, n)] for n in range(fewest, most + 1) if low < n * lead.xp <= high]
            continue
        # A boss is alone at the top and costs at least 40% of the budget
        if style == 'boss_and_helpers' and lead.xp < 0.4 * high:
            continue
        for leads in range(1, 2 if style == 'boss_and_helpers' else most):
            for others in range(max(1, fewest - leads), most - leads + 1):
                if low < leads * lead.xp + others * other.xp <= high:
                    fights.append([(lead, leads), (other, others)])
    return fights


def _xp(fight):
    return sum(monster.xp * count for monster, count in fight)


def _pick(style, groups, used, *limits):
    """One fight of this style that isn't like the ones already picked."""
    # The best fights pair one kind of creature with another, but a pack of one kind is fine too
    pairs_first = random.random() < 0.75
    for group in sorted(groups, key=lambda g: (style != 'boss' and (len(g) > 1) != pairs_first, random.random())):
        fights = [f for f in _fights(style, group, *limits) if frozenset(m.name for m, _ in f) not in used
                  and f[0][0].name not in used]
        if fights:
            # Spend most of the budget, and mix two kinds of monsters more often than not
            return random.choices(fights, [(_xp(f) / limits[-1]) ** 4 * (3 if len(f) > 1 else 1) for f in fights])[0]
    return None


def fight_within(levels, budget, creature_types, is_boss=False):
    """
    One fight for heroes of these levels that costs at most `budget` XP and as much of it as possible, as a list
    of (enemy, count). Empty if even the cheapest monster of these types costs more.
    """
    level, monsters = party_level(levels), {}
    for creature_type in creature_types:
        monsters.update({name: m for name, m in _monsters(level, creature_type).items()
                         if m.enemy.alignment not in ('LG', 'NG', 'CG')})
    grouped = [[monsters[name] for name in group if name in monsters] for group in GROUPS]
    groups = [g for g in grouped if len(g) > 1] + [[m] for m in monsters.values()]
    styles = ['boss', 'boss_and_helpers'] if is_boss else ['group', 'horde', 'boss_and_helpers']
    for least in (0.75, 0.5, 0.2, 0):
        for style in [*random.sample(styles, len(styles)), 'boss', 'group']:
            fight = _pick(style, groups, set(), level, len(levels), least * budget, budget)
            if fight:
                return [(monster.enemy, count) for monster, count in fight]
    return []


def suggest(levels, difficulty='moderate', style=None, creature_type=None, count=5):
    """Up to `count` different fights that have this difficulty for heroes of these levels."""
    limits, level = budgets(levels), party_level(levels)
    high = limits[difficulty]
    # More than the budget of an easier fight, or it would be that easier fight
    place = DIFFICULTIES.index(difficulty)
    low = limits[DIFFICULTIES[place - 1]] if place else high / 2

    monsters = _monsters(level, creature_type)
    grouped = [[monsters[name] for name in group if name in monsters] for group in GROUPS]
    groups = [g for g in grouped if len(g) > 1] + [[m] for m in monsters.values()]
    # Against one hero, "many" monsters are two, just like a small group
    mixed = [name for name in STYLES if name != 'horde' or len(levels) > 1]
    styles = [style] if style else random.sample(mixed, len(mixed))

    fights, used = [], set()
    while styles and len(fights) < count:
        current = styles.pop(0)
        fight = _pick(current, groups, used, level, len(levels), low, high)
        if fight:
            fights.append((current, fight))
            used |= {frozenset(m.name for m, _ in fight), fight[0][0].name}
            styles.append(current)
    return [_describe(current, fight, high, level, difficulty) for current, fight in fights]


def _describe(style, fight, budget, level, difficulty):
    return {
        'style': style,
        'style_label': STYLES[style],
        'difficulty': difficulty,
        'total_xp': _xp(fight),
        'budget_used': round(100 * _xp(fight) / budget),
        'monsters': [{
            'enemy_id': monster.enemy.pk,
            'name': monster.name,
            'count': count,
            'challenge_rating': monster.rating,
            'creature_type': monster.type,
            'xp': monster.xp,
            'above_level': monster.cr > level,
            'dangerous_spells': has_dangerous_spells(monster.enemy),
        } for monster, count in fight],
    }


def has_dangerous_spells(enemy):
    """Whether it casts spells that can turn a fight, which its challenge rating may not show."""
    from combat.monster_spells import is_devastating, spells_of
    return any(is_devastating(spell) for spell in spells_of(enemy))
