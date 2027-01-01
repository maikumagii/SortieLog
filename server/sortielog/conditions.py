"""What was up during a run, who did the damage, and the buff states a player has been logged in.

Three small summaries built from stored rows, with no modelling:

  conditions(rows, profile)  the buffs on you and the debuffs on the monster, each with the share
                             of your hits it was up for
  group_damage(rows)         weapon skill damage per party member (the only damage logged for
                             everyone; other people's melee and magic aren't logged)
  loadouts(rows)             the Attack/Accuracy buff combinations a player has actually fought
                             under, with the Attack and Accuracy the addon logged in each, so the
                             fight planner can start from real numbers instead of typed ones
"""

import re
from collections import Counter, defaultdict
from functools import lru_cache
from statistics import median

from .advice import DEF_DOWN, MAGIC_WS, _matches, defense_now
from .estimate import WEAPON_CLASS
from .model import DEF_PATTERNS, DOT_SECONDS, EVA_PATTERNS
from .party import measure
from .potency import CROOKED_CARDS, ROLLS, UNNAMED, accuracy_gain, aria_range, fury_tier, roll_tier, song_tier
from .schema import split_list

# Buff names as the game client reports them (songs are "Minuet"/"March", Geomancy and other
# generic boosts are "Attack Boost"/"Accuracy Boost"). First match wins.
BUFF_KINDS = [
    ("multi", [r"^Honor March"]),   # Attack, Accuracy and Haste at once
    ("attack", [r"^Attack (Boost|Down)", r"Minuet", r"^Chaos Roll", r"^Berserk", r"^Warcry", r"^Last Resort",
                r"^Food$", r"Fury", r"^Aria of Passion", r"^STR (Boost|Down)", r"^Boost$", r"^Mighty Strikes", r"^Blood Rage", r"^Brazen Rush",
                r"^Impetus", r"^Footwork", r"^Endark", r"^Hasso", r"^Innin", r"^Souleater", r"^Defense Down",
                r"^Double-Up Chance$"]),
    ("accuracy", [r"^Accuracy (Boost|Down)", r"Madrigal", r"^Hunter's Roll", r"^Aggressor", r"^Focus",
                  r"^DEX (Boost|Down)", r"^Blindness", r"^Sharpshot"]),
    ("speed", [r"^Haste", r"March", r"Samba$", r"^Samurai Roll", r"^Fighter's Roll", r"^Multi Strikes",
               r"^Slow", r"^Embrava", r"^Flurry", r"^Store TP", r"^Rogue's Roll", r"^Mighty Guard"]),
]
# Songs, named as cast (the addon names them from the spell that landed on you): what they add
# and bg-wiki's potency with no Song+ gear and at Song+8 (+9 for Madrigal). Merits (+5) and job
# points (+20, Minuet only) come on top; Marcato and Soul Voice multiply.
# Honor March gives all three (its numbers are with Marsyas, and its table stops at Song+4).
SONGS = {
    "Valor Minuet": [("Attack", 32, 57)], "Valor Minuet II": [("Attack", 64, 115)], "Valor Minuet III": [("Attack", 96, 172)],
    "Valor Minuet IV": [("Attack", 112, 201)], "Valor Minuet V": [("Attack", 124, 223)],
    "Sword Madrigal": [("Accuracy", 45, 85)], "Blade Madrigal": [("Accuracy", 60, 114)],
    "Advancing March": [("Haste %", 10.55, 18.95)], "Victory March": [("Haste %", 15.92, 28.61)],
    "Honor March": [("Attack", 168, 232), ("Accuracy", 42, 58), ("Haste %", 12.30, 16.99)],
}
SONG_STAT = {"Attack": "attack", "Accuracy": "accuracy"}
# Debuffs that lower DEF, in the four groups that stack with each other. Light Shot upgrades a Dia.
DEF_GROUPS = [("dia", (r"^Dia", r"^Light Shot")), ("frailty", (r"Frailty",)), ("step", (r"^Box Step",))]
# Evasion: Distract and Quick Step stack with each other and with the strongest of Torpor and the rest.
EVA_GROUPS = [("distract", (r"^Distract",)), ("qstep", (r"^Quick Step",)), ("torpor", (r"Torpor",))]
MIN_HITS = 5          # a loadout needs this many logged weapon skills, or
MIN_SWINGS = 30       # this many swings, to be offered
MAX_LOADOUTS = 8


@lru_cache(maxsize=4096)
def buff_kind(name):
    for kind, patterns in BUFF_KINDS:
        if any(re.search(p, name) for p in patterns):
            return kind
    return "other"


@lru_cache(maxsize=20000)
def _key_buffs(buffs):
    """The buffs that change Attack or Accuracy: what tells one loadout from another."""
    return tuple(sorted({b for b in split_list(buffs) if buff_kind(b) in ("attack", "accuracy", "multi")}))


