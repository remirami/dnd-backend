"""
What magic weapons, armor and shields do in a fight, besides their flat bonuses (SRD 5.2.1).

An item counts while its owner has it equipped, and is attuned to it if it asks for that. Items are
told apart by their `family`, such as 'Flame Tongue' for every sword of that kind. Three things need
to be remembered:
    CharacterItem.chosen_type           the damage type of armor and rings that protect against one type
    feature_uses['gear']['ablaze']      the ids of the Flame Tongues that burn
    feature_uses['gear']['sworn_enemy'] the Oathbow's sworn enemy
    feature_uses['gear']['ready']       by the id of a weapon, the powers that its next hit sets off
The buttons for powers are in item_powers.py, charges in item_charges.py and spells in item_spells.py.
"""
from combat import item_charges, lasting_spells
from combat.srd_class_features import best_type, give_condition, roll_save
from combat.utils import calculate_damage

PHYSICAL = ('bludgeoning', 'piercing', 'slashing')
ELEMENTS = ('acid', 'cold', 'fire', 'force', 'lightning', 'necrotic', 'poison', 'psychic', 'radiant', 'thunder')

# The damage types to choose from. The rules leave the choice to the GM.
CHOICES = {
    'Armor of Resistance': ELEMENTS,
    'Armor of Vulnerability': PHYSICAL,
    'Dragon Scale Mail': ('acid', 'cold', 'fire', 'lightning', 'poison'),
    'Ring of Resistance': ELEMENTS,
}

