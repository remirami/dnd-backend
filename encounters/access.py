"""Ownership rules for encounters."""
from django.db.models import Q

from .models import Encounter


def usable_encounters(user):
    """
    Encounters the user may use in a combat or campaign: their own, plus
    ownerless ones (system-made, or created before owners were recorded).
    """
    if user.is_staff:
        return Encounter.objects.all()
    return Encounter.objects.filter(Q(created_by=user) | Q(created_by__isnull=True))
