"""
Inventory Management Utilities

Handles equipment, weight tracking, and item effects.
"""
import re

from items.models import Weapon

from .models import CharacterItem

# Encumbrance thresholds (in pounds)
ENCUMBRANCE_THRESHOLDS = {
    'light': 0,  # No penalty
    'medium': None,  # Calculated as STR * 5
    'heavy': None,  # Calculated as STR * 10
    'overloaded': None,  # Calculated as STR * 15
}


def calculate_carrying_capacity(character):
    """
    Calculate carrying capacity based on STR score.
    Returns dict with thresholds.
    """
    if not character.stats:
        return {}
    
    strength = character.stats.strength
    
    # Base capacity: STR * 15 pounds
    # Medium load: STR * 5
    # Heavy load: STR * 10
    # Maximum: STR * 15
    
    return {
        'light': 0,
        'medium': strength * 5,
        'heavy': strength * 10,
        'maximum': strength * 15,
    }


def calculate_total_weight(character):
    """Calculate total weight of all items in inventory"""
    items = CharacterItem.objects.filter(character=character)
    total_weight = 0
    
    for char_item in items:
        item_weight = char_item.item.weight or 0
        total_weight += float(item_weight) * char_item.quantity
    
    return total_weight


def get_encumbrance_level(character):
    """
    Get encumbrance level based on total weight.
    Returns: 'light', 'medium', 'heavy', 'overloaded'
    """
    total_weight = calculate_total_weight(character)
    capacity = calculate_carrying_capacity(character)
    
    if not capacity:
        return 'light'
    
    if total_weight <= capacity['medium']:
        return 'light'
    elif total_weight <= capacity['heavy']:
        return 'medium'
    elif total_weight <= capacity['maximum']:
        return 'heavy'
    else:
        return 'overloaded'


def get_encumbrance_effects(character):
    """
    Get effects of encumbrance on character stats.
    Returns dict of stat modifications.
    """
    encumbrance = get_encumbrance_level(character)
    
    effects = {
        'light': {
            'speed_modifier': 1.0,
            'ability_check_disadvantage': False,
        },
        'medium': {
            'speed_modifier': 1.0,
            'ability_check_disadvantage': False,
        },
        'heavy': {
            'speed_modifier': 0.8,  # 20% speed reduction
            'ability_check_disadvantage': False,
        },
        'overloaded': {
            'speed_modifier': 0.5,  # 50% speed reduction
            'ability_check_disadvantage': True,  # Disadvantage on STR/DEX checks
        },
    }
    
    return effects.get(encumbrance, effects['light'])


def can_equip_item(character, item, slot):
    """Check if character can equip an item in the given slot"""
    # Downcast item if needed
    if hasattr(item, 'weapon'):
        item = item.weapon
    elif hasattr(item, 'armor'):
        item = item.armor

    # Check if slot is valid for item type
    if hasattr(item, 'weapon_type'):  # It's a Weapon
        valid_slots = ['main_hand', 'off_hand']
        if item.two_handed:
            valid_slots = ['main_hand']  # Two-handed weapons must be in main hand
        if slot not in valid_slots:
            return False, "Weapon must be equipped in main_hand or off_hand"
    
    elif hasattr(item, 'armor_type'):  # It's an Armor
        if slot != 'armor' and item.armor_type != 'shield':
             return False, "Armor must be equipped in armor slot"
        if item.armor_type == 'shield' and slot != 'off_hand':
             return False, "Shield must be equipped in off_hand"
    
    else:
        # Other items and Magic items can go in any equipment slot
        valid_slots = ['main_hand', 'off_hand', 'armor', 'ring', 'ring_2', 'amulet', 'boots', 'gloves', 'helmet', 'cloak', 'belt', 'eyes', 'other']
        if slot not in valid_slots and slot != 'inventory':
            return False, f"Item cannot be equipped in {slot}"
    
    # Note: We don't check if slot is occupied here because equip_item() 
    # handles auto-unequipping the old item when equipping a new one
    
    # Check two-handed weapon conflicts
    if hasattr(item, 'weapon_type') and item.two_handed:
        # If equipping 2H to main_hand, off_hand must be empty
        off_hand_item = CharacterItem.objects.filter(
            character=character,
            equipment_slot='off_hand',
            is_equipped=True
        ).first()
        if off_hand_item:
            return False, "Cannot equip two-handed weapon while off-hand is occupied"
            
    # Check if equipping to off-hand (shield/weapon) while holding 2H weapon
    if slot == 'off_hand':
        main_hand_item = get_equipped_weapon(character, 'main_hand')
        if main_hand_item and main_hand_item.two_handed:
             return False, "Cannot equip to off-hand while holding two-handed weapon"
    
    return True, None


