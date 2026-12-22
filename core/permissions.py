"""Shared access rules for the API."""
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import SAFE_METHODS, BasePermission


class IsStaffOrReadOnly(BasePermission):
    """Shared game content: anyone may read it, only staff may change it."""

    def has_permission(self, request, view):
        return request.method in SAFE_METHODS or bool(request.user and request.user.is_staff)


class OwnedParentMixin:
    """
    Stop users attaching records to a parent object they do not own.

    Filtering get_queryset() protects existing rows, but not a create or update
    whose payload points at someone else's object. Set ``owned_parents`` to
    ``{serializer_field: owner_field_on_that_object}``.
    """
    owned_parents = {}

    def check_owned_parents(self, serializer):
        for field, owner_field in self.owned_parents.items():
            parent = serializer.validated_data.get(field)
            if parent is not None and getattr(parent, f'{owner_field}_id') != self.request.user.pk:
                raise ValidationError({field: "Not found"})

    def perform_create(self, serializer):
        self.check_owned_parents(serializer)
        serializer.save()

    def perform_update(self, serializer):
        self.check_owned_parents(serializer)
        serializer.save()
