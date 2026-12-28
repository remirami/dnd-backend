"""The planner page's fights: a party, monsters, and how hard that is."""
from django.db import transaction
from rest_framework import serializers

from bestiary.models import Enemy
from characters.models import Character
from combat.roster import MAX_ENEMY_PARTICIPANTS, MAX_PARTY_PARTICIPANTS

from .models import EncounterPlan, PlannedMonster
from .services import encounter_calculator
from .services.combatants import CLASSES

DEFAULT_CLASS = 'fighter'


class OwnCharacters(serializers.PrimaryKeyRelatedField):
    def get_queryset(self):
        return Character.objects.filter(user=self.context['request'].user, stats__isnull=False)


class PlannedMonsterSerializer(serializers.ModelSerializer):
    enemy_id = serializers.PrimaryKeyRelatedField(source='enemy', queryset=Enemy.objects.filter(stats__isnull=False))
    count = serializers.IntegerField(min_value=1, max_value=MAX_ENEMY_PARTICIPANTS, default=1)
    name = serializers.CharField(source='enemy.name', read_only=True)
    challenge_rating = serializers.CharField(source='enemy.challenge_rating', read_only=True)
    creature_type = serializers.CharField(source='enemy.creature_type', read_only=True)

    class Meta:
        model = PlannedMonster
        fields = ['enemy_id', 'count', 'name', 'challenge_rating', 'creature_type']


class FightSerializer(serializers.Serializer):
    """Who fights, within the limits of a combat."""
    heroes = OwnCharacters(many=True, required=False)
    monsters = PlannedMonsterSerializer(many=True, required=False)

    def validate_heroes(self, heroes):
        heroes = list(dict.fromkeys(heroes))
        if len(heroes) > MAX_PARTY_PARTICIPANTS:
            raise serializers.ValidationError(f'A party has at most {MAX_PARTY_PARTICIPANTS} heroes.')
        return heroes

    def validate_monsters(self, monsters):
        counts = {}
        for monster in monsters:
            counts[monster['enemy']] = counts.get(monster['enemy'], 0) + monster['count']
        if sum(counts.values()) > MAX_ENEMY_PARTICIPANTS:
            raise serializers.ValidationError(f'A fight has at most {MAX_ENEMY_PARTICIPANTS} monsters.')
        return list(counts.items())


class PlannedFightSerializer(FightSerializer):
    """A fight whose party may also have heroes that are only a class and a level."""
    extra_levels = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=20), max_length=MAX_PARTY_PARTICIPANTS, required=False)
    extra_classes = serializers.ListField(
        child=serializers.ChoiceField(CLASSES), max_length=MAX_PARTY_PARTICIPANTS, required=False)

    def validate(self, data):
        plan = self.instance
        heroes = len(data['heroes']) if 'heroes' in data else plan.heroes.count() if plan else 0
        extra = data.get('extra_levels', plan.extra_levels if plan else [])
        if heroes + len(extra) > MAX_PARTY_PARTICIPANTS:
            raise serializers.ValidationError({'heroes': f'A party has at most {MAX_PARTY_PARTICIPANTS} heroes.'})
        # One class for each level, also if only one of the two was sent
        classes = data.get('extra_classes', plan.extra_classes if plan else [])
        data['extra_levels'] = extra
        data['extra_classes'] = [*classes, *[DEFAULT_CLASS] * len(extra)][:len(extra)]
        return data


class EncounterPlanSerializer(PlannedFightSerializer, serializers.ModelSerializer):
    notes = serializers.CharField(max_length=2000, allow_blank=True, required=False)
    party = serializers.SerializerMethodField(help_text='The level of each hero')
    difficulty = serializers.SerializerMethodField()

    class Meta:
        model = EncounterPlan
        fields = ['id', 'name', 'notes', 'heroes', 'extra_levels', 'extra_classes', 'monsters', 'party', 'difficulty',
                  'updated_at']

    def to_representation(self, plan):
        data = super().to_representation(plan)
        # Plans from before heroes had a class
        extra = len(data['extra_levels'])
        data['extra_classes'] = [*data['extra_classes'], *[DEFAULT_CLASS] * extra][:extra]
        return data

    def get_party(self, plan):
        # total_level: the sum of a multiclass hero's levels, which the view looks up
        return [hero.total_level or hero.level for hero in plan.heroes.all()] + plan.extra_levels

    def get_difficulty(self, plan):
        party = self.get_party(plan)
        ratings = [m.enemy.challenge_rating for m in plan.monsters.all() for _ in range(m.count)]
        return encounter_calculator.rate(party, ratings)['difficulty'] if party and ratings else None

    @transaction.atomic
    def create(self, data):
        heroes, monsters = data.pop('heroes', []), data.pop('monsters', [])
        plan = EncounterPlan.objects.create(**data)
        plan.heroes.set(heroes)
        self._set_monsters(plan, monsters)
        return plan

    @transaction.atomic
    def update(self, plan, data):
        heroes, monsters = data.pop('heroes', None), data.pop('monsters', None)
        for field, value in data.items():
            setattr(plan, field, value)
        plan.save()
        if heroes is not None:
            plan.heroes.set(heroes)
        if monsters is not None:
            plan.monsters.all().delete()
            self._set_monsters(plan, monsters)
        return plan

    @staticmethod
    def _set_monsters(plan, monsters):
        PlannedMonster.objects.bulk_create(
            PlannedMonster(plan=plan, enemy=enemy, count=count) for enemy, count in monsters)