# What each kind of item does in a fight, in a few words
EFFECTS = {
    'Adamantine Armor': 'Critical hits against you are normal hits',
    'Armor of Invulnerability': 'Resist bludgeoning, piercing and slashing damage',
    'Armor of Resistance': 'Resist the damage type you choose',
    'Armor of Vulnerability':
        'Resist bludgeoning, piercing or slashing damage. Cursed: once attuned, the other two hurt you twice as much',
    'Arrow-Catching Shield': '+2 AC against ranged attacks',
    'Demon Armor': 'Your Unarmed Strikes deal 1d8 + 1 slashing damage, and get +1 to hit',
    'Dragon Scale Mail': 'Resist the damage type of its dragon, and advantage on saves against dragon breath',
    'Dragon Slayer': '+3d6 damage to dragons',
    'Dwarven Thrower': 'Can be thrown 20/60 ft: +1d8 force damage then, or +2d8 to giants',
    'Energy Bow': 'Its arrows deal force damage',
    'Flame Tongue': 'Light it with a Bonus Action: +2d6 fire damage',
    'Frost Brand': '+1d6 cold damage, and you resist fire damage',
    'Giant Slayer': '+2d6 damage to giants, which can fall prone (Strength save, DC 15)',
    'Holy Avenger':
        '+2d10 radiant damage to fiends and undead. You and allies within 10 ft have advantage on saves against spells',
    'Javelin of Lightning': 'Deals lightning damage if that works better',
    'Mace of Disruption':
        '+2d6 radiant damage to fiends and undead. With 25 HP or fewer left, they can be destroyed (Wisdom save, DC 15)',
    'Mace of Smiting': '+3 against constructs. A roll of 20 deals 7 more damage, or 14 to constructs, and can destroy them',
    'Mantle of Spell Resistance': 'Advantage on saves against spells',
    'Oathbow': 'Swear an enemy: advantage, +3d6 damage and no cover or long range against it',
    'Ring of Resistance': 'Resist the damage type you choose',
    'Scimitar of Speed': 'One more attack each turn, as a Bonus Action',
    'Sentinel Shield': 'Advantage on Initiative',
    'Shield of Missile Attraction': 'Resist damage from ranged weapons',
    'Spellguard Shield': 'Advantage on saves against spells, and spell attacks against you have disadvantage',
    'Sun Blade': 'Deals radiant damage, and 1d8 more to undead',
    'Sword of Life Stealing': 'A roll of 20 deals 15 necrotic damage more, and gives you that many temporary HP',
    'Sword of Sharpness': 'A roll of 20 deals 14 damage more and gives a level of Exhaustion',
    'Sword of Wounding': '+2d6 necrotic damage, and the target may not be able to heal (Constitution save, DC 15)',
    'Thunderous Greatclub': 'Strength 20, and +1d8 thunder damage',
    'Vicious Weapon': '+2d6 damage',
    'Vorpal Sword': 'Ignores resistance to slashing damage. A roll of 20 cuts off the head, or deals 30 damage more',
    'Weapon of Warning': 'You and allies within 30 ft have advantage on Initiative',

    # Wands, staffs and other items with charges or once-a-day powers
    'Circlet of Blasting': 'Cast Scorching Ray (+5 to hit), once a day',
    'Cube of Force': 'Spend charges to cast Mage Armor, Resilient Sphere or Wall of Force (DC 17)',
    'Dagger of Venom':
        'Once a day, coat it with a Bonus Action. The next hit deals 2d10 poison damage and poisons (Constitution save, DC 15)',
    'Eyes of Charming': 'Spend charges to cast Charm Person (DC 13)',
    'Mace of Terror': 'Spend a charge to frighten the enemies within 30 ft (Wisdom save, DC 15)',
    'Nine Lives Stealer':
        'A roll of 20 can slay a creature with fewer than 100 HP (Constitution save, DC 15). That spends a charge',
    'Pipes of Haunting': 'Spend a charge to frighten the enemies within 30 ft (Wisdom save, DC 15)',
    'Ring of Animal Influence': 'Spend a charge to cast Animal Friendship (DC 13)',
    'Ring of Telekinesis': 'Cast Telekinesis as often as you like',
    'Rod of Resurrection': 'Spend a charge to cast Heal',
    'Staff of Charming': 'Spend charges to cast Charm Person or Command',
    'Staff of Fire': 'Resist fire damage. Spend charges to cast Burning Hands, Fireball or Wall of Fire',
    'Staff of Frost': 'Resist cold damage. Spend charges to cast Cone of Cold, Fog Cloud, Ice Storm or Wall of Ice',
    'Staff of Healing': 'Spend charges to cast Cure Wounds, Lesser Restoration or Mass Cure Wounds',
    'Staff of Power': '+2 to spell attacks. Spend charges to cast one of nine spells, such as Fireball or Hold Monster',
    'Staff of Striking': 'Spend up to 3 charges on a hit, for 1d6 force damage each',
    'Staff of Swarming Insects': 'Spend charges to cast Giant Insect or Insect Plague',
    'Staff of the Magi':
        '+2 to spell attacks, and advantage on saves against spells. Cast one of 12 spells, such as Fireball or Invisibility',
    'Staff of the Woodlands':
        '+2 to spell attacks. Spend charges to cast Animal Friendship, Barkskin or Wall of Thorns',
    'Staff of Thunder and Lightning':
        'Five powers, each once a day: lightning damage or a stunning hit, both at once, a lightning bolt or a thunderclap',
    'Staff of Withering':
        'Spend a charge on a hit: 2d10 necrotic damage, and worse Strength and Constitution saves (Constitution save, DC 15)',
    'Trident of Fish Command': 'Spend a charge to cast Dominate Beast (DC 15)',
    'Wand of Binding': 'Spend charges to cast Hold Person or Hold Monster (DC 17)',
    'Wand of Fear': 'Spend charges to cast Command, or Fear in a 60-foot cone (DC 15)',
    'Necklace of Fireballs': "Throw 1 to 5 beads up to 60 ft: a Fireball of level 3 to 7 (DC 15). Beads don't come back",
    'Wand of Fireballs': 'Spend 1 to 3 charges to cast Fireball at level 3 to 5 (DC 15)',
    'Wand of Lightning Bolts': 'Spend 1 to 3 charges to cast Lightning Bolt at level 3 to 5 (DC 15)',
    'Wand of Magic Missiles': 'Spend 1 to 3 charges to cast Magic Missile at level 1 to 3',
    'Wand of Paralysis': 'Spend a charge to paralyze a creature within 60 ft (Constitution save, DC 15)',
    'Wand of Polymorph': 'Spend a charge to cast Polymorph (DC 15)',
    'Wand of Web': 'Spend a charge to cast Web (DC 13)',
    'Wand of the War Mage': 'A bonus to spell attacks, which also ignore half cover',
}
# These have something in their description that the fight leaves out
IN_PART = {
    'Armor of Invulnerability', 'Armor of Vulnerability', 'Arrow-Catching Shield', 'Demon Armor', 'Energy Bow',
    'Javelin of Lightning', 'Shield of Missile Attraction', 'Thunderous Greatclub', 'Cube of Force', 'Mace of Terror',
    'Ring of Animal Influence', 'Rod of Resurrection', 'Staff of Charming', 'Staff of Power', 'Staff of Swarming Insects',
    'Staff of the Magi', 'Staff of the Woodlands', 'Trident of Fish Command',
}
HEADLESS = ('construct', 'elemental', 'ooze', 'plant')


