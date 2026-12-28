"""
Plays a fight many times with simplified rules, to estimate who wins and who does what.

It knows nothing about the database: combatants.py turns heroes and monsters into Combatants. Left out
are positions, walls, most conditions and spells that neither hurt nor heal.
"""
import math
import random
import time
from dataclasses import dataclass, field

FIGHTS = 200
MAX_SECONDS = 4  # a slow server plays fewer fights, but at least MIN_FIGHTS
MIN_FIGHTS = 20
MAX_ROUNDS = 30  # nobody wins after that
# How much more a spell that goes on is worth than its first turn, by what it takes to repeat it
SUSTAINED_VALUE = {'free': 2.5, 'bonus': 2, 'action': 1.3}
PHYSICAL = ('bludgeoning', 'piercing', 'slashing')
SHARE = {'immunity': 0, 'resistance': 0.5, 'vulnerability': 2}


@dataclass(eq=False)
class Option:
    """Something that hurts: one kind of attack, a breath weapon or a damaging spell."""
    name: str
    parts: list  # (dice, sides, bonus, damage type) for each kind of damage
    to_hit: int = None  # an attack roll, or
    dc: int = None  # a saving throw, or neither: it always hits
    ability: str = 'DEX'
    half: bool = False  # half damage on a successful save
    targets: int = 1
    count: int = 1  # attacks or rays
    slot: int = 0  # the spell slot it takes
    uses: int = None  # per fight
    recharge: int = None  # ready again on this d6 roll or higher
    big: bool = False  # shares the cooldown of devastating spells
    once: bool = False  # a legendary action that waits for the monster's next turn
    needs_setup: bool = False  # only works after another attack, such as a bite after a grapple
    is_spell: bool = False
    is_weapon: bool = False
    melee: bool = False
    sustained: str = None  # 'free', 'bonus' or 'action': what repeating it takes


@dataclass
class Healing:
    name: str
    dice: int
    sides: int
    bonus: int
    slot: int
    is_bonus: bool


@dataclass(eq=False)
class Combatant:
    name: str
    max_hp: int
    ac: int
    is_hero: bool
    row: int = 0  # its line in the report
    initiative: int = 0
    saves: dict = field(default_factory=dict)
    resists: dict = field(default_factory=dict)  # damage type: 'resistance', 'immunity' or 'vulnerability'
    routines: list = field(default_factory=list)  # each a list of Options that together take one action
    specials: list = field(default_factory=list)  # Options that take an action and are limited
    legendary: list = field(default_factory=list)
    spells: list = field(default_factory=list)  # Options that take a spell slot; the simulation narrows them down
    known_spells: list = field(default_factory=list)
    is_unarmed: bool = False
    healing: list = field(default_factory=list)
    slots: dict = field(default_factory=dict)
    in_front: bool = True
    # What some monsters have
    magic_resistance: bool = False
    legendary_resistances: int = 0
    pack_tactics: bool = False
    undead_fortitude: bool = False
    regeneration: int = 0
    regeneration_stops: tuple = ()
    # What some classes have
    crit_from: int = 20
    once_a_turn: tuple = None  # damage part of the first weapon hit of a turn, such as Sneak Attack
    each_hit: tuple = None  # damage part of every melee weapon hit
    mark: tuple = None  # damage part of every hit while Hex or Hunter's Mark lasts
    mark_uses: int = 0  # without a spell slot
    bonus_attacks: list = field(default_factory=list)
    flurry: list = field(default_factory=list)
    focus: int = 0
    smites: bool = False
    rage_damage: int = 0
    reckless: bool = False
    action_surges: int = 0
    second_wind: tuple = None  # dice, sides, bonus
    second_winds: int = 0
    lay_on_hands: int = 0
    halves_a_hit: bool = False  # Uncanny Dodge
    deflects: int = 0  # bonus to the d10 of a monk's Deflect Attacks
    evasion: bool = False
    aura: int = 0  # bonus to the saves of the whole party

    def begin(self):
        """Fresh for a new fight."""
        self.hp = self.max_hp
        self.left = dict(self.slots)
        self.used = {}  # Option: uses
        self.spent = set()  # options that have to recharge
        self.big_ready = 0
        self.active = None  # the lasting spell that it concentrates on, or 'mark'
        self.raging = self.is_reckless = False
        self.reacted = self.is_dead = False
        self.failures = self.successes = 0
        self.focus_left, self.surges_left = self.focus, self.action_surges
        self.winds_left, self.hands_left, self.marks_left = self.second_winds, self.lay_on_hands, self.mark_uses
        self.resistances_left = self.legendary_resistances
        self.regenerates = True
        self.points = 0
        self.turn = {'aimed': set(), 'once': False}
        self.legendary_spent = set()

    @property
    def cantrips(self):
        return [routine[0] for routine in self.routines if routine[0].is_spell]

    @property
    def is_up(self):
        return self.hp > 0