def _quantile(values, q):
    ordered = sorted(values)
    pos = q * (len(ordered) - 1)
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def _debuff_group(name):
    """('def', group) for a DEF-lowering debuff, ('eva', None) for an Evasion one, else ('other', None)."""
    if any(re.search(p, name, re.I) for p in DEF_PATTERNS):
        for group, patterns in DEF_GROUPS:
            if any(re.search(p, name) for p in patterns):
                return "def", group
        return "def", "defdown"
    if any(re.search(p, name, re.I) for p in EVA_PATTERNS):
        for group, patterns in EVA_GROUPS:
            if any(re.search(p, name) for p in patterns):
                return "eva", group
        return "eva", "evaother"
    return "other", None


def _merge_light_shot(tags):
    """A hit's debuffs with Light Shot folded into the Dia it upgrades: {"Dia III+": ("Dia III", "Light Shot")}.
    With two Dias logged, that's the strongest (the one in effect), then the first by name, so the
    answer doesn't depend on set order."""
    shot = min((t for t in tags if t.startswith("Light Shot")), default=None)
    dia = min((t for t in tags if t.split("+")[0] in ("Dia", "Dia II", "Dia III", "Diaga")),
              key=lambda t: (DEF_DOWN.get(t.split("+")[0], 0.0), t), default=None)
    if not (shot and dia):
        return {t: (t,) for t in tags}
    out = {t: (t,) for t in tags if t not in (shot, dia)}
    out[dia.split("+")[0] + "+"] = (dia, shot)
    return out


def torpor_range(name):
    """What a Torpor can be worth, from how it was cast: (strongest, weakest) Evasion change.
    bg-wiki: -50 at capped Geomancy skill, plus the caster's best Geomancy+ piece (Dunna Bell +25,
    Bagua Charm +1/+2 +30/+35, Idris +50), which we can't see, so the range runs from none to
    Idris. Bolster doubles it; otherwise Blaze of Glory (+50%) and Ecliptic Attrition (+25%) add up
    on a Geo- spell. An Entrusted Indi- spell gets neither Bolster nor the caster's gear."""
    mods = set(name.split("+")[1:])
    if "Entrust" in mods:
        return -50.0, -50.0
    scale = 2.0 if "Bolster" in mods else 1 + 0.5 * ("BoG" in mods) + 0.25 * ("EA" in mods)
    return -100.0 * scale, -50.0 * scale


ROLL_NAME = re.compile(r"^(.+ Roll) (\d{1,2})(\+CC)?$")
STEP_LEVEL = re.compile(r"^(.+ Step) lv(\d+)$")
DIA_TIERS = ("Dia", "Dia II", "Dia III", "Diaga")


def _debuff_family(label):
    """(family, part) for a debuff that comes in levels: a step at each level ("Box Step", "lv3"),
    and a Dia with or without Light Shot on it ("Dia III", "upgraded"). None for the rest."""
    found = STEP_LEVEL.match(label)
    if found:
        return found.group(1), int(found.group(2))
    if label.rstrip("+") in DIA_TIERS:
        return label.rstrip("+"), label.endswith("+")
    return None


def _merge_debuffs(debuffs, hit_labels):
    """Like the rolls: a step's levels are one debuff ("Box Step"), and a Dia with and without
    Light Shot on it is one ("Dia III+" once it was upgraded at all). Its share is of the hits
    with any of it up; "parts" says how often each level (or upgraded and not) was the one up, of
    that time, adding up to 100%; DEF and Evasion are the average over that time. A Light Shot
    with no Dia under it changes nothing, so it isn't listed."""
    families, rest = defaultdict(list), []
    for entry in debuffs:
        found = _debuff_family(entry["name"])
        if found:
            families[found[0]].append((found[1], entry))
        elif not entry["name"].startswith("Light Shot"):
            rest.append(entry)
    total = len(hit_labels) or 1
    for family, parts in families.items():
        names = {entry["name"] for _, entry in parts}
        up = sum(1 for labels in hit_labels if labels & names)
        weight = sum(entry["share"] for _, entry in parts) or 1
        first = max(parts, key=lambda p: p[1]["share"])[1]
        upgraded = next((entry for part, entry in parts if part is True), None)
        merged = dict(first, name=family + ("+" if upgraded else ""), share=up / total)
        merged.pop("upgraded", None)
        if upgraded and upgraded.get("upgraded"):
            merged["upgraded"] = upgraded["upgraded"]
        for field in ("def", "eva"):
            known = [(entry["share"], entry[field]) for _, entry in parts if entry.get(field) is not None]
            merged[field] = round(sum(w * v for w, v in known) / sum(w for w, _ in known), 2) if known else None
        merged["parts"] = [{"name": entry["name"], "share": entry["share"] / weight, "def": entry.get("def"), "eva": entry.get("eva"),
                            "label": (f"Level {part}" if isinstance(part, int) and not isinstance(part, bool)
                                      else "With Light Shot" if part else "Without Light Shot")}
                           for part, entry in sorted(parts, key=lambda p: (p[0] is True, p[0]))]
        if len(parts) == 1 and not upgraded and not STEP_LEVEL.match(first["name"]):
            merged.pop("parts")   # a Dia that was never upgraded has nothing to break down
        rest.append(merged)
    return rest