# ---------------------------------------------------------------------------
# What a creature has equipped
# ---------------------------------------------------------------------------

def worn(creature):
    """The owned items that work now: equipped, and attuned if they need it."""
    if not creature.character_id:
        return []
    owned = creature.character.character_items
    if 'character_items' in getattr(creature.character, '_prefetched_objects_cache', {}):
        rows = [row for row in owned.all() if row.is_equipped]
    else:
        rows = owned.filter(is_equipped=True, item__family__in=EFFECTS).select_related('item__magicitem')
    return [row for row in rows if row.item.family in EFFECTS
            and (row.is_attuned or not row.item.requires_attunement)]


def _wears(creature, *families):
    return any(row.item.family in families for row in worn(creature))


def wielded(creature, weapon):
    """The kind of magic weapon that this attack is made with, or None."""
    if not weapon or getattr(weapon, 'family', None) not in EFFECTS:
        return None
    return weapon.family if any(row.item_id == weapon.pk for row in worn(creature)) else None


def _gear(creature):
    uses = creature.feature_uses
    return uses.get('gear', {}) if isinstance(uses, dict) else {}


def _remember(creature, **what):
    creature.feature_uses = {**(creature.feature_uses or {}), 'gear': {**_gear(creature), **what}}
    creature.save(update_fields=['feature_uses'])


# ---------------------------------------------------------------------------
# Attacks with magic weapons
# ---------------------------------------------------------------------------

def is_sworn_enemy(attacker, target, weapon):
    return _gear(attacker).get('sworn_enemy') == target.pk and wielded(attacker, weapon) == 'Oathbow'


def forsakes_enemy(attacker, weapon):
    """While the Oathbow's sworn enemy lives, its owner has disadvantage with every other weapon."""
    enemy = _gear(attacker).get('sworn_enemy')
    if not enemy or not weapon or weapon.family == 'Oathbow':
        return False
    return attacker.combat_session.participants.filter(pk=enemy, is_active=True, current_hp__gt=0).exists()


def to_hit(attacker, target, weapon):
    """More on top of the weapon's own bonus, for the attack and for its damage."""
    if wielded(attacker, weapon) == 'Mace of Smiting' and target.get_creature_type() == 'construct':
        return 2
    return 1 if not weapon and _wears(attacker, 'Demon Armor') else 0


def claws(attacker, dice):
    """The damage of an Unarmed Strike with the gauntlets of Demon Armor, or None if fists are better."""
    sides = int(dice.split('d')[1]) if 'd' in dice else 1
    return '1d8' if sides <= 8 and _wears(attacker, 'Demon Armor') else None


def damage_type(attacker, target, weapon):
    """The type of the weapon's damage. Most have the one they were made with."""
    if wielded(attacker, weapon) == 'Javelin of Lightning':
        return best_type(target, ('piercing', 'lightning'))
    return weapon.damage_type


def beheads(attacker, target, weapon, roll):
    """Whether a Vorpal Sword cuts off the target's head."""
    if roll != 20 or wielded(attacker, weapon) != 'Vorpal Sword':
        return False
    if target.get_creature_type() in HEADLESS or target.get_size() in ('H', 'G'):
        return False
    if target._resist_damage(20, 'slashing')[0] == 0:
        return False
    resisted, _, _ = target.check_legendary_resistance('CON', 1, 0)
    return not resisted


