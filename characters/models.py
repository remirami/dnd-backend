from django.contrib.auth.models import User
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from bestiary.models import DamageType, Language


class CharacterClass(models.Model):
    """SRD 5.2 5e character classes"""
    CLASS_CHOICES = [
        ('barbarian', 'Barbarian'),
        ('bard', 'Bard'),
        ('cleric', 'Cleric'),
        ('druid', 'Druid'),
        ('fighter', 'Fighter'),
        ('monk', 'Monk'),
        ('paladin', 'Paladin'),
        ('ranger', 'Ranger'),
        ('rogue', 'Rogue'),
        ('sorcerer', 'Sorcerer'),
        ('warlock', 'Warlock'),
        ('wizard', 'Wizard'),
    ]
    
    name = models.CharField(max_length=20, choices=CLASS_CHOICES, unique=True)
    hit_dice = models.CharField(max_length=10)  # e.g. "d8", "d10"
    primary_ability = models.CharField(max_length=3)  # STR, DEX, CON, INT, WIS, CHA
    saving_throw_proficiencies = models.CharField(max_length=10)  # e.g. "STR,CON"
    description = models.TextField(blank=True, null=True)
    source_ruleset = models.CharField(
        max_length=10, 
        choices=[('2014', '2014'), ('2024', '2024'), ('all', 'All')],
        default='2014'
    )
    
    # Skill Choices (e.g. "Choose 2 from Acrobatics, Athletics...")
    skill_proficiency_choices = models.TextField(
        blank=True, 
        help_text="Comma-separated list of skills available to choose from"
    )
    num_skill_choices = models.IntegerField(default=2, help_text="Number of skills to choose")
    
    def __str__(self):
        return self.get_name_display()



class CharacterRace(models.Model):
    """SRD 5.2 5e character races"""
    RACE_CHOICES = [
        ('human', 'Human'),
        ('elf', 'Elf'),
        ('dwarf', 'Dwarf'),
        ('halfling', 'Halfling'),
        ('dragonborn', 'Dragonborn'),
        ('gnome', 'Gnome'),
        ('half-elf', 'Half-Elf'),
        ('half-orc', 'Half-Orc'),
        ('tiefling', 'Tiefling'),
    ]
    
    name = models.CharField(max_length=20, choices=RACE_CHOICES, unique=True)
    size = models.CharField(max_length=1, choices=[
        ('S', 'Small'),
        ('M', 'Medium'),
    ], default='M')
    speed = models.IntegerField(default=30)  # Base speed in feet
    ability_score_increases = models.CharField(max_length=50, blank=True)  # e.g. "STR+1,DEX+1"
    skill_proficiencies = models.CharField(max_length=100, blank=True, help_text="Comma-separated list of skills, e.g. 'Perception,Stealth'")
    traits = models.JSONField(default=list, blank=True, help_text="List of racial traits")
    description = models.TextField(blank=True, null=True)
    source_ruleset = models.CharField(
        max_length=10, 
        choices=[('2014', '2014'), ('2024', '2024'), ('all', 'All')],
        default='2014'
    )
    
    def __str__(self):
        return self.get_name_display()


class CharacterBackground(models.Model):
    """SRD 5.2 5e character backgrounds"""
    BACKGROUND_CHOICES = [
        ('acolyte', 'Acolyte'),
        ('criminal', 'Criminal'),
        ('folk-hero', 'Folk Hero'),
        ('noble', 'Noble'),
        ('sage', 'Sage'),
        ('soldier', 'Soldier'),
        ('hermit', 'Hermit'),
        ('outlander', 'Outlander'),
        ('entertainer', 'Entertainer'),
        ('guild-artisan', 'Guild Artisan'),
        ('charlatan', 'Charlatan'),
        ('sailor', 'Sailor'),
    ]
    
    name = models.CharField(max_length=20, choices=BACKGROUND_CHOICES, unique=True)
    skill_proficiencies = models.CharField(max_length=100, blank=True)  # e.g. "Insight,Religion"
    tool_proficiencies = models.CharField(max_length=100, blank=True)  # e.g. "Disguise Kit,Thieves' Tools"
    languages = models.IntegerField(default=0)  # Number of additional languages
    feature_name = models.CharField(max_length=100, blank=True, null=True) # e.g. "Shelter of the Faithful"
    feature_description = models.TextField(blank=True, null=True)
    description = models.TextField(blank=True, null=True)
    source_ruleset = models.CharField(
        max_length=10, 
        choices=[('2014', '2014'), ('2024', '2024'), ('all', 'All')],
        default='2014'
    )
    # 2024 Rules: Backgrounds provide ASIs
    ability_score_options = models.JSONField(
        default=dict, 
        blank=True, 
        help_text="For 2024 rules: {'options': ['+2/+1', '+1/+1/+1'], 'stats': ['str', 'dex', ...]}"
    )
    
    def __str__(self):
        return self.get_name_display()


