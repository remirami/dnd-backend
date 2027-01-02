import random

from django.db import transaction

from bestiary.models import Enemy
from combat.models import CombatParticipant, CombatSession
from encounters.services.encounter_calculator import budgets, fight_within, party_level, xp_of


# Thematic creature type preferences per arena theme
THEME_PREFERENCES = {
    'colosseum': ['humanoid', 'beast', 'monstrosity', 'giant'],
    'crypt': ['undead', 'fiend'],
    'inferno': ['fiend', 'elemental', 'dragon'],
    'wilds': ['beast', 'plant', 'monstrosity', 'fey', 'dragon'],
    'dungeon': ['aberration', 'monstrosity', 'ooze', 'construct', 'dragon'],
}


# What each wave costs, as a part of the party's XP budget for a Moderate fight. The party gets a full rest after
# waves 3, 6 and 9, so the waves before those are the hardest.
WAVE_BUDGETS = (0.35, 0.45, 0.75, 0.4, 0.55, 0.9, 0.45, 0.6, 0.7, 1.2)
WAVES_UNTIL_REST = 3
SOLO_BUDGET = 0.5  # one hero has nobody to help them, and is out of the run at 0 hit points
# The official budgets grow faster than what heroes can take in many fights in a row, so they shrink above level 5
GENTLE_ABOVE_LEVEL, SMALLER_PER_LEVEL = 5, 1 / 60
# What heroes find makes larger parties stronger with every wave
LOOT_COUNTS_AFTER, LOOT_COUNTS_FROM, HARDER_PER_WAVE = 3, 3, 0.03  # waves, heroes, part of the budget


def rests_after(wave_number):
    return wave_number % WAVES_UNTIL_REST == 0


class WaveGenerator:
    """
    Pillar 1: Procedural Wave Generator.
    Picks monsters that fit the arena's theme, by the encounter budgets of SRD 5.2.1, for Waves 1 to 10
    and beyond into Endless Overtime.
    """

    def budget_for(self, levels, wave_number):
        """The XP that a wave may cost for heroes of these levels."""
        if wave_number <= len(WAVE_BUDGETS):
            part = WAVE_BUDGETS[wave_number - 1]
        else:
            part = 0.9 + 0.1 * (wave_number - len(WAVE_BUDGETS))  # and overtime adds hit points too
        if len(levels) >= LOOT_COUNTS_FROM:
            part *= 1 + HARDER_PER_WAVE * max(0, wave_number - LOOT_COUNTS_AFTER)
        part *= 1 - SMALLER_PER_LEVEL * max(0, party_level(levels) - GENTLE_ABOVE_LEVEL)
        return budgets(levels)['moderate'] * part * (SOLO_BUDGET if len(levels) == 1 else 1)

    def pick_enemies_for_wave(self, theme, levels, wave_number):
        """A list of Enemy instances, with one entry for each monster."""
        levels = [min(20, max(1, level)) for level in levels]
        budget = self.budget_for(levels, wave_number)
        types = THEME_PREFERENCES.get(theme, ['humanoid', 'monstrosity', 'beast'])
        fight = fight_within(levels, budget, types, is_boss=wave_number % 5 == 0)
        if fight:
            return [enemy for enemy, count in fight for _ in range(count)]

        # Nothing is that cheap, such as for one hero of level 1, or the official monsters aren't there
        rated = [(xp_of(e.challenge_rating), e) for e in Enemy.objects.filter(hp__gt=0).exclude(challenge_rating='0')]
        rated = [(xp, e) for xp, e in rated if xp]
        fitting = [(xp, e) for xp, e in rated if e.creature_type in types] or rated
        if not fitting:
            return []
        wanted = max([xp for xp, _ in fitting if xp <= budget], default=min(xp for xp, _ in fitting))
        return [random.choice([e for xp, e in fitting if xp == wanted])]

    @transaction.atomic
    def spawn_wave_session(self, run, wave_number: int) -> CombatSession:
        """
        Creates an active CombatSession for the given wave,
        attaching snapshot heroes and generated enemies as CombatParticipants.
        """
        enemies = self.pick_enemies_for_wave(
            run.theme, [hero.level for hero in run.snapshot_heroes.all()], wave_number)

        from combat.srd_class_triggers import initiative_advantage

        # Create CombatSession
        session = CombatSession.objects.create(
            created_by=run.user,
            is_practice=True,
            status='active',
            current_round=1,
            current_turn_index=0,
            notes=f"Gauntlet: {run.name} - Wave {wave_number}"
        )

        # Every hero gets the tactical boons. CombatParticipant.gauntlet_boon reads them.
        boons = {boon['type']: boon.get('value', True) for boon in run.active_boons}

        # 1. Add Alive Snapshot Heroes
        for hero in run.snapshot_heroes.filter(is_alive=True):
            # Calculate initiative bonus from DEX
            dex_mod = 0
            if hasattr(hero.character, 'stats') and hero.character.stats:
                dex_mod = hero.character.stats.dexterity_modifier

            init_roll = random.randint(1, 20) + dex_mod
            ac_val = 10
            if hasattr(hero.character, 'stats') and hero.character.stats and hero.character.stats.armor_class:
                ac_val = hero.character.stats.armor_class
            elif hasattr(hero.character, 'armor_class') and getattr(hero.character, 'armor_class', None):
                ac_val = hero.character.armor_class

            fighter = CombatParticipant.objects.create(
                combat_session=session,
                character=hero.character,
                participant_type='character',
                current_hp=hero.current_hp,
                max_hp=hero.max_hp,
                armor_class=ac_val,
                initiative=init_roll,
                is_active=True,
                feature_uses={'gauntlet_boons': boons} if boons else {},
            )
            if initiative_advantage(fighter):
                fighter.initiative = max(init_roll, random.randint(1, 20) + dex_mod)
                fighter.save(update_fields=['initiative'])

        # 2. Add Enemies
        for idx, enemy in enumerate(enemies):
            dex_mod = 0
            if hasattr(enemy, 'stats') and enemy.stats:
                dex_mod = enemy.stats.dexterity_modifier

            init_roll = random.randint(1, 20) + dex_mod
            enemy_hp = enemy.hp or 15
            enemy_ac = enemy.ac or 12

            # Apply overtime scalar if endless
            if wave_number > 10:
                overtime_scalar = 1.0 + (0.10 * (wave_number - 10))
                enemy_hp = int(enemy_hp * overtime_scalar)

            CombatParticipant.objects.create(
                combat_session=session,
                participant_type='enemy',
                name=enemy.name,
                current_hp=enemy_hp,
                max_hp=enemy_hp,
                armor_class=enemy_ac,
                initiative=init_roll,
                is_active=True
            )

        return session