def damage_added(attacker, target, weapon, critical, roll=None, thrown=False, beheaded=False):
    """
    What the weapon adds to a hit, as (amount, type, name). Without a type it's the weapon's own.
    `roll` is the d20 of the attack.
    """
    kind = wielded(attacker, weapon)
    if not kind:
        return []
    creature = target.get_creature_type()
    unholy = creature in ('fiend', 'undead')
    dice = {
        'Dragon Slayer': creature == 'dragon' and ('3d6', None),
        'Dwarven Thrower': thrown and ('2d8' if creature == 'giant' else '1d8', 'force'),
        'Flame Tongue': weapon.pk in _gear(attacker).get('ablaze', []) and ('2d6', 'fire'),
        'Frost Brand': ('1d6', 'cold'),
        'Giant Slayer': creature == 'giant' and ('2d6', None),
        'Holy Avenger': unholy and ('2d10', 'radiant'),
        'Mace of Disruption': unholy and ('2d6', 'radiant'),
        'Oathbow': is_sworn_enemy(attacker, target, weapon) and ('3d6', 'piercing'),
        'Sun Blade': creature == 'undead' and ('1d8', 'radiant'),
        'Sword of Wounding': ('2d6', 'necrotic'),
        'Thunderous Greatclub': ('1d8', 'thunder'),
        'Vicious Weapon': ('2d6', None),
    }.get(kind)
    added = [(calculate_damage(dice[0], 0, critical)[0], dice[1], kind)] if dice else []
    attacker.set_off = set()
    # Only the attack on the owner's turn passes its roll, and what's readied waits for that one
    if roll and (not thrown or kind == 'Dagger of Venom'):
        added += _set_off(attacker, weapon, kind, critical)
    if roll == 20:
        fixed = {
            'Mace of Smiting': (14 if creature == 'construct' else 7, None),
            'Sword of Life Stealing': creature not in ('construct', 'undead') and (15, 'necrotic'),
            'Sword of Sharpness': (14, None),
            'Vorpal Sword': not beheaded and (30, None),
        }.get(kind)
        added += [(*fixed, kind)] if fixed else []
    return added


def _set_off(attacker, weapon, kind, critical):
    """
    Use the powers that were readied for the weapon's next hit. Returns the damage they add, and keeps
    their names in `attacker.set_off` for what after_hit does.
    """
    ready = _gear(attacker).get('ready', {})
    powers = ready.get(str(weapon.pk))
    if not powers:
        return []
    _remember(attacker, ready={pk: other for pk, other in ready.items() if pk != str(weapon.pk)})
    row = next(row for row in worn(attacker) if row.item_id == weapon.pk)
    session, added = attacker.combat_session, []
    if 'coated' in powers and session.current_round > powers['coated']:
        return []  # the poison has dried up
    if 'charges' in powers:
        charges = min(powers['charges'], item_charges.left(row))
        if not charges:
            return []
        dice, damage_type = (f'{charges}d6', 'force') if kind == 'Staff of Striking' else ('2d10', 'necrotic')
        added.append((calculate_damage(dice, 0, critical)[0], damage_type, kind))
        fate = item_charges.spend(row, charges)
        if fate:
            lasting_spells._log(session, attacker, fate)
    for power in ('lightning', 'thunder'):
        if power in powers:
            item_charges.use_up(row, power)
    if 'lightning' in powers or 'both' in powers:
        added.append((calculate_damage('2d6', 0, critical)[0], 'lightning', 'Lightning'))
    attacker.set_off = set(powers)
    return added


def _finish_set_off(session, attacker, target, kind):
    """The saves against the powers that the hit set off. Returns notes for the log."""
    powers, name = attacker.set_off, target.get_name()
    attacker.set_off = set()
    if 'coated' in powers:
        saved, text = roll_save(target, 'CON', 15)
        if saved:
            return [f'{kind}: {name} {text}']
        poisoned = give_condition(session, target, 'poisoned', kind, last_round=session.current_round + 10)
        target.take_damage(calculate_damage('2d10', 0, False)[0], damage_type='poison')
        return [f"{kind}: {name} {text} and takes {target.last_damage_dealt} poison damage"
                f"{target.resistance_note()}{' and is Poisoned' if poisoned else ''}"]
    if 'thunder' in powers or 'both' in powers:
        saved, text = roll_save(target, 'CON', 17)
        stunned = not saved and give_condition(
            session, target, 'stunned', kind, last_round=session.current_round + 1)
        return [f"Thunder: {name} {text}{' and is Stunned' if stunned else ''}"]
    if kind == 'Staff of Withering' and 'charges' in powers:
        saved, text = roll_save(target, 'CON', 15)
        if not saved:
            _lasting(session, attacker, target, kind, weakens=['STR', 'CON'])
        return [f"{kind}: {name} {text}{'' if saved else ': disadvantage on Strength and Constitution saves'}"]
    return []