def _merge_rolls(buffs, with_buffs):
    """One entry per Phantom Roll, however many numbers it came up on ("Samurai Roll 8", "Samurai
    Roll 2+CC"...): its share is of the hits with any of them up, and "rolls" says how often each
    number was the one up, of that time (so they add up to 100%), lowest number first. With
    bg-wiki's table for the roll, "average" is its effect over that time from the numbers alone,
    and per_plus what each point of Phantom Roll+ on the Corsair adds to it; a measured Chaos Roll
    that fits a Roll+ gives the whole of it, as "measured"."""
    groups = defaultdict(list)
    rest = []
    for entry in buffs:
        found = ROLL_NAME.match(entry["name"])
        if found:
            groups[found.group(1)].append((int(found.group(2)), bool(found.group(3)), entry))
        else:
            rest.append(entry)
    for roll, numbers in groups.items():
        names = {entry["name"] for _, _, entry in numbers}
        up = sum(1 for r in with_buffs if names & set(split_list(r["buffs"])))
        counts = {entry["name"]: entry["share"] * len(with_buffs) for _, _, entry in numbers}
        total = sum(counts.values()) or 1
        rolls = [{"number": n, "crooked": crooked, "name": entry["name"], "share": counts[entry["name"]] / total,
                  **({"potency": entry["potency"]} if entry.get("potency") else {})}
                 for n, crooked, entry in sorted(numbers, key=lambda x: (x[0], x[1]))]
        merged = {"name": roll, "kind": buff_kind(roll + " 1"), "share": up / len(with_buffs) if with_buffs else 0,
                  "rolls": rolls}
        table = ROLLS.get(roll)
        if table:
            boost = lambda r: CROOKED_CARDS if r["crooked"] else 1.0
            merged["effect"] = {"stat": table["stat"], "unit": table["unit"], "per_plus": table["plus"],
                                "job": list(table["job"]) if table["job"] else None,
                                "average": sum(r["share"] * table["values"][r["number"] - 1] * boost(r) for r in rolls if 1 <= r["number"] <= 11),
                                "per_plus_average": table["plus"] * sum(r["share"] * boost(r) for r in rolls)}
            for r in rolls:
                if 1 <= r["number"] <= 11:
                    r["value"] = round(table["values"][r["number"] - 1] * boost(r), 2)
            fitted = max((r for r in rolls if ((r.get("potency") or {}).get("roll") or {}).get("likely") is not None),
                         key=lambda r: r["share"], default=None)
            if fitted:   # the Corsair's Roll+ (and whether the job bonus was there), from a measured Chaos Roll
                plus, job = fitted["potency"]["roll"]["likely"], fitted["potency"]["roll"].get("job_bonus")
                extra = table["plus"] * plus + ((table["job"][1] if table["job"] and job else 0))
                merged["effect"]["measured"] = {"plus": plus, "job_bonus": bool(job), "average": sum(
                    r["share"] * (table["values"][r["number"] - 1] + extra) * boost(r) for r in rolls if 1 <= r["number"] <= 11)}
        rest.append(merged)
    return rest


