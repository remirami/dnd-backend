from django.db.models import Case, Q, When
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from core.permissions import IsStaffOrReadOnly
from core.srd_content import srd_items

from .catalog import catalog
from .models import Armor, Consumable, Item, ItemCategory, ItemProperty, MagicItem, Weapon
from .serializers import (
    ArmorSerializer,
    ConsumableSerializer,
    ItemCategorySerializer,
    ItemPropertySerializer,
    ItemSerializer,
    MagicItemSerializer,
    WeaponSerializer,
    serialize_item,
)


class ItemCategoryViewSet(viewsets.ModelViewSet):
    """API endpoint for item categories"""
    queryset = ItemCategory.objects.all()
    serializer_class = ItemCategorySerializer
    permission_classes = [IsStaffOrReadOnly]


def _ordinary_or_magical(queryset, request):
    """
    Ordinary weapons and armor, or with ?is_magical=true the magic ones.

    Character creation lists these as starting equipment, so magic ones have to be asked for.
    """
    return queryset.filter(is_magical=request.query_params.get('is_magical', '').lower() == 'true')


class ItemPropertyViewSet(viewsets.ModelViewSet):
    """API endpoint for item properties"""
    queryset = ItemProperty.objects.all()
    serializer_class = ItemPropertySerializer
    permission_classes = [IsStaffOrReadOnly]


class ItemViewSet(viewsets.ModelViewSet):
    """API endpoint for base items"""
    queryset = Item.objects.all()
    serializer_class = ItemSerializer
    permission_classes = [IsStaffOrReadOnly]
    
    def get_queryset(self):
        queryset = Item.objects.select_related('category', 'magicitem', 'weapon', 'armor').prefetch_related('properties')
        if self.action == 'list':
            queryset = srd_items(queryset)
        search = self.request.query_params.get('search', None)
        category = self.request.query_params.get('category', None)
        rarity = self.request.query_params.get('rarity', None)
        item_type = self.request.query_params.get('item_type', None)
        is_magical = self.request.query_params.get('is_magical', None)
        
        if search:
            queryset = queryset.filter(Q(name__icontains=search) | Q(family__icontains=search))
        if category:
            queryset = queryset.filter(category__name__icontains=category)
        if rarity:
            queryset = queryset.filter(rarity=rarity)
        if is_magical is not None:
            queryset = queryset.filter(is_magical=is_magical.lower() == 'true')
        
        if item_type:
            queryset = queryset.filter(item_type=item_type)
        if search:
            # The item itself comes before its magic versions
            return queryset.annotate(match=Case(
                When(name__iexact=search, then=0),
                When(name__istartswith=search, then=1),
                default=2,
            )).order_by('is_magical', 'match', 'name')
        return queryset.order_by('name')

    def retrieve(self, request, *args, **kwargs):
        return Response(serialize_item(self.get_object()))

    @action(detail=False, methods=['get'])
    def catalog(self, request):
        """All items at once, for browsing: each one once, with the versions it comes in."""
        return Response(catalog())


class WeaponViewSet(viewsets.ModelViewSet):
    """API endpoint for weapons"""
    queryset = Weapon.objects.all()
    serializer_class = WeaponSerializer
    permission_classes = [IsStaffOrReadOnly]
    pagination_class = None
    
    def get_queryset(self):
        queryset = Weapon.objects.all()
        if self.action == 'list':
            queryset = _ordinary_or_magical(srd_items(queryset), self.request)
        weapon_type = self.request.query_params.get('weapon_type', None)
        category = self.request.query_params.get('category', None)  # 'simple' or 'martial'
        finesse = self.request.query_params.get('finesse', None)
        
        if weapon_type:
            queryset = queryset.filter(weapon_type=weapon_type)
            
        if category:
            # Filter by simple or martial types
            # Use icontains because DB might have "Simple Melee Weapons" or "simple_melee"
            if category.lower() == 'simple':
                queryset = queryset.filter(weapon_type__icontains='simple')
            elif category.lower() == 'martial':
                queryset = queryset.filter(weapon_type__icontains='martial')
                
        if finesse is not None:
            queryset = queryset.filter(finesse=finesse.lower() == 'true')
        
        return queryset


class ArmorViewSet(viewsets.ModelViewSet):
    """API endpoint for armor"""
    queryset = Armor.objects.all()
    serializer_class = ArmorSerializer
    permission_classes = [IsStaffOrReadOnly]
    
    def get_queryset(self):
        queryset = Armor.objects.all()
        if self.action == 'list':
            queryset = _ordinary_or_magical(srd_items(queryset), self.request)
        armor_type = self.request.query_params.get('armor_type', None)
        
        if armor_type:
            queryset = queryset.filter(armor_type=armor_type)
        
        return queryset


class ConsumableViewSet(viewsets.ModelViewSet):
    """API endpoint for consumables"""
    queryset = Consumable.objects.all()
    serializer_class = ConsumableSerializer
    permission_classes = [IsStaffOrReadOnly]
    
    def get_queryset(self):
        queryset = Consumable.objects.all()
        consumable_type = self.request.query_params.get('consumable_type', None)
        
        if consumable_type:
            queryset = queryset.filter(consumable_type=consumable_type)
        
        return queryset


class MagicItemViewSet(viewsets.ModelViewSet):
    """API endpoint for magic items"""
    queryset = MagicItem.objects.all()
    serializer_class = MagicItemSerializer
    permission_classes = [IsStaffOrReadOnly]
    
    def get_queryset(self):
        queryset = MagicItem.objects.all()
        if self.action == 'list':
            queryset = srd_items(queryset)
        rarity = self.request.query_params.get('rarity', None)
        attunement_required = self.request.query_params.get('attunement_required', None)
        
        if rarity:
            queryset = queryset.filter(rarity=rarity)
        if attunement_required is not None:
            queryset = queryset.filter(attunement_required=attunement_required.lower() == 'true')
        
        return queryset
