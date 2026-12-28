"""
URL configuration for dnd_backend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from bestiary.views import EnemyViewSet, LanguageViewSet, import_monsters_view
from campaigns.views import CampaignCharacterViewSet, CampaignEncounterViewSet, CampaignViewSet
from characters.views import (
    CharacterBackgroundViewSet,
    CharacterClassViewSet,
    CharacterFeatureViewSet,
    CharacterProficiencyViewSet,
    CharacterRaceViewSet,
    CharacterResistanceViewSet,
    CharacterSpellViewSet,
    CharacterViewSet,
)
from combat.views import CombatActionViewSet, CombatLogViewSet, CombatParticipantViewSet, CombatSessionViewSet
from encounters.plan_views import EncounterPlanViewSet
from encounters.views import EncounterEnemyViewSet, EncounterThemeViewSet, EncounterViewSet
from items.views import (
    ArmorViewSet,
    ConsumableViewSet,
    ItemCategoryViewSet,
    ItemPropertyViewSet,
    ItemViewSet,
    MagicItemViewSet,
    WeaponViewSet,
)
from merchants.views import MerchantViewSet
from spells.views import SpellViewSet
from gauntlet.views import GauntletViewSet

router = DefaultRouter()
# Bestiary routes
router.register(r'enemies', EnemyViewSet, basename='enemy')
router.register(r'languages', LanguageViewSet, basename='language')
# Encounter system routes
router.register(r'encounters', EncounterViewSet, basename='encounter')
router.register(r'encounter-plans', EncounterPlanViewSet, basename='encounter-plan')
router.register(r'encounter-enemies', EncounterEnemyViewSet, basename='encounter-enemy')
router.register(r'encounter-themes', EncounterThemeViewSet, basename='encounter-theme')
# Character management routes
router.register(r'characters', CharacterViewSet, basename='character')
router.register(r'character-classes', CharacterClassViewSet, basename='character-class')
router.register(r'character-races', CharacterRaceViewSet, basename='character-race')
router.register(r'character-backgrounds', CharacterBackgroundViewSet, basename='character-background')
router.register(r'character-proficiencies', CharacterProficiencyViewSet, basename='character-proficiency')
router.register(r'character-features', CharacterFeatureViewSet, basename='character-feature')
router.register(r'character-spells', CharacterSpellViewSet, basename='character-spell')
router.register(r'character-resistances', CharacterResistanceViewSet, basename='character-resistance')
# Combat system routes
router.register(r'combat/sessions', CombatSessionViewSet, basename='combat-session')
router.register(r'combat/participants', CombatParticipantViewSet, basename='combat-participant')
router.register(r'combat/actions', CombatActionViewSet, basename='combat-action')
router.register(r'combat/logs', CombatLogViewSet, basename='combat-log')
# Items system routes
router.register(r'items', ItemViewSet, basename='item')
router.register(r'weapons', WeaponViewSet, basename='weapon')
router.register(r'armor', ArmorViewSet, basename='armor')
router.register(r'consumables', ConsumableViewSet, basename='consumable')
router.register(r'magic-items', MagicItemViewSet, basename='magic-item')
router.register(r'item-categories', ItemCategoryViewSet, basename='item-category')
router.register(r'item-properties', ItemPropertyViewSet, basename='item-property')
# Campaign system routes
router.register(r'campaigns', CampaignViewSet, basename='campaign')
router.register(r'campaign-characters', CampaignCharacterViewSet, basename='campaign-character')
router.register(r'campaign-encounters', CampaignEncounterViewSet, basename='campaign-encounter')
# Spell library routes
router.register(r'spells', SpellViewSet, basename='spell')
# Merchant/shop system routes
router.register(r'merchants', MerchantViewSet, basename='merchant')
# Gauntlet wave survival routes
router.register(r'gauntlet', GauntletViewSet, basename='gauntlet')


from django.http import JsonResponse

def root_health_view(request):
    return JsonResponse({
        'status': 'ok',
        'message': '5e Tabletop Realm API is running',
        'docs': '/api/',
        'admin': '/admin/'
    })

urlpatterns = [
    path('', root_health_view, name='root_health'),
    path('admin/', admin.site.urls),
    path('api/auth/', include('authentication.urls')),
    path('auth/', include('authentication.urls')),  # Fallback alias for direct /auth requests
    path('api/enemies/import/', import_monsters_view, name='import_monsters'),
    path('api/', include(router.urls)),
]