def conditions(rows, profile=None, measured=None):
    """rows: a player's own hits on one monster. Shares are of those hits. measured: what the whole
    run's Attack said about its buffs (party.measure), or None to go by these rows alone."""
    hits = [r for r in rows if r.get("kind") in ("ws", "melee", "melee_miss")]
    with_buffs = [r for r in hits if r.get("buffs") is not None]
    buffs = Counter(b for r in with_buffs for b in set(split_list(r["buffs"])))
    merged = {}
    tags = Counter()
    hit_labels = []
    for r in hits:
        labels = _merge_light_shot(set(split_list(r.get("mob_status"))))
        hit_labels.append(set(labels))
        for label, parts in labels.items():
            tags[label] += 1
            merged[label] = parts
    order = {"multi": 0, "attack": 1, "accuracy": 2, "speed": 3, "other": 4}
    measured = measured or measure(rows)
    fitted = measured["fitted"]
    out_buffs = []
    for name, n in buffs.items():
        entry = {"name": name, "kind": buff_kind(name), "share": n / len(with_buffs)}
        if name.split("+")[0] in SONGS:   # named as cast, with +Marcato or +SV when one boosted it
            parts = []
            for stat, base, top in SONGS[name.split("+")[0]]:
                value = (fitted[name][1] if stat == "Attack" and name in fitted
                         else accuracy_gain(rows, name) if stat == "Accuracy" else None)
                parts.append({"stat": stat, "base": base, "top": top, "measured": None if value is None else round(value),
                              "tier": song_tier(name, stat, value)})
            entry["song"] = parts
        elif name in fitted and fitted[name][0] == "pct":
            # Chaos Roll or Fury: percent Attack, and the gear that fits it.
            value = fitted[name][1]
            entry["potency"] = {"stat": "Attack", "value": round(value, 1), "unit": "%",
                                "roll": roll_tier(name, value), "fury": fury_tier(name, value)}
        elif name in UNNAMED:
            # A Fury whose cast wasn't seen: what the run measured, which may be more than one.
            found = [f for f in measured["furies"] if f["name"] is None]
            if found:
                main = max(found, key=lambda f: f["readings"])
                entry["potency"] = {"stat": "Attack", "value": main["value"], "unit": "%", "roll": None, "fury": main["fury"],
                                    "others": [f["value"] for f in found if f is not main]}
        out_buffs.append(entry)
    out_buffs = _merge_rolls(out_buffs, with_buffs)
    out_buffs.sort(key=lambda b: (order[b["kind"]], -b["share"], b["name"]))
    aria = _aria(out_buffs)
    out_tags = []
    for name, n in tags.items():
        parts = merged[name]
        kind, group = _debuff_group(parts[0])
        entry = {"name": name, "share": n / len(hits), "kind": kind, "group": group, "def": None, "eva": None}
        if len(parts) > 1:
            entry["upgraded"] = parts   # Dia with Light Shot on top
        if profile:
            if kind == "def" and not (len(parts) == 1 and name.startswith("Light Shot")):
                found, _ = defense_now({"def": 100.0, "def_effects": profile.get("def_effects") or {}}, parts)
                if found != 100.0:
                    entry["def"] = round(found - 100.0, 2)
            entry["eva"] = _matches(name, profile.get("eva_effects") or {})
        if group == "torpor":
            entry["eva_possible"] = list(torpor_range(name))
            # No fixed strength: show the range that's been measured (none yet without a profile).
            seen = ((profile or {}).get("def_variable") or {}).get(name)
            if seen:
                entry["def_range"] = [seen["strongest"], seen["weakest"]]
            seen = ((profile or {}).get("eva_variable") or {}).get(name)
            if seen:
                entry["eva_range"] = [seen["strongest"], seen["weakest"]]
        out_tags.append(entry)
    groups = {"dia": 0, "frailty": 1, "step": 2, "defdown": 3, "distract": 0, "qstep": 1, "torpor": 2, "evaother": 3, None: 4}
    out_tags = _merge_debuffs(out_tags, hit_labels)
    out_tags.sort(key=lambda d: ({"def": 0, "eva": 1, "other": 2}[d["kind"]], groups[d["group"]], -d["share"], d["name"]))
    return {"buffs": out_buffs, "debuffs": out_tags, "hits": len(hits), "buffs_known": len(with_buffs), "aria": aria}


def _aria(buffs):
    """[low, high, why] for an Aria of Passion on you, worked out from the other songs' fitted
    Song+ (and noted on its chip), or None when there was none."""
    found = [b for b in buffs if b["name"].startswith("Aria of Passion")]
    if not found:
        return None
    def likely(prefix):
        tiers = [p["tier"]["likely"] for b in buffs if b["name"].startswith(prefix) for p in b.get("song") or []
                 if p["stat"] == "Attack" and p.get("tier") and p["tier"].get("likely") is not None]
        return max(tiers) if tiers else None
    low, high, why = aria_range(likely("Honor March"), likely("Valor Minuet"))
    for b in found:
        b["aria"] = {"low": low, "high": high, "why": why}
    return [low, high, why]


def _detail(row):
    """'swings=20;hits=16;best=119' on a party_melee row, as a dict of ints."""
    out = {}
    for part in split_list(row.get("detail")):
        key, _, value = part.partition("=")
        try:
            out[key] = int(value)
        except ValueError:
            out[key] = value
    return out


ROUND_GAP = 0.08     # swings logged this close together came from one attack round (one packet)


def _attack_rounds(swings):
    """(rounds, rounds with a multi-attack) from a player's own swings as (time, hand).
    Every swing of one attack round is logged in the same instant. A round normally has one
    swing per hand, so a second swing from the same hand is Double, Triple or Quadruple Attack
    (or the weapon's own "occasionally attacks twice")."""
    rounds = multi = 0
    current, last = [], None
    for t, hand in sorted(swings) + [(None, None)]:
        if t is None or (last is not None and t - last > ROUND_GAP):
            if current:
                rounds += 1
                multi += any(current.count(h) > 1 for h in (0, 1))
            current = []
        if t is not None:
            current.append(hand)
            last = t
    return rounds, multi


FIGHT_GAP = 20.0     # seconds without a hit on a monster before its next hit starts a new fight
MIN_FIGHT = 10.0     # the shortest time damage is ever divided by


