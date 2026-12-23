from rest_framework import serializers

from bestiary.serializers import DamageTypeSerializer, LanguageSerializer
from core.srd_content import srd_backgrounds, srd_feats, srd_species

from .models import (
    Character,
    CharacterBackground,
    CharacterClass,
    CharacterClassLevel,
    CharacterFeature,
    CharacterItem,
    CharacterProficiency,
    CharacterRace,
    CharacterResistance,
    CharacterSpell,
    CharacterStats,
)


class CharacterClassSerializer(serializers.ModelSerializer):
    name_display = serializers.CharField(source='get_name_display', read_only=True)
    
    class Meta:
        model = CharacterClass
        fields = "__all__"


class CharacterRaceSerializer(serializers.ModelSerializer):
    name_display = serializers.CharField(source='get_name_display', read_only=True)
    size_display = serializers.CharField(source='get_size_display', read_only=True)
    
    class Meta:
        model = CharacterRace
        fields = "__all__"


class CharacterBackgroundSerializer(serializers.ModelSerializer):
    name_display = serializers.CharField(source='get_name_display', read_only=True)
    
    class Meta:
        model = CharacterBackground
        fields = "__all__"


class CharacterProficiencySerializer(serializers.ModelSerializer):
    proficiency_type_display = serializers.CharField(source='get_proficiency_type_display', read_only=True)
    proficiency_level_display = serializers.CharField(source='get_proficiency_level_display', read_only=True)
    language = LanguageSerializer(read_only=True)
    language_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    
    class Meta:
        model = CharacterProficiency
        fields = "__all__"


class CharacterFeatureSerializer(serializers.ModelSerializer):
    feature_type_display = serializers.CharField(source='get_feature_type_display', read_only=True)
    
    class Meta:
        model = CharacterFeature
        fields = "__all__"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # Dynamic options fallback for Favored Enemy & Natural Explorer if options list is empty
        if not data.get('options'):
            name_lower = (instance.name or '').lower()
            if 'favored enemy' in name_lower:
                from campaigns.class_features_data import FAVORED_ENEMY_OPTIONS
                data['options'] = FAVORED_ENEMY_OPTIONS
                data['choice_limit'] = 1
            elif 'natural explorer' in name_lower:
                from campaigns.class_features_data import NATURAL_EXPLORER_OPTIONS
                data['options'] = NATURAL_EXPLORER_OPTIONS
                data['choice_limit'] = 1
        return data
        
    def validate(self, data):
        """Validate selection against options and limit"""
        if 'selection' in data:
            selection = data['selection']
            instance = self.instance
            
            # If created via nested serializer, we might not have instance or options yet valid in context
            # But usually we update features via PATCH
            if instance:
                options = instance.options
                choice_limit = instance.choice_limit
                if not options:
                    name_lower = (instance.name or '').lower()
                    if 'favored enemy' in name_lower:
                        from campaigns.class_features_data import FAVORED_ENEMY_OPTIONS
                        options = FAVORED_ENEMY_OPTIONS
                        choice_limit = 1
                        instance.options = options
                        instance.choice_limit = choice_limit
                        instance.save(update_fields=['options', 'choice_limit'])
                    elif 'natural explorer' in name_lower:
                        from campaigns.class_features_data import NATURAL_EXPLORER_OPTIONS
                        options = NATURAL_EXPLORER_OPTIONS
                        choice_limit = 1
                        instance.options = options
                        instance.choice_limit = choice_limit
                        instance.save(update_fields=['options', 'choice_limit'])
                
                if selection:
                    # Generic validation for list
                    if not isinstance(selection, list):
                        raise serializers.ValidationError({"selection": "Selection must be a list."})
                    
                    # Check limit
                    if len(selection) > choice_limit:
                         raise serializers.ValidationError({"selection": f"You can only select up to {choice_limit} options."})
                    
                    # Check validity
                    if options:
                        for item in selection:
                            if item not in options:
                                raise serializers.ValidationError({"selection": f"'{item}' is not a valid option."})
        
        return data


from items.serializers import ItemSerializer


