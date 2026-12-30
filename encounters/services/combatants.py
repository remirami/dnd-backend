"""
Turns heroes and monsters into Combatants for the fight simulator.

Saved characters and monsters bring their own numbers. A hero added by level gets those of a typical
SRD 5.2 hero of that class.
"""
import re
from functools import lru_cache

from campaigns.utils import calculate_spell_slots, get_spellcasting_ability
from combat.class_resources import martial_arts_die, rage_uses, second_wind_uses
from combat.feats_and_invocations import has_eldritch_invocation
from combat.models import CombatParticipant
from combat.monster_spells import DAILY_USES, SPELLCASTING, is_devastating, spells_of
from combat.spell_rules import SPELL_RULES, get_cantrip_multiplier, scale_cantrip_damage, scale_upcast_spell_damage
from encounters.services.fight_simulator import Combatant, Healing, Option
from spells.srd_spells import load_srd_spells

ABILITIES = ('STR', 'DEX', 'CON', 'INT', 'WIS', 'CHA')
# Spells that go on, by what it takes to repeat them, and how many foes they usually catch
SUSTAINED = {
    'spirit guardians': ('free', 2), 'moonbeam': ('free', 1), 'conjure animals': ('free', 1),
    'insect plague': ('free', 3), 'cloudkill': ('free', 2), 'phantasmal killer': ('free', 1),
    'wall of fire': ('free', 1), 'conjure celestial': ('free', 2), 'incendiary cloud': ('free', 3),
    'spiritual weapon': ('bonus', 1), 'flaming sphere': ('bonus', 1),
    'call lightning': ('action', 1), 'sunbeam': ('action', 2), 'flame blade': ('action', 1),
    'vampiric touch': ('action', 1), 'arcane sword': ('bonus', 1),
}
CONCENTRATION_AT_ONCE = {'mind spike'}
HEALING = ('healing word', 'cure wounds', 'mass healing word', 'mass cure wounds', 'heal')
MARKS = {'hex': 'necrotic', "hunter's mark": 'force'}
CASTERS = ('bard', 'cleric', 'druid', 'sorcerer', 'warlock', 'wizard')
IN_FRONT = {'barbarian', 'cleric', 'fighter', 'monk', 'paladin'}
# The Fiend, the only SRD patron, adds what most warlocks fight with
FIEND_SPELLS = ('burning hands', 'scorching ray', 'fireball', 'wall of fire', 'insect plague')

# Typical heroes: hit die, saves, weapon (name, dice, sides, damage type, melee), Armor Class by level
TYPICAL = {
    'barbarian': (12, 'STR CON', ('Greataxe', 1, 12, 'slashing', True), {1: 14, 4: 15, 12: 16}),
    'bard': (8, 'DEX CHA', ('Rapier', 1, 8, 'piercing', True), {1: 13, 4: 14, 12: 15}),
    'cleric': (8, 'WIS CHA', ('Mace', 1, 6, 'bludgeoning', True), {1: 18, 5: 19, 9: 20}),
    'druid': (8, 'INT WIS', ('Quarterstaff', 1, 6, 'bludgeoning', True), {1: 15, 5: 16}),
    'fighter': (10, 'STR CON', ('Greatsword', 2, 6, 'slashing', True), {1: 17, 5: 18, 9: 19}),
    'monk': (8, 'STR DEX', ('Quarterstaff', 1, 6, 'bludgeoning', True), {1: 15, 4: 16, 8: 17, 12: 18, 16: 20}),
    'paladin': (10, 'WIS CHA', ('Longsword', 1, 8, 'slashing', True), {1: 18, 5: 19, 9: 20}),
    'ranger': (10, 'STR DEX', ('Longbow', 1, 8, 'piercing', False), {1: 14, 4: 16, 8: 17}),
    'rogue': (8, 'DEX INT', ('Shortsword', 1, 6, 'piercing', True), {1: 14, 4: 16, 8: 17}),
    'sorcerer': (6, 'CON CHA', None, {1: 13, 3: 15}),
    'warlock': (8, 'WIS CHA', None, {1: 13, 4: 14, 8: 15}),
    'wizard': (6, 'INT WIS', None, {1: 15}),
}
CLASSES = tuple(TYPICAL)
MAIN_ABILITY = {
    'barbarian': 'STR', 'fighter': 'STR', 'paladin': 'STR', 'monk': 'DEX', 'ranger': 'DEX', 'rogue': 'DEX',
    **{name: get_spellcasting_ability(name) for name in CASTERS},
}
HEAVY_ARMOR = {'fighter', 'paladin', 'cleric'}
# The stat blocks that the game imports leave these limits out: uses a day, so once per fight
ONCE_A_FIGHT = {('vrock', 'stunning screech'), ('sphinx of valor', 'third roar')}
# Actions that need something the simulation leaves out
NEEDS_SETUP = re.compile(r'Prone condition\.|Grappled by|Charmed by|has the Grappled', re.IGNORECASE)