def fight_seconds(rows):
    """Time spent actually fighting: each monster's fights (hits with no gap longer than
    FIGHT_GAP), with fights that overlap counted once. Four monsters pulled together for a
    minute are one minute, and the walk between pulls isn't counted at all. Party totals cover a
    stretch of time ("seconds=28"), so a fight's edges are only known to within that."""
    by_monster = defaultdict(list)
    for r in rows:
        if r.get("t") is None:
            continue
        try:
            seconds = float(_detail(r).get("seconds", 0)) if r.get("kind") in ("party_melee", "party_damage") else 0.0
        except (TypeError, ValueError):
            seconds = 0.0
        by_monster[(r.get("target"), r.get("target_id"))].append((r["t"] - seconds, r["t"]))
    fights = []
    for spans in by_monster.values():
        spans.sort()
        start, end = spans[0]
        for a, b in spans[1:]:
            if a - end > FIGHT_GAP:
                fights.append((start, end))
                start, end = a, b
            else:
                end = max(end, b)
        fights.append((start, end))
    total, reached = 0.0, None
    for a, b in sorted(fights):
        if reached is None or a > reached:
            total += b - a
            reached = b
        elif b > reached:
            total += b - reached
            reached = b
    return max(total, MIN_FIGHT)


def group_damage(rows, label=lambda row: row.get("target")):
    """Damage per player, over the run and per monster. rows: everything one uploader logged in
    a session, so each hit appears once. Weapon skills are logged for everyone; melee is logged
    hit by hit for the uploader and as 30-second totals ('party_melee') for the rest of the
    party, from addon 0.6.3 on. `melee_logged` says whether the others' melee is in here."""
    def summarise(group):
        times = [r["t"] for r in group]
        span = max(max(times) - min(times), 60.0)
        fighting = fight_seconds(group)
        new_player = lambda: {"ws": [], "ws_used": 0, "melee": 0, "other": 0, "sources": Counter(), "swings": 0, "hits": 0,
                              "me": False, "skills": defaultdict(lambda: {"uses": 0, "hits": [], "tp": []}),
                              "source_detail": defaultdict(lambda: {"times": 0, "best": 0}), "best_hit": 0, "crits": 0,
                              "named": defaultdict(lambda: {"damage": 0, "times": 0, "best": 0}), "rounds": 0, "round_swings": 0, "own": [],
                              "hands": defaultdict(lambda: {"damage": 0, "swings": 0, "hits": 0})}
        players = defaultdict(new_player)
        for r in group:
            p = players[r.get("actor") or "?"]
            p["me"] = p["me"] or bool(r.get("is_me"))
            kind, damage = r["kind"], r.get("damage") or 0
            if kind in ("ws", "ws_miss"):
                p["ws_used"] += 1
                skill = p["skills"][r.get("ws") or "Unknown"]
                skill["uses"] += 1
                if kind == "ws" and damage:
                    p["ws"].append(damage)
                    skill["hits"].append(damage)
                if r.get("tp") is not None:
                    skill["tp"].append(r["tp"])
            elif kind == "party_damage":
                detail = _detail(r)
                source = detail.get("source") or "other"
                p["other"] += damage
                p["sources"][source] += damage
                count = detail.get("hits", 0) if isinstance(detail.get("hits", 0), int) else 0
                best = detail.get("best", 0) if isinstance(detail.get("best", 0), int) else 0
                # By source, and (from addon 0.6.6) by what it was: the spell, the skillchain, the added effect.
                for seen in (p["source_detail"][source], p["named"][(source, str(detail.get("name") or ""))]):
                    seen["times"] += count
                    seen["best"] = max(seen["best"], best)
                p["named"][(source, str(detail.get("name") or ""))]["damage"] += damage
            elif kind == "party_melee":
                detail = _detail(r)
                p["melee"] += damage
                p["swings"] += detail.get("swings", 0)
                p["hits"] += detail.get("hits", 0)
                p["best_hit"] = max(p["best_hit"], detail.get("best", 0) if isinstance(detail.get("best", 0), int) else 0)
                p["crits"] += r.get("crit") or 0
                if isinstance(detail.get("rounds"), int) and detail["rounds"] > 0:   # addon 0.6.6 on
                    p["rounds"] += detail["rounds"]
                    p["round_swings"] += detail.get("swings", 0)
            else:
                p["melee"] += damage
                p["swings"] += 1
                p["hits"] += kind == "melee"
                p["best_hit"] = max(p["best_hit"], damage)
                p["crits"] += 1 if r.get("crit") else 0
                p["own"].append((r["t"], r.get("hand") or 0))
                # Hand-to-Hand is one weapon: both fists hit with the same Accuracy and damage.
                hand = p["hands"]["off" if r.get("hand") == 1 and r.get("weapon") != "Hand-to-Hand" else "main"]
                hand["damage"] += damage
                hand["swings"] += 1
                hand["hits"] += kind == "melee"
        total = sum(sum(p["ws"]) + p["melee"] + p["other"] for p in players.values())
        out = []
        for actor, p in players.items():
            ws = sum(p["ws"])
            damage = ws + p["melee"] + p["other"]
            skills = [{"name": name, "uses": k["uses"], "damage": sum(k["hits"]), "missed": k["uses"] - len(k["hits"]),
                       "average": sum(k["hits"]) / len(k["hits"]) if k["hits"] else 0, "best": max(k["hits"], default=0),
                       "capped": sum(1 for d in k["hits"] if d >= 99999),
                       "tp": sum(k["tp"]) / len(k["tp"]) if k["tp"] else None} for name, k in p["skills"].items()]
            rounds, multi = _attack_rounds(p["own"]) if p["own"] else (p["rounds"], None)
            spent = [tp for k in p["skills"].values() for tp in k["tp"]]
            average_tp = sum(spent) / len(spent) if spent else None
            out.append({"player": actor, "me": p["me"], "damage": damage, "ws_damage": ws, "melee_damage": p["melee"],
                        "rounds": rounds, "multi_rounds": multi, "average_tp": average_tp,
                        # Swings in the rounds that were counted (party totals only count rounds from addon 0.6.6).
                        "round_swings": len(p["own"]) if p["own"] else p["round_swings"],
                        # TP spent on weapon skills over the time fighting: what they were gaining.
                        "tp_per_second": average_tp * p["ws_used"] / fighting if average_tp else None,
                        "named": sorted(({"source": source, "name": name, **seen} for (source, name), seen in p["named"].items()),
                                        key=lambda n: -n["damage"]),
                        "other_damage": p["other"], "sources": dict(p["sources"]),
                        "source_detail": {name: dict(seen, damage=p["sources"][name]) for name, seen in p["source_detail"].items()},
                        "weapon_skills": p["ws_used"], "missed": p["ws_used"] - len(p["ws"]),
                        "average": ws / len(p["ws"]) if p["ws"] else 0, "best": max(p["ws"], default=0),
                        "skills": sorted(skills, key=lambda k: -k["damage"]),
                        "swings": p["swings"], "hits": p["hits"], "best_hit": p["best_hit"], "crits": p["crits"],
                        "hands": {name: dict(hand) for name, hand in p["hands"].items()} if len(p["hands"]) > 1 else {},
                        "share": damage / total if total else 0, "per_minute": damage / (span / 60)})
        out.sort(key=lambda p: -p["damage"])
        return {"players": out, "total": total, "minutes": span / 60, "fight_seconds": fighting}

    party = any(r.get("kind") in ("party_melee", "party_damage") for r in rows)
    kinds = {"ws", "ws_miss"} | ({"party_melee", "party_damage", "melee", "melee_miss"} if party else set())
    hits = [r for r in rows if r.get("kind") in kinds and r.get("target") and r.get("t")
            and (r.get("is_me") or r["kind"] not in ("melee", "melee_miss"))]
    if not hits:
        return None
    by_target = defaultdict(list)
    for r in hits:
        by_target[label(r)].append(r)
    out = summarise(hits)
    out["targets"] = {name: summarise(group) for name, group in by_target.items()}
    out["melee_logged"] = party
    out["all_logged"] = any(r.get("kind") in ("party_melee", "party_damage") and (r.get("v") or 0) >= 5 for r in rows)
    out["my_melee"] = sum(r["damage"] for r in rows if r.get("is_me") and r.get("kind") == "melee" and r.get("damage"))
    return out