class CharacterManager(models.Manager):
    """The players' own characters, without the copies that fight in a Gauntlet run."""

    def get_queryset(self):
        return super().get_queryset().filter(is_run_copy=False)


class Character(models.Model):
    """Player character"""
    SIZE_CHOICES = [
        ('S', 'Small'),
        ('M', 'Medium'),
    ]

    RULESET_CHOICES = [
        ('2014', '2014 Legacy'),
        ('2024', '2024 Standard'),
    ]
    
    ALIGNMENT_CHOICES = [
        ('LG', 'Lawful Good'),
        ('NG', 'Neutral Good'),
        ('CG', 'Chaotic Good'),
        ('LN', 'Lawful Neutral'),
        ('N', 'Neutral'),
        ('CN', 'Chaotic Neutral'),
        ('LE', 'Lawful Evil'),
        ('NE', 'Neutral Evil'),
        ('CE', 'Chaotic Evil'),
        ('U', 'Unaligned'),
    ]

    HP_METHOD_CHOICES = [
        ('fixed', 'Fixed (Max Roll)'),
        ('average', 'Average'),
        ('manual', 'Manual / Dice Roll'),
    ]
    
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='characters', null=True, blank=True)
    name = models.CharField(max_length=100)
    level = models.IntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(20)])
    character_class = models.ForeignKey(CharacterClass, on_delete=models.PROTECT, related_name='characters')
    race = models.ForeignKey(CharacterRace, on_delete=models.PROTECT, related_name='characters')
    background = models.ForeignKey(CharacterBackground, on_delete=models.PROTECT, related_name='characters', blank=True, null=True)
    
    # Subclass (chosen at level 2 or 3 depending on class)
    subclass = models.CharField(max_length=100, blank=True, null=True, help_text="Character's subclass (e.g., 'Champion', 'Battle Master', 'College of Lore')")
    
    # Basic properties
    size = models.CharField(max_length=1, choices=SIZE_CHOICES, default='M')
    alignment = models.CharField(max_length=2, choices=ALIGNMENT_CHOICES, default='N')
    ruleset_version = models.CharField(max_length=10, choices=RULESET_CHOICES, default='2014')
    hp_method = models.CharField(max_length=10, choices=HP_METHOD_CHOICES, default='fixed', help_text="Method used for HP calculation")
    
    # Experience points
    experience_points = models.IntegerField(default=0, validators=[MinValueValidator(0)])
    
    # Currency (SRD 5.2 standard denominations)
    gold_pieces = models.IntegerField(default=0, validators=[MinValueValidator(0)], help_text="Gold pieces (gp)")
    silver_pieces = models.IntegerField(default=0, validators=[MinValueValidator(0)], help_text="Silver pieces (sp)")
    copper_pieces = models.IntegerField(default=0, validators=[MinValueValidator(0)], help_text="Copper pieces (cp)")
    electrum_pieces = models.IntegerField(default=0, validators=[MinValueValidator(0)], help_text="Electrum pieces (ep)")
    platinum_pieces = models.IntegerField(default=0, validators=[MinValueValidator(0)], help_text="Platinum pieces (pp)")
    
    # Pending choices (for standalone character tracking)
    pending_asi_levels = models.JSONField(default=list, blank=True, help_text="List of levels where ASI/Feat is pending player choice (e.g., [4, 8])")
    pending_subclass_selection = models.BooleanField(default=False, help_text="True if character needs to select subclass")
    pending_language_choices = models.IntegerField(default=0, help_text="Number of languages the character can select (e.g. from Linguist feat)")
    pending_spell_choices = models.JSONField(default=dict, blank=True, help_text="Config for pending spell selection e.g. {'count': 2, 'max_level': 2}")
    
    # Character description
    player_name = models.CharField(max_length=100, blank=True)
    description = models.TextField(blank=True, null=True)
    backstory = models.TextField(blank=True, null=True)
    
    # Personality traits (from SRD 5.2 5e backgrounds)
    bonds = models.TextField(blank=True, null=True, help_text="Character's bonds (connections to people, places, or ideals)")
    flaws = models.TextField(blank=True, null=True, help_text="Character's flaws or weaknesses")
    ideals = models.TextField(blank=True, null=True, help_text="Character's ideals or beliefs")
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    is_run_copy = models.BooleanField(
        default=False, help_text="A copy that only exists for a Gauntlet run, with its own equipment")

    objects = CharacterManager()
    all_objects = models.Manager()

    class Meta:
        indexes = [
            models.Index(fields=['user'], name='char_user_idx'),
            models.Index(fields=['level'], name='char_level_idx'),
            models.Index(fields=['character_class'], name='char_class_idx'),
            models.Index(fields=['race'], name='char_race_idx'),
            models.Index(fields=['-created_at'], name='char_created_idx'),
        ]
    
    def __str__(self):
        return f"{self.name} (Level {self.level} {self.character_class.get_name_display()})"
    
    def clean(self):
        """Validate character data"""
        from django.core.exceptions import ValidationError
        errors = {}
        
        # Validate level range
        if not (1 <= self.level <= 20):
            errors['level'] = 'Level must be between 1 and 20'
        
        # Validate XP is non-negative
        if self.experience_points < 0:
            errors['experience_points'] = 'Experience points cannot be negative'
        
        # Validate XP matches level (minimum XP for that level)
        xp_table = {
            1: 0, 2: 300, 3: 900, 4: 2700, 5: 6500,
            6: 14000, 7: 23000, 8: 34000, 9: 48000, 10: 64000,
            11: 85000, 12: 100000, 13: 120000, 14: 140000, 15: 165000,
            16: 195000, 17: 225000, 18: 265000, 19: 305000, 20: 355000,
        }
        min_xp = xp_table.get(self.level, 0)
        if self.level > 1 and self.experience_points < min_xp:
            errors['experience_points'] = f'XP ({self.experience_points}) is too low for level {self.level}. Minimum XP required: {min_xp}'
        
        if errors:
            raise ValidationError(errors)
    
    @property
    def proficiency_bonus(self):
        """Calculate proficiency bonus based on total level"""
        from core.dnd_utils import calculate_proficiency_bonus
        total_level = self.level
        # Check for multiclass
        try:
            from .multiclassing import get_total_level
            multiclass_level = get_total_level(self)
            # Only use multiclass level if it's greater than 0
            if multiclass_level > 0:
                total_level = multiclass_level
        except:
            pass
        return calculate_proficiency_bonus(total_level)