class CharacterSpellSerializer(serializers.ModelSerializer):
    level_display = serializers.CharField(source='get_level_display', read_only=True)
    spell_details = serializers.SerializerMethodField()
    spell_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    
    class Meta:
        model = CharacterSpell
        fields = "__all__"
        extra_kwargs = {
            'name': {'required': False},
            'level': {'required': False},
            'school': {'required': False},
            'spell': {'required': False},
        }

    def get_spell_details(self, obj):
        spell = obj.spell
        if not spell and obj.name:
            from spells.models import Spell
            spell = Spell.objects.filter(name__iexact=obj.name).first()
        if not spell:
            return None
        from spells.serializers import SpellSerializer
        return SpellSerializer(spell).data
    
    def validate(self, data):
        # If spell_id is provided, populate name, level, school from it
        if 'spell_id' in data:
            from spells.models import Spell
            try:
                spell = Spell.objects.get(pk=data['spell_id'])
                data['spell'] = spell
                # Auto-populate legacy fields if they are missing
                if 'name' not in data:
                    data['name'] = spell.name
                if 'level' not in data:
                    data['level'] = spell.level
                if 'school' not in data:
                    data['school'] = spell.school
            except Spell.DoesNotExist:
                raise serializers.ValidationError({"spell_id": "Spell not found"})
        return data


class CharacterItemSerializer(serializers.ModelSerializer):
    item_details = serializers.SerializerMethodField()
    item_id = serializers.IntegerField(write_only=True)

    class Meta:
        model = CharacterItem
        fields = "__all__"
        read_only_fields = ('character',)

    def get_item_details(self, obj):
        if not obj.item:
            return None
        
        item = obj.item
        if hasattr(item, 'weapon'):
            from items.serializers import WeaponSerializer
            return WeaponSerializer(item.weapon).data
        elif hasattr(item, 'armor'):
            from items.serializers import ArmorSerializer
            return ArmorSerializer(item.armor).data
        elif hasattr(item, 'consumable'):
            from items.serializers import ConsumableSerializer
            return ConsumableSerializer(item.consumable).data
        elif hasattr(item, 'magicitem'):
            from items.serializers import MagicItemSerializer
            return MagicItemSerializer(item.magicitem).data
        
        return ItemSerializer(item).data


class CharacterResistanceSerializer(serializers.ModelSerializer):
    resistance_type_display = serializers.CharField(source='get_resistance_type_display', read_only=True)
    damage_type = DamageTypeSerializer(read_only=True)
    damage_type_id = serializers.IntegerField(write_only=True)
    
    class Meta:
        model = CharacterResistance
        fields = "__all__"
        read_only_fields = ('character',)


class CharacterStatsSerializer(serializers.ModelSerializer):
    # Include ability score modifiers as computed fields
    strength_modifier = serializers.ReadOnlyField()
    dexterity_modifier = serializers.ReadOnlyField()
    constitution_modifier = serializers.ReadOnlyField()
    intelligence_modifier = serializers.ReadOnlyField()
    wisdom_modifier = serializers.ReadOnlyField()
    charisma_modifier = serializers.ReadOnlyField()
    effective_strength = serializers.ReadOnlyField()
    effective_dexterity = serializers.ReadOnlyField()
    effective_constitution = serializers.ReadOnlyField()
    effective_intelligence = serializers.ReadOnlyField()
    effective_wisdom = serializers.ReadOnlyField()
    effective_charisma = serializers.ReadOnlyField()
    effective_max_hit_points = serializers.ReadOnlyField()
    ki_points_max = serializers.ReadOnlyField()
    ki_points_current = serializers.ReadOnlyField()
    martial_arts_die = serializers.ReadOnlyField()
    sorcery_points_max = serializers.ReadOnlyField()
    sorcery_points_current = serializers.ReadOnlyField()
    
    class Meta:
        model = CharacterStats
        fields = "__all__"


class CharacterClassLevelSerializer(serializers.ModelSerializer):
    """Serializer for character class levels"""
    class_name = serializers.CharField(source='character_class.get_name_display', read_only=True)
    character_class_id = serializers.IntegerField(source='character_class.id', read_only=True)
    
    class Meta:
        model = CharacterClassLevel
        fields = ['id', 'character_class_id', 'class_name', 'level', 'subclass', 'created_at', 'updated_at']


