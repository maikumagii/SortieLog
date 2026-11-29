"""Food stats, read once from the game's own description of the item.

The addon sends the description with each 'food' row ("HP+20 STR+2 VIT+3 / Acc.+10% (Max. 80) /
Atk.+10% (Max. 50) / Pet: ..."). It's parsed here the first time a food is seen and kept in the
store, so nothing is looked up again.
"""

import re

# Longer names first, so "Rng. Acc." isn't read as "Acc.".
NAMES = [
    ("ranged_accuracy", r"Rng\. Acc\.|Ranged Accuracy"), ("ranged_attack", r"Rng\. Atk\.|Ranged Attack"),
    ("magic_accuracy", r"M\. Acc\.|Magic Accuracy|Mag\. Acc\."), ("magic_attack", r"\"?M\. Atk\. Bonus\"?|\"?Magic Atk\. Bonus\"?"),
    ("accuracy", r"Acc\.|Accuracy"), ("attack", r"Atk\.|Attack"), ("defense", r"DEF"), ("hp", r"HP"), ("mp", r"MP"),
    ("str", r"STR"), ("dex", r"DEX"), ("vit", r"VIT"), ("agi", r"AGI"), ("int", r"INT"), ("mnd", r"MND"), ("chr", r"CHR"),
]
STAT = re.compile(r"(?<!\w)(%s)\s*([+-]\d+)(%%)?(?:\s*\(Max\.\s*(\d+)\))?" % "|".join(p for _, p in NAMES))


def parse_food(text):
    """{'attack': {'pct': 10, 'max': 50}, 'accuracy': {...}, 'str': {'flat': 2}, ...} for the player
    (anything after "Pet:" belongs to the pet and is left out)."""
    own = re.split(r"\bPet:", text or "")[0]
    stats = {}
    for match in STAT.finditer(own):
        label, amount, percent, cap = match.groups()
        key = next(key for key, pattern in NAMES if re.fullmatch(pattern, label))
        if key in stats:
            continue
        stats[key] = {"pct": int(amount), "max": int(cap) if cap else None} if percent else {"flat": int(amount)}
    return stats


def bonus(stat, value_with_food):
    """What a food stat adds, given the player's value with the food up. A percentage applies to
    the value without food, up to its maximum."""
    if not stat:
        return None
    if "flat" in stat:
        return stat["flat"]
    if value_with_food is None:
        return stat.get("max")
    share = stat["pct"] / 100
    gained = value_with_food * share / (1 + share)
    return min(gained, stat["max"]) if stat.get("max") else gained


def describe(stat):
    if not stat:
        return None
    if "flat" in stat:
        return f"{stat['flat']:+d}"
    return f"+{stat['pct']}%" + (f" (max {stat['max']})" if stat.get("max") else "")


def split_food(detail):
    """A food row's detail, "Grape Daifuku|<description>", as (name, description)."""
    name, _, text = (detail or "").partition("|")
    return name.strip(), text.strip()


def foods_eaten(rows, known):
    """The foods a player was under during a run, from the run's own rows.

    rows: one uploader's rows, oldest first. known: {name: {"stats"}} from the store. A hit counts
    for the latest 'food' row before it while the Food status is on it; hits with the status but
    no food row (eaten before the addon was loaded) are counted as unidentified.
    Returns [{name, hits, share, stats, attack, accuracy (what it adds for this player)}]."""
    current, groups, total = None, {}, 0
    for row in rows:
        if row.get("kind") == "food" and row.get("is_me"):
            current = split_food(row.get("detail"))[0] or None
            continue
        if not row.get("is_me") or row.get("kind") not in ("ws", "melee", "melee_miss") or row.get("buffs") is None:
            continue
        total += 1
        if "Food" not in row["buffs"].split(";"):
            current = None
            continue
        entry = groups.setdefault(current, {"hits": 0, "attack": [], "accuracy": []})
        entry["hits"] += 1
        if row.get("attack") and row["kind"] != "ws":
            entry["attack"].append(row["attack"])
        if row.get("accuracy"):
            entry["accuracy"].append(row["accuracy"])
    middle = lambda values: sorted(values)[len(values) // 2] if values else None
    out = []
    for name, entry in sorted(groups.items(), key=lambda item: -item[1]["hits"]):
        stats = (known.get(name) or {}).get("stats") or {}
        out.append({"name": name, "hits": entry["hits"], "share": entry["hits"] / total, "stats": stats,
                    "attack_text": describe(stats.get("attack")), "accuracy_text": describe(stats.get("accuracy")),
                    "attack": bonus(stats.get("attack"), middle(entry["attack"])),
                    "accuracy": bonus(stats.get("accuracy"), middle(entry["accuracy"]))})
    return out
