from rest_framework import serializers

from combat import magic_gear, spell_scrolls, supplies
from combat.potions import effect_text

from .catalog import in_fights, price
from .models import Armor, Consumable, Item, ItemCategory, ItemProperty, MagicItem, Weapon


class ItemPropertySerializer(serializers.ModelSerializer):
    """Serializer for item properties"""
    class Meta:
        model = ItemProperty
        fields = '__all__'


class ItemCategorySerializer(serializers.ModelSerializer):
    """Serializer for item categories"""
    class Meta:
        model = ItemCategory
        fields = '__all__'


class ItemSerializer(serializers.ModelSerializer):
    """Base item serializer"""
    category = ItemCategorySerializer(read_only=True)
    category_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    properties = ItemPropertySerializer(many=True, read_only=True)
    property_ids = serializers.PrimaryKeyRelatedField(
        many=True, queryset=ItemProperty.objects.all(), write_only=True, required=False
    )
    rarity_display = serializers.CharField(source='get_rarity_display', read_only=True)
    magic = serializers.SerializerMethodField()
    price = serializers.SerializerMethodField()
    in_fights = serializers.SerializerMethodField()
    drink = serializers.SerializerMethodField()
    power = serializers.SerializerMethodField()
    supply = serializers.SerializerMethodField()
    type_choices = serializers.SerializerMethodField()
    
    class Meta:
        model = Item
        fields = '__all__'
    
    def get_magic(self, item):
        """The bonuses and charges of a magic item, which can be a weapon or armor as well."""
        magic = getattr(item, 'magicitem', item)
        if not isinstance(magic, MagicItem):
            return None
        return {field: getattr(magic, field) for field in (
            'bonus_to_hit', 'bonus_to_damage', 'bonus_to_ac', 'bonus_to_saves', 'charges', 'recharge')}

    def get_price(self, item):
        return price(item.cost_cp, item.value, item.is_magical)

    def get_in_fights(self, item):
        magic = self.get_magic(item) or {}
        is_equipment = isinstance(item, (Weapon, Armor)) or hasattr(item, 'weapon') or hasattr(item, 'armor')
        has_bonus = any(magic.get(f'bonus_to_{kind}') for kind in ('hit', 'damage', 'ac', 'saves'))
        return in_fights(item.name, item.family, item.is_magical, is_equipment, has_bonus)

    def get_power(self, item):
        """What an equipped magic weapon, armor or ring does in a fight, if it's more than a bonus."""
        if item.family == spell_scrolls.FAMILY:
            return spell_scrolls.EFFECT
        return magic_gear.EFFECTS.get(item.family)

    def get_supply(self, item):
        """How something like Acid or a Net is used in a fight, and what it does there. None for other items."""
        return supplies.usage(item)

    def get_type_choices(self, item):
        """The damage types that its owner can choose from, for items that protect against one."""
        return magic_gear.CHOICES.get(item.family, ())

    def get_drink(self, item):
        """What drinking it does in a fight, or None if that isn't possible."""
        return effect_text(item.name)

    def create(self, validated_data):
        property_ids = validated_data.pop('property_ids', [])
        item = Item.objects.create(**validated_data)
        if property_ids:
            item.properties.set(property_ids)
        return item
    
    def update(self, instance, validated_data):
        property_ids = validated_data.pop('property_ids', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if property_ids is not None:
            instance.properties.set(property_ids)
        return instance


class WeaponSerializer(ItemSerializer):
    """Serializer for weapons"""
    weapon_type_display = serializers.CharField(source='get_weapon_type_display', read_only=True)
    damage_type = serializers.StringRelatedField(read_only=True)
    damage_type_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    
    class Meta:
        model = Weapon
        fields = '__all__'


class ArmorSerializer(ItemSerializer):
    """Serializer for armor"""
    armor_type_display = serializers.CharField(source='get_armor_type_display', read_only=True)
    
    class Meta:
        model = Armor
        fields = '__all__'


class ConsumableSerializer(ItemSerializer):
    """Serializer for consumables"""
    consumable_type_display = serializers.CharField(source='get_consumable_type_display', read_only=True)
    
    class Meta:
        model = Consumable
        fields = '__all__'


class MagicItemSerializer(ItemSerializer):
    """Serializer for magic items"""
    
    class Meta:
        model = MagicItem
        fields = '__all__'


def serialize_item(item):
    """An item with the numbers of the weapon, armor and so on that it is."""
    for kind, serializer in (('weapon', WeaponSerializer), ('armor', ArmorSerializer),
                             ('consumable', ConsumableSerializer), ('magicitem', MagicItemSerializer)):
        if hasattr(item, kind):
            return serializer(getattr(item, kind)).data
    return ItemSerializer(item).data
