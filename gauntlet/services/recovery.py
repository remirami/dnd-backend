"""
How the heroes recover between the waves of a Gauntlet.

Hit points and Hit Dice are kept on the run's heroes. Spell slots, points and the charges of items are spent on
their characters, which are copies for the run (see copies.py). In runs from before that, these were the players'
own characters, and get back what they spent when the run is over.
"""
import random

from combat import item_charges

HIGHEST_SURGE = 5  # the highest level of spell slot that Arcane Surge brings back


def _die_size(hero):
    digits = ''.join(c for c in (hero.hit_die_type or '').lower().split('d')[-1] if c.isdigit())
    return int(digits or 8)


def _stats(hero):
    return getattr(hero.character, 'stats', None)


def _get_up(hero, hit_points):
    hero.is_alive = True
    hero.current_hp = hit_points
    hero.death_saves = {'successes': 0, 'failures': 0}


def take_breather(run):
    """Fallen heroes get up with a quarter of their hit points, and everyone spends a third of their Hit Dice."""
    healed, returned = 0, []
    for hero in run.snapshot_heroes.all():
        before = hero.current_hp
        if not hero.is_alive or hero.current_hp <= 0:
            _get_up(hero, max(1, hero.max_hp // 4))
            returned.append(hero.name)
        stats = _stats(hero)
        bonus = stats.constitution_modifier if stats else 0
        for _ in range(max(1, round(hero.hit_dice_total / 3))):
            if hero.hit_dice_remaining <= 0 or hero.current_hp >= hero.max_hp:
                break
            hero.hit_dice_remaining -= 1
            hero.current_hp = min(hero.max_hp, hero.current_hp + max(1, random.randint(1, _die_size(hero)) + bonus))
        healed += hero.current_hp - before
        hero.save()
    message = f'Party took a breather, restoring {healed} HP.'
    if returned:
        message += f" {' and '.join(returned)} can fight again."
    return {'message': message, 'healed_hp': healed, 'returned': returned}


def surge(run):
    """Every hero who can still fight regains their highest spent spell slot."""
    restored = []
    for hero in run.snapshot_heroes.filter(is_alive=True):
        stats = _stats(hero)
        spent = dict(stats.expended_spell_slots or {}) if stats else {}
        levels = [level for level, count in spent.items() if str(level).isdigit() and int(level) <= HIGHEST_SURGE and count > 0]
        if not levels:
            continue
        level = max(levels, key=int)
        spent[level] -= 1
        stats.expended_spell_slots = spent
        stats.save(update_fields=['expended_spell_slots'])
        restored.append(f'{hero.name} (level {level})')
    message = f"Arcane Surge restored a spell slot for {', '.join(restored)}." if restored else 'Arcane Surge: nobody had spent a spell slot.'
    return {'message': message, 'restored_slots': len(restored)}


def full_rest(run):
    """Everything comes back, also the fallen heroes."""
    for hero in run.snapshot_heroes.all():
        _get_up(hero, hero.max_hp)
        hero.hit_dice_remaining = hero.hit_dice_total
        hero.save()
    restore_characters(run)


def restore_characters(run):
    """Give the characters back the spell slots, points and charges that they spent in the run."""
    for hero in run.snapshot_heroes.select_related('character__stats'):
        if hero.character:
            item_charges.dawn(hero.character)
        stats = _stats(hero)
        if stats:
            stats.expended_spell_slots = {}
            stats.created_spell_slots = {}
            stats.ki_points_used = 0
            stats.sorcery_points_used = 0
            stats.save(update_fields=['expended_spell_slots', 'created_spell_slots', 'ki_points_used', 'sorcery_points_used'])