def by_level(table, level):
    return table[max(start for start in table if start <= level)]


def parse_damage(formula, kind=None):
    """'2d6+3 fire' as (2, 6, 3, 'fire'). `kind` is for formulas that don't name a damage type."""
    text = str(formula or '')
    dice = re.search(r'(\d+)d(\d+)', text)
    rest = text.replace(dice[0], '', 1) if dice else text
    bonus = re.search(r'([+-]?)\s*(\d+)', rest)
    named = re.search(r'[a-z]{4,}', rest.lower())
    return (int(dice[1]) if dice else 0, int(dice[2]) if dice else 0,
            int(bonus[1] + bonus[2]) if bonus else 0, kind or (named[0] if named else None))


def targets_in(shape, size):
    """How many foes an area usually catches. Without positions, this can only be a guess."""
    if shape in ('line', 'wall'):
        return 2
    if shape == 'cone':
        return 2 if size < 60 else 3 if size < 90 else 4
    if shape == 'cube':
        return 2 if size < 30 else 3
    return 1 if size < 10 else 2 if size < 20 else 3 if size < 40 else 5


# ---------------------------------------------------------------------------
# Spells
# ---------------------------------------------------------------------------

@lru_cache
def _official_spells():
    return {s['name'].lower(): s for s in load_srd_spells()}


def spell_option(name, slot, level, to_hit, dc, modifier=0, agonizing=False):
    """A damaging spell cast with this slot (0 for a cantrip) as an Option, or None."""
    name = name.lower()
    rule, official = SPELL_RULES.get(name) or {}, _official_spells().get(name)
    if not rule.get('srd') or not official or not official['casting_time'].lower().startswith(
            ('1 action', '1 bonus action')):
        return None
    if name == 'magic missile':
        return Option(rule['name'], [(1, 4, 1, 'force')], count=2 + slot, slot=slot, is_spell=True)
    lasting = SUSTAINED.get(name)
    if not rule.get('damage') or rule.get('after_hit') or (
            rule.get('requires_concentration') and not lasting and name not in CONCENTRATION_AT_ONCE):
        return None
    kind = rule.get('damage_type') or (rule.get('damage_types') or ['force'])[0]
    base = rule['base_level']
    count, damage = 1, rule['damage']
    if name == 'eldritch blast':
        count = get_cantrip_multiplier(level)
    elif name == 'scorching ray':
        count, damage = 1 + slot, '2d6'
    elif not base:
        damage = scale_cantrip_damage(damage, level)
    else:
        damage = scale_upcast_spell_damage(name, damage, base, slot)
    parts = [parse_damage(damage, kind)]
    if rule.get('damage2'):
        parts.append(parse_damage(rule['damage2'], rule.get('damage2_type')))
    if rule.get('damage_adds_modifier') or agonizing and name == 'eldritch blast':
        dice, sides, bonus, kind = parts[0]
        parts[0] = (dice, sides, bonus + modifier, kind)
    area = rule.get('area')
    targets = lasting[1] if lasting else targets_in(area['shape'], area['size']) if area else 1
    if name in ('chain lightning', 'fire storm'):
        targets = 4
    rolls = bool(rule.get('requires_attack_roll'))
    return Option(
        rule['name'], parts, to_hit=to_hit if rolls else None, dc=None if rolls or not rule.get('save_type') else dc,
        ability=rule.get('save_type') or 'DEX', half=bool(rule.get('half_on_save')), targets=1 if rolls else targets,
        count=count, slot=slot, is_spell=True, melee=rule.get('attack_type') == 'melee_spell',
        sustained=lasting[0] if lasting else None)


