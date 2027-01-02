"""What a monster's action does to its target besides damage, and how long that lasts."""
from django.utils import timezone

from bestiary.models import Condition
from combat.condition_effects import is_condition_immune
from combat.utils import roll_d20

# These end by standing up or escaping, not after some time
UNTIMED_CONDITIONS = {'prone', 'grappled'}


def _last_round_of_next_turn(session, target):
    """The round in which the target's next turn is."""
    order = [p.pk for p in session.get_initiative_order()]
    still_to_act = target.pk in order and order.index(target.pk) > session.current_turn_index
    return session.current_round + (0 if still_to_act else 1)


def _grapple(source, target):
    """Record who grapples whom, so that the target can escape and the grapple ends when they part."""
    if target.grappled_by_id is None:
        target.grappled_by = source
        target.save(update_fields=['grappled_by'])
        source.is_grappling = True
        source.save(update_fields=['is_grappling'])


def inflict_conditions(session, source, target, action):
    """
    Give `target` the conditions of a monster's action, except those it's immune to.
    Call this once the attack has hit or the save has failed. Returns the names of the conditions.

    A condition that lasts "until the end of its next turn" ends with that round. One that allows
    repeated saves ends with a successful save at the end of the target's turn. Where the stat block
    has another way out that the game doesn't have (such as destroying a web), the target gets
    repeated saves too, or, if the action has no save, the condition ends after its next turn.
    """
    from combat.models import ConditionApplication

    if target.current_hp <= 0:
        return []
    conditions = [c for c in action.conditions_inflicted.all() if not is_condition_immune(target, c.name)]
    names = {c.name.lower() for c in conditions}
    for condition in conditions:
        name = condition.name.lower()
        target.conditions.add(condition)
        if name == 'grappled':
            _grapple(source, target)
        if name in UNTIMED_CONDITIONS:
            continue
        if not isinstance(target.feature_uses, dict):
            target.feature_uses = {}
        if name == 'restrained' and 'grappled' in names:  # ends with the grapple
            target.feature_uses['pinned_by'] = source.pk
            target.save(update_fields=['feature_uses'])
            continue

        # Being hit again starts the time anew
        target.condition_applications.filter(condition=condition, removed_at__isnull=True).update(
            removed_at=timezone.now(), removal_reason='replaced',
        )
        save_ends = target.feature_uses.setdefault('save_ends', {})
        save_ends.pop(name, None)
        if action.saving_throw_dc and not action.condition_ends_next_turn:
            save_ends[name] = {
                'dc': action.saving_throw_dc, 'ability': action.saving_throw_ability or 'CON', 'source': action.name,
            }
        else:
            last_round = _last_round_of_next_turn(session, target)
            ConditionApplication.objects.create(
                participant=target, condition=condition, applied_round=session.current_round,
                applied_turn=session.current_turn_index, duration_type='round',
                duration_rounds=1, expires_at_round=last_round,
                source_type='ability', source_name=action.name[:100],
            )
        target.save(update_fields=['feature_uses'])
    return [c.name for c in conditions]


def repeat_saves(session, participant):
    """At the end of a creature's turn, let it save again against the conditions that allow it."""
    from combat.models import CombatAction
    from combat.srd_class_triggers import rescue_save, save_advantage

    save_ends = (participant.feature_uses or {}).get('save_ends')
    if not save_ends:
        return
    active = {c.name.lower(): c for c in participant.conditions.all()}
    for name, save in list(save_ends.items()):
        if name not in active:
            del save_ends[name]
            continue
        roll, _ = roll_d20(advantage=save_advantage(participant, save['ability']) or (
            name == 'poisoned' and participant.resists_being_poisoned()))
        total, _ = rescue_save(
            participant, save['ability'], roll, roll + participant.get_save_modifier(save['ability']), save['dc'], [name])
        success = total >= save['dc']
        if success:
            participant.conditions.remove(active[name])
            del save_ends[name]
        becomes = '' if success else save.get('becomes', '')
        if becomes:
            del save_ends[name]
            worse = Condition.objects.filter(name__iexact=becomes).first()
            participant.conditions.remove(active[name])
            if worse:
                participant.conditions.add(worse)
        if save.get('becomes') and success:
            participant.feature_uses.pop('magically_asleep', None)
        CombatAction.objects.create(
            combat_session=session, actor=participant, action_type='other',
            round_number=session.current_round, turn_number=session.current_turn_index,
            description=(
                f"{participant.get_name()} rolled {total} on a DC {save['dc']} {save['ability']} save against "
                f"{save['source']} and is "
                f"{'no longer ' + name if success else 'now ' + becomes if becomes else 'still ' + name}."
            ),
        )
    participant.save(update_fields=['feature_uses'])
