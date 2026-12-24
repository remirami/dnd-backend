"""The SRD 5.2.1 monsters: updating the database to them, and playing out their actions."""
from unittest.mock import patch

from django.apps import apps

from bestiary.management.commands.purge_non_srd_monsters import SRD_MONSTER_NAMES
from bestiary.models import Condition, Enemy, EnemyAction, EnemyStats, EnemyTrait
from bestiary.srd_monsters import RENAMED_MONSTERS, load_srd_monsters, update_srd_monsters
from combat.combat_ai import (
    _check_action_range,
    _get_enemy_attacks,
    _get_ready_special_action,
    execute_ai_legendary_action,
    resolve_enemy_turn,
)
from combat.models import CombatAction, CombatParticipant
from combat.monster_effects import inflict_conditions
from combat.test_saves_and_unconscious import SaveAndConditionTestCase
from encounters.models import Encounter, EncounterEnemy


def update(*names):
    monsters = [m for m in load_srd_monsters() if not names or m['name'] in names]
    return update_srd_monsters(lambda name: apps.get_model('bestiary', name), monsters=monsters)


class UpdateMonstersTests(SaveAndConditionTestCase):
    def test_every_monster_is_complete(self):
        self.assertEqual(update(), (0, 330))
        self.assertEqual(update(), (330, 0))
        self.assertEqual(EnemyStats.objects.count(), 330)
        self.assertFalse(Enemy.objects.filter(actions__isnull=True).exclude(
            name__in=['Seahorse', 'Shrieker Fungus']).exists())
        self.assertEqual(set(RENAMED_MONSTERS.values()) - {m['name'] for m in load_srd_monsters()}, set())
        self.assertEqual(set(Enemy.objects.values_list('name', flat=True)) - SRD_MONSTER_NAMES, set())

    def test_old_monsters_are_changed_in_place(self):
        zombie = Enemy.objects.create(name='zombie', hp=22, ac=8)
        EnemyTrait.objects.create(enemy=zombie, name='Old trait')
        goblin = Enemy.objects.create(name='Goblin', hp=7, ac=15)
        homebrew = Enemy.objects.create(name='Zombie Duke', hp=99, ac=15)
        encounter = Encounter.objects.create(name='Ambush')
        placed = EncounterEnemy.objects.create(encounter=encounter, enemy=goblin, name='Snik', current_hp=7)
        self.assertEqual(update('Zombie', 'Goblin Warrior', 'Skeleton'), (2, 1))
        zombie.refresh_from_db()
        placed.refresh_from_db()
        homebrew.refresh_from_db()
        self.assertEqual((zombie.name, zombie.hp, zombie.stats.hit_points), ('Zombie', 15, 15))
        self.assertEqual([t.name for t in zombie.traits.all()], ['Undead Fortitude'])
        self.assertEqual((placed.enemy_id, placed.enemy.name), (goblin.pk, 'Goblin Warrior'))
        self.assertEqual(homebrew.hp, 99)

    def test_older_name_is_left_alone_when_the_new_one_exists(self):
        old, new = Enemy.objects.create(name='Goblin'), Enemy.objects.create(name='Goblin Warrior')
        self.assertEqual(update('Goblin Warrior'), (1, 0))
        old.refresh_from_db()
        new.refresh_from_db()
        self.assertEqual((old.name, new.hp), ('Goblin', 10))


class MonsterFightCase(SaveAndConditionTestCase):
    def monster(self, name, **values):
        update(RENAMED_MONSTERS.get(name, name))
        return CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', name=name,
            **{'initiative': 5, 'current_hp': 300, 'max_hp': 300, 'armor_class': 15, **values},
        )

    def conditions(self):
        return sorted(c.name for c in self.hero.conditions.all())

    def act(self, monster, name):
        return monster.resolve_enemy().actions.get(name=name)

    def next_turn(self):
        self.session.refresh_from_db()
        self.session.next_turn()


