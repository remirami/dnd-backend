"""Effects on another creature that last until the start of the actor's next turn."""

KEY = 'until_turn_of'


def until_next_turn(actor, target, flags=None, condition=None):
    """
    Set `flags` in the target's feature_uses until the start of the actor's next turn. With
    `condition`, that condition (already applied) ends then too.
    """
    if not isinstance(target.feature_uses, dict):
        target.feature_uses = {}
    target.feature_uses.update(flags or {})
    effects = target.feature_uses.setdefault(KEY, {}).setdefault(str(actor.id), {'flags': [], 'conditions': []})
    effects['flags'] = sorted({*effects['flags'], *(flags or {})})
    if condition:
        effects['conditions'] = sorted({*effects['conditions'], condition})
    target.save(update_fields=['feature_uses'])


def end_turn_effects(actor):
    """Called when the actor's turn starts."""
    for target in actor.combat_session.participants.filter(feature_uses__has_key=KEY):
        effects = target.feature_uses[KEY].pop(str(actor.id), None)
        if effects is None:
            continue
        for flag in effects['flags']:
            target.feature_uses.pop(flag, None)
        if not target.feature_uses[KEY]:
            del target.feature_uses[KEY]
        target.save(update_fields=['feature_uses'])
        if effects['conditions']:
            target.conditions.remove(*target.conditions.filter(name__in=effects['conditions']))