OUTCOMES = ("evaded", "parried", "blocked", "shadows", "anticipated", "countered", "intimidated")


def group_support(rows):
    """Healing done and damage taken per character, from the addon's 'party_heal' and
    'party_taken' totals (0.8.0 on). Healing is what was actually restored; damage taken keeps
    what each attack was (so it can be sorted into physical, magic and breath) and what became
    of the attacks that did nothing. Returns None when the run has neither."""
    number = lambda detail, key: detail.get(key, 0) if isinstance(detail.get(key, 0), int) else 0
    taken = defaultdict(lambda: {"damage": 0, "swings": 0, "hits": 0, "crits": 0, "best": 0, "me": False, "outcomes": Counter(),
                                 "monsters": Counter(), "attacks": defaultdict(lambda: {"damage": 0, "swings": 0, "hits": 0, "best": 0})})
    healing = defaultdict(lambda: {"healed": 0, "casts": 0, "best": 0, "me": False, "to": Counter(),
                                   "spells": defaultdict(lambda: {"healed": 0, "casts": 0, "best": 0})})
    for r in rows:
        kind = r.get("kind")
        if kind not in ("party_taken", "party_heal"):
            continue
        detail, actor, amount = _detail(r), r.get("actor") or "?", r.get("damage") or 0
        source, name = str(detail.get("source") or "ability"), str(detail.get("name") or "")
        if kind == "party_taken":
            p = taken[actor]
            attack = p["attacks"][(source, name)]
            for entry in (p, attack):
                entry["damage"] += amount
                entry["swings"] += number(detail, "swings")
                entry["hits"] += number(detail, "hits")
                entry["best"] = max(entry["best"], number(detail, "best"))
            p["crits"] += r.get("crit") or 0
            p["monsters"][r.get("target") or "?"] += amount
            for outcome in OUTCOMES:
                p["outcomes"][outcome] += number(detail, outcome)
        else:
            p = healing[actor]
            spell = p["spells"][(source, name)]
            for entry in (p, spell):
                entry["healed"] += amount
                entry["casts"] += number(detail, "hits")
                entry["best"] = max(entry["best"], number(detail, "best"))
            p["to"][str(detail.get("to") or "?")] += amount
        p["me"] = p["me"] or bool(r.get("is_me"))
    if not taken and not healing:
        return None
    took = [{"player": actor, "me": p["me"], "damage": p["damage"], "swings": p["swings"], "hits": p["hits"], "crits": p["crits"],
             "best": p["best"], "outcomes": {k: v for k, v in p["outcomes"].items() if v},
             "monsters": [{"name": name, "damage": damage} for name, damage in p["monsters"].most_common(8)],
             "attacks": sorted(({"source": source, "name": name, **attack} for (source, name), attack in p["attacks"].items()),
                               key=lambda a: -a["damage"])}
            for actor, p in taken.items()]
    healed = [{"player": actor, "me": p["me"], "healed": p["healed"], "casts": p["casts"], "best": p["best"],
               "to": [{"name": name, "healed": amount} for name, amount in p["to"].most_common(8)],
               "spells": sorted(({"source": source, "name": name, **spell} for (source, name), spell in p["spells"].items()),
                                key=lambda k: -k["healed"])}
              for actor, p in healing.items()]
    return {"taken": {"players": sorted(took, key=lambda p: -p["damage"]), "total": sum(p["damage"] for p in took)},
            "healing": {"players": sorted(healed, key=lambda p: -p["healed"]), "total": sum(p["healed"] for p in healed)}}


