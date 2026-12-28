"""Puts heroes and monsters in a combat that is being set up."""
from combat.models import CombatParticipant

# Hard limits for combat participants (Option 1: Balanced Tabletop Limits)
MAX_TOTAL_PARTICIPANTS = 16
MAX_PARTY_PARTICIPANTS = 6
MAX_ENEMY_PARTICIPANTS = 10


def add_hero(session, character):
    """The character needs stats. Returns the new participant."""
    stats = character.stats
    return CombatParticipant.objects.create(
        combat_session=session, participant_type='character', character=character, initiative=0,
        current_hp=stats.hit_points, max_hp=stats.max_hit_points, armor_class=stats.armor_class)


def add_monsters(session, monsters):
    """monsters holds (enemy, count) pairs. More than one of a kind are numbered. Each needs stats."""
    for enemy, count in monsters:
        for number in range(1, count + 1):
            CombatParticipant.objects.create(
                combat_session=session, participant_type='enemy', initiative=0,
                name=f'{enemy.name} {number}' if count > 1 else enemy.name,
                current_hp=enemy.stats.hit_points, max_hp=enemy.stats.hit_points,
                armor_class=enemy.stats.armor_class)
