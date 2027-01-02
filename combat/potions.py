"""
Drinking potions in a fight (SRD 5.2.1).

Drinking a potion, or giving it to a creature within 5 feet, takes a Bonus Action. What a potion does for a
while is one of the drinker's lasting effects (see `combat.lasting_spells`), marked with `potion`:
    gives      the buff of a spell, by its name, without the spell's concentration
    strength   the Strength score that it raises the drinker to
    resists    damage types that the drinker resists, or 'all'
    flies      it can fly as fast as it walks, and hover
    gaseous    it's a cloud of mist
    size       'larger' or 'smaller'
"""
import random

from rest_framework import status
from rest_framework.response import Response

from bestiary.models import Condition
from combat import lasting_spells
from combat.srd_class_features import give_condition, roll_save
from combat.utils import calculate_damage

HEALING = {
    'Potion of Healing': (2, 2), 'Potion of Healing (Greater)': (4, 4),
    'Potion of Healing (Superior)': (8, 8), 'Potion of Healing (Supreme)': (10, 20),
}
GIANTS = {'Hill': 21, 'Frost': 23, 'Stone': 23, 'Fire': 25, 'Cloud': 27, 'Storm': 29}
RESISTANCES = ('acid', 'cold', 'fire', 'force', 'lightning', 'necrotic', 'poison', 'psychic', 'radiant', 'thunder')

# What each potion that does something in a fight does there, in a few words
EFFECTS = {
    **{name: f'Regain {count}d4 + {more} HP' for name, (count, more) in HEALING.items()},
    **{f'Potion of Giant Strength ({giant})': f'Strength {score}' for giant, score in GIANTS.items()},
    'Antitoxin': 'Advantage on saves to avoid or end being Poisoned',
    'Elixir of Health': 'Ends Blinded, Deafened, Paralyzed and Poisoned',
    'Potion of Animal Friendship': 'Charms up to 3 beasts within 30 ft (Wisdom save, DC 13)',
    'Potion of Diminution': 'Shrink: 1d4 less weapon damage, disadvantage on Strength saves',
    'Potion of Flying': 'Fly as fast as you walk',
    'Potion of Gaseous Form':
        'Become mist: fly 10 ft, resist weapon damage, but no attacks, spells or items',
    'Potion of Growth': '+1d4 weapon damage, advantage on Strength saves',
    'Potion of Heroism': '10 temporary HP, +1d4 to attacks and saves',
    'Potion of Invisibility': 'Invisible until you attack, deal damage or cast a spell',
    'Potion of Invulnerability': 'Resist all damage for 10 rounds',
    'Potion of Poison': 'Harmful: 4d6 poison damage, and maybe Poisoned',
    'Potion of Resistance': 'Resist one random type of damage',
    'Potion of Speed': 'Haste for 10 rounds: +2 AC, double speed, one more attack',
    'Potion of Vitality': 'Ends Exhaustion and Poisoned',
}
# These have something in their description that the fight leaves out
IN_PART = {'Potion of Diminution', 'Potion of Gaseous Form', 'Potion of Growth', 'Potion of Vitality'}


def official_name(name):
    """The official potion that an item is, or None. Items made by hand can have older names for healing potions."""
    if name in EFFECTS:
        return name
    lower = (name or '').lower()
    if 'potion' in lower and 'healing' in lower:
        tier = next((tier for tier in ('Supreme', 'Superior', 'Greater') if tier.lower() in lower), None)
        return f'Potion of Healing ({tier})' if tier else 'Potion of Healing'
    return None


def effect_text(name):
    """What an item does when it's drunk in a fight. None if it can't be, or does nothing there."""
    return EFFECTS.get(official_name(name))


# ---------------------------------------------------------------------------
# What a potion does while it lasts
# ---------------------------------------------------------------------------

def _effects(creature):
    return [effect for effect in lasting_spells.effects_on(creature) if effect.get('potion')]


def given_buffs(creature):
    """The buffs that potions give, in the form of the buffs from spells."""
    from combat.spell_rules import get_buff_rule
    buffs = []
    for effect in _effects(creature):
        if effect.get('gives'):
            rule = get_buff_rule(effect['gives'])
            buffs.append({
                'name': rule['name'], 'caster_id': creature.pk, 'source_spell': effect['name'],
                'ac_bonus': rule.get('ac_bonus', 0), 'bonus_dice': rule.get('bonus_dice'), 'concentration': False,
                'description': rule.get('description', ''), 'is_buff': True, 'potion': True,
            })
    return buffs


