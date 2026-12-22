"""
Ownership rules for combat data.

Every combat endpoint must look sessions, participants, actions and logs up
through these helpers so one player can never reach another player's combat.
Staff can see everything. Sessions with no owner (created before login was
required) are visible to staff only.
"""
from django.db.models import Q

from combat.models import CombatSession


def owned_by(queryset, user, owner_field='created_by'):
    """Limit a queryset to rows whose combat session belongs to the user."""
    if not user or not user.is_authenticated:
        return queryset.none()
    if user.is_staff:
        return queryset
    return queryset.filter(**{owner_field: user})


def sessions_for(user):
    """Combat sessions the user may read or change."""
    return owned_by(CombatSession.objects.all(), user)


def usable_characters(queryset, user):
    """Characters the user may bring into combat: their own, or shared ones with no owner."""
    if not user or not user.is_authenticated:
        return queryset.none()
    if user.is_staff:
        return queryset
    return queryset.filter(Q(user=user) | Q(user__isnull=True))
