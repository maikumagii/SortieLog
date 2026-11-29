"""Gear sets: which set a player made each hit in, how the sets compare, and how much damage
limit (PDL) each one carries.

The addon (0.9.0) stamps every row of the player's own with 'gear', a signature of the sixteen
equipped items, and describes each set once per session: a 'gearset' row naming its pieces and
an 'item' row per piece with the game's own text for it. From those:

    what a set is for       the TP set is the one most swings were made in; a weapon skill set
                            is one weapon skills landed in
    Attack between sets     the same buffs in both sets, compared: only gear differs
    PDL listed              read from the item text; augments, job traits and songs aren't in it
    PDL measured            the cap actually in effect in a benchmark fight made in that set,
                            which has everything in it

A weapon skill set's PDL can't be measured from its weapon skills (their damage depends on too
much else), so measuring one means meleeing something weak in it: lock the set on with
`//gs disable all`, flag the fight with `//slog flag bench`, and swing.
"""

import re
from collections import defaultdict

SLOTS = ["main", "sub", "range", "ammo", "head", "neck", "left_ear", "right_ear", "body", "hands",
         "left_ring", "right_ring", "back", "waist", "legs", "feet"]
SLOT_NAMES = {"main": "Main", "sub": "Sub", "range": "Range", "ammo": "Ammo", "head": "Head", "neck": "Neck",
              "left_ear": "Left Ear", "right_ear": "Right Ear", "body": "Body", "hands": "Hands", "left_ring": "Left Ring",
              "right_ring": "Right Ring", "back": "Back", "waist": "Waist", "legs": "Legs", "feet": "Feet"}
# A line that opens one of these ends the always-on stats: what follows needs a state (an
# aftermath, a kind of content) or belongs to a pet. The addon's ruleset carries the same list.
CONDITIONS = ("Aftermath", "Domain Invasion", "Besieged", "Pet", "Automaton", "Avatar", "Wyvern", "Luopan",
              "Latent effect", "Campaign", "Dynamis", "Reives")
PDL = re.compile(r"Physical damage limit ?\+(\d+)%")
CONDITION = re.compile(r"^\s*([A-Za-z ]+?)\s*[:(]")
MIN_USES = 3          # a set seen fewer times than this is a swap caught mid-way, not a set
SWINGS_PER_WS = 5     # a set with weapon skills and fewer swings than this per weapon skill is a weapon skill set


def split_item(detail):
    """'Nyame Mail|DEF:136 ... / Physical damage limit+9%' -> (name, text)."""
    name, _, text = (detail or "").partition("|")
    return name.strip(), text.strip()


def split_gearset(detail):
    """'1a2b3c4d5e6f|main=Mandau;sub=Centovente' -> (signature, {slot: item name})."""
    sig, _, rest = (detail or "").partition("|")
    pieces = dict(part.split("=", 1) for part in rest.split(";") if "=" in part)
    return sig.strip(), {slot: name for slot, name in pieces.items() if slot in SLOT_NAMES}


def parse_gear_text(text):
    """What an item's text gives its wearer, always: {"pdl": percent}, plus "aftermath_pdl" when
    it lists damage limit under an aftermath (the amount there depends on the aftermath level)."""
    out = {"pdl": 0}
    conditional = None
    for line in re.split(r"\s*/\s*|[\r\n]+", text or ""):
        opened = CONDITION.match(line)
        if opened and opened.group(1) in CONDITIONS:
            conditional = opened.group(1)
        if conditional:
            if conditional == "Aftermath" and "Physical damage limit" in line:
                out["aftermath_pdl"] = True
            continue
        for amount in PDL.findall(line):
            out["pdl"] += int(amount)
    return out


def listed(pieces, items):
    """A set's pieces with the damage limit each lists: ([{slot, name, pdl}], total, aftermath).
    The total is None when a piece hasn't been described yet."""
    out, total, aftermath = [], 0, False
    for slot in SLOTS:
        name = pieces.get(slot)
        if not name:
            continue
        text = items.get(name)
        found = parse_gear_text(text) if text is not None else None
        out.append({"slot": SLOT_NAMES[slot], "name": name, "pdl": found["pdl"] if found else None})
        if found is None:
            total = None
        else:
            total = None if total is None else total + found["pdl"]
            aftermath = aftermath or bool(found.get("aftermath_pdl"))
    return out, total, aftermath


