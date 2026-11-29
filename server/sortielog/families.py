"""Monster families for the bestiary.

The game doesn't send a monster's family, so it's read from the name: most families are in it
("Locus Dire Bat", "Cachaemic Bhoot", "Volte Monk"). A name that matches nothing is "Unsorted"
until someone sets it:

    docker compose exec sortielog python -m sortielog.admin set-family --target "Degei" --family "Sortie bosses"
"""

import re

UNSORTED = "Unsorted"

# First match wins. Name groups that share a prefix come first, then the family noun in the name.
RULES = [(re.compile(pattern, re.I), family) for pattern, family in [
    (r"^Volte ", "Volte"), (r"^Demisang ", "Demisang"), (r" Circle$", "Circles"),
    (r"\bBats?$", "Bats"), (r"\b(Bhoot|Ghost|Ghast|Specter|Spectre|Haunt|Shade)$", "Ghosts"),
    (r"\bFlan\b", "Flans"), (r"\bSlime$", "Slimes"), (r"^Cehuetzi$", "Cehuetzi"), (r"^Waktza$", "Waktza"),
    (r"Yggdreant$", "Yggdreants"), (r"\bTreant$", "Treants"),
    (r"\bCrabs?$", "Crabs"), (r"\bLeech$", "Leeches"), (r"\bWorm$", "Worms"), (r"\b(Bee|Wasp|Hornet)$", "Bees"),
    (r"\bCrawler$", "Crawlers"), (r"\b(Rabbit|Hare)$", "Rabbits"), (r"\bSheep$|\bRam$", "Sheep"),
    (r"\bTiger$", "Tigers"), (r"\bCoeurl$", "Coeurls"), (r"\bLizard$", "Lizards"), (r"\bRaptor$", "Raptors"),
    (r"\bScorpion$", "Scorpions"), (r"\bSpider$", "Spiders"), (r"\bBeetle$", "Beetles"), (r"\bFly$", "Flies"),
    (r"\bPugil$", "Pugils"), (r"\bMandragora$", "Mandragoras"), (r"\bFunguar$", "Funguars"),
    (r"\bSkeleton$", "Skeletons"), (r"\bHound$", "Hounds"), (r"\bBomb$", "Bombs"), (r"\bGolem$", "Golems"),
    (r"\bDoll$", "Dolls"), (r"\bElemental$", "Elementals"), (r"\bDemon$", "Demons"), (r"\bWyvern$", "Wyverns"),
    (r"\bDragon$", "Dragons"), (r"\bCockatrice$", "Cockatrices"), (r"\bGoblin\b", "Goblins"), (r"\bOrc(ish)?\b", "Orcs"),
    (r"\bYagudo\b", "Yagudo"), (r"\bQuadav\b", "Quadav"), (r"\bTonberry\b", "Tonberries"), (r"\bSahagin\b", "Sahagin"),
]]


def base_name(label):
    """'Aminon [hard] @ Outer Ra'Kaznar' -> 'Aminon'."""
    return label.split(" @ ")[0].split(" [")[0]


def family_of(label, overrides=None):
    name = base_name(label)
    if overrides and name in overrides:
        return overrides[name]
    for pattern, family in RULES:
        if pattern.search(name):
            return family
    return UNSORTED