def strength_modifier(creature, modifier):
    """The Strength modifier, with a Potion of Giant Strength if that makes it better."""
    return max([modifier, *((effect['strength'] - 10) // 2 for effect in _effects(creature) if effect.get('strength'))])


def is_gaseous(creature):
    return any(effect.get('gaseous') for effect in _effects(creature))


def flies(creature):
    return any(effect.get('flies') for effect in _effects(creature))


def size_change(creature):
    return next((effect['size'] for effect in _effects(creature) if effect.get('size')), None)


def resistance_from(creature, damage_type):
    """The name of the potion that gives resistance to this damage, or None."""
    for effect in _effects(creature):
        if effect.get('resists') == 'all' or damage_type in effect.get('resists', ()):
            return effect['name']
        if effect.get('gaseous') and damage_type in ('bludgeoning', 'piercing', 'slashing'):
            return effect['name']
    return None


def _last(drinker, name, rounds=None, conditions=(), **does):
    """Start a potion's lasting effect. Most go on for longer than any fight."""
    key = name.lower()
    now = drinker.combat_session.current_round
    drinker.feature_uses = {**(drinker.feature_uses or {}), 'spell_effects': [
        *(effect for effect in lasting_spells.effects_on(drinker) if effect['spell'] != key),
        {'spell': key, 'name': name, 'caster': drinker.pk, 'dc': None, 'concentration': False,
         'conditions': list(conditions), 'round': now, 'until': now + rounds if rounds else None,
         'potion': True, **does},
    ]}
    drinker.save(update_fields=['feature_uses'])


# ---------------------------------------------------------------------------
# Drinking. Each returns what happened, for the log. ValueError: nothing would happen, so it isn't drunk
# ---------------------------------------------------------------------------

def _condition(name):
    return Condition.objects.filter(name__iexact=name).first() or Condition.objects.create(name=name)


def _cure(drinker, names):
    ended = [name for name in names if drinker.has_condition(name)]
    for name in ended:
        for effect in [e for e in lasting_spells.effects_on(drinker) if name in e['conditions']]:
            lasting_spells._take_off(drinker, effect)
        (drinker.feature_uses or {}).get('save_ends', {}).pop(name, None)
        drinker.conditions.remove(*drinker.conditions.filter(name__iexact=name))
    if ended:
        drinker.save(update_fields=['feature_uses'])
    return ended


def _elixir_of_health(drinker, name):
    ended = _cure(drinker, ('blinded', 'deafened', 'paralyzed', 'poisoned'))
    if not ended:
        raise ValueError(f"{drinker.get_name()} isn't Blinded, Deafened, Paralyzed or Poisoned.")
    return f"is no longer {' or '.join(ended)}"


def _vitality(drinker, name):
    ended = _cure(drinker, ('poisoned',))
    if drinker.get_exhaustion_level() > 0:
        drinker.set_exhaustion_level(0)
        ended.append('exhausted')
    if not ended:
        raise ValueError(f"{drinker.get_name()} isn't Exhausted or Poisoned.")
    return f"is no longer {' or '.join(ended)}"


def _animal_friendship(drinker, name):
    session = drinker.combat_session
    beasts = sorted(
        (p for p in session.participants.filter(is_active=True, current_hp__gt=0).exclude(
            participant_type=drinker.participant_type)
         if (p.get_creature_type() or '').lower() == 'beast' and drinker.get_distance_to(p) <= 30
         and not p.has_condition('charmed')),
        key=drinker.get_distance_to)[:3]
    if not beasts:
        raise ValueError(f'There is no beast to befriend within 30 feet of {drinker.get_name()}.')
    results = []
    for beast in beasts:
        saved, text = roll_save(beast, 'WIS', 13)
        if not saved:
            charmed = _condition('charmed')
            if beast.apply_condition(charmed):
                lasting_spells.add_effect(session, drinker, beast, 'animal friendship', 3, 13, charmed)
                text += ' and is charmed'
            else:
                text += " but can't be charmed"
        results.append(f'{beast.get_name()} {text}')
    return f"befriends animals: {'; '.join(results)}"


def _heroism(drinker, name):
    drinker.temporary_hp = max(10, drinker.temporary_hp)
    _last(drinker, name, gives='bless')
    return 'has 10 temporary HP and is blessed'


def _speed(drinker, name):
    was_hasted = drinker.has_buff('haste')
    _last(drinker, name, rounds=lasting_spells.ROUNDS_IN_A_MINUTE, gives='haste')
    if not was_hasted and drinker.combat_session.get_current_participant() == drinker:
        drinker.attacks_remaining = (drinker.attacks_remaining or 0) + 1
        drinker.action_used = False
        drinker.save(update_fields=['attacks_remaining', 'action_used'])
    return 'is hasted'


def _invisibility(drinker, name):
    invisible = _condition('invisible')
    drinker.apply_condition(invisible)
    _last(drinker, name, conditions=('invisible',))
    return 'turns invisible'


def _poison(drinker, name):
    drinker.take_damage(calculate_damage('4d6')[0], damage_type='poison')
    text = f'takes {drinker.last_damage_dealt} poison damage{drinker.resistance_note()}'
    if drinker.current_hp > 0:
        saved, save = roll_save(drinker, 'CON', 13, helped=drinker.resists_being_poisoned())
        text += f', {save}'
        if not saved:
            poisoned = give_condition(drinker.combat_session, drinker, 'poisoned', name)
            text += ' and is poisoned' if poisoned else " but can't be poisoned"
    return text


def _resistance(drinker, name):
    kind = random.choice(RESISTANCES)
    _last(drinker, f'{name} ({kind.title()})', resists=[kind])
    return f'resists {kind} damage'


def _antitoxin(drinker, name):
    if lasting_spells.affected_by(drinker, 'antitoxin'):
        raise ValueError(f'{drinker.get_name()} is protected already.')
    _last(drinker, name)
    return 'has advantage on saves against poison'


def _giant_strength(drinker, name):
    score = GIANTS[name.split('(')[1].rstrip(')')]
    if (score - 10) // 2 <= drinker.get_ability_modifier('STR'):
        raise ValueError(f'{drinker.get_name()} is already as strong as this potion would make them.')
    _last(drinker, name, strength=score)
    return f'now has a Strength of {score}'


def _gaseous_form(drinker, name):
    _last(drinker, name, gaseous=True)
    return 'turns into a cloud of mist'


def _flying(drinker, name):
    _last(drinker, name, flies=True)
    return 'can fly'


def _invulnerability(drinker, name):
    _last(drinker, name, rounds=lasting_spells.ROUNDS_IN_A_MINUTE, resists='all')
    return 'resists all damage'


def _size(drinker, name):
    # The opposite effects end each other
    for effect in [e for e in _effects(drinker) if e.get('size')]:
        lasting_spells._take_off(drinker, effect)
    if name == 'Potion of Growth':
        _last(drinker, name, size='larger', gives='enlarge/reduce')
        return 'grows'
    _last(drinker, name, size='smaller')
    return 'shrinks'


DRINK = {
    'Antitoxin': _antitoxin,
    'Elixir of Health': _elixir_of_health, 'Potion of Animal Friendship': _animal_friendship,
    'Potion of Diminution': _size, 'Potion of Flying': _flying, 'Potion of Gaseous Form': _gaseous_form,
    'Potion of Growth': _size, 'Potion of Heroism': _heroism, 'Potion of Invisibility': _invisibility,
    'Potion of Invulnerability': _invulnerability, 'Potion of Poison': _poison,
    'Potion of Resistance': _resistance, 'Potion of Speed': _speed, 'Potion of Vitality': _vitality,
    **{f'Potion of Giant Strength ({giant})': _giant_strength for giant in GIANTS},
}


def _refuse(message, code=status.HTTP_400_BAD_REQUEST):
    return Response({'error': message}, status=code)


def _find_owned(character, item_name):
    """The character's potion with this name."""
    if not character:
        return None
    owned = character.character_items.filter(quantity__gt=0).select_related('item')
    exact = owned.filter(item__name__iexact=item_name).first()
    if exact or official_name(item_name) not in HEALING:
        return exact
    return next((one for one in owned if official_name(one.item.name) == official_name(item_name)), None)


def use_potion(session, data):
    """Drink a potion that the character owns, or give it to an ally. Returns the answer for the website."""
    from combat.models import CombatAction, CombatParticipant
    from combat.serializers import CombatActionSerializer

    if session.status != 'active':
        return _refuse('Combat is not active')
    try:
        user = session.participants.get(pk=data.get('participant_id'))
        target = session.participants.get(pk=data.get('target_id') or user.pk)
    except (CombatParticipant.DoesNotExist, ValueError, TypeError):
        return _refuse('Participant not found', status.HTTP_404_NOT_FOUND)

    if session.get_current_participant() != user:
        return _refuse(f"It is not {user.get_name()}'s turn.")
    if not user.is_active or user.current_hp <= 0 or user.is_incapacitated():
        return _refuse(f"{user.get_name()} can't use a potion right now.")
    if is_gaseous(user) or lasting_spells.away(user):
        return _refuse(f"{user.get_name()} can't use items in this form.")
    if user.bonus_action_used:
        return _refuse(f'{user.get_name()} has already used their bonus action this turn.')
    if target.participant_type == 'enemy':
        return _refuse('Cannot use beneficial supplies on a hostile enemy.')
    if lasting_spells.away(target) or is_gaseous(target):
        return _refuse(f"{target.get_name()} can't drink right now.")
    if user.get_distance_to(target) > 5:
        return _refuse(f'{target.get_name()} is too far away. Move within 5 feet to give them a potion.')

    item_name = str(data.get('item_name') or 'Potion of Healing')
    owned = _find_owned(user.character, item_name)
    if not owned:
        return _refuse(f"{user.get_name()} doesn't have a {item_name}.")
    item_name = owned.item.name
    potion = official_name(item_name)
    if not potion:
        return _refuse(f"{item_name} can't be used in a fight.")
    if target.is_dead():
        return _refuse('Target is deceased. Simple potions cannot revive the dead.')
    if target.current_hp <= 0 and potion not in HEALING:
        return _refuse(f'Only a healing potion helps {target.get_name()} at 0 HP.')

    healed, rolled, hp_before = 0, None, target.current_hp
    if potion in HEALING:
        count, more = HEALING[potion]
        rolled = sum(random.randint(1, 4) for _ in range(count)) + more
        target.heal(rolled)
        healed = target.current_hp - hp_before
        result = f'restoring {rolled} HP'
    else:
        try:
            result = f'{target.get_name()} {DRINK[potion](target, potion)}'
        except ValueError as problem:
            return _refuse(str(problem))

    if user.pk == target.pk:
        user = target  # so that saving it doesn't undo what the potion did
    user.bonus_action_used = True
    user.save(update_fields=['bonus_action_used'])
    if owned.quantity > 1:
        owned.quantity -= 1
        owned.save(update_fields=['quantity'])
    else:
        owned.delete()

    how = f'drinks a {item_name}' if user.pk == target.pk else f'administers a {item_name} to {target.get_name()}'
    description = f"{user.get_name()} {how}{', ' if potion in HEALING else ': '}{result}."
    action = CombatAction.objects.create(
        combat_session=session, actor=user, target=target, action_type='item', attack_name=item_name,
        damage_amount=rolled, hit=True, round_number=session.current_round, turn_number=session.current_turn_index,
        description=description)
    return Response({
        'message': description, 'heal_amount': rolled or 0, 'actual_healed': healed, 'target_hp': target.current_hp,
        'action': CombatActionSerializer(action).data,
    })


def end_gaseous_form(session, data):
    """Turn back from mist, as a Bonus Action."""
    creature = session.participants.filter(pk=data.get('participant_id')).first()
    if session.status != 'active' or not creature or not is_gaseous(creature):
        return _refuse('There is no gaseous form to end.')
    if session.get_current_participant() != creature:
        return _refuse(f"It is not {creature.get_name()}'s turn.")
    if creature.bonus_action_used:
        return _refuse(f'{creature.get_name()} has already used their bonus action this turn.')
    for effect in [e for e in _effects(creature) if e.get('gaseous')]:
        lasting_spells._take_off(creature, effect)
    creature.bonus_action_used = True
    creature.save(update_fields=['bonus_action_used'])
    text = f'{creature.get_name()} turns back from mist.'
    lasting_spells._log(session, creature, text)
    if not creature.can_fly():
        creature.handle_flying_fall(session)
    return Response({'message': text})