def stretch(r):
    """How far back a party total reaches: it covers 'seconds' before its time."""
    try:
        return float(_detail(r).get("seconds", 0)) if r.get("kind") in ("party_melee", "party_damage", "party_taken", "party_heal") else 0.0
    except (TypeError, ValueError):
        return 0.0


def healed_during(heal, start, end):
    """Whether a healing total overlaps a fight from start to end."""
    return heal["t"] >= start and heal["t"] - stretch(heal) <= end


def fight_support(rows, label=lambda row: row.get("target")):
    """Healing and damage taken for each monster's fight, as group_support has them for the run.
    Damage taken names its monster. Healing doesn't, so it goes to every fight it happened during:
    from the first row about the monster to the last (a party total covers a stretch of time, so it
    counts when that stretch overlaps the fight). Returns {label: {"start", "end", "taken", "healing"}}."""
    spans, mob_spans, taken = {}, {}, defaultdict(list)
    for r in rows:
        if not r.get("target") or r.get("t") is None or r.get("kind") not in FIGHT_KINDS:
            continue
        key = label(r)
        for span in (spans.setdefault(key, [r["t"] - stretch(r), r["t"]]),
                     mob_spans.setdefault((key, r.get("target_id") or r["target"]), [r["t"] - stretch(r), r["t"]])):
            span[0], span[1] = min(span[0], r["t"] - stretch(r)), max(span[1], r["t"])
        if r["kind"] == "party_taken":
            taken[key].append(r)
    heals = [r for r in rows if r.get("kind") == "party_heal" and r.get("t") is not None]
    empty = {"taken": {"players": [], "total": 0}, "healing": {"players": [], "total": 0}}
    debuffs = debuff_uptime(rows, mob_spans, label)
    out = {}
    for key, (start, end) in spans.items():
        during = [r for r in heals if healed_during(r, start, end)]
        out[key] = dict(group_support(taken[key] + during) or empty, start=start, end=end, debuffs=debuffs.get(key, []))
    return out


FIGHT_KINDS = ("ws", "ws_miss", "melee", "melee_miss", "party_melee", "party_damage", "party_taken")
# Rows that carry the monster's debuffs as the addon saw them at that moment.
SNAPSHOT_KINDS = ("melee", "melee_miss", "ws", "ws_miss", "ws_other", "party_action", "state")


def debuff_name(label):
    """A debuff as the uptime counts it: 'Distract III+Saboteur', 'Box Step lv3 <- Box Step' and
    'Dia II' are Distract, Box Step and Dia, so a stronger cast replacing a weaker one stays up."""
    label = label.split(" <- ")[0].split("+")[0].strip()
    label = re.sub(r" lv\d+$", "", label)
    return re.sub(r" (?:I|II|III|IV|V)$", "", label).strip()


