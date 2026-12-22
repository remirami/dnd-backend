"""Monsters' official condition immunities: the data, how it is stored, and that combat respects it."""
from unittest.mock import patch

from bestiary.condition_immunities import CONDITION_IMMUNITIES, add_condition_immunities
from bestiary.management.commands.purge_non_srd_monsters import SRD_MONSTER_NAMES
from bestiary.models import Condition, Enemy, EnemyConditionImmunity, EnemyStats
from characters.models import CharacterClass
from combat.models import CombatParticipant
from combat.subclasses import resolve_open_hand_technique
from combat.test_saves_and_unconscious import SaveAndConditionTestCase
from combat.weapon_mastery import apply_mastery_on_hit
from encounters.models import Encounter, EncounterEnemy


def add_all():
    return add_condition_immunities(Enemy.objects.all(), Condition, EnemyConditionImmunity)


def immunities(enemy):
    return sorted(enemy.condition_immunities.values_list('condition__name', flat=True))


class ImmunityDataTests(SaveAndConditionTestCase):
    def test_table_uses_known_monsters_and_conditions(self):
        self.assertEqual(set(CONDITION_IMMUNITIES) - SRD_MONSTER_NAMES, set())
        known = {name for name, _ in Condition.CONDITION_CHOICES}
        self.assertEqual({c for names in CONDITION_IMMUNITIES.values() for c in names} - known, set())

    def test_adds_immunities_by_name_and_can_be_repeated(self):
        skeleton = Enemy.objects.create(name='skeleton')
        wisp = Enemy.objects.create(name="Will-o\u2019-Wisp")
        homebrew = Enemy.objects.create(name='Skeleton King')
        added = add_all()
        self.assertEqual(immunities(skeleton), ['exhaustion', 'poisoned'])
        self.assertIn('grappled', immunities(wisp))
        self.assertEqual(immunities(homebrew), [])
        self.assertEqual(added, EnemyConditionImmunity.objects.count())
        self.assertEqual(add_all(), 0)

    def test_keeps_immunities_entered_by_hand(self):
        poisoned = Condition.objects.create(name='Poisoned')
        stunned = Condition.objects.create(name='stunned')
        skeleton = Enemy.objects.create(name='Skeleton')
        for condition in (poisoned, stunned):
            EnemyConditionImmunity.objects.create(enemy=skeleton, condition=condition, notes='mine')
        self.assertEqual(add_all(), 1)
        self.assertEqual(immunities(skeleton), ['Poisoned', 'exhaustion', 'stunned'])
        self.assertEqual(skeleton.condition_immunities.filter(notes='mine').count(), 2)