class Tally:
    """What one hero, or all monsters of one kind, did in all fights together."""

    def __init__(self, columns):
        self.dealt = [0] * columns  # to each hero or kind of monster
        self.turns_on = [0] * columns  # turns on which it went for them
        self.taken = self.healed = self.turns = self.tries = self.landed = 0
        self.dropped = self.fights_dropped = self.took_out = self.rounds_up = 0


def _average(option):
    return sum(dice * (sides + 1) / 2 + bonus for dice, sides, bonus, _ in option.parts)


class Simulation:
    def __init__(self, heroes, monsters, rng=None):
        self.heroes, self.monsters = heroes, monsters
        self.random = (rng or random).random
        rows = [max((c.row for c in side), default=-1) + 1 for side in (heroes, monsters)]
        self.hero_tally = [Tally(rows[1]) for _ in range(rows[0])]
        self.monster_tally = [Tally(rows[0]) for _ in range(rows[1])]
        self.wins = self.losses = self.fights = self.rounds = 0
        self._expected = {}
        self.aura = max((h.aura for h in heroes), default=0)
        for hero in heroes:
            hero.known_spells, hero.spells = hero.spells, self._best_spells(hero)

    # ----- dice -----

    def d(self, sides):
        return int(self.random() * sides) + 1

    def roll(self, dice, sides, bonus=0):
        total = bonus
        for _ in range(dice):
            total += int(self.random() * sides) + 1
        return total

    # ----- choosing -----

    def expected(self, option, attacker, target):
        """Average damage of one try, without anything that only holds for a moment."""
        key = (option, target.is_hero, target.row)
        if key in self._expected:
            return self._expected[key]
        damage = sum((dice * (sides + 1) / 2 + bonus) * SHARE.get(target.resists.get(kind), 1)
                     for dice, sides, bonus, kind in option.parts)
        if option.to_hit is not None:
            damage *= min(0.95, max(0.05, (21 + option.to_hit - target.ac) / 20))
        elif option.dc is not None:
            save = target.saves.get(option.ability, 0) + (self.aura if target.is_hero else 0)
            fails = min(1, max(0, (option.dc - 1 - save) / 20))
            if target.magic_resistance and option.is_spell:
                fails *= fails
            damage *= fails + (1 - fails) * 0.5 if option.half else fails
        self._expected[key] = damage
        return damage

    def _best_spells(self, hero):
        """Only the most promising spells for each slot against these monsters, as there may be hundreds."""
        best = []
        for slot in hero.slots:
            fitting = [s for s in hero.spells if s.slot == slot]
            for foes in ([m] for m in {m.row: m for m in self.monsters}.values()):
                fitting_one = sorted(fitting, key=lambda s: -self._value(s, hero, foes, False)[0])
                best += fitting_one[:1]
            best += sorted(fitting, key=lambda s: -self._value(s, hero, self.monsters, False)[0])[:2]
        return list(dict.fromkeys(best))

    def _value(self, option, attacker, foes, is_playing=True):
        """(expected damage that counts, targets) if it's used now."""
        scored = []
        for foe in foes:
            hurt = self.expected(option, attacker, foe) * option.count
            left = foe.hp if is_playing else foe.max_hp
            # Rather finish someone off than spread the damage
            scored.append((min(hurt, left) * (1 + 0.5 * min(1, hurt / left)), foe))
        scored.sort(key=lambda pair: -pair[0])
        scored = scored[:option.targets]
        return (sum(value for value, _ in scored) * SUSTAINED_VALUE.get(option.sustained, 1),
                [foe for _, foe in scored])

    def _routine_value(self, routine, attacker, foes):
        return sum(self._value(option, attacker, foes)[0] for option in routine)

    def pick_hero(self, option, foes):
        """Monsters mostly fight who stands in front, and often go for someone who is hurt."""
        if option.melee and self.random() < 0.75:
            foes = [h for h in foes if h.in_front] or foes
        if self.random() < 0.5:
            return min(foes, key=lambda h: h.hp / h.max_hp)
        return foes[int(self.random() * len(foes))]

    # ----- hurting and healing -----

    def hurt(self, attacker, target, parts, crit=False, factor=1, by_attack=False):
        """Roll the damage and apply it. Returns what the target lost."""
        total, kinds = 0, []
        for dice, sides, bonus, kind in parts:
            amount = int(self.roll(dice * 2 if crit else dice, sides, bonus) * factor)
            share = SHARE.get(target.resists.get(kind), 1)
            if target.raging and kind in PHYSICAL:
                share = min(share, 0.5)
            amount = max(0, int(amount * share))
            if amount:
                kinds.append(kind)
            total += amount
        if by_attack and total and not target.reacted:
            if target.halves_a_hit:
                total, target.reacted = total // 2, True
            elif target.deflects and any(k in PHYSICAL for k in kinds):
                total, target.reacted = max(0, total - self.d(10) - target.deflects), True
        if not total:
            return 0
        lost = min(total, target.hp)
        target.hp -= lost
        if target.regeneration and any(kind in target.regeneration_stops for kind in kinds):
            target.regenerates = False
        if target.hp <= 0 and target.undead_fortitude and not crit and 'radiant' not in kinds:
            if self.d(20) + target.saves.get('CON', 0) >= 5 + total:
                target.hp, lost = 1, lost - 1
        ours, theirs = self._tally(attacker), self._tally(target)
        ours.dealt[target.row] += lost
        theirs.taken += lost
        if target.hp <= 0:
            target.active, target.raging = None, False
            target.failures = target.successes = 0
            theirs.dropped += 1
            ours.took_out += 1
            self.dropped.add(target)
        elif target.active and self.d(20) + target.saves.get('CON', 0) < max(10, total // 2):
            target.active = None
        return lost

    def _tally(self, combatant):
        return (self.hero_tally if combatant.is_hero else self.monster_tally)[combatant.row]

    def heal(self, healer, target, amount):
        amount = min(amount, target.max_hp - target.hp)
        target.hp += amount
        self._tally(healer).healed += amount

    # ----- attacks -----

    def attack(self, option, attacker, target, turn):
        """One attack roll. Returns whether it hit."""
        advantage = target.is_reckless or (attacker.is_reckless and option.is_weapon) or (
            attacker.pack_tactics and self.standing_monsters > 1)
        roll = self.d(20)
        if advantage:
            roll = max(roll, self.d(20))
        self._note_try(attacker, target, turn)
        crit = roll >= (attacker.crit_from if option.is_weapon else 20)
        if not crit and (roll == 1 or roll + option.to_hit < target.ac):
            return False
        self._tally(attacker).landed += 1
        parts = option.parts
        if attacker.is_hero:
            parts = [*parts, *self._extra_damage(option, attacker, target, turn, crit)]
        self.hurt(attacker, target, parts, crit, by_attack=True)
        return True

    def _note_try(self, attacker, target, turn):
        tally = self._tally(attacker)
        tally.tries += 1
        if target.row not in turn['aimed']:
            turn['aimed'].add(target.row)
            tally.turns_on[target.row] += 1

    def _extra_damage(self, option, hero, target, turn, crit):
        extra = []
        if hero.active == 'mark':
            extra.append(hero.mark)
        if not option.is_weapon:
            return extra
        if hero.once_a_turn and not turn['once']:
            turn['once'] = True
            extra.append(hero.once_a_turn)
        if hero.each_hit and option.melee:
            extra.append(hero.each_hit)
        if hero.raging and option.melee:
            extra.append((0, 0, hero.rage_damage, option.parts[0][3]))
        if hero.smites and option.melee and not turn['bonus'] and not turn['slot']:
            slots = [level for level, left in hero.left.items() if left]
            # A slot isn't worth it for a foe that falls anyway
            if slots and (crit or target.hp > 1.5 * _average(option)):
                level = max(slots)
                hero.left[level] -= 1
                turn['bonus'] = turn['slot'] = True
                extra.append((1 + level, 8, 0, 'radiant'))
        return extra

    def use(self, option, attacker, foes, turn):
        """Do it to the best targets that are still standing."""
        if option.to_hit is not None or option.targets == 1:
            for _ in range(option.count):
                standing = [f for f in foes if f.is_up]
                if not standing:
                    return
                target = (self._value(option, attacker, standing)[1][0] if attacker.is_hero
                          else self.pick_hero(option, standing))
                self._apply(option, attacker, target, turn)
            return
        standing = [f for f in foes if f.is_up]
        targets = (self._value(option, attacker, standing)[1] if attacker.is_hero
                   else sorted(standing, key=lambda _: self.random())[:option.targets])
        for target in targets:
            self._apply(option, attacker, target, turn)

    def _apply(self, option, attacker, target, turn):
        if option.to_hit is not None:
            self.attack(option, attacker, target, turn)
            return
        self._note_try(attacker, target, turn)
        factor = 1
        if option.dc is not None:
            roll = self.d(20)
            if option.is_spell and target.magic_resistance:
                roll = max(roll, self.d(20))
            saved = roll + target.saves.get(option.ability, 0) + (self.aura_now if target.is_hero else 0) >= option.dc
            if not saved and target.resistances_left:
                target.resistances_left -= 1
                saved = True
            evades = target.evasion and option.ability == 'DEX' and option.half
            if saved:
                factor = 0.5 if option.half and not evades else 0
            elif evades:
                factor = 0.5
            if not saved:
                self._tally(attacker).landed += 1
        else:
            self._tally(attacker).landed += 1
        if factor:
            self.hurt(attacker, target, option.parts, factor=factor)

    # ----- turns -----

    def hero_turn(self, hero):
        turn = {'aimed': set(), 'once': False, 'bonus': False, 'slot': False}
        hero.reacted = hero.is_reckless = False
        if not hero.is_up:
            self._death_save(hero)
            return
        self._tally(hero).turns += 1
        foes = [m for m in self.monsters if m.is_up]
        self._bonus_action(hero, turn)

        lasting = hero.active if isinstance(hero.active, Option) else None
        if lasting and (lasting.sustained == 'free' or lasting.sustained == 'bonus' and not turn['bonus']):
            turn['bonus'] = turn['bonus'] or lasting.sustained == 'bonus'
            self.use(lasting, hero, foes, turn)
        if hero.mark and not hero.active and not turn['bonus'] and (hero.marks_left or not turn['slot']):
            self._start_mark(hero, turn)

        if not self._heal_with_action(hero, turn):
            self._act(hero, turn)
            if hero.surges_left:
                hero.surges_left -= 1
                self._act(hero, turn, may_cast=False)
        if not turn['bonus']:
            extra = hero.bonus_attacks
            if hero.flurry and hero.focus_left:
                hero.focus_left -= 1
                extra = hero.flurry
            for option in extra:
                self.use(option, hero, self.monsters, turn)

    def _bonus_action(self, hero, turn):
        if hero.rage_damage and not hero.raging:
            hero.raging = turn['bonus'] = True
        hero.is_reckless = hero.reckless
        down = [h for h in self.heroes if not h.is_up and not h.is_dead]
        if not turn['bonus'] and down:
            self._cast_healing(hero, down[0], turn, True)
        if not turn['bonus'] and hero.hands_left:
            hurt = down[0] if down else hero if hero.hp < hero.max_hp * 0.4 else None
            if hurt:
                amount = min(hero.hands_left, max(5, hero.lay_on_hands // 2))
                hero.hands_left -= amount
                turn['bonus'] = True
                self.heal(hero, hurt, amount)
        if not turn['bonus'] and hero.winds_left and hero.hp < hero.max_hp * 0.5:
            hero.winds_left -= 1
            turn['bonus'] = True
            self.heal(hero, hero, self.roll(*hero.second_wind))

    def _cast_healing(self, hero, target, turn, is_bonus):
        """Get someone back up, with the cheapest slot: they'll be hit again anyway."""
        if turn['slot']:
            return False
        fitting = [h for h in hero.healing if h.is_bonus == is_bonus and hero.left.get(h.slot)]
        if not fitting:
            return False
        spell = min(fitting, key=lambda h: h.slot)
        hero.left[spell.slot] -= 1
        turn['slot'] = True
        if is_bonus:
            turn['bonus'] = True
        self.heal(hero, target, self.roll(spell.dice, spell.sides, spell.bonus))
        return True

    def _heal_with_action(self, hero, turn):
        down = [h for h in self.heroes if not h.is_up and not h.is_dead]
        return bool(down) and self._cast_healing(hero, down[0], turn, False)

    def _start_mark(self, hero, turn):
        if hero.marks_left:
            hero.marks_left -= 1
        else:
            slots = [level for level, left in sorted(hero.left.items()) if left]
            if not slots:
                return
            hero.left[slots[0]] -= 1
            turn['slot'] = True
        hero.active, turn['bonus'] = 'mark', True

    def _act(self, hero, turn, may_cast=True):
        foes = [m for m in self.monsters if m.is_up]
        if not foes:
            return
        routine = max(hero.routines, key=lambda r: self._routine_value(r, hero, foes))
        best, spell = self._routine_value(routine, hero, foes), None
        lasting = hero.active if isinstance(hero.active, Option) else None
        if may_cast and lasting and lasting.sustained == 'action':
            value = self._value(lasting, hero, foes)[0] / SUSTAINED_VALUE['action']
            if value > best:
                best, spell = value, lasting
        if may_cast and not turn['slot']:
            open_slots = sorted((level for level, left in hero.left.items() if left), reverse=True)[:3]
            for option in hero.spells:
                if option.slot not in open_slots or option.sustained and hero.active:
                    continue
                value = self._value(option, hero, foes)[0]
                # A slot has to be clearly better than what costs nothing, and a high slot than a low one
                if value > best * 1.1 + 0.2 * option.slot:
                    best, spell = value, option
        if spell is None:
            for option in routine:
                self.use(option, hero, self.monsters, turn)
            return
        if spell is not lasting:
            hero.left[spell.slot] -= 1
            turn['slot'] = True
            if spell.sustained:
                hero.active = spell
        self.use(spell, hero, self.monsters, turn)

    def _death_save(self, hero):
        if hero.is_dead or hero.successes >= 3:
            return
        roll = self.d(20)
        if roll == 20:
            hero.hp = 1
        elif roll >= 10:
            hero.successes += 1
        else:
            hero.failures += 2 if roll == 1 else 1
            hero.is_dead = hero.failures >= 3

    def monster_turn(self, monster, round_number):
        if not monster.is_up:
            return
        turn = monster.turn = {'aimed': set(), 'once': False}
        self._tally(monster).turns += 1
        monster.points, monster.legendary_spent = (3 if monster.legendary else 0), set()
        if monster.regeneration:
            if monster.regenerates:
                self.heal(monster, monster, monster.regeneration)
            monster.regenerates = True
        for option in [o for o in monster.spent if self.d(6) >= o.recharge]:
            monster.spent.discard(option)

        foes = [h for h in self.heroes if h.is_up]
        best, choice = max(((self._routine_value(r, monster, foes), r) for r in monster.routines),
                           key=lambda pair: pair[0], default=(0, None))
        for option in monster.specials:
            if self._may_use(monster, option, round_number):
                value = self._value(option, monster, foes)[0]
                if value > best:
                    best, choice = value, [option]
        for option in choice or []:
            self._spend(monster, option, round_number)
            self.use(option, monster, self.heroes, turn)

    @staticmethod
    def _may_use(monster, option, round_number):
        return (option not in monster.spent and option not in monster.legendary_spent
                and (option.uses is None or monster.used.get(option, 0) < option.uses)
                and not (option.big and round_number < monster.big_ready))

    @staticmethod
    def _spend(monster, option, round_number):
        from combat.monster_spells import COOLDOWN_ROUNDS
        if option.recharge:
            monster.spent.add(option)
        if option.uses is not None:
            monster.used[option] = monster.used.get(option, 0) + 1
        if option.big:
            monster.big_ready = round_number + COOLDOWN_ROUNDS

    def legendary_actions(self, round_number):
        """After a hero's turn, each legendary monster may act."""
        for monster in self.monsters:
            foes = [h for h in self.heroes if h.is_up]
            if not foes:
                return
            if not monster.points or not monster.is_up:
                continue
            ready = [o for o in monster.legendary if self._may_use(monster, o, round_number)]
            if not ready:
                continue
            option = max(ready, key=lambda o: self._value(o, monster, foes)[0])
            monster.points -= 1
            if option.once:
                monster.legendary_spent.add(option)
            self._spend(monster, option, round_number)
            self.use(option, monster, self.heroes, monster.turn)

    # ----- fights -----

    def fight(self):
        everyone = [*self.heroes, *self.monsters]
        self.dropped = set()
        for combatant in everyone:
            combatant.begin()
        order = sorted(everyone, key=lambda c: (-(self.d(20) + c.initiative), self.random()))
        result = None
        for round_number in range(1, MAX_ROUNDS + 1):
            for combatant in order:
                self.standing_monsters = sum(m.is_up for m in self.monsters)
                self.aura_now = max((h.aura for h in self.heroes if h.is_up), default=0)
                if combatant.is_hero:
                    was_up = combatant.is_up
                    self.hero_turn(combatant)
                    if was_up:
                        self.legendary_actions(round_number)
                else:
                    self.monster_turn(combatant, round_number)
                if not any(m.is_up for m in self.monsters):
                    result = 'wins'
                elif not any(h.is_up for h in self.heroes):
                    result = 'losses'
                if result:
                    break
            for combatant in everyone:
                if combatant.is_up:
                    self._tally(combatant).rounds_up += 1
            if result:
                setattr(self, result, getattr(self, result) + 1)
                break
        for combatant in self.dropped:
            self._tally(combatant).fights_dropped += 1
        self.fights += 1
        self.rounds += round_number

    def run(self, fights=FIGHTS, max_seconds=MAX_SECONDS):
        start = time.monotonic()
        while self.fights < fights and (self.fights < MIN_FIGHTS or time.monotonic() - start < max_seconds):
            self.fight()
        return self

    @property
    def margin(self):
        """How many percentage points the win rate can easily be off, because of luck alone."""
        share = (self.wins + 1) / (self.fights + 2)
        return math.ceil(196 * math.sqrt(share * (1 - share) / self.fights))
