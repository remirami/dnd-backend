"""
The powers of magic items that a player uses with a button (SRD 5.2.1).

`powers` lists the ones that are ready, and `use_power` uses one. What an item does by itself is in
magic_gear.py, and the spells of wands and staffs are in item_spells.py. Powers of a weapon that work
"when you hit" are readied first, without an action, and the next hit sets them off.
"""
import math

from rest_framework import status
from rest_framework.response import Response

from combat import item_charges, lasting_spells
from combat.aoe_utils import get_targets_in_line
from combat.battlefield import get_attack_cover
from combat.magic_gear import _gear, _remember, worn
from combat.srd_class_features import FeatureError, _foes, _frighten, _spend, give_condition, roll_save
from combat.utils import calculate_damage

# How long the poison on a Dagger of Venom lasts, in rounds
MINUTE = 10

# Powers that cost charges, or that work once per day ('daily'). `action` is None if it takes none.
# The ones with `ready` wait for the weapon's next hit.
POWERS = {
    'Dagger of Venom': [
        {'key': 'coated', 'label': 'Coat with poison', 'daily': True, 'action': 'bonus action',
         'description': 'The next hit within a minute deals 2d10 poison damage and poisons (Constitution save, DC 15)'}],
    'Mace of Terror': [
        {'key': 'terror', 'label': 'Wave of terror', 'cost': 1, 'action': 'action',
         'description': 'Enemies within 30 ft are Frightened (Wisdom save, DC 15)'}],
    'Pipes of Haunting': [
        {'key': 'terror', 'label': 'Play the pipes', 'cost': 1, 'action': 'action',
         'description': 'Enemies within 30 ft are Frightened (Wisdom save, DC 15)'}],
    'Staff of Striking': [
        {'key': 'charges', 'label': 'Strike harder', 'cost': 1, 'ready': True, 'most': 3,
         'description': '+1d6 force damage on your next hit. Press again for up to 3d6'}],
    'Staff of Withering': [
        {'key': 'charges', 'label': 'Wither', 'cost': 1, 'ready': True, 'most': 1,
         'description': 'Your next hit deals 2d10 necrotic damage more and can weaken (Constitution save, DC 15)'}],
    'Staff of Thunder and Lightning': [
        {'key': 'lightning', 'label': 'Lightning', 'daily': True, 'ready': True,
         'description': '+2d6 lightning damage on your next hit'},
        {'key': 'thunder', 'label': 'Thunder', 'daily': True, 'ready': True,
         'description': 'Your next hit can stun (Constitution save, DC 17)'},
        {'key': 'both', 'label': 'Thunder and Lightning', 'daily': True, 'action': 'bonus action',
         'description': 'Your next hit deals +2d6 lightning damage and can stun (Constitution save, DC 17)'},
        {'key': 'bolt', 'label': 'Lightning Strike', 'daily': True, 'action': 'action', 'needs_target': True,
         'description': '9d6 lightning damage to everyone in a 120 ft line toward your target, allies too '
                        '(Dexterity save, DC 17, for half)'},
        {'key': 'clap', 'label': 'Thunderclap', 'daily': True, 'action': 'action',
         'description': '2d6 thunder damage to everyone within 60 ft, allies too, who can go deaf '
                        '(Constitution save, DC 17, for half)'}],
    'Wand of Paralysis': [
        {'key': 'paralyze', 'label': 'Paralyze', 'cost': 1, 'action': 'action', 'needs_target': True,
         'description': 'A creature within 60 ft is Paralyzed for up to a minute (Constitution save, DC 15)'}],
}


def powers(creature):
    """The buttons for the items in hand. `needs_target` ones work on the selected enemy."""
    found = {}
    for row in worn(creature):
        item = row.item
        for power in [*_uncounted(creature, item), *_counted(creature, row)]:
            found[(item.pk, power['key'])] = {
                'item_id': item.pk, 'item': item.name, 'active': False, 'needs_target': False,
                'charges': None, 'max_charges': None, 'action': None, **power,
                'bonus_action': power.get('action') == 'bonus action'}
    return list(found.values())


