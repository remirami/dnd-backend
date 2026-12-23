"""
How often a character can use a class feature, and what a rest gives back.

SRD 5.2 characters (ruleset_version '2024') and 2014 characters have different tables.
Combat participants and the resting rules both read them from here.
"""


def is_srd_5_2(character) -> bool:
    return getattr(character, 'ruleset_version', '2014') == '2024'


def by_level(level, table):
    """The value of the highest level in `table` that `level` reaches, or 0."""
    return next((value for start, value in sorted(table.items(), reverse=True) if level >= start), 0)


def rage_uses(level, srd_5_2):
    table = {1: 2, 3: 3, 6: 4, 12: 5, 17: 6}
    if not srd_5_2:
        table[20] = 999  # Unlimited
    return by_level(level, table)


def channel_divinity_uses(cleric_level, paladin_level, srd_5_2):
    if srd_5_2:
        return max(by_level(cleric_level, {2: 2, 6: 3, 18: 4}), by_level(paladin_level, {3: 2, 11: 3}))
    return by_level(cleric_level, {2: 1, 6: 2, 18: 3}) or by_level(paladin_level, {3: 1})


def second_wind_uses(level, srd_5_2):
    return by_level(level, {1: 2, 4: 3, 10: 4}) if srd_5_2 else 1


def wild_shape_uses(level, srd_5_2):
    return by_level(level, {2: 2, 6: 3, 17: 4} if srd_5_2 else {2: 2})


def martial_arts_die(level, srd_5_2):
    if srd_5_2:
        return by_level(level, {1: '1d6', 5: '1d8', 11: '1d10', 17: '1d12'})
    return by_level(level, {1: '1d4', 5: '1d6', 11: '1d8', 17: '1d10'})


def restore_after_rest(participant, is_long_rest):
    """Refill the uses that `participant.feature_uses` counts. Doesn't save."""
    uses = participant.feature_uses
    srd_5_2 = is_srd_5_2(participant.character)
    level = participant.character.level or 1

    for key, maximum, short_rest in (
        ('rage_uses_remaining', participant.get_max_rage_uses(), 1 if srd_5_2 else 0),
        ('channel_divinity_uses_remaining', participant.get_channel_divinity_max_uses(), 1 if srd_5_2 else None),
        ('wild_shape_uses_remaining', participant.get_wild_shape_max_uses(), 1 if srd_5_2 else None),
        ('second_wind_uses_remaining', participant.get_second_wind_max_uses(), 1 if srd_5_2 else None),
        ('ki_pool_remaining', participant.get_ki_pool_max(), None),
        ('bardic_inspiration_uses_remaining', participant.get_bardic_inspiration_max_uses(), None if level >= 5 else 0),
    ):
        if maximum <= 0:
            continue
        if is_long_rest or short_rest is None:
            uses[key] = maximum
        else:
            uses[key] = min(maximum, uses.get(key, maximum) + short_rest)

    uses['action_surge_used'] = False
    uses['second_wind_used'] = False
    uses['is_raging'] = False
    uses['relentless_rage_dc'] = 10
    from combat.srd_class_features import LONG_REST_USES, SHORT_REST_USES
    for key in ('innate_sorcery_until', 'superior_defense', 'holy_nimbus', *SHORT_REST_USES, *(LONG_REST_USES if is_long_rest else ())):
        uses.pop(key, None)
    if is_long_rest:
        uses['arcane_recovery_used'] = False
        uses['natural_recovery_used'] = False
        uses['wholeness_of_body_uses'] = 0
        uses['indomitable_used'] = False
        uses['indomitable_used_count'] = 0
        if participant.is_paladin():
            uses['lay_on_hands_pool'] = level * 5