class CharacterStats(models.Model):
    """Comprehensive SRD 5.2 5e stat block for player characters"""
    character = models.OneToOneField(Character, on_delete=models.CASCADE, related_name="stats")
    
    # Core Stats (ability scores)
    strength = models.IntegerField(default=10)
    dexterity = models.IntegerField(default=10)
    constitution = models.IntegerField(default=10)
    intelligence = models.IntegerField(default=10)
    wisdom = models.IntegerField(default=10)
    charisma = models.IntegerField(default=10)
    
    # Combat Stats
    hit_points = models.IntegerField()
    max_hit_points = models.IntegerField()  # Maximum HP (for healing)
    temporary_hit_points = models.IntegerField(default=0)  # Temporary HP
    armor_class = models.IntegerField()
    speed = models.IntegerField(default=30)  # Base speed in feet
    initiative = models.IntegerField(default=0)  # Initiative modifier
    
    # Hit Dice
    hit_dice_total = models.CharField(max_length=20, blank=True, null=True)  # e.g. "5d8"
    hit_dice_current = models.CharField(max_length=20, blank=True, null=True)  # e.g. "3d8" (remaining)
    
    # Senses
    darkvision = models.IntegerField(default=0)  # Range in feet
    passive_perception = models.IntegerField(default=10)
    passive_investigation = models.IntegerField(default=10)
    passive_insight = models.IntegerField(default=10)
    
    # Spellcasting (if applicable)
    spell_save_dc = models.IntegerField(blank=True, null=True)
    spell_attack_bonus = models.IntegerField(blank=True, null=True)
    
    # Spell slots tracking
    spell_slots = models.JSONField(default=dict, blank=True, help_text="Max spell slots available by level (e.g. {'1': 2})")
    expended_spell_slots = models.JSONField(default=dict, blank=True, help_text="Expended spell slots by level (e.g. {'1': 1})")
    
    # Rest mechanics
    hit_dice_used = models.IntegerField(default=0, help_text="Number of hit dice spent")
    ki_points_used = models.IntegerField(default=0, help_text="Number of Ki points spent")
    sorcery_points_used = models.IntegerField(default=0, help_text="Number of Sorcery points spent")
    sorcerous_restoration_used = models.BooleanField(default=False, help_text="Sorcerous Restoration (SRD 5.2) used since the last long rest")
    created_spell_slots = models.JSONField(default=dict, blank=True, help_text="Bonus spell slots created via Font of Magic")
    temp_hp = models.IntegerField(default=0, help_text="Temporary Hit Points")
    exhaustion_level = models.IntegerField(
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(10)],
        help_text="2024 Cumulative Exhaustion level (0-10)"
    )
    
    def apply_exhaustion(self, amount: int = 1) -> int:
        """Increase exhaustion level (up to 10). At 10, HP drops to 0 (death)."""
        self.exhaustion_level = min(10, max(0, (self.exhaustion_level or 0) + amount))
        if self.exhaustion_level >= 10:
            self.hit_points = 0
            self.save(update_fields=['exhaustion_level', 'hit_points'])
        else:
            self.save(update_fields=['exhaustion_level'])
        return self.exhaustion_level

    def recover_exhaustion(self, amount: int = 1) -> int:
        """Decrease exhaustion level down to 0."""
        self.exhaustion_level = max(0, (self.exhaustion_level or 0) - amount)
        self.save(update_fields=['exhaustion_level'])
        return self.exhaustion_level

    def __str__(self):
        return f"{self.character.name} - Stats"
    
    @property
    def ki_points_max(self):
        """Calculate maximum Ki points based on Monk level (Level 2+)"""
        if not self.character:
            return 0
        class_name = getattr(self.character.character_class, 'name', '').lower()
        if class_name == 'monk' or self.character.features.filter(models.Q(name__in=['Ki', "Monk's Focus"]) | models.Q(name__icontains='martial arts')).exists():
            return self.character.level if self.character.level >= 2 else 0
        return 0

    @property
    def ki_points_current(self):
        """Calculate remaining Ki points"""
        max_ki = self.ki_points_max
        if max_ki <= 0:
            return 0
        return max(0, max_ki - (self.ki_points_used or 0))

    @property
    def sorcery_points_max(self):
        """Calculate maximum Sorcery Points based on Sorcerer level (Level 2+)"""
        if not self.character:
            return 0
        class_name = getattr(self.character.character_class, 'name', '').lower()
        if class_name == 'sorcerer' or self.character.features.filter(name__icontains='font of magic').exists():
            return self.character.level if self.character.level >= 2 else 0
        return 0

    @property
    def sorcery_points_current(self):
        """Calculate remaining Sorcery Points"""
        max_sp = self.sorcery_points_max
        if max_sp <= 0:
            return 0
        return max(0, max_sp - (self.sorcery_points_used or 0))

    def spend_sorcery_points(self, amount: int) -> bool:
        """Spend Sorcery Points if enough are available. Returns True if successful."""
        if amount <= 0:
            return True
        if self.sorcery_points_current < amount:
            return False
        self.sorcery_points_used = (self.sorcery_points_used or 0) + amount
        self.save(update_fields=['sorcery_points_used'])
        return True

    def regain_sorcery_points(self, amount: int) -> int:
        """Regain Sorcery Points up to maximum. Returns actual points regained."""
        if amount <= 0:
            return 0
        current_used = self.sorcery_points_used or 0
        actual_regained = min(current_used, amount)
        self.sorcery_points_used = max(0, current_used - amount)
        self.save(update_fields=['sorcery_points_used'])
        return actual_regained

    @property
    def martial_arts_die(self):
        """Calculate Monk Martial Arts damage die based on level"""
        if not self.character:
            return None
        class_name = getattr(self.character.character_class, 'name', '').lower()
        if class_name == 'monk' or self.character.features.filter(name__icontains='martial arts').exists():
            from combat.class_resources import is_srd_5_2, martial_arts_die
            return martial_arts_die(self.character.level or 1, is_srd_5_2(self.character))
        return None

    def get_ability_score_modifiers(self):
        """Calculates effective ability scores considering equipped and attuned magic items."""
        if hasattr(self, '_cached_effective_scores'):
            return self._cached_effective_scores

        effective = {
            'strength': self.strength,
            'dexterity': self.dexterity,
            'constitution': self.constitution,
            'intelligence': self.intelligence,
            'wisdom': self.wisdom,
            'charisma': self.charisma,
        }
        if not self.character_id:
            self._cached_effective_scores = effective
            return effective

        try:
            from .models import CharacterItem
            if hasattr(self.character, '_prefetched_objects_cache') and 'character_items' in self.character._prefetched_objects_cache:
                equipped = [ci for ci in self.character.character_items.all() if ci.is_equipped]
            else:
                equipped = list(CharacterItem.objects.filter(
                    character_id=self.character_id,
                    is_equipped=True
                ).select_related('item', 'item__magicitem'))

            for ci in equipped:
                item = ci.item
                magic_item = getattr(item, 'magicitem', None)
                requires_attune = getattr(item, 'requires_attunement', False)
                if magic_item:
                    requires_attune = requires_attune or magic_item.attunement_required

                if requires_attune and not ci.is_attuned:
                    continue

                item_name = item.name.lower()
                desc = (item.description or '').lower()

                # 1. Named 5E items (with variant support and fallback if description is missing)
                if 'gauntlets of ogre power' in item_name:
                    effective['strength'] = max(effective['strength'], 19)
                elif 'headband of intellect' in item_name:
                    effective['intelligence'] = max(effective['intelligence'], 19)
                elif 'amulet of health' in item_name:
                    effective['constitution'] = max(effective['constitution'], 19)
                elif 'belt of dwarvenkind' in item_name:
                    effective['constitution'] = min(20, effective['constitution'] + 2)
                elif 'belt of giant strength' in item_name:
                    if 'frost' in item_name or 'stone' in item_name:
                        effective['strength'] = max(effective['strength'], 23)
                    elif 'fire' in item_name:
                        effective['strength'] = max(effective['strength'], 25)
                    elif 'cloud' in item_name:
                        effective['strength'] = max(effective['strength'], 27)
                    elif 'storm' in item_name:
                        effective['strength'] = max(effective['strength'], 29)
                    else:
                        effective['strength'] = max(effective['strength'], 21)
                else:
                    # 2. Universal 5E parsing for any item setting ability scores (e.g. Aurochs Bracers, Crown of the Pharaoh, Celestial Aegis)
                    import re
                    set_matches = re.finditer(
                        r'(?:(?:your\s+)?(strength|dexterity|constitution|intelligence|wisdom|charisma)\s+(?:score\s+)?(?:is|increases?\s+to)\s+(\d+)|increases?\s+(?:your\s+)?(strength|dexterity|constitution|intelligence|wisdom|charisma)\s+(?:score\s+)?to\s+(\d+))',
                        desc,
                        re.IGNORECASE
                    )
                    for m in set_matches:
                        stat = (m.group(1) or m.group(3)).lower()
                        val = int(m.group(2) or m.group(4))
                        if stat in effective:
                            effective[stat] = max(effective[stat], val)

                    # 3. Universal 5E parsing for any item adding bonuses to ability scores (e.g. Hammer of Thunderbolts, Ioun Stones, Hopeful Slippers)
                    plus_matches = re.finditer(
                        r'(?:(?:your\s+)?(strength|dexterity|constitution|intelligence|wisdom|charisma)\s+(?:score\s+)?increases?\s+by\s+(\d+)|increases?\s+(?:your\s+)?(strength|dexterity|constitution|intelligence|wisdom|charisma)\s+(?:score\s+)?by\s+(\d+))',
                        desc,
                        re.IGNORECASE
                    )
                    for m in plus_matches:
                        stat = (m.group(1) or m.group(3)).lower()
                        val = int(m.group(2) or m.group(4))
                        if stat in effective:
                            cap = 30 if ('hammer of thunderbolts' in item_name or 'artifact' in desc) else 20
                            effective[stat] = min(cap, effective[stat] + val)
        except Exception:
            pass

        self._cached_effective_scores = effective
        return effective

    @property
    def effective_strength(self):
        return self.get_ability_score_modifiers()['strength']

    @property
    def effective_dexterity(self):
        return self.get_ability_score_modifiers()['dexterity']

    @property
    def effective_constitution(self):
        return self.get_ability_score_modifiers()['constitution']

    @property
    def effective_intelligence(self):
        return self.get_ability_score_modifiers()['intelligence']

    @property
    def effective_wisdom(self):
        return self.get_ability_score_modifiers()['wisdom']

    @property
    def effective_charisma(self):
        return self.get_ability_score_modifiers()['charisma']

    @property
    def strength_modifier(self):
        from core.dnd_utils import calculate_ability_modifier
        return calculate_ability_modifier(self.effective_strength)
    
    @property
    def dexterity_modifier(self):
        from core.dnd_utils import calculate_ability_modifier
        return calculate_ability_modifier(self.effective_dexterity)
    
    @property
    def constitution_modifier(self):
        from core.dnd_utils import calculate_ability_modifier
        return calculate_ability_modifier(self.effective_constitution)
    
    @property
    def intelligence_modifier(self):
        from core.dnd_utils import calculate_ability_modifier
        return calculate_ability_modifier(self.effective_intelligence)
    
    @property
    def wisdom_modifier(self):
        from core.dnd_utils import calculate_ability_modifier
        return calculate_ability_modifier(self.effective_wisdom)
    
    @property
    def charisma_modifier(self):
        from core.dnd_utils import calculate_ability_modifier
        return calculate_ability_modifier(self.effective_charisma)

    @property
    def effective_max_hit_points(self):
        """
        Calculate effective max hit points including CON modifier bonus from magic items
        (e.g., Amulet of Health setting CON to 19 or Belt of Dwarvenkind +2 CON).
        In 5e, each +1 CON modifier gives +1 max HP per character level.
        """
        try:
            base_con_mod = (self.constitution - 10) // 2
            eff_con_mod = self.constitution_modifier
            diff = eff_con_mod - base_con_mod
            if diff != 0 and self.character_id:
                level = getattr(self.character, 'level', 1) or 1
                return max(1, self.max_hit_points + (diff * level))
        except Exception:
            pass
        return self.max_hit_points