ACCESSORY_WORDS = {
    'ring': r'rings?',
    'amulet': r'amulet|necklace|pendant|periapt|medallion|brooch|scarab|talisman',
    'boots': r'boots?|shoes?|slippers',
    'gloves': r'gloves?|gauntlets?|bracers',
    'helmet': r'helmet|helm|crown|circlet|hat|headband',
    'cloak': r'cloak|cape|mantle|robe|wings',
    'belt': r'belt',
    'eyes': r'eyes|goggles',
}


def accessory_slot(item):
    """Where a worn item goes, or None if it's held in the hand."""
    if hasattr(item, 'weapon_type') or hasattr(item, 'weapon'):
        return None
    # "Boots of Striding and Springing" are boots, "Ring of X-ray Vision" is a ring: the first word counts
    found = [(match.start(), slot) for slot, words in ACCESSORY_WORDS.items()
             if (match := re.search(rf'\b(?:{words})\b', item.name.lower()))]
    if found:
        return min(found)[1]
    return 'other' if item.item_type == 'wondrous item' else None


def equip_item(character, item, slot='main_hand'):
    """
    Equip an item to a character.
    Returns (success, message, character_item)
    """
    # Safe lookup — use filter() so that having two rows (dual-wield split)
    # never raises MultipleObjectsReturned.  Prefer an unequipped/inventory
    # row so we don't accidentally move an already-equipped item.
    qs = CharacterItem.objects.filter(character=character, item=item)
    unequipped_qs = qs.filter(is_equipped=False)
    if unequipped_qs.exists():
        char_item = unequipped_qs.order_by('id').first()
        created = False
    elif qs.exists():
        char_item = qs.order_by('id').first()
        created = False
    else:
        char_item = CharacterItem.objects.create(
            character=character, item=item, equipment_slot=slot
        )
        created = True

    # Auto-detect slot for armor/shields (always, not just when slot='main_hand')
    # This is needed because shields might have been incorrectly set to 'armor' slot previously
    
    # Check if item is an Armor type (includes shields)
    if hasattr(item, 'armor_type'):
        # It's already an Armor object (shields are armor with armor_type='shield')
        if item.armor_type == 'shield':
            slot = 'off_hand'
        else:
            slot = 'armor'
    elif hasattr(item, 'armor'):
        # Item is a base Item with an armor relation
        armor_item = item.armor
        if armor_item.armor_type == 'shield':
            slot = 'off_hand'
        else:
            slot = 'armor'
    elif slot == 'main_hand':
        # Check for accessories based on item name
        accessory = accessory_slot(item)
        if accessory == 'ring':
            # Use ring_2 if ring slot is already occupied
            ring_taken = CharacterItem.objects.filter(
                character=character,
                equipment_slot='ring',
                is_equipped=True
            ).exclude(id=char_item.id).exists()
            slot = 'ring_2' if ring_taken else 'ring'
        elif accessory:
            slot = accessory
        elif hasattr(item, 'weapon_type') and not item.two_handed:
            # item is already a Weapon subclass object (downcast earlier)
            # One-handed weapon: auto-route to off_hand if main_hand is already occupied
            main_hand_taken = CharacterItem.objects.filter(
                character=character,
                equipment_slot='main_hand',
                is_equipped=True
            ).exclude(id=char_item.id).exists()
            if main_hand_taken:
                slot = 'off_hand'
        else:
            # item is a base Item — check Weapon table directly to detect one-handed weapons
            from items.models import Weapon as WeaponModel
            try:
                weapon_obj = WeaponModel.objects.get(pk=item.pk)
                if not weapon_obj.two_handed:
                    main_hand_taken = CharacterItem.objects.filter(
                        character=character,
                        equipment_slot='main_hand',
                        is_equipped=True
                    ).exclude(id=char_item.id).exists()
                    if main_hand_taken:
                        slot = 'off_hand'
            except WeaponModel.DoesNotExist:
                pass  # Not a weapon — leave slot as main_hand
    
    # Auto-resolve two-handed weapon conflicts:
    # 1. If equipping a 2H weapon to main_hand, unequip off_hand
    item_is_two_handed = getattr(item, 'two_handed', False) or getattr(getattr(item, 'weapon', None), 'two_handed', False)
    stowed_item_name = None
    if item_is_two_handed and slot == 'main_hand':
        off_hand_equipped = CharacterItem.objects.filter(
            character=character,
            equipment_slot='off_hand',
            is_equipped=True
        ).first()
        if off_hand_equipped:
            stowed_item_name = off_hand_equipped.item.name
            off_hand_equipped.is_equipped = False
            off_hand_equipped.save(update_fields=['is_equipped'])
    # 2. If equipping into off_hand, unequip main_hand if it holds a 2H weapon
    elif slot == 'off_hand':
        main_hand_weapon = get_equipped_weapon(character, 'main_hand')
        if main_hand_weapon and getattr(main_hand_weapon, 'two_handed', False):
            main_hand_equipped = CharacterItem.objects.filter(
                character=character,
                equipment_slot='main_hand',
                is_equipped=True
            ).first()
            if main_hand_equipped:
                stowed_item_name = main_hand_equipped.item.name
                main_hand_equipped.is_equipped = False
                main_hand_equipped.save(update_fields=['is_equipped'])

    # Check if can equip
    can_equip, error_msg = can_equip_item(character, item, slot)
    if not can_equip:
        return False, error_msg, None
    
    # ── DUAL-WIELD STACK SPLIT ───────────────────────────────────────────────
    # If the character has e.g. "Handaxe ×2" as a single CharacterItem row
    # (quantity ≥ 2) that is already equipped in main_hand, and we now want
    # to equip one copy to off_hand, we cannot just move the row — that would
    # unequip main_hand.  Instead, decrement the stack by 1 and create a fresh
    # CharacterItem row (quantity=1) for the off_hand slot.
    if (
        slot == 'off_hand'
        and not created                          # item was already in inventory
        and char_item.is_equipped
        and char_item.equipment_slot == 'main_hand'
        and char_item.quantity >= 2
    ):
        char_item.quantity -= 1
        char_item.save(update_fields=['quantity'])
        off_hand_char_item = CharacterItem.objects.create(
            character=character,
            item=item,
            quantity=1,
            equipment_slot='off_hand',
            is_equipped=True,
        )
        recalculate_armor_class(character)
        return True, f"Equipped {item.name} in off_hand (split from stack)", off_hand_char_item
    # ────────────────────────────────────────────────────────────────────────
    
    # Unequip any item currently in this slot
    if slot != 'other':
        CharacterItem.objects.filter(
            character=character,
            equipment_slot=slot,
            is_equipped=True
        ).exclude(id=char_item.id).update(is_equipped=False)
    
    # Equip the item
    char_item.is_equipped = True
    char_item.equipment_slot = slot
    char_item.save()
    
    # Recalculate stats (AC)
    recalculate_armor_class(character)
    
    msg = f"Equipped {item.name} in {slot}"
    if stowed_item_name:
        msg += f" (stowed {stowed_item_name})"
    return True, msg, char_item