class ImmunityInCombatTests(SaveAndConditionTestCase):
    def monster(self, *immune_to, creature_type='undead'):
        enemy = Enemy.objects.create(name='Monster', hp=30, ac=10, challenge_rating='5', creature_type=creature_type)
        EnemyStats.objects.create(enemy=enemy, hit_points=30, armor_class=10)
        for name in immune_to:
            condition, _ = Condition.objects.get_or_create(name=name)
            EnemyConditionImmunity.objects.create(enemy=enemy, condition=condition)
        placed = EncounterEnemy.objects.create(
            encounter=Encounter.objects.create(name='E'), enemy=enemy, name='Monster', current_hp=30,
        )
        return CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', encounter_enemy=placed,
            initiative=5, current_hp=30, max_hp=30, armor_class=10,
        )

    def become(self, class_name):
        self.hero.character.character_class = CharacterClass.objects.create(name=class_name, hit_dice='d8')
        self.hero.character.save()

    def use_feature(self, feature, target=None):
        with patch('combat.views.combat_action_views.roll_d20', return_value=(1, '1')):
            response = self.client.post(f'/api/combat/sessions/{self.session.id}/use_feature/', {
                'participant_id': self.hero.id, 'feature_name': feature, 'target_id': target and target.id,
            }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_stunning_strike(self):
        self.become('monk')
        for immune, stuns in ((['stunned'], False), ([], True)):
            with self.subTest(immune=immune):
                target = self.monster(*immune)
                data = self.use_feature('Stunning Strike', target)
                self.assertEqual(data['stun_success'], stuns)
                self.assertEqual('immune' in data['message'], not stuns)
                self.assertEqual(target.has_condition('stunned'), stuns)

    def test_practice_and_gauntlet_monsters_are_matched_by_name(self):
        zombie = Enemy.objects.create(name='Zombie', hp=22, ac=8, creature_type='undead')
        EnemyStats.objects.create(enemy=zombie, hit_points=22, armor_class=8)
        add_all()
        poisoned = Condition.objects.get(name='poisoned')
        frightened = Condition.objects.create(name='frightened')
        # The website adds practice monsters like this, the gauntlet by name alone
        response = self.client.post(f'/api/combat/sessions/{self.session.id}/add_participant/', {
            'participant_type': 'enemy', 'enemy_id': zombie.id, 'enemy_name': 'Zombie 2',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        practice = CombatParticipant.objects.get(pk=response.data['participant']['id'])
        gauntlet = CombatParticipant.objects.create(
            combat_session=self.session, participant_type='enemy', name='Zombie',
            initiative=1, current_hp=22, max_hp=22, armor_class=8,
        )
        for participant in (practice, gauntlet):
            self.assertFalse(participant.apply_condition(poisoned))
            self.assertTrue(participant.apply_condition(frightened))

    def test_turn_undead(self):
        self.become('cleric')
        ghost, zombie = self.monster('frightened'), self.monster()
        self.use_feature('Turn Undead')
        self.assertFalse(ghost.has_condition('frightened'))
        self.assertTrue(zombie.has_condition('frightened'))

    def test_grapple(self):
        url = f'/api/combat/sessions/{self.session.id}/grapple/'
        for immune, code in ((['grappled'], 400), ([], 200)):
            with self.subTest(immune=immune):
                target = self.monster(*immune)
                response = self.client.post(
                    url, {'grappler_id': self.hero.id, 'target_id': target.id}, format='json')
                self.assertEqual(response.status_code, code, response.data)

    def test_topple_and_open_hand(self):
        for immune in (['prone'], []):
            with self.subTest(immune=immune):
                Condition.objects.get_or_create(name='prone')
                falls = not immune
                target = self.monster(*immune)
                self.hero.feature_uses = {'has_weapon_mastery': True}
                with patch('combat.utils.roll_d20', return_value=(1, '1')):
                    result = apply_mastery_on_hit(
                        self.session, self.hero, target, 'Maul', None, damage_amount=5, damage_type='bludgeoning',
                        attack_total=15, ability_mod=3, proficiency_bonus=3,
                    )
                self.assertEqual(result['target_toppled'], falls)
                self.assertEqual(target.has_condition('prone'), falls)
                other = self.monster(*immune)
                with patch('combat.subclasses.roll_d20', return_value=(1, '1')):
                    result = resolve_open_hand_technique(self.session, self.hero, other, 'topple')
                self.assertEqual(result['target_prone'], falls)
                self.assertEqual(other.has_condition('prone'), falls)

    def test_exhaustion_and_falling(self):
        target = self.monster('exhaustion', 'prone')
        self.assertEqual(target.set_exhaustion_level(3), 0)
        self.assertFalse(target.has_condition('exhaustion'))
        target.altitude, target.is_flying = 10, True
        target.save()
        with patch('random.randint', return_value=1):
            target.handle_flying_fall(self.session)
        self.assertFalse(target.has_condition('prone'))
        self.assertEqual(self.hero.set_exhaustion_level(3), 3)

    def test_adding_a_condition_by_hand_is_refused(self):
        target = self.monster('poisoned')
        response = self.client.post(f'/api/combat/participants/{target.id}/add_condition/', {
            'condition_id': Condition.objects.get(name='poisoned').id,
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(target.has_condition('poisoned'))