class CharacterProficiency(models.Model):
    """Character proficiencies (skills, tools, weapons, armor, languages)"""
    PROFICIENCY_TYPES = [
        ('skill', 'Skill'),
        ('tool', 'Tool'),
        ('weapon', 'Weapon'),
        ('armor', 'Armor'),
        ('language', 'Language'),
        ('saving_throw', 'Saving Throw'),
    ]
    
    PROFICIENCY_LEVELS = [
        ('proficient', 'Proficient'),
        ('expertise', 'Expertise'),  # Double proficiency (Rogues, Bards)
    ]
    
    character = models.ForeignKey(Character, on_delete=models.CASCADE, related_name="proficiencies")
    proficiency_type = models.CharField(max_length=20, choices=PROFICIENCY_TYPES)
    proficiency_level = models.CharField(max_length=20, choices=PROFICIENCY_LEVELS, default='proficient')
    
    # For skills
    skill_name = models.CharField(max_length=50, blank=True, null=True)  # e.g. "Athletics", "Stealth"
    
    # For tools, weapons, armor
    item_name = models.CharField(max_length=100, blank=True, null=True)  # e.g. "Thieves' Tools", "Longsword"
    
    # For languages
    language = models.ForeignKey(Language, on_delete=models.CASCADE, blank=True, null=True, related_name='character_proficiencies')
    
    # For saving throws
    ability_score = models.CharField(max_length=3, blank=True, null=True)  # STR, DEX, CON, INT, WIS, CHA
    
    source = models.CharField(max_length=50, blank=True)  # e.g. "Class", "Race", "Background", "Feat"
    
    def __str__(self):
        if self.proficiency_type == 'skill':
            return f"{self.character.name} - {self.skill_name} ({self.proficiency_level})"
        elif self.proficiency_type == 'language':
            return f"{self.character.name} - {self.language.name}"
        elif self.proficiency_type == 'saving_throw':
            return f"{self.character.name} - {self.ability_score} Save"
        else:
            return f"{self.character.name} - {self.item_name} ({self.proficiency_type})"
    
    class Meta:
        unique_together = [
            ['character', 'proficiency_type', 'skill_name'],
            ['character', 'proficiency_type', 'item_name'],
            ['character', 'proficiency_type', 'language'],
            ['character', 'proficiency_type', 'ability_score'],
        ]