def _add_spells(hero, names, slots, level, to_hit, dc, modifier, agonizing):
    """Give the hero every option that these spells are with these slots."""
    names = sorted({n.lower() for n in names})
    hero.slots = {int(slot): count for slot, count in slots.items() if count}
    for name in names:
        rule = SPELL_RULES.get(name) or {}
        base = rule.get('base_level')
        if base == 0:
            cantrip = spell_option(name, 0, level, to_hit, dc, modifier, agonizing)
            if cantrip:
                hero.routines.append([cantrip])
        elif base:
            options = [spell_option(name, slot, level, to_hit, dc, modifier) for slot in hero.slots if slot >= base]
            hero.spells += [option for option in options if option]
        if name in HEALING and rule.get('healing'):
            for slot in hero.slots:
                if slot >= base:
                    dice, sides, bonus, _ = parse_damage(scale_upcast_spell_damage(name, rule['healing'], base, slot))
                    if rule.get('healing_adds_modifier'):
                        bonus += modifier
                    hero.healing.append(Healing(rule['name'], dice, sides, bonus, slot, rule['is_bonus_action']))
        if name in MARKS:
            hero.mark = (1, 6, 0, MARKS[name])


def _mystic_arcanum(warlock_level):
    return {slot: 1 for slot, start in ((6, 11), (7, 13), (8, 15), (9, 17)) if warlock_level >= start}


# ---------------------------------------------------------------------------
# Heroes
# ---------------------------------------------------------------------------

