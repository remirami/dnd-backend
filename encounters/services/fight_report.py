"""Simulates a fight many times and explains how it goes."""
from collections import Counter

from characters.models import Character
from combat.monster_spells import CONTROL, spells_of
from encounters.services import combatants
from encounters.services.fight_simulator import Simulation

MAX_REMARKS = 6
DISABLING = {'paralyzed': 'paralyze', 'stunned': 'stun', 'petrified': 'petrify', 'unconscious': 'knock out',
             'charmed': 'charm', 'incapacitated': 'incapacitate', 'frightened': 'frighten', 'blinded': 'blind',
             'restrained': 'restrain'}


def simulate(heroes, extra, monsters, fights=None, rng=None):
    """
    `heroes` are saved characters, `extra` (class name, level) pairs, `monsters` (enemy, count) pairs.
    """
    heroes = Character.objects.filter(pk__in=[h.pk for h in heroes]).order_by('id').select_related(
        'stats', 'character_class').prefetch_related(
        'class_levels__character_class', 'features', 'resistances__damage_type', 'spells')
    party, about = [], []
    for hero in heroes:
        party.append(combatants.saved_hero(hero))
        about.append({'level': sum(c.level for c in hero.class_levels.all()) or hero.level,
                      'class': hero.character_class.name.lower(), 'typical': False})
    for name, (class_name, level) in zip(_typical_names(extra), extra):
        party.append(combatants.typical_hero(class_name, level, name))
        about.append({'level': level, 'class': class_name, 'typical': True})
    for row, hero in enumerate(party):
        hero.row = row

    foes = []
    for row, (enemy, count) in enumerate(monsters):
        for _ in range(count):
            foe = combatants.monster(enemy)
            foe.row = row
            foes.append(foe)
    simulation = Simulation(party, foes, rng)
    simulation.run(*([fights] if fights else []))
    return _report(simulation, about, monsters)


def _typical_names(extra):
    """'Wizard', or 'Wizard 1' and 'Wizard 2' if there are more."""
    total, seen = Counter(c for c, _ in extra), Counter()
    for class_name, _ in extra:
        seen[class_name] += 1
        yield class_name.title() + (f' {seen[class_name]}' if total[class_name] > 1 else '')


def _ratio(part, whole, digits=1):
    return round(part / whole, digits) if whole else None


def _percent(part, whole):
    return round(100 * part / whole) if whole else None


def _report(simulation, about, monsters):
    fights = simulation.fights
    kinds = [next(m for m in simulation.monsters if m.row == row) for row in range(len(monsters))]
    report = {
        'fights': fights,
        'win_rate': _percent(simulation.wins, fights),
        'margin': simulation.margin,
        'undecided': _percent(fights - simulation.wins - simulation.losses, fights),
        'rounds': _ratio(simulation.rounds, fights),
        'heroes': [{
            'name': hero.name, **facts,
            'damage': _ratio(sum(tally.dealt), tally.turns),
            'hit_chance': _percent(tally.landed, tally.tries),
            'taken': _ratio(tally.taken, fights),
            'healed': _ratio(tally.healed, fights),
            'drops': _percent(tally.fights_dropped, fights),
            'damage_to': [_ratio(dealt, turns) for dealt, turns in zip(tally.dealt, tally.turns_on)],
        } for hero, facts, tally in zip(simulation.heroes, about, simulation.hero_tally)],
        'monsters': [{
            'name': kind.name, 'count': count,
            'damage': _ratio(sum(tally.dealt), tally.turns),
            'hit_chance': _percent(tally.landed, tally.tries),
            'rounds_up': _ratio(tally.rounds_up, fights * count),
            'knockouts': _ratio(tally.took_out, fights, 2),
            'damage_to': [_ratio(dealt, turns) for dealt, turns in zip(tally.dealt, tally.turns_on)],
        } for kind, (_, count), tally in zip(kinds, monsters, simulation.monster_tally)],
    }
    report['remarks'] = _remarks(simulation, report, kinds, monsters)
    return report


# ---------------------------------------------------------------------------
# Why
# ---------------------------------------------------------------------------

def _the(name, count):
    if count == 1:
        return f'The {name}'
    return f'The {count} {name}s' if not name.endswith(('s', 'x', 'f')) else f'The {name} group'


def _strength(option):
    return option.count * option.targets * sum(d * (s + 1) / 2 + b for d, s, b, _ in option.parts)