class CharacterFeature(models.Model):
    """Character features (class features, racial features, feats)"""
    FEATURE_TYPES = [
        ('class', 'Class Feature'),
        ('racial', 'Racial Feature'),
        ('background', 'Background Feature'),
        ('feat', 'Feat'),
    ]
    
    character = models.ForeignKey(Character, on_delete=models.CASCADE, related_name="features")
    name = models.CharField(max_length=100)
    feature_type = models.CharField(max_length=20, choices=FEATURE_TYPES)
    description = models.TextField()
    source = models.CharField(max_length=100, blank=True)  # e.g. "Fighter Level 2", "Elf Race"
    
    # Choice handling
    options = models.JSONField(default=list, blank=True, help_text="List of available choices (e.g. ['Archery', 'Defense'])")
    choice_limit = models.IntegerField(default=1, help_text="Number of choices allowed")
    selection = models.JSONField(default=list, blank=True, null=True, help_text="User's selection (list of strings)")
    
    def __str__(self):
        return f"{self.character.name} - {self.name}"


class CharacterSpell(models.Model):
    """Spells known/prepared by a character"""
    SPELL_LEVELS = [
        (0, 'Cantrip'),
        (1, '1st Level'),
        (2, '2nd Level'),
        (3, '3rd Level'),
        (4, '4th Level'),
        (5, '5th Level'),
        (6, '6th Level'),
        (7, '7th Level'),
        (8, '8th Level'),
        (9, '9th Level'),
    ]
    
    character = models.ForeignKey(Character, on_delete=models.CASCADE, related_name="spells")
    spell = models.ForeignKey('spells.Spell', on_delete=models.SET_NULL, null=True, blank=True, related_name='known_by')
    name = models.CharField(max_length=100)
    level = models.IntegerField(choices=SPELL_LEVELS)
    school = models.CharField(max_length=50, blank=True)  # e.g. "Evocation", "Abjuration"
    is_prepared = models.BooleanField(default=False)  # For prepared casters
    is_ritual = models.BooleanField(default=False)
    in_spellbook = models.BooleanField(default=False)  # For Wizards - spell is in spellbook
    description = models.TextField(blank=True, null=True)
    
    def __str__(self):
        return f"{self.character.name} - {self.name} (Level {self.level})"
    
    class Meta:
        unique_together = [['character', 'name']] # Keep unique by name for now, simpler migration