def after_hit(session, attacker, target, weapon, roll=None, beheaded=False):
    """What the weapon does once its damage is dealt. Returns notes for the log."""
    kind = wielded(attacker, weapon)
    if not kind:
        return []
    creature, name, notes = target.get_creature_type(), target.get_name(), []
    if kind == 'Sword of Life Stealing' and roll == 20 and creature not in ('construct', 'undead'):
        stolen = target._resist_damage(15, 'necrotic')[0]
        if stolen > attacker.temporary_hp:
            attacker.temporary_hp = stolen
            attacker.save(update_fields=['feature_uses'])
            notes.append(f'{attacker.get_name()} gains {stolen} temporary HP')
    if target.current_hp <= 0:
        return notes
    if getattr(attacker, 'set_off', None):
        notes += _finish_set_off(session, attacker, target, kind)

    if beheaded:
        _destroy(target)
        notes.append(f'💀 {kind}: {name} loses its head and dies')
    elif kind == 'Nine Lives Stealer' and roll == 20 and creature not in ('construct', 'undead'):
        row = next(row for row in worn(attacker) if row.item_id == weapon.pk)
        if item_charges.left(row) and target.current_hp + (target.last_damage_dealt or 0) < 100:
            saved, text = roll_save(target, 'CON', 15)
            if not saved:
                _destroy(target)
                item_charges.spend(row, 1)
            notes.append(f"{'' if saved else '💀 '}{kind}: {name} {text}{'' if saved else ' and is slain'}")
    elif kind == 'Mace of Smiting' and roll == 20 and creature == 'construct' and target.current_hp <= 25:
        _destroy(target)
        notes.append(f'💀 {kind}: {name} is destroyed')
    elif kind == 'Mace of Disruption' and creature in ('fiend', 'undead') and target.current_hp <= 25:
        saved, text = roll_save(target, 'WIS', 15, magic=True)
        if not saved:
            _destroy(target)
            notes.append(f'💀 {kind}: {name} {text} and is destroyed')
        else:
            feared = give_condition(session, target, 'frightened', kind, last_round=session.current_round + 1)
            notes.append(f"{kind}: {name} {text}{' and is Frightened' if feared else ''}")
    elif kind == 'Giant Slayer' and creature == 'giant':
        saved, text = roll_save(target, 'STR', 15, magic=True)
        falls = not saved and give_condition(session, target, 'prone', kind)
        notes.append(f"{kind}: {name} {text}{' and falls Prone' if falls else ''}")
    elif kind == 'Sword of Sharpness' and roll == 20:
        before = target.get_exhaustion_level()
        if target.set_exhaustion_level(before + 1) > before:
            target.save()
            notes.append(f'{kind}: {name} gains 1 Exhaustion level')
    elif kind == 'Sword of Wounding' and not cannot_heal(target):
        saved, text = roll_save(target, 'CON', 15, magic=True)
        if not saved:
            _wound(session, attacker, target, kind)
        notes.append(f"{kind}: {name} {text}{'' if saved else ' and cannot regain hit points'}")
    return notes


def _destroy(target):
    """Kill a creature outright, whatever it resists."""
    target.current_hp, target.temporary_hp, target.is_active = 0, 0, False
    if target.participant_type == 'character':
        target.death_save_failures = 3
        target.feature_uses = {**(target.feature_uses or {}), 'instant_death': True, 'is_dead': True}
    caster = target.is_concentrating
    target.is_concentrating, target.concentration_spell = False, ''
    target.save()
    if caster:
        from combat.spell_rules import remove_caster_concentration_buffs
        remove_caster_concentration_buffs(target)
        lasting_spells.end_for_caster(target)