def _uncounted(creature, item):
    """Powers without charges."""
    gear = _gear(creature)
    if item.family == 'Flame Tongue':
        lit = item.pk in gear.get('ablaze', [])
        return [{
            'key': 'flames', 'label': 'Put out flames' if lit else 'Light blade', 'active': lit, 'action': 'bonus action',
            'description': 'The flames go out' if lit else '+2d6 fire damage on each hit until you put it out'}]
    if item.family == 'Oathbow' and not gear.get('sworn_enemy'):
        return [{'key': 'oath', 'label': 'Swear enemy', 'needs_target': True, 'description': (
            'Advantage and +3d6 damage against it. Until it dies, you have disadvantage with other weapons. '
            'Only one enemy per day')}]
    if item.family == 'Scimitar of Speed':
        return [{
            'key': 'quick', 'label': 'Quick attack', 'action': 'bonus action', 'description': 'One more attack this turn'}]
    return []


def _counted(creature, row):
    """Powers that cost charges or work once per day, as long as there are some left."""
    left, ready = item_charges.left(row), _ready(creature, row.item)
    for power in POWERS.get(row.item.family, ()):
        shown = {field: power.get(field) for field in ('key', 'label', 'description', 'action')}
        shown['needs_target'] = power.get('needs_target', False)
        if power.get('cost'):
            if left < power['cost']:
                continue
            shown.update(charges=left, max_charges=item_charges.maximum(row))
        elif item_charges.is_used(row, power['key']):
            continue
        if power.get('ready') and power['key'] in ready:
            shown['active'] = True
            if power['key'] == 'charges':
                shown['label'] += f" ({ready['charges']} charge{'' if ready['charges'] == 1 else 's'})"
        yield shown


def _ready(creature, item):
    return _gear(creature).get('ready', {}).get(str(item.pk), {})


def _get_ready(creature, item, chosen):
    """Keep what the next hit with this weapon sets off."""
    ready = {pk: other for pk, other in _gear(creature).get('ready', {}).items() if pk != str(item.pk)}
    _remember(creature, ready={**ready, str(item.pk): chosen} if chosen else ready)


def _refuse(message):
    return Response({'error': message}, status=status.HTTP_400_BAD_REQUEST)


def use_power(session, data):
    """Use the power of an equipped item."""
    user = session.participants.filter(pk=data.get('participant_id')).first()
    if session.status != 'active' or not user:
        return _refuse('That creature is not in an active fight.')
    key = data.get('power')
    power = next((one for one in powers(user) if str(one['item_id']) == str(data.get('item_id'))
                  and key in (None, one['key'])), None)
    if not power:
        return _refuse(f'{user.get_name()} has no such power ready.')
    name = user.get_name()
    if session.get_current_participant() != user:
        return _refuse(f"It is not {name}'s turn.")
    if user.is_incapacitated() or user.current_hp <= 0:
        return _refuse(f'{name} cannot act now.')

    target = None
    if power['needs_target']:
        target = session.participants.filter(pk=data.get('target_id'), is_active=True, current_hp__gt=0).first()
        if not target or target.participant_type == user.participant_type:
            return _refuse('Choose an enemy first.')
    row = next(row for row in worn(user) if row.item_id == power['item_id'])
    try:
        problem = _problem(session, user, target, power['key'])
        if problem:
            return _refuse(problem)
        _spend(user, power['action'])
    except FeatureError as error:
        return _refuse(str(error))
    if power['key'] == 'quick':
        user.attacks_remaining = max(0, user.attacks_remaining or 0) + 1
    user.save(update_fields=['action_used', 'bonus_action_used', 'attacks_remaining'])

    text = _play_out(session, user, target, row, power)
    lasting_spells._log(session, user, text, target=target)
    rule = next((one for one in POWERS.get(row.item.family, ()) if one['key'] == power['key']), {})
    if not rule.get('ready'):
        if rule.get('cost'):
            fate = item_charges.spend(row, rule['cost'])
            if fate:
                lasting_spells._log(session, user, fate)
                text = f'{text} {fate}'
        elif rule.get('daily'):
            item_charges.use_up(row, rule['key'])
        if power['key'] in ('terror', 'bolt', 'clap', 'paralyze'):
            user.refresh_from_db()
            lasting_spells.reveal(user)
    return Response({'message': text})


def _problem(session, user, target, key):
    """Why the power can't be used here, or None."""
    if key == 'terror' and not _foes(session, user, 30):
        return 'There is no enemy within 30 feet.'
    reach = {'bolt': 120, 'paralyze': 60}.get(key)
    if reach and user.get_distance_to(target) > reach:
        return f'{target.get_name()} is more than {reach} feet away.'
    if reach and get_attack_cover(
            session.pk, user.position_x, user.position_y, target.position_x, target.position_y,
            target_size_tiles=target.get_size_dimensions()['tiles']).get('has_total_cover'):
        return f'{target.get_name()} is behind total cover.'
    return None


