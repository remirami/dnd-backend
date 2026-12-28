"""Which SRD 5.2 monsters belong together, for the encounter calculator."""

CHROMATIC, METALLIC = ('Black', 'Blue', 'Green', 'Red', 'White'), ('Brass', 'Bronze', 'Copper', 'Gold', 'Silver')


def _dragons(color, *servants):
    return [f'{color} Dragon Wyrmling', f'Young {color} Dragon', f'Adult {color} Dragon', f'Ancient {color} Dragon',
            *servants]


GROUPS = [
    ['Goblin Minion', 'Goblin Warrior', 'Goblin Boss', 'Worg', 'Wolf'],
    ['Goblin Warrior', 'Goblin Boss', 'Hobgoblin Warrior', 'Hobgoblin Captain', 'Bugbear Warrior', 'Bugbear Stalker'],
    ['Goblin Warrior', 'Goblin Boss', 'Ogre', 'Hill Giant'],
    ['Gnoll Warrior', 'Giant Hyena', 'Hell Hound'],
    ['Kobold Warrior', 'Half-Dragon', 'Wyvern'],
    ['Ogre', 'Ettin', 'Hill Giant', 'Dire Wolf'],
    ['Troll', 'Troll Limb', 'Ogre'],
    ['Fire Giant', 'Hell Hound', 'Salamander', 'Azer Sentinel'],
    ['Frost Giant', 'Winter Wolf', 'Ice Mephit', 'Polar Bear'],
    ['Stone Giant', 'Earth Elemental', 'Gargoyle', 'Basilisk'],
    ['Cloud Giant', 'Griffon', 'Wyvern'],
    ['Bandit', 'Tough', 'Bandit Captain', 'Scout', 'Spy', 'Assassin'],
    ['Tough', 'Tough Boss', 'Spy', 'Wererat', 'Swarm of Rats', 'Giant Rat'],
    ['Pirate', 'Pirate Captain', 'Bandit'],
    ['Cultist', 'Cultist Fanatic', 'Imp', 'Quasit', 'Barbed Devil', 'Vrock'],
    ['Guard', 'Guard Captain', 'Knight', 'Warrior Infantry', 'Warrior Veteran', 'Priest', 'Mage'],
    ['Warrior Infantry', 'Warrior Veteran', 'Berserker', 'Gladiator', 'Scout'],
    ['Mage', 'Archmage', 'Animated Armor', 'Animated Flying Sword', 'Shield Guardian', 'Stone Golem', 'Iron Golem'],
    ['Animated Armor', 'Animated Flying Sword', 'Animated Rug of Smothering', 'Flesh Golem', 'Clay Golem', 'Mimic'],
    ['Skeleton', 'Zombie', 'Warhorse Skeleton', 'Minotaur Skeleton', 'Ogre Zombie', 'Wight', 'Swarm of Crawling Claws'],
    ['Ghoul', 'Ghast', 'Zombie', 'Wight'],
    ['Shadow', 'Specter', 'Ghost', 'Wraith', "Will-o'-Wisp"],
    ['Mummy', 'Mummy Lord', 'Skeleton', 'Giant Scorpion'],
    ['Vampire Familiar', 'Vampire Spawn', 'Vampire', 'Swarm of Bats', 'Dire Wolf', 'Wolf'],
    ['Lich', 'Wraith', 'Wight', 'Mummy', 'Stone Golem', 'Iron Golem', 'Flesh Golem'],
    ['Imp', 'Bearded Devil', 'Barbed Devil', 'Chain Devil', 'Bone Devil', 'Horned Devil', 'Hell Hound'],
    ['Bone Devil', 'Horned Devil', 'Erinyes', 'Ice Devil', 'Pit Fiend'],
    ['Quasit', 'Dretch', 'Vrock', 'Hezrou', 'Glabrezu', 'Nalfeshnee', 'Marilith', 'Balor'],
    ['Night Hag', 'Nightmare', 'Hell Hound', 'Shadow'],
    ['Green Hag', 'Awakened Tree', 'Shambling Mound', 'Violet Fungus'],
    ['Lamia', 'Jackal', 'Giant Hyena', 'Lion'],
    ['Minotaur of Baphomet', 'Gnoll Warrior', 'Giant Goat'],
    ['Giant Spider', 'Giant Wolf Spider', 'Ettercap', 'Phase Spider', 'Drider'],
    ['Wolf', 'Dire Wolf', 'Winter Wolf', 'Werewolf'],
    ['Boar', 'Giant Boar', 'Wereboar'],
    ['Tiger', 'Weretiger', 'Panther'],
    ['Black Bear', 'Brown Bear', 'Werebear'],
    ['Venomous Snake', 'Giant Venomous Snake', 'Constrictor Snake', 'Giant Constrictor Snake', 'Swarm of Venomous Snakes',
     'Medusa', 'Spirit Naga'],
    ['Harpy', 'Giant Vulture', 'Manticore', 'Chimera'],
    ['Lion', 'Saber-Toothed Tiger', 'Rhinoceros', 'Elephant', 'Mammoth'],
    ['Allosaurus', 'Ankylosaurus', 'Triceratops', 'Tyrannosaurus Rex', 'Pteranodon'],
    ['Crocodile', 'Giant Crocodile', 'Giant Frog', 'Giant Toad', 'Hydra'],
    ['Giant Rat', 'Swarm of Rats', 'Giant Centipede', 'Swarm of Insects', 'Otyugh'],
    ['Giant Bat', 'Swarm of Bats', 'Stirge', 'Darkmantle', 'Cloaker'],
    ['Gray Ooze', 'Ochre Jelly', 'Gelatinous Cube', 'Black Pudding'],
    ['Grimlock', 'Grick', 'Roper', 'Gibbering Mouther', 'Aboleth', 'Chuul'],
    ['Dust Mephit', 'Air Elemental', 'Invisible Stalker', 'Djinni'],
    ['Magmin', 'Magma Mephit', 'Fire Elemental', 'Salamander', 'Efreeti'],
    ['Steam Mephit', 'Water Elemental', 'Sea Hag', 'Merrow', 'Sahuagin Warrior'],
    ['Earth Elemental', 'Xorn', 'Gargoyle', 'Bulette'],
    ['Violet Fungus', 'Awakened Tree', 'Shambling Mound', 'Treant'],
    ['Cockatrice', 'Basilisk', 'Medusa'],
    ['Death Dog', 'Giant Scorpion', 'Giant Hyena', 'Giant Vulture'],
    ['Giant Eagle', 'Pegasus', 'Unicorn', 'Couatl'],
    ['Deva', 'Planetar', 'Solar', 'Couatl'],
    ['Sprite', 'Satyr', 'Dryad', 'Centaur Trooper', 'Blink Dog', 'Treant'],
    ['Sphinx of Wonder', 'Sphinx of Lore', 'Sphinx of Valor', 'Guardian Naga'],
    ['Griffon', 'Hippogriff', 'Giant Eagle', 'Roc'],
    *(_dragons(color, 'Kobold Warrior', 'Half-Dragon') for color in CHROMATIC),
    *(_dragons(color, 'Half-Dragon') for color in METALLIC),
    # Wyrms and what their lairs attract
    ['Adult Red Dragon', 'Ancient Red Dragon', 'Fire Giant', 'Hell Hound'],
    ['Adult White Dragon', 'Ancient White Dragon', 'Frost Giant', 'Winter Wolf'],
    ['Balor', 'Marilith', 'Nalfeshnee', 'Ancient Red Dragon'],
]

# Creatures that live in water: most battlefields have none
SWIMMERS = {
    'Giant Seahorse', 'Giant Shark', 'Hunter Shark', 'Killer Whale', 'Kraken', 'Merfolk Skirmisher', 'Octopus',
    'Giant Octopus', 'Piranha', 'Plesiosaurus', 'Reef Shark', 'Seahorse', 'Swarm of Piranhas', 'Archelon',
    'Dragon Turtle',
}
# Animals that nobody expects to be attacked by
TAME = {
    'Camel', 'Draft Horse', 'Elk', 'Giant Weasel', 'Mastiff', 'Mule', 'Noble', 'Pony', 'Priest Acolyte',
    'Riding Horse', 'Warhorse', 'Pseudodragon',
}
NOT_SUGGESTED = SWIMMERS | TAME