def _add_class_features(hero, classes, modifiers, proficiency, srd_5_2, subclass):
    """What the classes of a hero add in a fight. `classes` maps class names to levels."""
    barbarian, fighter, monk = (classes.get(c, 0) for c in ('barbarian', 'fighter', 'monk'))
    paladin, ranger, rogue = (classes.get(c, 0) for c in ('paladin', 'ranger', 'rogue'))
    subclass = (subclass or '').lower()
    if barbarian and rage_uses(barbarian, srd_5_2):
        hero.rage_damage = by_level({1: 2, 9: 3, 16: 4}, barbarian)
        hero.reckless = barbarian >= 2
        if 'berserker' in subclass and barbarian >= 3:
            hero.once_a_turn = (hero.rage_damage, 6, 0, hero.routines[0][0].parts[0][3])
    if fighter:
        hero.action_surges = 2 if fighter >= 17 else 1 if fighter >= 2 else 0
        hero.second_wind, hero.second_winds = (1, 10, fighter), second_wind_uses(fighter, srd_5_2)
        if 'champion' in subclass and fighter >= 3:
            hero.crit_from = 18 if fighter >= 15 else 19
    if monk:
        dice, sides, _, _ = parse_damage(martial_arts_die(monk, srd_5_2))
        ability = max(modifiers['STR'], modifiers['DEX'])
        strike = {'parts': [(dice, sides, ability, 'bludgeoning')], 'to_hit': ability + proficiency,
                  'is_weapon': True, 'melee': True}
        attacks = 2 if monk >= 5 else 1
        hero.routines.append([Option('Unarmed Strike', count=attacks, **strike)])
        hero.bonus_attacks = [Option('Unarmed Strike', **strike)]
        if monk >= 2:
            hero.flurry = [Option('Flurry of Blows', count=3 if srd_5_2 and monk >= 10 else 2, **strike)]
            hero.focus = monk
        if monk >= 3:
            hero.deflects = modifiers['DEX'] + monk
    if paladin:
        hero.smites = paladin >= 2 and bool(hero.slots)
        hero.lay_on_hands = 5 * paladin
        if paladin >= 11:
            hero.each_hit = (1, 8, 0, 'radiant')
        if paladin >= 6:
            hero.aura = max(1, modifiers['CHA'])
    if ranger and srd_5_2:
        hero.mark = hero.mark or (1, 6, 0, 'force')
        hero.mark_uses = by_level({1: 2, 5: 3, 9: 4, 13: 5, 17: 6}, ranger)
    if 'hunter' in subclass and ranger >= 3:
        hero.once_a_turn = (1, 8, 0, hero.routines[0][0].parts[0][3])
    if rogue:
        hero.once_a_turn = ((rogue + 1) // 2, 6, 0, hero.routines[0][0].parts[0][3])
        hero.halves_a_hit = rogue >= 5
    hero.evasion = rogue >= 7 or monk >= 7


def _extra_attacks(classes):
    fighter = classes.get('fighter', 0)
    if fighter >= 11:
        return 4 if fighter >= 20 else 3
    return 2 if any(classes.get(c, 0) >= 5 for c in ('barbarian', 'fighter', 'monk', 'paladin', 'ranger')) else 1


def typical_hero(class_name, level, name=None):
    """A sensible SRD 5.2 hero of this class, without magic items."""
    die, save_names, weapon, armor = TYPICAL[class_name]
    proficiency = 2 + (level - 1) // 4
    main = 3 if level < 4 else 4 if level < 8 else 5
    constitution = 2 if level < 12 else 3
    modifiers = dict.fromkeys(ABILITIES, 0)
    modifiers.update(CON=constitution, DEX=0 if class_name in HEAVY_ARMOR else 2)
    if class_name in ('monk', 'ranger'):
        modifiers['WIS'] = 3
    if class_name == 'paladin':
        modifiers['CHA'] = 3
    if class_name == 'cleric':
        modifiers['STR'] = 2
    modifiers[MAIN_ABILITY[class_name]] = main

    hero = Combatant(
        name or f'{class_name.title()} (level {level})',
        die + constitution + (level - 1) * (die // 2 + 1 + constitution), by_level(armor, level), True,
        initiative=modifiers['DEX'], in_front=class_name in IN_FRONT,
        saves={a: modifiers[a] + (proficiency if a in save_names else 0) for a in ABILITIES})
    if weapon:
        weapon_name, dice, sides, kind, melee = weapon
        ability = max(modifiers['STR'], modifiers['DEX'])
        option = Option(weapon_name, [(dice, sides, ability, kind)], count=_extra_attacks({class_name: level}),
                        to_hit=ability + proficiency + (2 if class_name == 'ranger' and level >= 2 else 0),
                        is_weapon=True, melee=melee)
        hero.routines.append([option])
        if class_name == 'rogue':
            hero.bonus_attacks = [Option('Second Shortsword', [(1, 6, 0, kind)], to_hit=option.to_hit,
                                         is_weapon=True, melee=True)]
    casting = get_spellcasting_ability(class_name)
    if casting:
        # Few would rely on Poison Spray: so many monsters are immune to it
        names = {n for n, s in _official_spells().items() if class_name in s['classes'] and n != 'poison spray'}
        slots = calculate_spell_slots(class_name, level)
        if class_name == 'warlock':
            names |= set(FIEND_SPELLS)
            slots = {int(k): v for k, v in slots.items()} | _mystic_arcanum(level)
        modifier = modifiers[casting]
        _add_spells(hero, names, slots, level, modifier + proficiency, 8 + modifier + proficiency, modifier,
                    class_name == 'warlock' and level >= 2)
    subclass = {'barbarian': 'berserker', 'fighter': 'champion', 'ranger': 'hunter'}.get(class_name, '')
    _add_class_features(hero, {class_name: level}, modifiers, proficiency, True, subclass)
    return hero


def _weapon_options(character, fighter, classes, modifiers, proficiency):
    """(routines, bonus attacks) with the weapons that the character has equipped."""
    chosen = {str(o) for f in character.features.all() for o in (f.selection or [])}
    held = {slot: fighter.get_equipped_weapon(slot) for slot in ('main_hand', 'two_handed', 'off_hand')}
    attacks = max(_extra_attacks(classes), fighter._calculate_attacks_per_action())

    def option(weapon, count, adds_ability=True):
        magic = fighter.get_magic_item_bonuses(weapon)
        ranged = 'ranged' in weapon.weapon_type
        if weapon.finesse or classes.get('monk'):
            ability = max(modifiers['STR'], modifiers['DEX'])
        else:
            ability = modifiers['DEX' if ranged else 'STR']
        dice, sides, bonus, _ = parse_damage(weapon.damage_dice)
        kind = weapon.damage_type.name.lower() if weapon.damage_type else 'bludgeoning'
        return Option(
            weapon.name, [(dice, sides, bonus + magic['to_damage'] + (ability if adds_ability else 0), kind)],
            count=count, is_weapon=True, melee=not ranged,
            to_hit=ability + proficiency + magic['to_hit'] + (2 if ranged and 'Archery' in chosen else 0))

    main = held['main_hand'] or held['two_handed']
    if not main and not held['off_hand']:
        strength = modifiers['STR']
        return [[Option('Unarmed Strike', [(0, 0, max(1, 1 + strength), 'bludgeoning')], to_hit=strength + proficiency,
                        count=attacks, is_weapon=True, melee=True)]], []
    if main and held['off_hand']:
        return [[option(main, attacks)]], [option(held['off_hand'], 1, 'Two-Weapon Fighting' in chosen)]
    return [[option(main or held['off_hand'], attacks)]], []


def saved_hero(character):
    """One of the player's own characters, rested and with everything that they have equipped."""
    stats, level = character.stats, character.level
    fighter = CombatParticipant(participant_type='character', character=character)  # never saved
    classes = {c.character_class.name.lower(): c.level for c in character.class_levels.all()}
    if not classes:
        classes = {character.character_class.name.lower(): level}
    level = sum(classes.values())
    main_class = max(classes, key=classes.get)
    modifiers = {a: fighter.get_ability_modifier(a) for a in ABILITIES}
    proficiency = character.proficiency_bonus

    hero = Combatant(
        character.name, max(1, stats.effective_max_hit_points), stats.armor_class, True,
        initiative=stats.initiative or modifiers['DEX'], in_front=main_class in IN_FRONT,
        saves={a: fighter.get_save_modifier(a) for a in ABILITIES},
        resists={r.damage_type.name.lower(): r.resistance_type for r in character.resistances.all()})
    hero.routines, hero.bonus_attacks = _weapon_options(character, fighter, classes, modifiers, proficiency)

    hero.is_unarmed = hero.routines[0][0].name == 'Unarmed Strike' and 'monk' not in classes

    casting = next((get_spellcasting_ability(c) for c in sorted(classes, key=lambda c: -classes[c])
                    if get_spellcasting_ability(c)), None)
    if casting:
        modifier = modifiers[casting]
        slots = {int(slot): int(count) for slot, count in (stats.spell_slots or {}).items() if int(count or 0) > 0}
        if not slots and len(classes) == 1:
            slots = {int(slot): count for slot, count in calculate_spell_slots(main_class, level).items()}
        for slot, count in _mystic_arcanum(classes.get('warlock', 0)).items():
            slots.setdefault(slot, count)
        # A cantrip needs no preparing. Classes that know their spells may not mark them as prepared
        known = list(character.spells.all())
        ready = [s.name for s in known if s.is_prepared or not s.level] if any(s.is_prepared for s in known) else [
            s.name for s in known]
        _add_spells(hero, ready, slots, level, stats.spell_attack_bonus or modifier + proficiency,
                    fighter.get_spell_save_dc(casting), modifier, has_eldritch_invocation(fighter, 'agonizing blast'))
    _add_class_features(hero, classes, modifiers, proficiency, character.ruleset_version == '2024',
                        character.subclass)
    return hero


# ---------------------------------------------------------------------------
# Monsters
# ---------------------------------------------------------------------------

def _action_option(enemy, action):
    """An action that hurts as an Option, or None."""
    parts = [(d.dice_count, d.dice_sides, d.damage_bonus, d.damage_type.name.lower() if d.damage_type else None)
             for d in action.damage_rolls.all()]
    if not parts:
        return None
    common = {
        'recharge': (action.recharge_min_roll or 6) if action.has_recharge else None,
        'needs_setup': bool(NEEDS_SETUP.search(re.split('Failure:|Hit:', action.description)[0])),
        'once': "can't take this action again" in action.description,
        'uses': 1 if (enemy.name.lower(), action.name.lower()) in ONCE_A_FIGHT else None,
    }
    if action.attack_type == 'saving_throw':
        if not action.saving_throw_dc:
            return None
        area = re.match(r'(\d+)-foot (\w+)', action.target_count_or_area or '')
        return Option(
            action.name, parts, dc=action.saving_throw_dc, ability=action.saving_throw_ability or 'DEX',
            half=action.half_damage_on_save, targets=targets_in(area[2].lower(), int(area[1])) if area else 1, **common)
    if action.attack_bonus is None:
        return None
    return Option(action.name, parts, to_hit=action.attack_bonus, is_weapon=True,
                  melee='range' not in action.reach_or_range.lower(), **common)


def _attacks(enemy, options):
    """The routines that take the monster's action, with Multiattack if it has it."""
    actions = {name.lower(): option for name, option in options.items() if not option.recharge and not option.uses}
    if not actions:
        old = [Option(a.name, [parse_damage(a.damage)], to_hit=a.bonus, is_weapon=True, melee=True)
               for a in enemy.attacks.all()]
        actions = {o.name.lower(): o for o in old}
    multiattack = getattr(enemy, 'multiattack', None)
    routines = [[option] for option in actions.values() if not option.needs_setup]
    if not multiattack:
        return routines
    listed = [(actions.get(str(s.get('action_name', '')).lower()), int(s.get('count') or 1))
              for s in multiattack.sequence or []]
    listed = [_times(option, count) for option, count in listed if option]
    # "makes two Claw attacks and uses Bite"
    also = re.findall(r'uses ([A-Z][\w\' -]+)', multiattack.description or '')
    listed += [actions[name.strip().lower()] for name in also if name.strip().lower() in actions]
    if listed:
        return [*routines, listed]
    return routines + [[_times(option, multiattack.action_count)] for option in actions.values()
                       if option.to_hit is not None and not option.needs_setup]


def _times(option, count):
    if count == 1:
        return option
    return Option(**{**option.__dict__, 'count': count})


def _monster_spells(enemy, stats, level):
    """(options that take an action, legendary ones)"""
    specials, legendary = [], []
    dc = stats.spell_save_dc or 8 + (stats.proficiency_bonus or 2) + max(
        (stats.intelligence - 10) // 2, (stats.wisdom - 10) // 2, (stats.charisma - 10) // 2)
    to_hit = stats.spell_attack_bonus or dc - 8
    daily = {s.name: next((slot.uses for slot in s.slots.all()), None) for s in enemy.spells.all()}
    for spell in spells_of(enemy):
        if spell.cost not in ('action', 'legendary') or spell.on_itself:
            continue
        option = spell_option(spell.name, spell.level, level, to_hit, dc)
        if not option:
            continue
        option.slot, option.sustained = 0, None
        option.big, option.once = is_devastating(spell), spell.once
        option.recharge = 5 if spell.recharges else None
        if spell.action == SPELLCASTING:
            option.uses = daily.get(spell.name)
        elif spell.cost == 'action':
            option.uses = DAILY_USES.get((enemy.name.lower(), spell.action.lower()))
        (legendary if spell.cost == 'legendary' else specials).append(option)
    return specials, legendary


def monster(enemy, name=None):
    stats = enemy.stats
    modifier = {a: (getattr(stats, field) - 10) // 2 for a, field in zip(
        ABILITIES, ('strength', 'dexterity', 'constitution', 'intelligence', 'wisdom', 'charisma'))}
    listed = {a: getattr(stats, f'{a.lower()}_save') for a in ABILITIES}
    traits = {t.trait_type: t for t in enemy.traits.all()}
    result = Combatant(
        name or enemy.name, max(1, stats.hit_points), stats.armor_class, False, initiative=modifier['DEX'],
        saves={a: modifier[a] if listed[a] is None else listed[a] for a in ABILITIES},
        resists={r.damage_type.name.lower(): r.resistance_type for r in enemy.resistances.all()},
        magic_resistance='magic_resistance' in traits,
        legendary_resistances=3 if 'legendary_resistance' in traits else 0,
        pack_tactics='pack_tactics' in traits, undead_fortitude='undead_fortitude' in traits)
    if 'regeneration' in traits:
        text = traits['regeneration'].description
        amount, stops = re.search(r'regains (\d+)', text), re.search(r'takes ([^.]*?) damage', text)
        result.regeneration = int(amount[1]) if amount else 0
        result.regeneration_stops = tuple(re.findall(r'[a-z]{4,}', stops[1].lower())) if stops else ()

    actions = {'action': {}, 'legendary_action': {}}
    for action in enemy.actions.all():
        option = _action_option(enemy, action) if action.action_type in actions else None
        if option:
            actions[action.action_type][action.name] = option
    result.routines = _attacks(enemy, actions['action'])
    result.specials = [o for o in actions['action'].values() if (o.recharge or o.uses) and not o.needs_setup]
    rating = str(enemy.challenge_rating or '0')
    spells, legendary = _monster_spells(enemy, stats, int(rating) if rating.isdigit() else 1)
    result.specials += spells
    result.legendary = [*(o for o in actions['legendary_action'].values() if not o.needs_setup), *legendary]
    return result
