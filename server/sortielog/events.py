"""Which monsters in a run are the ones worth a card of their own.

Events like Dynamis - Divergence and Sortie are mostly ordinary monsters ("trash") around a few
bosses. A run page folds the trash into one block and, where the event has them, splits the run
into its waves. Nothing here is measured: it's a list of names per event, checked against
BG-Wiki, and anything not listed is trash. A zone with no entry here isn't grouped at all.

Dynamis - Divergence has three waves in every zone. Wave 1 is Squadrons and Leaders and ends
with the zone's mid-boss; wave 2 is Regiments and Commanders and ends with its mega boss; wave 3
is Volte monsters and the elemental Circles, with the Disjoined boss. Sortie is split by sector
the same way. A monster whose name doesn't say (a statue, Aurix, a mini-Naakual) goes with
whatever was being fought around it.
"""

import re

EVENTS = [
    {"name": "Dynamis - Divergence", "zone": r"^Dynamis - .*\[D\]$",
     "sections": [
         ("Wave 1", [r"^Squadron\b", r"^Squadron's ", r"\bLeader$", r"^Leader's ",
                     r"^(Impish Golem|Overseer's Tombstone|Mu'Sha Effigy|Evincing Idol)$"]),
         ("Wave 2", [r"^Regiment\b", r"^Regiment's ", r"\bCommander$", r"^Commander's ",
                     r"^(Obstatrix|Halphas|Ka'Rho Fearsinger|Fii Pexu the Eternal)$"]),
         ("Wave 3", [r"^Volte\b", r"^Volte's ", r" (Circle|Halo)$", r"^Disjoined\b"]),
     ],
     "bosses": [r"^(Impish Golem|Overseer's Tombstone|Mu'Sha Effigy|Evincing Idol)$",
                r"^(Obstatrix|Halphas|Ka'Rho Fearsinger|Fii Pexu the Eternal)$",
                r"^Disjoined (Mithra|Elvaan|Galka|Tarutaru|Hume)$", r"^Aurix$"]},
    # Sortie: eight sectors, each with its own name prefix, one minor NM that roams and one major
    # NM behind a gate. The mini-Naakuals of the basement carry no prefix and go by time.
    {"name": "Sortie", "zone": r"^Outer Ra'Kaznar \[U\d?\]$",
     "sections": [("Sector A", [r"^Abject\b", r"^Ghatjot$"]), ("Sector B", [r"^Biune\b", r"^Leshonn$"]),
                  ("Sector C", [r"^Cachaemic\b", r"^Skomora$"]), ("Sector D", [r"^Demisang\b", r"^Degei$"]),
                  ("Sector E", [r"^Esurient\b", r"^Dhartok$"]), ("Sector F", [r"^Fetid\b", r"^Gartell$"]),
                  ("Sector G", [r"^Gyvewrapped\b", r"^Triboulex$"]), ("Sector H", [r"^Haughty\b", r"^Aita$"])],
     "bosses": [r"^(Ghatjot|Leshonn|Skomora|Degei|Dhartok|Gartell|Triboulex|Aita|Aminon)$"],
     "nms": [r"^(Abject Obdella|Biune Porxie|Cachaemic Bhoot|Demisang Deleterious|Esurient Botulus|Fetid Ixion|"
             r"Gyvewrapped Naraka|Haughty Tulittia)$"]},
]


def event_for(zone):
    for event in EVENTS:
        if zone and re.search(event["zone"], zone):
            return event
    return None


def classify(zone, monsters):
    """Adds "role" ('boss', 'nm' or 'trash') and "section" (a wave, or None) to each monster of a run
    in this zone. monsters: [{"name", "start", ...}]. Returns the event's name, or None when the
    zone isn't one that's grouped (the monsters are then left alone)."""
    event = event_for(zone)
    if not event:
        return None
    matches = lambda name, patterns: any(re.search(p, name or "", re.I) for p in patterns)
    for m in monsters:
        m["role"] = ("boss" if matches(m["name"], event["bosses"]) else "nm" if matches(m["name"], event.get("nms", []))
                     else "trash")
        m["section"] = next((title for title, patterns in event["sections"] if matches(m["name"], patterns)), None)
    if event["sections"]:
        placed = [m for m in monsters if m["section"]]
        for m in monsters:
            if not m["section"] and placed:   # no telling from the name: it goes with its neighbours in time
                m["section"] = min(placed, key=lambda other: abs((other.get("start") or 0) - (m.get("start") or 0)))["section"]
    return event["name"]
