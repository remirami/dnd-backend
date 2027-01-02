"""
Ordinary supplies that are used in a fight (SRD 5.2.1): flasks and nets to throw, and poison for a weapon.

Throwing one takes the place of an attack. The target avoids it with a Dexterity save against 8 + the
thrower's Dexterity modifier and Proficiency Bonus. What goes on afterwards, such as burning, is one of the
target's lasting effects (see lasting_spells.py), marked with `mundane`: no Dispel Magic ends it.
"""
from rest_framework import status
from rest_framework.response import Response

from bestiary.models import Condition
from combat import lasting_spells
from combat.battlefield import get_attack_cover
from combat.srd_class_features import roll_save
from combat.utils import calculate_damage, roll_d20

MINUTE = 10
OIL_DAMAGE = 5
NET_DC = 10

# How each one is used ('throw' or 'coat'), and what it does
SUPPLIES = {
    'Acid': ('throw', '2d6 acid damage (Dexterity save avoids it), 20 ft'),
    "Alchemist's Fire": ('throw', '1d4 fire damage, and 1d4 more each turn (Dexterity save avoids it), 20 ft'),
    'Basic Poison': ('coat', '+1d4 poison damage on your next hit with a piercing or slashing weapon, within a minute'),
    'Holy Water': ('throw', '2d8 radiant damage to a Fiend or Undead (Dexterity save avoids it), 20 ft'),
    'Net': ('throw', 'Restrains a creature up to Large size until it gets free (Dexterity save avoids it), 15 ft'),
    'Oil': ('throw', '+5 fire damage the next time it takes fire damage, within a minute (Dexterity save avoids it), 20 ft'),
}
IN_PART = {'Oil'}  # it can't be poured on the ground


def usage(item):
    """How an item is used in a fight, for the website. None if it's not one of these."""
    how, text = SUPPLIES.get(item.name, (None, None))
    return {'how': how, 'text': text} if how else None


def left(row):
    """How many are at hand. Thrown nets lie around until after the fight, see item_charges.dawn."""
    return max(0, row.quantity - int((row.spent or {}).get('thrown', 0)))


def _refuse(message, code=status.HTTP_400_BAD_REQUEST):
    return Response({'error': message}, status=code)


def use(session, data):
    """Throw something at an enemy, or coat a weapon with poison. Returns the answer for the website."""
    name = str(data.get('item_name'))
    how = SUPPLIES[name][0]
    user = session.participants.filter(pk=data.get('participant_id')).first()
    if session.status != 'active' or not user:
        return _refuse('That creature is not in an active fight.')
    if session.get_current_participant() != user:
        return _refuse(f"It is not {user.get_name()}'s turn.")
    if not user.is_active or user.current_hp <= 0 or user.is_incapacitated() or lasting_spells.away(user):
        return _refuse(f"{user.get_name()} can't use items right now.")
    from combat.potions import is_gaseous
    if is_gaseous(user):
        return _refuse(f"{user.get_name()} can't use items in this form.")
    row = user.character.character_items.filter(item__name=name).select_related('item').first() if user.character else None
    if not row or not left(row):
        return _refuse(f"{user.get_name()} has no {name} left.")
    return (_coat if how == 'coat' else _throw)(session, user, row, data)


def _throw(session, user, row, data):
    name, reach = row.item.name, 15 if row.item.name == 'Net' else 20
    target = session.participants.filter(pk=data.get('target_id'), is_active=True, current_hp__gt=0).first()
    if not target or target.participant_type == user.participant_type:
        return _refuse('Choose an enemy first.')
    if lasting_spells.away(target):
        return _refuse(f"{target.get_name()} can't be reached right now.")
    if target.pk in lasting_spells.charmers_of(user):
        return _refuse(f"{user.get_name()} is charmed by {target.get_name()} and can't harm them.")
    if user.attacks_remaining <= 0:
        return _refuse(f'{user.get_name()} has no attacks remaining this turn.')
    if user.get_distance_to(target) > reach:
        return _refuse(f'{target.get_name()} is more than {reach} feet away.')
    if get_attack_cover(
            session.pk, user.position_x, user.position_y, target.position_x, target.position_y,
            target_size_tiles=target.get_size_dimensions()['tiles']).get('has_total_cover'):
        return _refuse(f'{target.get_name()} is behind total cover.')
    if name == 'Net' and target.get_size() in ('H', 'G'):
        return _refuse(f'{target.get_name()} is too big for a net.')

    user.attacks_remaining -= 1
    user.action_used = user.action_used or user.attacks_remaining <= 0
    user.save(update_fields=['attacks_remaining', 'action_used'])
    if name == 'Net':
        row.spent = {**(row.spent or {}), 'thrown': int((row.spent or {}).get('thrown', 0)) + 1}
        row.save(update_fields=['spent'])
    else:
        _use_up(row)

    saved, result = roll_save(target, 'DEX', 8 + user.get_ability_modifier('DEX') + user.character.proficiency_bonus)
    target.last_damage_dealt = None
    if not saved:
        result += _hit(session, user, target, name)
    article = 'a net' if name == 'Net' else f'a flask of {name}'
    text = f'{user.get_name()} throws {article} at {target.get_name()}, who {result}.'
    user.refresh_from_db()
    lasting_spells.reveal(user)
    return _answer(session, user, target, name, text, not saved, target.last_damage_dealt)