def gear_pdl(pieces_by_set, items):
    """{signature: damage limit listed on the set's gear} for the sets fully described."""
    out = {}
    for sig, pieces in pieces_by_set.items():
        total = listed(pieces, items)[1]
        if total is not None:
            out[sig] = total
    return out


def gear_sets(usage, pieces_by_set, items, measured=None):
    """A player's sets, per job.
    usage: rows of {job, gear, kind ('melee' | 'ws'), ws, buffs, n, attack, last} (one per group).
    measured: {(job, gear): damage limit in percent} from benchmarks.
    Returns [{job, sets: [...]}], each job's TP set first, then weapon skill sets by use."""
    measured = measured or {}
    sets = defaultdict(lambda: {"swings": 0, "skills": defaultdict(int), "attack": defaultdict(lambda: [0, 0.0]), "last": 0})
    for row in usage:
        if not row.get("gear"):
            continue
        entry = sets[(row.get("job") or "?", row["gear"])]
        entry["last"] = max(entry["last"], row.get("last") or 0)
        if row["kind"] == "ws":
            entry["skills"][row.get("ws") or "?"] += row["n"]
        else:
            entry["swings"] += row["n"]
        if row.get("attack"):
            state = entry["attack"][row.get("buffs") or ""]
            state[1] = (state[1] * state[0] + row["attack"] * row["n"]) / (state[0] + row["n"])
            state[0] += row["n"]

    by_job = defaultdict(list)
    for (job, sig), entry in sets.items():
        uses = sum(entry["skills"].values())
        if entry["swings"] + uses < MIN_USES:
            continue
        role = "ws" if uses and entry["swings"] < SWINGS_PER_WS * uses else "tp"
        pieces, total, aftermath = listed(pieces_by_set.get(sig, {}), items)
        most = max(entry["attack"].items(), key=lambda kv: kv[1][0], default=(None, None))
        by_job[job].append({
            "gear": sig, "job": job, "role": role, "swings": entry["swings"], "last": entry["last"],
            "weapon_skills": [{"name": name, "uses": n} for name, n in sorted(entry["skills"].items(), key=lambda kv: -kv[1])],
            "pieces": pieces, "listed_pdl": total if pieces else None, "aftermath_pdl": aftermath,
            "measured_pdl": measured.get((job, sig)),
            "attack": round(most[1][1]) if most[0] is not None else None,
            "_attack": entry["attack"],
        })

    out = []
    for job, found in by_job.items():
        tp = max((s for s in found if s["role"] == "tp"), key=lambda s: s["swings"], default=None)
        for s in found:
            s["main"] = s is tp
            s["versus"] = _versus(s, tp) if tp and s is not tp else None
            s["changed"] = _changed(s, tp) if tp and s is not tp and s["pieces"] and tp["pieces"] else None
        for s in found:
            del s["_attack"]
        found.sort(key=lambda s: (not s["main"], s["role"] != "ws", -(s["swings"] + sum(w["uses"] for w in s["weapon_skills"]))))
        out.append({"job": job, "sets": found, "last": max(s["last"] for s in found)})
    return sorted(out, key=lambda j: -j["last"])


def _versus(this, other):
    """Attack in this set against the other, over the buff states both were seen in."""
    weight = delta = ratio = 0
    for buffs, (n, attack) in this["_attack"].items():
        there = other["_attack"].get(buffs)
        if there and there[1]:
            w = min(n, there[0])
            weight += w
            delta += w * (attack - there[1])
            ratio += w * (attack / there[1] - 1)
    if not weight:
        return None
    shared = sum(1 for buffs in this["_attack"] if buffs in other["_attack"])
    return {"attack": round(delta / weight), "percent": ratio / weight * 100, "states": shared}


def _changed(this, other):
    """The slots where this set differs from the other: [{slot, name, instead_of}]."""
    there = {p["slot"]: p["name"] for p in other["pieces"]}
    mine = {p["slot"]: p["name"] for p in this["pieces"]}
    return [{"slot": slot, "name": mine.get(slot), "instead_of": there.get(slot)}
            for slot in SLOT_NAMES.values() if mine.get(slot) != there.get(slot)]