def _favourites(hero):
    """What the hero would mostly fight with if nothing resisted it."""
    result = []
    if hero.routines:
        result.append(max(hero.routines, key=lambda r: sum(map(_strength, r)))[0])
    top = max((s.slot for s in hero.known_spells), default=0)
    best = [s for s in hero.known_spells if s.slot == top]
    if best:
        result.append(max(best, key=_strength))
    return result


def _whose(hero):
    return f"{hero.name}'" if hero.name.endswith('s') else f"{hero.name}'s"


def _matchups(simulation, kinds, counts):
    """Which favourites a monster shrugs off, and which options hurt it more."""
    immune, resistant, vulnerable = [], [], []
    for kind, count in zip(kinds, counts):
        for hero in simulation.heroes:
            for option in _favourites(hero):
                shares = {kind.resists.get(damage_type) for *_, damage_type in option.parts}
                verb = 'is' if count == 1 or _the(kind.name, count).endswith('group') else 'are'
                text = f"{_the(kind.name, count)} {verb} {{}} {_whose(hero)} {option.name}."
                if shares == {'immunity'}:
                    immune.append(text.format('immune to'))
                elif shares <= {'immunity', 'resistance'}:
                    resistant.append(text.format('resistant to'))
            weak = [o for o in [*(o for r in hero.routines for o in r), *hero.known_spells]
                    if any(kind.resists.get(damage_type) == 'vulnerability' for *_, damage_type in o.parts)]
            if weak:
                option = max(weak, key=_strength)
                verb = 'is' if count == 1 or _the(kind.name, count).endswith('group') else 'are'
                vulnerable.append(
                    f'{_the(kind.name, count)} {verb} vulnerable to {_whose(hero)} {option.name}.')
    return immune[:2] + vulnerable[:2] + resistant[:1]


def _disables(enemy):
    """What the monster does to heroes that the simulation leaves out."""
    conditions = {c.name.lower() for a in enemy.actions.all() for c in a.conditions_inflicted.all()}
    verbs = [verb for condition, verb in DISABLING.items() if condition in conditions]
    if not verbs and any(s.name.lower() in CONTROL for s in spells_of(enemy)):
        return 'take heroes out of the fight with its spells'
    return f'{verbs[0]} heroes' if verbs else None


def _remarks(simulation, report, kinds, monsters):
    counts = [count for _, count in monsters]
    remarks = []

    left_out = [(enemy.name, what) for enemy, _ in monsters if (what := _disables(enemy))]
    if left_out:
        name, what = left_out[0]
        others = f' The same goes for {" and ".join(n for n, _ in left_out[1:3])}.' if left_out[1:] else ''
        remarks.append(f'The {name} can {what}. The simulation leaves that out, so expect a harder fight.{others}')

    # Say so before the player wonders about a hero who hardly does anything
    for hero in simulation.heroes:
        if hero.is_unarmed and not hero.known_spells and not hero.cantrips:
            remarks.append(f'{hero.name} has no weapon equipped and no attack spells ready, so they only punch.')

    remarks += _matchups(simulation, kinds, counts)

    for kind in kinds:
        if kind.regeneration:
            stops = ' or '.join(kind.regeneration_stops)
            remarks.append(f'The {kind.name} regains {kind.regeneration} hit points every turn'
                           + (f', unless it takes {stops} damage.' if stops else '.'))

    if len(kinds) > 1:
        total = sum(m['knockouts'] for m in report['monsters'])
        worst = max(range(len(kinds)), key=lambda i: report['monsters'][i]['knockouts'])
        if total >= 0.5 and report['monsters'][worst]['knockouts'] > total * 0.6:
            remarks.append(f'{_the(kinds[worst].name, counts[worst])} cause most of the knockouts.'
                           if counts[worst] > 1 else f'The {kinds[worst].name} causes most of the knockouts.')

    heroes = sorted(report['heroes'], key=lambda h: -h['drops'])
    if heroes[0]['drops'] >= 30 and (len(heroes) == 1 or heroes[0]['drops'] >= heroes[1]['drops'] + 10):
        remarks.append(f"{heroes[0]['name']} goes down in {heroes[0]['drops']}% of the fights"
                       + (', more than anyone else.' if len(heroes) > 1 else '.'))
    for hero in report['heroes']:
        if hero['hit_chance'] is not None and hero['hit_chance'] < 40:
            remarks.append(f"Only {hero['hit_chance']}% of {hero['name']}'s attacks and spells land.")
            break
    return remarks[:MAX_REMARKS]