def unequip_item(character, char_item_or_item):
    """
    Unequip an item from a character.

    Accepts either:
      - A CharacterItem instance  (preferred — unambiguous when dual-wielding)
      - A base Item object        (legacy; picks the first equipped match)

    Returns (success, message)
    """
    # Resolve to a concrete CharacterItem
    if isinstance(char_item_or_item, CharacterItem):
        char_item = char_item_or_item
        if not char_item.is_equipped:
            return False, f"{char_item.item.name} is not equipped"
    else:
        # Legacy path: bare Item passed in — find an equipped CharacterItem
        item_obj = char_item_or_item
        qs = CharacterItem.objects.filter(
            character=character, item=item_obj, is_equipped=True
        )
        if not qs.exists():
            return False, f"{item_obj.name} is not equipped"
        # Prefer off_hand when dual-wielding (so main_hand stays equipped)
        char_item = qs.order_by('equipment_slot').first()  # 'main_hand' > 'off_hand' alpha

    item = char_item.item

    # Helper function for merging into an existing inventory stack to prevent IntegrityError
    def move_to_inventory(ci, extra_qty=0):
        total_qty = ci.quantity + extra_qty
        existing = CharacterItem.objects.filter(
            character=character,
            item=item,
            equipment_slot='inventory'
        ).exclude(id=ci.id).first()
        if existing:
            existing.quantity += total_qty
            existing.chosen_type = existing.chosen_type or ci.chosen_type
            existing.spent = {**existing.spent, **ci.spent}  # or putting a wand away would refill it
            existing.scroll_spells = [*existing.scroll_spells, *ci.scroll_spells]
            existing.save(update_fields=['quantity', 'chosen_type', 'spent', 'scroll_spells'])
            ci.delete()
        else:
            ci.quantity = total_qty
            ci.is_equipped = False
            ci.equipment_slot = 'inventory'
            ci.save()

    # ── DUAL-WIELD STACK MERGE (bidirectional) ──────────────────────────────
    # Case A — unequipping the off_hand half of a split stack:
    #   merge it back into the main_hand row (restores the ×2 stack).
    if (
        char_item.quantity == 1
        and char_item.equipment_slot == 'off_hand'
        and char_item.is_equipped
    ):
        main_sibling = CharacterItem.objects.filter(
            character=character,
            item=item,
            equipment_slot='main_hand',
            is_equipped=True,
        ).first()
        if main_sibling:
            main_sibling.quantity += 1
            main_sibling.save(update_fields=['quantity'])
            char_item.delete()
            recalculate_armor_class(character)
            return True, f"Unequipped {item.name} from off-hand (merged back to stack)"

    # Case B — unequipping the main_hand half while an off_hand sibling exists:
    #   absorb the off_hand row into this one, unequip both, restore the stack.
    if (
        char_item.quantity == 1
        and char_item.equipment_slot == 'main_hand'
        and char_item.is_equipped
    ):
        off_sibling = CharacterItem.objects.filter(
            character=character,
            item=item,
            equipment_slot='off_hand',
            is_equipped=True,
        ).first()
        if off_sibling:
            qty_to_add = off_sibling.quantity
            off_sibling.delete()
            move_to_inventory(char_item, extra_qty=qty_to_add)
            recalculate_armor_class(character)
            return True, f"Unequipped {item.name} (dual-wield ended, stack ×2 restored)"
    # ────────────────────────────────────────────────────────────────────────

    move_to_inventory(char_item)

    recalculate_armor_class(character)

    return True, f"Unequipped {item.name}"