def debuff_uptime(rows, mob_spans, label=lambda row: row.get("target")):
    """How long each debuff was up during each monster's fight. A debuff is up from when it lands
    to when it wears off, and counts as gone at a hit that no longer shows it (a wear-off the addon
    didn't see); one a hit shows that wasn't seen landing counts from there. A Dia cast counts for
    its full length. mob_spans: {(label, monster id): (start, end)}, each monster's own fight.
    Returns {label: [{"name", "uptime", "seconds", "by"}]}, most up first."""
    by_mob = defaultdict(list)
    for r in rows:
        if r.get("t") is not None and r.get("target") and (r.get("kind") in ("status_on", "status_off") or r.get("kind") in SNAPSHOT_KINDS):
            by_mob[(label(r), r.get("target_id") or r.get("target"))].append(r)
    up, appliers, fought = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(Counter)), defaultdict(dict)
    for (key, mob), events in by_mob.items():
        if (key, mob) not in mob_spans:
            continue
        start, end = mob_spans[(key, mob)]
        fought[key][mob] = (start, end)
        events.sort(key=lambda r: r["t"])
        opened, intervals = {}, up[key]
        for r in events:
            kind, t = r["kind"], r["t"]
            if kind == "status_on" and r.get("detail"):
                name = debuff_name(r["detail"])
                opened.setdefault(name, t)
                if r.get("actor"):
                    appliers[key][name][r["actor"]] += 1
            elif kind == "status_off" and r.get("detail"):
                name = debuff_name(r["detail"])
                if name in opened:
                    intervals[name].append((opened.pop(name), t))
            elif r.get("mob_status") is not None:
                shown = {debuff_name(tag) for tag in split_list(r["mob_status"])}
                for name in [n for n in opened if n not in shown]:
                    intervals[name].append((opened.pop(name), t))
                for name in shown - set(opened):
                    opened[name] = t
            if kind == "party_action" and r.get("detail") in DOT_SECONDS:
                intervals["Dia"].append((t, t + DOT_SECONDS[r["detail"]]))
                if r.get("actor"):
                    appliers[key]["Dia"][r["actor"]] += 1
        for name, since in opened.items():
            intervals[name].append((since, end))
    out = {}
    for key, intervals in up.items():
        total = sum(max(b - a, 0) for a, b in fought[key].values()) or 1
        found = []
        for name, pieces in intervals.items():
            seconds = 0.0
            for mob_start, mob_end in fought[key].values():
                clipped = sorted((max(a, mob_start), min(b, mob_end)) for a, b in pieces if min(b, mob_end) > max(a, mob_start))
                reach = None
                for a, b in clipped:   # the union, so overlapping casts count once
                    if reach is None or a > reach[1]:
                        if reach:
                            seconds += reach[1] - reach[0]
                        reach = [a, b]
                    else:
                        reach[1] = max(reach[1], b)
                if reach:
                    seconds += reach[1] - reach[0]
            if seconds > 0:
                kind, group = _debuff_group(name)   # for its icon and colour, as on a card's debuffs
                found.append({"name": name, "uptime": min(seconds / total, 1.0), "seconds": round(seconds, 1), "kind": kind, "group": group,
                              "by": [actor for actor, _ in appliers[key][name].most_common(3)]})
        shot = next((d for d in found if d["name"] == "Light Shot"), None)
        dia = next((d for d in found if d["name"] == "Dia"), None)
        if shot:   # it only adds to a Dia: shown as part of it, not on its own
            found.remove(shot)
            if dia:
                dia["upgraded"] = min(shot["uptime"], dia["uptime"])
        out[key] = sorted(found, key=lambda d: (-d["uptime"], d["name"]))
    return out




def loadouts(rows, player=None):
    """rows: a player's own weapon skills and swings across their runs (Accuracy already filled in)."""
    groups = defaultdict(list)
    for r in rows:
        if not r.get("is_me") or r.get("kind") not in ("ws", "melee", "melee_miss") or r.get("buffs") is None:
            continue
        if player and r.get("actor") != player:
            continue
        if r.get("attack") is None and r.get("accuracy") is None:
            continue
        groups[(r.get("job") or "?", WEAPON_CLASS.get(r.get("weapon") or "", "1h"), _key_buffs(r["buffs"]))].append(r)
    out = []
    for (job, weapon_class, buffs), group in groups.items():
        ws = [r["attack"] for r in group if r["kind"] == "ws" and r.get("attack") and r.get("ws") not in MAGIC_WS]
        melee = [r["attack"] for r in group if r["kind"] != "ws" and r.get("attack")]
        acc = [r["accuracy"] for r in group if r["kind"] != "ws" and r.get("accuracy") is not None]
        sub = [r["acc_sub"] for r in group if r["kind"] != "ws" and r.get("acc_sub") is not None]
        if len(ws) < MIN_HITS and len(melee) + len(acc) < MIN_SWINGS:
            continue
        entry = {"job": job, "weapon_class": weapon_class, "weapon": Counter(r.get("weapon") or "?" for r in group).most_common(1)[0][0],
                 "buffs": [{"name": b, "kind": buff_kind(b)} for b in buffs], "hits": len(group),
                 "weapon_skills": len(ws), "last": max(r["t"] for r in group if r.get("t")),
                 "ws_attack": None, "melee_attack": None, "accuracy": None, "acc_sub": None}
        if len(ws) >= MIN_HITS:
            entry.update(ws_attack=median(ws), ws_attack_low=_quantile(ws, 0.1), ws_attack_high=_quantile(ws, 0.9))
        if len(melee) >= MIN_HITS:
            entry["melee_attack"] = median(melee)
        if len(acc) >= MIN_HITS:
            entry["accuracy"] = median(acc)
        if len(sub) >= MIN_HITS and weapon_class != "h2h":
            entry["acc_sub"] = median(sub)
        out.append(entry)
    out.sort(key=lambda e: (-e["last"] // 86400, -e["hits"]))
    return out[:MAX_LOADOUTS]
