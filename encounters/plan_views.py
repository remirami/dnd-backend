"""Fights that players prepare on the planner page."""
from django.db import transaction
from django.db.models import Prefetch, Sum
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from characters.models import Character
from combat.models import CombatSession
from combat.roster import add_hero, add_monsters
from combat.utils import enforce_user_combat_limits

from .models import EncounterPlan, PlannedMonster
from .plan_serializers import EncounterPlanSerializer, FightSerializer

MAX_PLANS_PER_USER = 50


class EncounterPlanViewSet(viewsets.ModelViewSet):
    """The player's own plans. Not even staff see another player's."""
    serializer_class = EncounterPlanSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None  # There are at most MAX_PLANS_PER_USER

    def get_queryset(self):
        return EncounterPlan.objects.filter(user=self.request.user).prefetch_related(
            Prefetch('heroes', Character.objects.annotate(total_level=Sum('class_levels__level')).order_by('id')),
            Prefetch('monsters', PlannedMonster.objects.select_related('enemy')),
        )

    def create(self, request, *args, **kwargs):
        if EncounterPlan.objects.filter(user=request.user).count() >= MAX_PLANS_PER_USER:
            raise ValidationError({
                'error': f'You can save at most {MAX_PLANS_PER_USER} plans. Delete one that you no longer need.',
                'code': 'PLAN_LIMIT_REACHED',
            })
        return self._save(self.get_serializer(data=request.data), status.HTTP_201_CREATED, user=request.user)

    def update(self, request, *args, partial=False, **kwargs):
        plan = self.get_object()
        return self._save(self.get_serializer(plan, data=request.data, partial=partial), status.HTTP_200_OK)

    def _save(self, serializer, code, **extra):
        serializer.is_valid(raise_exception=True)
        plan = serializer.save(**extra)
        return Response(self.get_serializer(self.get_queryset().get(pk=plan.pk)).data, status=code)

    @action(detail=False, methods=['post'])
    def start(self, request):
        """
        Set up a combat with these heroes and monsters, which needn't be a saved plan.

        POST /api/encounter-plans/start/
        {"heroes": [3, 8], "monsters": [{"enemy_id": 12, "count": 3}], "auto_delete_oldest": false}

        Returns {"session_id"}. The player can still change who fights before the combat starts.
        """
        fight = FightSerializer(data=request.data, context=self.get_serializer_context())
        fight.is_valid(raise_exception=True)
        monsters = fight.validated_data.get('monsters')
        if not monsters:
            raise ValidationError({'monsters': 'Pick at least one monster.'})

        with transaction.atomic():
            enforce_user_combat_limits(
                request.user, auto_delete_oldest=request.data.get('auto_delete_oldest') is True)
            session = CombatSession.objects.create(created_by=request.user, status='preparing', is_practice=True)
            for hero in fight.validated_data.get('heroes', []):
                add_hero(session, hero)
            add_monsters(session, monsters)
        return Response({'session_id': session.pk}, status=status.HTTP_201_CREATED)