class CharacterResistance(models.Model):
    """Damage resistances/immunities for characters"""
    RESISTANCE_TYPES = [
        ('resistance', 'Resistance'),
        ('immunity', 'Immunity'),
        ('vulnerability', 'Vulnerability'),
    ]
    
    character = models.ForeignKey(Character, on_delete=models.CASCADE, related_name="resistances")
    damage_type = models.ForeignKey(DamageType, on_delete=models.CASCADE)
    resistance_type = models.CharField(max_length=20, choices=RESISTANCE_TYPES)
    source = models.CharField(max_length=100, blank=True)  # e.g. "Racial", "Class Feature", "Item"
    
    def __str__(self):
        return f"{self.character.name} - {self.resistance_type.title()} to {self.damage_type.name}"
    
    class Meta:
        unique_together = ['character', 'damage_type', 'resistance_type']


class CharacterItem(models.Model):
    """Tracks items in character inventory and equipment"""
    EQUIPMENT_SLOTS = [
        ('main_hand', 'Main Hand'),
        ('off_hand', 'Off Hand'),
        ('armor', 'Armor'),
        ('shield', 'Shield'),
        ('ring', 'Ring'),
        ('ring_2', 'Ring 2'),
        ('amulet', 'Amulet'),
        ('boots', 'Boots'),
        ('gloves', 'Gloves'),
        ('helmet', 'Helmet'),
        ('cloak', 'Cloak'),
        ('belt', 'Belt'),
        ('eyes', 'Eyes'),
        ('other', 'Other'),  # Worn or carried magic items; there can be more than one
        ('inventory', 'Inventory'),  # Not equipped
    ]
    
    character = models.ForeignKey(Character, on_delete=models.CASCADE, related_name='character_items')
    item = models.ForeignKey('items.Item', on_delete=models.CASCADE, related_name='character_items')
    quantity = models.IntegerField(default=1, validators=[MinValueValidator(1)])
    is_equipped = models.BooleanField(default=False)
    is_attuned = models.BooleanField(default=False)
    equipment_slot = models.CharField(max_length=20, choices=EQUIPMENT_SLOTS, default='inventory')
    notes = models.TextField(blank=True)
    chosen_type = models.CharField(
        max_length=20, blank=True, help_text="The damage type that e.g. Armor of Resistance protects against")
    spent = models.JSONField(
        default=dict, blank=True, help_text="Charges and once-a-day powers used since dawn, see combat/item_charges.py")
    scroll_spells = models.JSONField(
        default=list, blank=True, help_text="The spell on each Spell Scroll of the stack, see combat/spell_scrolls.py")
    
    class Meta:
        unique_together = ['character', 'item', 'equipment_slot']
        ordering = ['equipment_slot', 'item__name']
    
    def __str__(self):
        status = "equipped" if self.is_equipped else "inventory"
        return f"{self.character.name} - {self.item.name} x{self.quantity} ({status})"