class CharacterSerializer(serializers.ModelSerializer):
    stats = CharacterStatsSerializer(read_only=True)
    proficiencies = CharacterProficiencySerializer(many=True, read_only=True)
    features = CharacterFeatureSerializer(many=True, read_only=True)
    spells = CharacterSpellSerializer(many=True, read_only=True)
    character_items = CharacterItemSerializer(many=True, read_only=True)
    resistances = CharacterResistanceSerializer(many=True, read_only=True)
    class_levels = CharacterClassLevelSerializer(many=True, read_only=True)
    
    # Nested serializers for related objects
    character_class = CharacterClassSerializer(read_only=True)
    character_class_id = serializers.IntegerField(write_only=True)
    
    race = CharacterRaceSerializer(read_only=True)
    race_id = serializers.IntegerField(write_only=True)
    
    background = CharacterBackgroundSerializer(read_only=True, allow_null=True)
    background_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    
    # Ability Scores (Write Only - used for creation)
    strength = serializers.IntegerField(write_only=True, min_value=1, max_value=30, required=False)
    dexterity = serializers.IntegerField(write_only=True, min_value=1, max_value=30, required=False)
    constitution = serializers.IntegerField(write_only=True, min_value=1, max_value=30, required=False)
    intelligence = serializers.IntegerField(write_only=True, min_value=1, max_value=30, required=False)
    wisdom = serializers.IntegerField(write_only=True, min_value=1, max_value=30, required=False)
    charisma = serializers.IntegerField(write_only=True, min_value=1, max_value=30, required=False)
    
    # Extra Choices
    language_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False)
    
    # Display choices as readable text
    size_display = serializers.CharField(source='get_size_display', read_only=True)
    alignment_display = serializers.CharField(source='get_alignment_display', read_only=True)
    
    # Computed fields
    proficiency_bonus = serializers.ReadOnlyField()
    saving_throws = serializers.SerializerMethodField()
    skills = serializers.SerializerMethodField()
    
    # Multiclass info
    total_level = serializers.SerializerMethodField()
    multiclass_info = serializers.SerializerMethodField()
    
    def get_saving_throws(self, obj):
        """Calculate saving throws with bonuses"""
        try:
            if not hasattr(obj, 'stats'):
                return {}
                
            stats = obj.stats
            prof_bonus = obj.proficiency_bonus
            saves = {}
            abilities = ['strength', 'dexterity', 'constitution', 'intelligence', 'wisdom', 'charisma']
            
            # Get proficient saves (using prefetched proficiencies cache in memory)
            proficient_saves = {
                p.ability_score for p in obj.proficiencies.all()
                if p.proficiency_type == 'saving_throw' and p.ability_score
            }
            
            # Calculate magic save bonus from equipped and attuned items
            magic_saves_bonus = 0
            if hasattr(obj, 'character_items'):
                for ci in obj.character_items.all():
                    if ci.is_equipped and hasattr(ci.item, 'magicitem'):
                        m = ci.item.magicitem
                        req = getattr(ci.item, 'requires_attunement', False) or m.attunement_required
                        if not req or ci.is_attuned:
                            magic_saves_bonus += m.bonus_to_saves

            for ability in abilities:
                # Get modifier
                mod = getattr(stats, f"{ability}_modifier", 0)
                is_proficient = ability in proficient_saves
                bonus = mod + (prof_bonus if is_proficient else 0) + magic_saves_bonus
                
                saves[ability] = {
                    'modifier': mod,
                    'proficient': is_proficient,
                    'bonus': bonus
                }
                
            return saves
        except Exception as e:
            print(f"Error calculating saves for character {obj.id}: {e}")
            return {}

    def get_skills(self, obj):
        """Calculate skill bonuses"""
        try:
            if not hasattr(obj, 'stats'):
                return {}
            
            stats = obj.stats
            prof_bonus = obj.proficiency_bonus
            skills = {}
            
            # Standard 5e Skills Map
            skill_map = {
                'Acrobatics': 'dexterity',
                'Animal Handling': 'wisdom',
                'Arcana': 'intelligence',
                'Athletics': 'strength',
                'Deception': 'charisma',
                'History': 'intelligence',
                'Insight': 'wisdom',
                'Intimidation': 'charisma',
                'Investigation': 'intelligence',
                'Medicine': 'wisdom',
                'Nature': 'intelligence',
                'Perception': 'wisdom',
                'Performance': 'charisma',
                'Persuasion': 'charisma',
                'Religion': 'intelligence',
                'Sleight of Hand': 'dexterity',
                'Stealth': 'dexterity',
                'Survival': 'wisdom'
            }
            
            # Get proficient skills (using prefetched proficiencies cache in memory)
            # proficiency_level: 'proficient' (x1) or 'expertise' (x2) or 'jack' (x0.5 - Bard)
            proficiencies = {
                p.skill_name: p.proficiency_level 
                for p in obj.proficiencies.all()
                if p.proficiency_type == 'skill' and p.skill_name
            }
            
            for skill_name, ability in skill_map.items():
                mod = getattr(stats, f"{ability}_modifier", 0)
                prof_level = proficiencies.get(skill_name)
                
                is_proficient = prof_level is not None
                
                # Calculate bonus based on proficiency level
                bonus_add = 0
                if prof_level == 'expertise':
                    bonus_add = prof_bonus * 2
                elif prof_level == 'proficient':
                    bonus_add = prof_bonus
                elif prof_level == 'jack_of_all_trades': # Future proofing
                    bonus_add = prof_bonus // 2
                    
                total_bonus = mod + bonus_add
                
                skills[skill_name] = {
                    'ability': ability,
                    'modifier': mod,
                    'proficient': is_proficient,
                    'expertise': prof_level == 'expertise',
                    'bonus': total_bonus
                }
                
            return skills
        except Exception as e:
            print(f"Error calculating skills for character {obj.id}: {e}")
            return {}
    
    def get_total_level(self, obj):
        """Get total character level (sum of all class levels)"""
        try:
            from .multiclassing import get_total_level
            return get_total_level(obj)
        except:
            return obj.level
    
    def get_multiclass_info(self, obj):
        """Get multiclass information"""
        try:
            from .multiclassing import (
                calculate_multiclass_spell_slots,
                get_multiclass_hit_dice,
                get_multiclass_spellcasting_ability,
            )
            return {
                'spell_slots': calculate_multiclass_spell_slots(obj),
                'spellcasting_ability': get_multiclass_spellcasting_ability(obj),
                'hit_dice': get_multiclass_hit_dice(obj),
            }
        except:
            return {}
    
    def validate_character_class_id(self, value):
        """Validate that the character class exists"""
        try:
            CharacterClass.objects.get(pk=value)
        except CharacterClass.DoesNotExist:
            raise serializers.ValidationError(f"Character class with id {value} does not exist. Run 'python manage.py populate_character_data' to create base data.")
        return value
    
    def validate_race_id(self, value):
        """Validate that the race exists"""
        try:
            race = CharacterRace.objects.get(pk=value)
        except CharacterRace.DoesNotExist:
            raise serializers.ValidationError(f"Character race with id {value} does not exist. Run 'python manage.py populate_character_data' to create base data.")
        # An existing character can keep a species that isn't offered any more
        if not (self.instance and self.instance.race_id == value) and not srd_species(CharacterRace.objects.filter(pk=value)).exists():
            raise serializers.ValidationError(f"{race} isn't an SRD 5.2 species.")
        return value
    
    def validate_background_id(self, value):
        """Validate that the background exists (if provided)"""
        if value is not None:
            try:
                background = CharacterBackground.objects.get(pk=value)
            except CharacterBackground.DoesNotExist:
                raise serializers.ValidationError(f"Character background with id {value} does not exist. Run 'python manage.py populate_character_data' to create base data.")
            if not (self.instance and self.instance.background_id == value) and not srd_backgrounds(CharacterBackground.objects.filter(pk=value)).exists():
                raise serializers.ValidationError(f"{background} isn't an SRD 5.2 background.")
        return value
    
    def validate_ruleset_version(self, value):
        """New characters use SRD 5.2; existing ones keep the rules they were made with"""
        if value != '2024' and not (self.instance and self.instance.ruleset_version == value):
            raise serializers.ValidationError("New characters use the SRD 5.2 (2024) rules.")
        return value
    
    def create(self, validated_data):
        """Create a character with proper foreign key handling and auto-create stats"""
        # Extract the _id fields and convert them to the actual foreign key fields
        character_class_id = validated_data.pop('character_class_id', None)
        race_id = validated_data.pop('race_id', None)
        background_id = validated_data.pop('background_id', None)
        language_ids = validated_data.pop('language_ids', [])
        
        # Extract ability scores if provided (for create)
        ability_scores = {
            'strength': validated_data.pop('strength', 10),
            'dexterity': validated_data.pop('dexterity', 10),
            'constitution': validated_data.pop('constitution', 10),
            'intelligence': validated_data.pop('intelligence', 10),
            'wisdom': validated_data.pop('wisdom', 10),
            'charisma': validated_data.pop('charisma', 10),
        }
        
        # Get the actual objects
        character_class = None
        race = None
        if character_class_id:
            character_class = CharacterClass.objects.get(pk=character_class_id)
            validated_data['character_class'] = character_class
        if race_id:
            race = CharacterRace.objects.get(pk=race_id)
            validated_data['race'] = race
        if background_id:
            validated_data['background'] = CharacterBackground.objects.get(pk=background_id)
        
        # Create the character
        validated_data.setdefault('ruleset_version', '2024')
        character = super().create(validated_data)
        
        # Apply racial bonuses to stats (ONLY for 2014 Rules)
        # For 2024, species have no ASI. Backgrounds provide them, but we assume
        # the frontend sends the FINAL calculated scores for 2024 characters (base + background).
        ruleset_version = validated_data.get('ruleset_version', '2014')
        
        if race and ruleset_version != '2024':
            from .services.validators import RacialBonusCalculator
            # Map full names to short names for calculator
            short_scores = {
                'str': ability_scores['strength'],
                'dex': ability_scores['dexterity'],
                'con': ability_scores['constitution'],
                'int': ability_scores['intelligence'],
                'wis': ability_scores['wisdom'],
                'cha': ability_scores['charisma'],
            }
            
            # Apply bonuses
            final_scores_short = RacialBonusCalculator.apply_bonuses(short_scores, race)
            
            # Update ability_scores with results
            ability_scores['strength'] = final_scores_short['str']
            ability_scores['dexterity'] = final_scores_short['dex']
            ability_scores['constitution'] = final_scores_short['con']
            ability_scores['intelligence'] = final_scores_short['int']
            ability_scores['wisdom'] = final_scores_short['wis']
            ability_scores['charisma'] = final_scores_short['cha']
        
        
        # 2024 Rules: Auto-grant Origin Feat from Background
        if ruleset_version == '2024' and validated_data.get('background'):
            bg = validated_data['background']
            origin_feat_name = bg.ability_score_options.get('feat')
            if origin_feat_name:
                try:
                    from .models import CharacterFeat, Feat
                    feat = Feat.objects.filter(name__iexact=origin_feat_name).first()
                    if feat:
                        from campaigns.feat_data import get_feat_config
                        feat_config = get_feat_config(feat.name)
                        
                        CharacterFeat.objects.create(
                            character=character,
                            feat=feat,
                            level_taken=1,
                            options=feat_config.get('options', []),
                            choice_limit=feat_config.get('choice_limit', 1)
                        )
                        print(f"Granted Origin Feat: {feat.name}")
                except Exception as e:
                    print(f"Failed to grant origin feat {origin_feat_name}: {e}")

        # Auto-create CharacterStats
        con_mod = (ability_scores['constitution'] - 10) // 2
        dex_mod = (ability_scores['dexterity'] - 10) // 2
        
        # Calculate HP based on class hit dice
        hit_dice_map = {'d6': 6, 'd8': 8, 'd10': 10, 'd12': 12}
        die_size = hit_dice_map.get(character_class.hit_dice if character_class else 'd8', 8)
        max_hp = max(1, die_size + con_mod)  # Level 1: max die + CON mod
        
        # Calculate AC (base 10 + DEX mod)
        armor_class = 10 + dex_mod
        
        # Get race speed if available
        speed = race.speed if race else 30
        
        # Calculate initial spell slots (Level 1)
        from campaigns.utils import calculate_spell_slots
        initial_slots = {}
        if character_class:
            initial_slots = calculate_spell_slots(character_class.name, 1)

        CharacterStats.objects.create(
            character=character,
            **ability_scores,
            hit_points=max_hp,
            max_hit_points=max_hp,
            armor_class=armor_class,
            speed=speed,
            initiative=dex_mod,
            passive_perception=10 + ((ability_scores['wisdom'] - 10) // 2),
            passive_investigation=10 + ((ability_scores['intelligence'] - 10) // 2),
            passive_insight=10 + ((ability_scores['wisdom'] - 10) // 2),
            spell_slots=initial_slots
        )
        
        # Apply racial skills and traits
        if race:
            # Parse skill proficiencies (comma-separated)
            if race.skill_proficiencies:
                skill_names = [s.strip() for s in race.skill_proficiencies.split(',') if s.strip()]
                for skill_name in skill_names:
                    CharacterProficiency.objects.create(
                        character=character,
                        proficiency_type='skill',
                        skill_name=skill_name,
                        source='Race'
                    )
            
            # Parse traits (JSON list)
            if race.traits:
                for trait in race.traits:
                    CharacterFeature.objects.create(
                        character=character,
                        name=trait.get('name', 'Unknown Trait'),
                        feature_type='racial',
                        description=trait.get('description', ''),
                        source='Race'
                    )
            
            # Add Ability Score Increases as a feature
            if race.ability_score_increases:
                # Parse the increases (e.g., "+2 str, +1 con")
                increases_str = race.ability_score_increases
                # Format it nicely for display
                ability_map = {
                    'str': 'Strength',
                    'dex': 'Dexterity', 
                    'con': 'Constitution',
                    'int': 'Intelligence',
                    'wis': 'Wisdom',
                    'cha': 'Charisma'
                }
                
                # Parse and format the description
                parts = []
                for part in increases_str.split(','):
                    part = part.strip()
                    if part:
                        # Extract bonus (e.g., "+2") and ability (e.g., "str")
                        for abbr, full_name in ability_map.items():
                            if abbr in part.lower():
                                # Get the number
                                import re
                                match = re.search(r'[+-]?\d+', part)
                                if match:
                                    bonus = match.group()
                                    parts.append(f"{bonus} {full_name}")
                                break
                
                if parts:
                    description = "Your ability scores increase by: " + ", ".join(parts) + "."
                    CharacterFeature.objects.create(
                        character=character,
                        name='Ability Score Increase',
                        feature_type='racial',
                        description=description,
                        source='Race'
                    )

        # Apply Class Skills (New Logic)
        if character_class and character_class.skill_proficiency_choices:
            options = [s.strip() for s in character_class.skill_proficiency_choices.split(',')]
            CharacterFeature.objects.create(
                character=character,
                name="Class Skills",
                feature_type='class',
                description=f"As a {character_class.name.title()}, you gain proficiency in {character_class.num_skill_choices} skills of your choice.",
                source=f"{character_class.name.title()} (Level 1)",
                options=options,
                choice_limit=character_class.num_skill_choices
            )
        
        # Apply background skills and features
        background = validated_data.get('background')
        if background:
            # Skills
            if background.skill_proficiencies:
                skill_names = [s.strip() for s in background.skill_proficiencies.split(',') if s.strip()]
                for skill_name in skill_names:
                    # Check for duplicates or handle gracefully? 
                    # For now just create, assuming unique_together handles or we ignore overlap
                    if not CharacterProficiency.objects.filter(character=character, proficiency_type='skill', skill_name=skill_name).exists():
                         CharacterProficiency.objects.create(
                            character=character,
                            proficiency_type='skill',
                            skill_name=skill_name,
                            source='Background'
                        )

            # Tools
            if background.tool_proficiencies:
                tool_names = [t.strip() for t in background.tool_proficiencies.split(',') if t.strip()]
                for tool_name in tool_names:
                     if not CharacterProficiency.objects.filter(character=character, proficiency_type='tool', item_name=tool_name).exists():
                        CharacterProficiency.objects.create(
                            character=character,
                            proficiency_type='tool',
                            item_name=tool_name,
                            source='Background'
                        )
            
            # Feature
            if background.feature_name:
                CharacterFeature.objects.create(
                    character=character,
                    name=background.feature_name,
                    feature_type='background',
                    description=background.feature_description or '',
                    source='Background'
                )

        # Apply Selected Languages (e.g. from Race Choice)
        if language_ids:
            from bestiary.models import Language
            for lang_id in language_ids:
                try:
                    lang = Language.objects.get(pk=lang_id)
                    CharacterProficiency.objects.get_or_create(
                        character=character,
                        proficiency_type='language',
                        language=lang,
                        defaults={'source': 'Choice'}
                    )
                except Language.DoesNotExist:
                    pass
        
        
        # Create initial Class Level entry
        if character_class:
            CharacterClassLevel.objects.create(
                character=character,
                character_class=character_class,
                level=1
            )

        # Apply Class Features (Level 1)
        if character_class:
            from campaigns.class_features_data import get_class_features
            features = get_class_features(character_class.name, 1, ruleset=ruleset_version)
            for feature_data in features:
                CharacterFeature.objects.create(
                    character=character,
                    name=feature_data['name'],
                    feature_type='class',
                    description=feature_data['description'],
                    source=f"{character_class.name} Level 1",
                    options=feature_data.get('options', []),
                    choice_limit=feature_data.get('choice_limit', 1)
                )
        # Recalculate derived stats (like Armor Class from Unarmored Defense)
        from .inventory_management import recalculate_armor_class
        recalculate_armor_class(character)
                 
        return character

    def update(self, instance, validated_data):
        """Update character and check for ASI levels"""
        old_level = instance.level
        instance = super().update(instance, validated_data)
        new_level = instance.level
        
        # Check for ASI levels if level increased
        if new_level > old_level:
            asi_levels = [4, 8, 12, 16, 19, 20]
            pending = instance.pending_asi_levels or []
            
            # Check all levels reached in this update
            for level in range(old_level + 1, new_level + 1):
                if level in asi_levels and level not in pending:
                    pending.append(level)
            
            if pending != instance.pending_asi_levels:
                instance.pending_asi_levels = pending
                instance.save(update_fields=['pending_asi_levels'])
            
            # Check for Subclass Selection
            if not instance.subclass:
                subclass_levels = {
                    'Cleric': 1,
                    'Druid': 2,
                    'Wizard': 2,
                    'Sorcerer': 1,
                    'Warlock': 1,
                }
                default_subclass_level = 3
                # Get class name safely
                class_name = instance.character_class.name if instance.character_class else None
                if class_name:
                    required_level = subclass_levels.get(class_name, default_subclass_level)
                    if new_level >= required_level:
                        instance.pending_subclass_selection = True
                        instance.save(update_fields=['pending_subclass_selection'])
            
            # Apply Class Features for gained levels
            if instance.character_class:
                from campaigns.class_features_data import get_class_features

                from .models import CharacterFeature
                
                # We need to apply features for ALL levels gained in this jump
                for level in range(old_level + 1, new_level + 1):
                    # Handle case-insensitive class name lookup
                    features = get_class_features(instance.character_class.name.lower(), level)
                    for feature_data in features:
                        CharacterFeature.objects.get_or_create(
                            character=instance,
                            name=feature_data['name'],
                            defaults={
                                'feature_type': 'class',
                                'description': feature_data['description'],
                                'source': f"{instance.character_class.name} Level {level}",
                                'options': feature_data.get('options', []),
                                'choice_limit': feature_data.get('choice_limit', 1)
                            }
                        )

        return instance

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # Ensure level 20 characters have an Epic Boon / Feat selection pending if not yet chosen
        if instance.level >= 20:
            pending = list(instance.pending_asi_levels or [])
            if 20 not in pending:
                has_lvl20_feat = instance.character_feats.filter(level_taken=20).exists()
                has_epic_boon = instance.character_feats.filter(feat__category='epic_boon').exists()
                if not has_lvl20_feat and not has_epic_boon:
                    pending.append(20)
                    instance.pending_asi_levels = pending
                    instance.save(update_fields=['pending_asi_levels'])
                    data['pending_asi_levels'] = pending
        return data

    class Meta:
        model = Character
        fields = "__all__"
        read_only_fields = ['user']



class FeatSerializer(serializers.ModelSerializer):
    """Serializer for feats with optional eligibility checking"""
    is_eligible = serializers.SerializerMethodField()
    reason_if_not = serializers.SerializerMethodField()
    
    class Meta:
        from .models import Feat
        model = Feat
        fields = '__all__'
        extra_kwargs = {
            'is_eligible': {'read_only': True},
            'reason_if_not': {'read_only': True},
        }
    
    def get_is_eligible(self, obj):
        """Check if character (from context) is eligible for this feat"""
        character = self.context.get('character')
        if not character:
            return None
        is_eligible, _ = obj.check_prerequisites(character)
        return is_eligible
    
    def get_reason_if_not(self, obj):
        """Get reason why character is not eligible"""
        character = self.context.get('character')
        if not character:
            return None
        _, reason = obj.check_prerequisites(character)
        return reason


class CharacterFeatSerializer(serializers.ModelSerializer):
    """Serializer for character feats with nested feat details"""
    feat = FeatSerializer(read_only=True)
    feat_id = serializers.IntegerField(write_only=True, required=False)
    
    class Meta:
        from .models import CharacterFeat
        model = CharacterFeat
        fields = '__all__'
        read_only_fields = ('character', 'taken_at', 'options', 'choice_limit')
        
    def validate(self, data):
        """Check for duplicates and validate selection"""
        character = self.context.get('character')
        # If character not in context (creation via nested?), try to get from data (not usually present in nested)
        
        # 1. Duplicate Check
        feat_id = data.get('feat_id')
        if not feat_id and self.instance:
            feat_id = self.instance.feat_id
            
        if character and feat_id:
            # Check if likely duplicate, unless it's repeatable
            from campaigns.feat_data import get_feat_config

            from .models import CharacterFeat, Feat

            if not self.instance and not srd_feats(Feat.objects.filter(pk=feat_id)).exists():
                raise serializers.ValidationError("This feat isn't in SRD 5.2.")

            duplicate_exists = not self.instance and CharacterFeat.objects.filter(character=character, feat_id=feat_id).exists()
            
            if duplicate_exists:
                # Check config
                try:
                    feat = Feat.objects.get(pk=feat_id)
                    feat_config = get_feat_config(feat.name)
                    if feat_config.get('repeatable'):
                        # Allowed to duplicate
                        pass
                    else:
                        # Error out
                        error_msg = f"You already have {feat.name}."
                        # Add context if it's an auto-granted feat
                        if feat.name == "Tough" and character.background and "Farmer" in character.background.name:
                             error_msg += " It was granted automatically by your Farmer background."
                        raise serializers.ValidationError(error_msg)
                except Feat.DoesNotExist:
                     pass

        # 2. Selection Validation
        selection = data.get('selection')
        if selection is not None:
            # Get options and limit from instance or data (instance preferred as options usually pre-set)
            options = self.instance.options if self.instance else data.get('options', [])
            choice_limit = self.instance.choice_limit if self.instance else data.get('choice_limit', 1)
            
            if not isinstance(selection, list):
                raise serializers.ValidationError({"selection": "Selection must be a list."})
            
            if len(selection) > choice_limit:
                raise serializers.ValidationError({
                    "selection": f"You can only choose {choice_limit} options (selected {len(selection)})."
                })
            
            # Validate each selection is in options
            # If options are empty, selection should probably be empty unless it's free-form (unlikely for strict mode)
            if options:
                # Options can be strings or dicts? heavily depends on usage. 
                # Assuming strings for now as per Feature selection.
                invalid_choices = [s for s in selection if s not in options]
                if invalid_choices:
                     raise serializers.ValidationError({
                        "selection": f"Invalid choices: {', '.join(invalid_choices)}. Must be from available options."
                    })
                
        return data