def get_equipped_items(character):
    """Get all equipped items for a character"""
    return CharacterItem.objects.filter(character=character, is_equipped=True)


def get_equipped_weapon(character, slot='main_hand'):
    """Get equipped weapon in specified slot"""
    try:
        char_item = CharacterItem.objects.get(
            character=character,
            equipment_slot=slot,
            is_equipped=True
        )
        # Query Weapon table directly by pk — more reliable than the hasattr
        # reverse-accessor on a base Item object (which can silently return None).
        try:
            return Weapon.objects.get(pk=char_item.item.pk)
        except Weapon.DoesNotExist:
            return None
    except CharacterItem.DoesNotExist:
        return None


def get_equipped_armor(character):
    """Get equipped armor"""
    try:
        char_item = CharacterItem.objects.get(
            character=character,
            equipment_slot='armor',
            is_equipped=True
        )
        if hasattr(char_item.item, 'armor'):
            return char_item.item.armor
    except CharacterItem.DoesNotExist:
        pass
    return None


def get_equipped_shield(character):
    """Get equipped shield (base armor or magic shield)"""
    try:
        char_item = CharacterItem.objects.filter(
            character=character,
            equipment_slot='off_hand',
            is_equipped=True
        ).first()
        if not char_item:
            return None
        if hasattr(char_item.item, 'armor') and char_item.item.armor.armor_type == 'shield':
            return char_item.item.armor
        if 'shield' in char_item.item.name.lower():
            return char_item.item
    except Exception:
        pass
    return None


def apply_item_effects(character):
    """
    Apply effects from equipped magic items (stat overrides, AC recalculation).
    Returns dict of stat modifications.
    """
    if hasattr(character, 'stats') and character.stats:
        if hasattr(character.stats, '_cached_effective_scores'):
            del character.stats._cached_effective_scores

    ac = recalculate_armor_class(character)
    modifications = {'armor_class': ac}
    if hasattr(character, 'stats') and character.stats:
        modifications['effective_abilities'] = character.stats.get_ability_score_modifiers()

    return modifications