def _wound(session, attacker, target, name):
    _lasting(session, attacker, target, name, save='end', no_healing=True)


def _lasting(session, attacker, target, name, **effect):
    uses = target.feature_uses if isinstance(target.feature_uses, dict) else {}
    target.feature_uses = {**uses, 'spell_effects': [*lasting_spells.effects_on(target), {
        'spell': name.lower(), 'name': name, 'caster': attacker.pk, 'dc': 15, 'ability': 'CON',
        'concentration': False, 'conditions': [], 'round': session.current_round, 'until': None, **effect,
    }]}
    target.save(update_fields=['feature_uses'])


def cannot_heal(creature):
    return any(effect.get('no_healing') for effect in lasting_spells.effects_on(creature))


# ---------------------------------------------------------------------------
# Armor, shields and other protection
# ---------------------------------------------------------------------------

def ranged_armor(creature, ranged):
    """More Armor Class against a ranged attack."""
    return 2 if ranged and _wears(creature, 'Arrow-Catching Shield') else 0


def softens_criticals(creature):
    return _wears(creature, 'Adamantine Armor')


def hampers_spell_attacks(creature):
    return _wears(creature, 'Spellguard Shield')


def resistance_from(creature, damage_type, shot=False):
    """The name of the item that gives resistance to this damage, or None. `shot`: it's from a ranged weapon."""
    for row in worn(creature):
        family = row.item.family
        if (
            (family in CHOICES and damage_type and row.chosen_type == damage_type)
            or (family == 'Armor of Invulnerability' and damage_type in PHYSICAL)
            or (family in ('Frost Brand', 'Staff of Fire') and damage_type == 'fire')
            or (family == 'Staff of Frost' and damage_type == 'cold')
            or (family == 'Shield of Missile Attraction' and shot)
        ):
            return row.item.name
    return None


def vulnerable_through(creature, damage_type):
    """The name of the cursed armor that makes this damage worse, or None."""
    if damage_type not in PHYSICAL:
        return None
    return next((row.item.name for row in worn(creature) if row.item.family == 'Armor of Vulnerability'
                 and row.is_attuned and row.chosen_type and row.chosen_type != damage_type), None)


def spell_attack_bonus(creature):
    """What the held wands and staffs add to spell attacks."""
    bonus = 0
    for row in worn(creature):
        if row.item.family == 'Wand of the War Mage':
            bonus += int(row.item.name.rpartition('+')[2])
        elif row.item.family in ('Staff of Power', 'Staff of the Magi', 'Staff of the Woodlands'):
            bonus += 2
    return bonus


def ignores_half_cover(creature):
    return _wears(creature, 'Wand of the War Mage')


def helps_save(creature, magic=False, breath=False):
    """Whether an item gives advantage on a save against a spell (`magic`) or a dragon's breath."""
    if breath and _wears(creature, 'Dragon Scale Mail'):
        return True
    if not magic:
        return False
    if _wears(creature, 'Spellguard Shield', 'Mantle of Spell Resistance', 'Holy Avenger', 'Staff of the Magi'):
        return True
    return any(
        _wears(friend, 'Holy Avenger') and creature.get_distance_to(friend) <= _aura(friend)
        for friend in _friends(creature))


def is_dragon_breath(attacker, action_name):
    return 'breath' in (action_name or '').lower() and attacker.get_creature_type() == 'dragon'


def _aura(holder):
    return 30 if holder.is_paladin() and (holder.character.level or 1) >= 17 else 10


def is_alert(creature):
    """Whether an item gives advantage on Initiative."""
    if _wears(creature, 'Sentinel Shield', 'Weapon of Warning'):
        return True
    return any(_wears(friend, 'Weapon of Warning') and creature.get_distance_to(friend) <= 30
               for friend in _friends(creature))


def _friends(creature):
    return creature.combat_session.participants.filter(
        participant_type=creature.participant_type, character__isnull=False, is_active=True, current_hp__gt=0,
    ).exclude(pk=creature.pk).select_related('character')