def _play_out(session, user, target, row, power):
    """What the power does. Returns the words for the log."""
    name, item, key = user.get_name(), row.item, power['key']
    if key == 'oath':
        _remember(user, sworn_enemy=target.pk)
        return f'{name} swears {target.get_name()} as the enemy of their {item.name}.'
    if key == 'quick':
        return f'{name} moves with the speed of their {item.name}, for one more attack.'
    if key == 'flames':
        lit = [pk for pk in _gear(user).get('ablaze', []) if pk != item.pk]
        _remember(user, ablaze=lit if power['active'] else [*lit, item.pk])
        return f"The flames of {name}'s {item.name} go out." if power['active'] else (
            f"🔥 {name}'s {item.name} bursts into flames.")

    if key in ('charges', 'lightning', 'thunder'):
        chosen = dict(_ready(user, item))
        most = min(next(one for one in POWERS[item.family] if one['key'] == key).get('most', 1), item_charges.left(row) or 1)
        if chosen.get(key, 0) >= most:
            del chosen[key]
            _get_ready(user, item, chosen)
            return f'{name} holds back the power of their {item.name}.'
        chosen[key] = chosen.get(key, 0) + 1
        _get_ready(user, item, chosen)
        what = 'a charge' if chosen[key] == 1 else f'{chosen[key]} charges'
        return f"{name} readies {what if key == 'charges' else power['label']} of their {item.name} for the next hit."
    if key == 'both':
        _get_ready(user, item, {**_ready(user, item), 'both': 1})
        return f'{name} calls on the thunder and lightning of their {item.name} for the next hit.'
    if key == 'coated':
        _get_ready(user, item, {'coated': session.current_round + MINUTE})
        return f'{name} coats their {item.name} with poison.'

    if key == 'terror':
        fate = _frighten(session, user, _foes(session, user, 30), 15, item.name, repeat_save=('WIS', 15))
        return f'{name} uses their {item.name}: {fate}.'
    if key == 'paralyze':
        saved, text = roll_save(target, 'CON', 15)
        paralyzed = not saved and give_condition(session, target, 'paralyzed', item.name, repeat_save=('CON', 15))
        result = ' and is Paralyzed' if paralyzed else '' if saved else " but can't be paralyzed"
        return f'{name} aims their {item.name}: {target.get_name()} {text}{result}.'
    if key == 'bolt':
        return f"⚡ {name}'s {item.name} hurls lightning: " + _blast(
            _in_line(session, user, target), 'DEX', '9d6', 'lightning')
    near = [c for c in _bystanders(session, user) if user.get_distance_to(c) <= 60]
    return f"{name}'s {item.name} thunders: " + _blast(near, 'CON', '2d6', 'thunder', deafened_by=(session, item.name))


def _bystanders(session, user):
    everyone = session.participants.filter(is_active=True, current_hp__gt=0).exclude(pk=user.pk)
    return [creature for creature in everyone if not creature.is_spell_object()]


def _in_line(session, user, target):
    """Everyone in a line of 120 feet that goes through the target."""
    across, down = target.position_x - user.position_x, target.position_y - user.position_y
    length = math.hypot(across, down) or 1
    end = (user.position_x + 120 * across / length, user.position_y + 120 * down / length)
    hit = [creature for creature, _ in get_targets_in_line(
        _bystanders(session, user), user.position_x, user.position_y, *end)]
    return hit if target in hit else [target, *hit]


def _blast(creatures, ability, dice, damage_type, deafened_by=None):
    """Damage that a save (DC 17) halves. Everyone takes the same roll."""
    if not creatures:
        return 'nobody is near enough.'
    rolled, results = calculate_damage(dice, 0, False)[0], []
    for creature in creatures:
        saved, text = roll_save(creature, ability, 17)
        share = lasting_spells.damage_share(creature, ability, saved, True)  # with Evasion
        creature.take_damage(int(rolled * share), damage_type=damage_type)
        result = f'{creature.get_name()} {text} and takes {creature.last_damage_dealt} {damage_type} damage'
        if not saved and deafened_by and creature.current_hp > 0:
            session, source = deafened_by
            if give_condition(session, creature, 'deafened', source, last_round=session.current_round + MINUTE):
                result += ' and is Deafened'
        results.append(result + creature.resistance_note())
    return '; '.join(results) + '.'