def _hit(session, user, target, name):
    if name == 'Acid':
        return f" and {lasting_spells._hurt(target, calculate_damage('2d6')[0], 'acid')}"
    if name == 'Holy Water':
        if target.get_creature_type() not in ('fiend', 'undead'):
            return ' but only gets wet'
        return f" and {lasting_spells._hurt(target, calculate_damage('2d8')[0], 'radiant')}"
    if name == "Alchemist's Fire":
        hurt = lasting_spells._hurt(target, calculate_damage('1d4')[0], 'fire')
        if target.current_hp <= 0:
            return f' and {hurt}'
        _mark(session, user, target, name, burn=['1d4', 'fire'])
        return f' and {hurt}, and starts burning'
    if name == 'Oil':
        _mark(session, user, target, name, until=session.current_round + MINUTE, oily=True)
        return ' and is covered in oil'
    restrained = Condition.objects.filter(name__iexact='restrained').first() or Condition.objects.create(name='Restrained')
    if not target.apply_condition(restrained):
        return " but can't be restrained"
    _mark(session, user, target, name, conditions=['restrained'], net=True)
    return ' and is caught: Restrained until it gets free'


def _mark(session, user, target, name, until=None, conditions=(), **does):
    """Start what goes on after the throw. A second flask doesn't add to the first."""
    key = name.lower()
    target.feature_uses = {**(target.feature_uses or {}), 'spell_effects': [
        *(effect for effect in lasting_spells.effects_on(target) if effect['spell'] != key),
        {'spell': key, 'name': name, 'caster': user.pk, 'dc': None, 'concentration': False,
         'conditions': list(conditions), 'round': session.current_round, 'until': until, 'mundane': True, **does},
    ]}
    target.save(update_fields=['feature_uses'])


def _coat(session, user, row, data):
    weapons = [one.item.weapon for one in user.character.character_items.filter(
        is_equipped=True, item__weapon__isnull=False).select_related('item__weapon__damage_type')]
    if not any(_pierces(weapon) for weapon in weapons):
        return _refuse(f'{user.get_name()} holds no piercing or slashing weapon.')
    if user.bonus_action_used:
        return _refuse(f'{user.get_name()} has already used their bonus action this turn.')
    if _poison_lasts(user):
        return _refuse(f"{user.get_name()}'s weapon is poisoned already.")
    user.bonus_action_used = True
    user.feature_uses = {**(user.feature_uses or {}), 'poisoned_weapon': session.current_round + MINUTE}
    user.save(update_fields=['bonus_action_used', 'feature_uses'])
    _use_up(row)
    return _answer(session, user, None, row.item.name, f'{user.get_name()} coats their weapon with {row.item.name}.', True)


def _answer(session, user, target, name, text, hit, damage=None):
    from combat.models import CombatAction
    from combat.serializers import CombatActionSerializer
    action = CombatAction.objects.create(
        combat_session=session, actor=user, target=target, action_type='item', attack_name=name, hit=hit,
        damage_amount=damage, round_number=session.current_round, turn_number=session.current_turn_index, description=text)
    return Response({'message': text, 'heal_amount': 0, 'action': CombatActionSerializer(action).data})


def _use_up(row):
    if row.quantity > 1:
        row.quantity -= 1
        row.save(update_fields=['quantity'])
    else:
        row.delete()


def _pierces(weapon):
    kind = getattr(getattr(weapon, 'damage_type', None), 'name', '') or ''
    return kind.lower() in ('piercing', 'slashing')


def _poison_lasts(creature):
    until = (creature.feature_uses or {}).get('poisoned_weapon')
    return bool(until and creature.combat_session.current_round <= until)


def poison_added(attacker, weapon, critical):
    """The damage that Basic Poison adds to this hit, which uses it up."""
    if not weapon or not _poison_lasts(attacker) or not _pierces(getattr(weapon, 'weapon', weapon)):
        return []
    attacker.feature_uses = {key: value for key, value in attacker.feature_uses.items() if key != 'poisoned_weapon'}
    attacker.save(update_fields=['feature_uses'])
    return [(calculate_damage('1d4', 0, critical)[0], 'poison', 'Basic Poison')]


def oil_catches_fire(creature, parts):
    """The damage that oil adds when its bearer takes fire damage. `parts` has the amount and type of each part."""
    oil = next((effect for effect in lasting_spells.effects_on(creature) if effect.get('oily')), None)
    if not oil or not any(kind == 'fire' and amount > 0 for amount, kind in parts):
        return 0
    lasting_spells._take_off(creature, oil)
    lasting_spells._log(creature.combat_session, creature,
                        f'🔥 The oil on {creature.get_name()} catches fire: {OIL_DAMAGE} more fire damage.')
    return OIL_DAMAGE


def struggle(session, creature, net):
    """A creature in a net fights on if an enemy is within its reach. Otherwise it spends its action to get free."""
    if creature.is_incapacitated():
        return
    reach = creature.get_reach() or 5
    foes = session.participants.filter(is_active=True, current_hp__gt=0).exclude(participant_type=creature.participant_type)
    if any(creature.get_distance_to(foe) <= reach for foe in foes):
        return
    total = roll_d20()[0] + creature.get_ability_modifier('STR')
    free = total >= NET_DC
    if free:
        lasting_spells._take_off(creature, net)
    lasting_spells._lose_actions(creature, 'spends its action on the net', may_move=free)
    lasting_spells._log(session, creature, f"{creature.get_name()} struggles with the net ({total} vs DC {NET_DC}) and "
                        f"{'gets free' if free else 'stays caught'}.")