class MonsterActionTests(MonsterFightCase):
    def test_older_name_in_a_fight_still_finds_the_monster(self):
        self.assertEqual(self.monster('Goblin').resolve_enemy().name, 'Goblin Warrior')

    def test_saves_come_from_the_stat_block(self):
        dragon = self.monster('Adult Red Dragon')
        self.assertEqual([dragon.get_save_modifier(a) for a in ('DEX', 'WIS', 'STR')], [6, 7, 8])

    def test_attacks_leave_out_legendary_and_bonus_actions(self):
        dragon = self.monster('Adult Red Dragon')
        weapons = [a['name'] for a in _get_enemy_attacks(dragon, dragon.resolve_enemy()) if not a['is_spell']]
        self.assertEqual(weapons, ['Rend'])
        bronze = self.monster('Ancient Bronze Dragon')
        bronze.recharge_state = {a.name: False for a in bronze.resolve_enemy().actions.filter(has_recharge=True)}
        special = _get_ready_special_action(bronze, bronze.resolve_enemy())
        self.assertNotEqual(getattr(special, 'name', None), 'Thunderclap')

    def test_multiattack_is_played_out(self):
        dragon = self.monster('Adult Red Dragon', recharge_state={'Fire Breath': False})
        with patch('combat.combat_ai._get_ready_special_action', return_value=None), \
                patch('combat.monster_spells.plan_spell', return_value=None):
            attacks = [a for a in resolve_enemy_turn(self.session, dragon) if a.get('type') == 'attack']
        self.assertGreaterEqual(len(attacks), 1)
        self.assertEqual(dragon.resolve_enemy().multiattack.sequence, [{'action_name': 'Rend', 'count': 3}])

    def test_condition_without_save_ends_after_the_targets_next_turn(self):
        lich = self.monster('Lich', initiative=20)
        self.session.current_round = 1
        self.session.save()
        self.assertEqual(inflict_conditions(self.session, lich, self.hero, self.act(lich, 'Paralyzing Touch')), ['paralyzed'])
        with patch('combat.combat_ai.execute_ai_legendary_action'):
            self.next_turn()  # the hero's turn
            self.assertEqual(self.conditions(), ['paralyzed'])
            self.next_turn()  # the next round
        self.assertEqual(self.conditions(), [])

    def test_repeated_save_ends_condition(self):
        doppelganger = self.monster('Doppelganger')  # acts after the hero
        inflict_conditions(self.session, doppelganger, self.hero, self.act(doppelganger, 'Unsettling Visage'))
        with patch('combat.monster_effects.roll_d20', return_value=(1, '1')):
            self.next_turn()
        self.assertEqual(self.conditions(), ['frightened'])
        with patch('combat.monster_effects.roll_d20', return_value=(20, '20')):
            self.next_turn()
            self.assertEqual(self.conditions(), ['frightened'])  # only at the end of the hero's own turn
            self.next_turn()
        self.assertEqual(self.conditions(), [])

    def test_grapple_and_what_comes_with_it_end_together(self):
        crocodile = self.monster('Crocodile')
        inflict_conditions(self.session, crocodile, self.hero, self.act(crocodile, 'Bite'))
        self.hero.refresh_from_db()
        self.assertEqual((self.conditions(), self.hero.grappled_by), (['grappled', 'restrained'], crocodile))
        self.hero.release_grapple()
        self.assertEqual(self.conditions(), [])

    def test_attack_endpoint_inflicts_condition_without_save(self):
        bear = self.monster('Brown Bear', initiative=20)
        with patch('combat.views.combat_action_views.roll_d20', return_value=(15, '15')):
            response = self.client.post(f'/api/combat/sessions/{self.session.id}/attack/', {
                'attacker_id': bear.id, 'target_id': self.hero.id, 'attack_name': 'Claw',
            }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.conditions(), ['prone'])

    def test_legendary_attack_and_save(self):
        # Enough hit points to stay up whatever the dice show
        self.hero.current_hp = self.hero.max_hp = 5000
        self.hero.save()
        dragon = self.monster('Adult Red Dragon', legendary_actions_max=3, legendary_actions_remaining=3)
        with patch('combat.monster_spells.plan_spell', return_value=None):
            self.assertEqual(execute_ai_legendary_action(self.session, dragon)['action_name'], 'Pounce')
        bronze = self.monster('Ancient Bronze Dragon', legendary_actions_max=3, legendary_actions_remaining=3)
        with patch('combat.monster_spells.plan_spell', return_value=None), \
                patch('combat.combat_ai.roll_d20', return_value=(1, '1')):
            used = {execute_ai_legendary_action(self.session, bronze)['action_name'] for _ in range(2)}
        self.assertEqual(used, {'Pounce', 'Thunderclap'})
        self.assertIn('deafened', self.conditions())
        self.assertEqual(CombatAction.objects.filter(is_legendary_action=True).count(), 3)

    def test_thrown_weapon_reaches_further_than_melee(self):
        guard = self.monster('Guard', position_x=5, position_y=5)
        spear = self.act(guard, 'Spear')
        self.hero.position_x, self.hero.position_y = 25, 5
        self.assertEqual(_check_action_range(guard, self.hero, spear)[0:2], (True, False))
        self.hero.position_x = 50
        self.assertEqual(_check_action_range(guard, self.hero, spear)[0:2], (True, True))

    def test_action_without_damage_does_none(self):
        enemy = Enemy.objects.create(name='Starer')
        stare = EnemyAction.objects.create(
            enemy=enemy, name='Stare', attack_type='saving_throw', saving_throw_dc=30, saving_throw_ability='WIS')
        stare.conditions_inflicted.add(Condition.objects.get_or_create(name='frightened')[0])
        starer = CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', name='Starer', current_hp=9, max_hp=9,
            initiative=1, armor_class=10)
        resolve_enemy_turn(self.session, starer)
        self.hero.refresh_from_db()
        self.assertEqual((self.hero.current_hp, self.conditions()), (40, ['frightened']))