def recalculate_armor_class(character):
    """
    Recalculate and save character's Armor Class based on:
    - Base: 10 + DEX mod
    - Armor: Base AC + DEX mod (capped if medium, ignored if heavy)
    - Shield: +2 AC
    - Magic Items: Ring/Cloak of Protection, +1/2/3 Armor & Shields, Bracers of Defense, etc.
    """
    if not character.stats:
        return
        
    stats = character.stats
    dex_mod = stats.dexterity_modifier
    
    # 1. Determine Base AC from Armor
    equipped_armor = get_equipped_armor(character)
    
    if equipped_armor:
        # Armor equipped
        ac = equipped_armor.base_ac
        
        # Apply DEX bonus based on armor type
        if equipped_armor.armor_type == 'light':
            ac += dex_mod
        elif equipped_armor.armor_type == 'medium':
            # Cap DEX bonus at +2, but allow negative
            bonus = min(dex_mod, 2)
            ac += bonus
        elif equipped_armor.armor_type == 'heavy':
            # No DEX bonus (neither positive nor negative usually, though strict 5e says no bonus)
            pass

        # Defense Fighting Style: +1 AC while wearing armor
        has_defense = False
        if hasattr(character, 'features'):
            for feat in character.features.all():
                f_name = (feat.name or '').lower()
                if 'defense' in f_name:
                    has_defense = True
                    break
                if 'fighting style' in f_name and feat.selection:
                    if any('defense' in str(s).lower() for s in feat.selection):
                        has_defense = True
                        break
        if not has_defense and hasattr(character, 'character_feats'):
            for cf in character.character_feats.select_related('feat').all():
                if 'defense' in (cf.feat.name or '').lower():
                    has_defense = True
                    break
        if has_defense:
            ac += 1
    else:
        # Unarmored Defense & Draconic Resilience
        from .multiclassing import get_class_level
        
        barb_level = get_class_level(character, 'barbarian')
        monk_level = get_class_level(character, 'monk')
        
        # Check primary class too in case class levels aren't initialized yet
        is_barbarian = barb_level > 0 or (character.character_class and character.character_class.name.lower() == 'barbarian')
        is_monk = monk_level > 0 or (character.character_class and character.character_class.name.lower() == 'monk')
        
        # Check for Draconic Sorcerer subclass
        is_draconic = False
        if character.subclass:
            subclass_lower = character.subclass.lower()
            if 'draconic' in subclass_lower:
                is_draconic = True
        
        options = [10 + dex_mod]
        if is_barbarian:
            options.append(10 + dex_mod + stats.constitution_modifier)
        if is_monk:
            # Monk Unarmored Defense only applies if not wielding a shield
            equipped_shield = get_equipped_shield(character)
            if not equipped_shield:
                options.append(10 + dex_mod + stats.wisdom_modifier)
        if is_draconic:
            options.append(13 + dex_mod)
            
        ac = max(options)
        
    # 2. Add Shield Bonus
    equipped_shield = get_equipped_shield(character)
    if equipped_shield:
        ac += 2  # Standard shield bonus
        
    # 3. Add Magic Item Bonuses (Ring of Protection, +1/2/3 Armors & Shields, etc.)
    from .models import CharacterItem
    equipped_magic_items = CharacterItem.objects.filter(
        character=character,
        is_equipped=True,
        item__magicitem__isnull=False
    ).select_related('item__magicitem')

    magic_ac_bonus = 0
    for char_item in equipped_magic_items:
        magic_item = char_item.item.magicitem
        requires_attune = getattr(char_item.item, 'requires_attunement', False) or magic_item.attunement_required
        if requires_attune and not char_item.is_attuned:
            continue

        # Bracers of Defense: only applies if no armor and no shield equipped
        if 'bracers of defense' in magic_item.name.lower():
            if equipped_armor or equipped_shield:
                continue

        magic_ac_bonus += magic_item.bonus_to_ac

    ac += magic_ac_bonus
    
    # Update stats
    if stats.armor_class != ac:
        stats.armor_class = ac
        stats.save(update_fields=['armor_class'])
    
    return ac