class Feat(models.Model):
    """SRD 5.2 5e feats that can be taken instead of ASI"""
    
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField()
    
    # Prerequisites
    strength_requirement = models.IntegerField(default=0, validators=[MinValueValidator(0), MaxValueValidator(20)])
    dexterity_requirement = models.IntegerField(default=0, validators=[MinValueValidator(0), MaxValueValidator(20)])
    constitution_requirement = models.IntegerField(default=0, validators=[MinValueValidator(0), MaxValueValidator(20)])
    intelligence_requirement = models.IntegerField(default=0, validators=[MinValueValidator(0), MaxValueValidator(20)])
    wisdom_requirement = models.IntegerField(default=0, validators=[MinValueValidator(0), MaxValueValidator(20)])
    charisma_requirement = models.IntegerField(default=0, validators=[MinValueValidator(0), MaxValueValidator(20)])
    
    # Level requirements
    minimum_level = models.IntegerField(default=4, validators=[MinValueValidator(1), MaxValueValidator(20)])
    
    # Proficiency requirements
    proficiency_requirements = models.CharField(
        max_length=200, 
        blank=True,
        help_text="Comma-separated list of required proficiencies (e.g., 'Heavy Armor,Martial Weapons')"
    )
    
    # Ability score increases granted by this feat (some feats give +1 to a stat)
    ability_score_increase = models.CharField(
        max_length=3,
        blank=True,
        choices=[
            ('STR', 'Strength'),
            ('DEX', 'Dexterity'),
            ('CON', 'Constitution'),
            ('INT', 'Intelligence'),
            ('WIS', 'Wisdom'),
            ('CHA', 'Charisma'),
        ],
        help_text="If this feat grants +1 to an ability score, specify which one"
    )
    
    # 2024 Category
    CATEGORY_CHOICES = [
        ('origin', 'Origin'),
        ('general', 'General'),
        ('fighting_style', 'Fighting Style'),
        ('epic_boon', 'Epic Boon'),
        ('other', 'Other'),
    ]
    category = models.CharField(
        max_length=20, 
        choices=CATEGORY_CHOICES, 
        default='other',
        help_text="Feat Category (2024 Rules)"
    )
    
    # Source book
    source = models.CharField(max_length=100, default='Player\'s Handbook')
    
    def __str__(self):
        return self.name
    
    def check_prerequisites(self, character):
        """
        Check if a character meets the prerequisites for this feat.
        
        Args:
            character: Character instance
        
        Returns:
            tuple: (is_eligible, reason_if_not)
        """
        if not hasattr(character, 'stats'):
            return False, "Character must have stats"
        
        stats = character.stats
        
        # Check level requirement: Epic Boons need level 19 (SRD 5.2) or 20 (2014 rules)
        if getattr(self, 'category', 'other') == 'epic_boon' or (self.name and self.name.startswith('Boon of')):
            from campaigns.srd_classes import boon_level
            required = boon_level(character.ruleset_version)
            if character.level < required:
                return False, f"Requires level {required} (Epic Boon)"
        elif character.level < self.minimum_level:
            return False, f"Requires level {self.minimum_level}"

        # Check if already acquired (unless repeatable like Skilled)
        from campaigns.feat_data import get_feat_config
        feat_config = get_feat_config(self.name)
        if getattr(character, 'pk', None) and not feat_config.get('repeatable'):
            if character.character_feats.filter(feat=self).exists():
                return False, "Already acquired"
        
        # Check ability score requirements
        if stats.strength < self.strength_requirement:
            return False, f"Requires Strength {self.strength_requirement}"
        if stats.dexterity < self.dexterity_requirement:
            return False, f"Requires Dexterity {self.dexterity_requirement}"
        if stats.constitution < self.constitution_requirement:
            return False, f"Requires Constitution {self.constitution_requirement}"
        if stats.intelligence < self.intelligence_requirement:
            return False, f"Requires Intelligence {self.intelligence_requirement}"
        if stats.wisdom < self.wisdom_requirement:
            return False, f"Requires Wisdom {self.wisdom_requirement}"
        if stats.charisma < self.charisma_requirement:
            return False, f"Requires Charisma {self.charisma_requirement}"
        
        # Check proficiency requirements
        if self.proficiency_requirements:
            required_profs = [p.strip() for p in self.proficiency_requirements.split(',')]
            character_profs = set(
                character.proficiencies.values_list('skill_name', flat=True)
            ) | set(
                character.proficiencies.values_list('item_name', flat=True)
            )
            
            for req_prof in required_profs:
                if req_prof not in character_profs:
                    return False, f"Requires proficiency in {req_prof}"
        
        return True, None
    
    class Meta:
        ordering = ['name']


