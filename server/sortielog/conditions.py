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

from .advice import MAGIC_WS, _matches
from .estimate import WEAPON_CLASS
from .schema import split_list

# Buff names as the game client reports them (songs are "Minuet"/"March", Geomancy and other
# generic boosts are "Attack Boost"/"Accuracy Boost"). First match wins.
BUFF_KINDS = [
    ("attack", [r"^Attack (Boost|Down)", r"^Minuet", r"^Chaos Roll", r"^Berserk", r"^Warcry", r"^Last Resort",
                r"^Food$", r"^STR (Boost|Down)", r"^Boost$", r"^Mighty Strikes", r"^Blood Rage", r"^Brazen Rush",
                r"^Impetus", r"^Footwork", r"^Endark", r"^Hasso", r"^Innin", r"^Souleater", r"^Defense Down",
                r"^Double-Up Chance$"]),
    ("accuracy", [r"^Accuracy (Boost|Down)", r"^Madrigal", r"^Hunter's Roll", r"^Aggressor", r"^Focus",
                  r"^DEX (Boost|Down)", r"^Blindness", r"^Sharpshot"]),
    ("speed", [r"^Haste", r"^March", r"Samba$", r"^Samurai Roll", r"^Fighter's Roll", r"^Multi Strikes",
               r"^Slow", r"^Embrava", r"^Flurry", r"^Store TP", r"^Rogue's Roll", r"^Mighty Guard"]),
]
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
    return tuple(sorted({b for b in split_list(buffs) if buff_kind(b) in ("attack", "accuracy")}))


def _quantile(values, q):
    ordered = sorted(values)
    pos = q * (len(ordered) - 1)
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def conditions(rows, profile=None):
    """rows: a player's own hits on one monster. Shares are of those hits."""
    hits = [r for r in rows if r.get("kind") in ("ws", "melee", "melee_miss")]
    with_buffs = [r for r in hits if r.get("buffs") is not None]
    buffs = Counter(b for r in with_buffs for b in set(split_list(r["buffs"])))
    tags = Counter(t for r in hits for t in set(split_list(r.get("mob_status"))))
    order = {"attack": 0, "accuracy": 1, "speed": 2, "other": 3}
    out_buffs = sorted(({"name": name, "kind": buff_kind(name), "share": n / len(with_buffs)} for name, n in buffs.items()),
                       key=lambda b: (order[b["kind"]], -b["share"], b["name"]))
    out_tags = []
    for name, n in tags.items():
        entry = {"name": name, "share": n / len(hits), "kind": "other", "def": None, "eva": None}
        if profile:
            entry["def"] = _matches(name, profile.get("def_effects") or {})
            entry["eva"] = _matches(name, profile.get("eva_effects") or {})
            seen = (profile.get("def_variable") or {}).get(name)
            if seen:   # no fixed strength: show the range that's been measured
                entry["def_range"] = [seen["strongest"], seen["weakest"]]
            seen = (profile.get("eva_variable") or {}).get(name)
            if seen:
                entry["eva_range"] = [seen["strongest"], seen["weakest"]]
        entry["kind"] = "def" if entry["def"] is not None or entry.get("def_range") else "eva" if entry["eva"] is not None or entry.get("eva_range") else "other"
        out_tags.append(entry)
    out_tags.sort(key=lambda d: ({"def": 0, "eva": 1, "other": 2}[d["kind"]], -d["share"], d["name"]))
    return {"buffs": out_buffs, "debuffs": out_tags, "hits": len(hits), "buffs_known": len(with_buffs)}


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


def group_damage(rows, label=lambda row: row.get("target")):
    """Damage per player, over the run and per monster. rows: everything one uploader logged in
    a session, so each hit appears once. Weapon skills are logged for everyone; melee is logged
    hit by hit for the uploader and as 30-second totals ('party_melee') for the rest of the
    party, from addon 0.6.3 on. `melee_logged` says whether the others' melee is in here."""
    def summarise(group):
        times = [r["t"] for r in group]
        span = max(max(times) - min(times), 60.0)
        players = defaultdict(lambda: {"ws": [], "ws_used": 0, "melee": 0, "other": 0, "sources": Counter(),
                                       "swings": 0, "hits": 0, "me": False})
        for r in group:
            p = players[r.get("actor") or "?"]
            p["me"] = p["me"] or bool(r.get("is_me"))
            kind, damage = r["kind"], r.get("damage") or 0
            if kind in ("ws", "ws_miss"):
                p["ws_used"] += 1
                if kind == "ws" and damage:
                    p["ws"].append(damage)
            elif kind == "party_damage":
                p["other"] += damage
                p["sources"][_detail(r).get("source") or "other"] += damage
            elif kind == "party_melee":
                detail = _detail(r)
                p["melee"] += damage
                p["swings"] += detail.get("swings", 0)
                p["hits"] += detail.get("hits", 0)
            else:
                p["melee"] += damage
                p["swings"] += 1
                p["hits"] += kind == "melee"
        total = sum(sum(p["ws"]) + p["melee"] + p["other"] for p in players.values())
        out = []
        for actor, p in players.items():
            ws = sum(p["ws"])
            damage = ws + p["melee"] + p["other"]
            out.append({"player": actor, "me": p["me"], "damage": damage, "ws_damage": ws, "melee_damage": p["melee"],
                        "other_damage": p["other"], "sources": dict(p["sources"]),
                        "weapon_skills": p["ws_used"], "missed": p["ws_used"] - len(p["ws"]),
                        "average": ws / len(p["ws"]) if p["ws"] else 0, "best": max(p["ws"], default=0),
                        "swings": p["swings"], "hits": p["hits"],
                        "share": damage / total if total else 0, "per_minute": damage / (span / 60)})
        out.sort(key=lambda p: -p["damage"])
        return {"players": out, "total": total, "minutes": span / 60}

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