class CharacterFeat(models.Model):
    """Tracks which feats a character has taken"""
    
    character = models.ForeignKey(Character, on_delete=models.CASCADE, related_name='character_feats')
    feat = models.ForeignKey(Feat, on_delete=models.CASCADE, related_name='character_feats')
    level_taken = models.IntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(20)],
        help_text="Level at which this feat was taken"
    )
    taken_at = models.DateTimeField(auto_now_add=True)
    
    # Feature Choice Logic (e.g. for "Skilled", "Magic Initiate")
    options = models.JSONField(default=list, blank=True, help_text="List of available options for this feat")
    selection = models.JSONField(default=list, blank=True, help_text="User's selected options")
    choice_limit = models.IntegerField(default=1, help_text="Number of choices allowed")
    
    class Meta:
        # unique_together = ['character', 'feat']  # Removed to support repeatable feats (e.g. Skilled)
        ordering = ['level_taken', 'feat__name']
    
    def __str__(self):
        return f"{self.character.name} - {self.feat.name} (Level {self.level_taken})"


class CharacterClassLevel(models.Model):
    """Tracks levels in each class for multiclass characters"""
    character = models.ForeignKey(Character, on_delete=models.CASCADE, related_name='class_levels')
    character_class = models.ForeignKey(CharacterClass, on_delete=models.PROTECT, related_name='character_levels')
    level = models.IntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(20)])
    
    # Subclass for this class (if applicable)
    subclass = models.CharField(max_length=100, blank=True, null=True, help_text="Subclass for this class")
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        unique_together = ['character', 'character_class']
        ordering = ['-level', 'character_class__name']

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.character_id:
            from django.db.models import Sum
            total = CharacterClassLevel.objects.filter(character_id=self.character_id).aggregate(Sum('level'))['level__sum']
            if total and total != getattr(self.character, 'level', None):
                Character.objects.filter(id=self.character_id).update(level=total)
                self.character.level = total

    def delete(self, *args, **kwargs):
        char_id = self.character_id
        res = super().delete(*args, **kwargs)
        if char_id:
            from django.db.models import Sum
            total = CharacterClassLevel.objects.filter(character_id=char_id).aggregate(Sum('level'))['level__sum']
            if total:
                Character.objects.filter(id=char_id).update(level=total)
        return res

    def __str__(self):
        return f"{self.character.name} - {self.character_class.get_name_display()} Level {self.level}"

