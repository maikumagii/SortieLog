"""Benchmarks: what a fight against something far too weak says about the player.

When Attack is high enough against a monster's DEF, pDIF sits at its cap and the monster stops
mattering. Every normal hit is then base damage x the cap x a random 1.00-1.05, so the hits
fall in a band only 5% wide. From that band and the rows around it:

    base hit at the cap     the bottom of the band
    the cap in effect       that, over weapon DMG + maximum fSTR (shows damage limit+ gear)
    double / triple damage  hits at 2x, 2.5x and 3x the band ("occasionally deals ...")
    critical hits           how often, and how much bigger than a normal hit
    multi-attack            how many swings each hand made in a round
    TP per hit              from the TP logged on each swing (addon 0.6.6)
    weapon skill steps      extra hits on a weapon skill show as steps in its damage

A fight counts as a benchmark when its hits show the band, or when it was logged with
`//slog flag bench` (which also keeps it out of the bestiary). Flagged fights that aren't capped
still give the rates that don't depend on damage.
"""

from collections import Counter, defaultdict
from statistics import median

from .estimate import WEAPON_CLASS
from .model import PDIF_CAP
from .schema import split_list

FLAG = "bench"
BAND = 1.06          # the 5% randomizer, plus rounding
MIN_HITS = 100       # normal main-hand hits needed before anything is said
ROUND_GAP = 0.08     # swings this close together are one attack round
FIGHT_GAP = 20.0
MULTIPLES = (2.0, 2.5, 3.0)
KINDS = ["melee", "melee_miss", "ws", "ws_miss"]


def flagged(row):
    return FLAG in split_list(row.get("flags"))


def band_of(damages):
    """The x1 band of a set of normal hits: (bottom, share in the band, {multiple: share}, share explained)."""
    ordered = sorted(damages)
    if not ordered:
        return None
    low = ordered[int(0.01 * len(ordered))]
    inside = sum(1 for d in ordered if low <= d <= low * BAND)
    multiples = {m: sum(1 for d in ordered if low * m * 0.995 <= d <= low * m * BAND) for m in MULTIPLES}
    explained = (inside + sum(multiples.values())) / len(ordered)
    return low, inside / len(ordered), {m: n / len(ordered) for m, n in multiples.items() if n}, explained


def is_capped(damages):
    """Whether these normal hits show the 5% band of a capped pDIF."""
    found = band_of(damages)
    return bool(found and len(damages) >= MIN_HITS and found[1] >= 0.5 and found[3] >= 0.9)


def candidates(rows):
    """[(player, monster, normal hits, flagged, capped)] for one session's rows: which of its
    fights are worth benchmarking. Cheap enough to run on every session as it's digested."""
    groups = defaultdict(lambda: {"damages": [], "flagged": False})
    for r in rows:
        if r.get("is_me") and r.get("kind") in ("melee", "melee_miss") and r.get("target"):
            group = groups[(r.get("actor") or "?", r["target"])]
            group["flagged"] = group["flagged"] or flagged(r)
            if r["kind"] == "melee" and not r.get("crit") and not r.get("hand") and r.get("damage"):
                group["damages"].append(r["damage"])
    out = []
    for (player, target), group in groups.items():
        capped = is_capped(group["damages"])
        if capped or group["flagged"]:
            out.append([player, target, len(group["damages"]), group["flagged"], capped])
    return out


def _fights(rows):
    """Splits rows (oldest first) into fights: one monster, no gap longer than FIGHT_GAP."""
    by_monster = defaultdict(list)
    for r in rows:
        by_monster[r.get("target_id")].append(r)
    fights = []
    for group in by_monster.values():
        current = [group[0]]
        for r in group[1:]:
            if r["t"] - current[-1]["t"] > FIGHT_GAP:
                fights.append(current)
                current = []
            current.append(r)
        fights.append(current)
    return fights


def _rounds(swings):
    """Attack rounds from one fight's swings: rows logged in the same instant."""
    rounds, current = [], []
    for r in swings:
        if current and r["t"] - current[-1]["t"] > ROUND_GAP:
            rounds.append(current)
            current = []
        current.append(r)
    if current:
        rounds.append(current)
    return rounds


def _steps(damages):
    """Clusters in a weapon skill's damage. An extra hit adds a fixed chunk, so a weapon skill
    that sometimes multi-attacks shows two or three clean steps. Returns [{damage, share, extra}],
    or None when the damage is one smear (TP or buffs varied too much to tell)."""
    ordered = sorted(damages)
    clusters = [[ordered[0]]]
    for d in ordered[1:]:
        if d > clusters[-1][-1] * 1.03:
            clusters.append([])
        clusters[-1].append(d)
    clusters = [c for c in clusters if len(c) >= 2]
    if not clusters or any(c[-1] > c[0] * 1.12 for c in clusters):
        return None
    centres = [median(c) for c in clusters]
    step = median([b - a for a, b in zip(centres, centres[1:])]) if len(centres) > 1 else None
    return [{"damage": centre, "share": len(c) / len(ordered), "extra": round((centre - centres[0]) / step) if step else 0}
            for c, centre in zip(clusters, centres)]


def benchmark(rows):
    """One player's own rows (KINDS) on one monster with one weapon, oldest first."""
    swings = [r for r in rows if r["kind"] in ("melee", "melee_miss")]
    main = [r for r in swings if not r.get("hand")]
    normal = [r["damage"] for r in main if r["kind"] == "melee" and not r.get("crit") and r.get("damage")]
    landed = [r for r in main if r["kind"] == "melee"]
    crits = [r["damage"] for r in landed if r.get("crit") and r.get("damage")]
    if len(main) < 20:
        return None
    first = rows[0]
    weapon_class = WEAPON_CLASS.get(first.get("weapon") or "", "1h")
    out = {"h2h": weapon_class == "h2h", "target": first.get("target"), "job": first.get("job"), "gear": first.get("gear"), "weapon": first.get("main_weapon") or first.get("weapon"),
           "weapon_dmg": first.get("main_dmg"), "start": rows[0]["t"], "end": rows[-1]["t"], "flagged": any(flagged(r) for r in rows),
           "swings": len(main), "hits": len(landed), "hit_rate": len(landed) / len(main) * 100,
           "crit_rate": len(crits) / len(landed) * 100 if landed else None, "capped": is_capped(normal)}

    buffs = Counter(b for r in swings if r.get("buffs") for b in set(split_list(r["buffs"])))
    logged = sum(1 for r in swings if r.get("buffs") is not None)
    out["buffs"] = sorted(name for name, n in buffs.items() if logged and n >= 0.8 * logged)

    # What depends on the band: only said when the fight really was capped.
    found = band_of(normal)
    if out["capped"]:
        low, _, multiples, _ = found
        out.update(base_low=low, base_high=round(low * 1.05), double_rate=multiples.get(2.0, 0) * 100,
                   triple_rate=multiples.get(3.0, 0) * 100, other_multiples={str(m): share * 100 for m, share in multiples.items() if m == 2.5})
        crit_band = band_of(crits) if len(crits) >= 20 else None
        out["crit_multiplier"] = crit_band[0] / low if crit_band else None
        if first.get("main_dmg"):
            # fSTR tops out at about weapon rank + 8 against something this weak.
            base = first["main_dmg"] + first["main_dmg"] // 9 + 8
            cap = PDIF_CAP.get(weapon_class, 3.25)
            out.update(pdif=low / base, pdif_cap=cap, damage_limit=(low / base / cap - 1) * 100)

    # Multi-attack: swings each hand made in a round, leaving out the round that killed it.
    per_hand = {"main": Counter(), "off": Counter()}
    gains, gain_hits, rounds_seen = 0, 0, 0
    ws_times = sorted(r["t"] for r in rows if r["kind"] in ("ws", "ws_miss"))
    for fight in _fights(swings):
        rounds = _rounds(fight)
        for i, current in enumerate(rounds[:-1]):
            rounds_seen += 1
            for hand, code in (("main", 0), ("off", 1)):
                made = sum(1 for r in current if (r.get("hand") or 0) == code)
                if made:
                    per_hand[hand][min(made, 4)] += 1
            # TP gained between this round and the next, when no weapon skill spent it in between.
            here, after = current[0], rounds[i + 1][0]
            if here.get("tp") is not None and after.get("tp") is not None and after["tp"] > here["tp"] \
                    and not any(here["t"] <= t <= after["t"] for t in ws_times):
                gains += after["tp"] - here["tp"]
                gain_hits += sum(1 for r in current if r["kind"] == "melee")
    out["rounds"] = rounds_seen
    out["multi"] = {hand: {str(n): made / sum(seen.values()) * 100 for n, made in sorted(seen.items())}
                    for hand, seen in per_hand.items() if seen}
    out["swings_per_round"] = sum(n * made for seen in per_hand.values() for n, made in seen.items()) / rounds_seen if rounds_seen else None
    out["tp_per_hit"] = gains / gain_hits if gain_hits >= 20 else None

    # Weapon skills: steps in the damage, among uses at about the same TP.
    skills = defaultdict(list)
    for r in rows:
        if r["kind"] == "ws" and r.get("damage") and r.get("ws"):
            skills[r["ws"]].append(r)
    out["weapon_skills"] = []
    for name, used in sorted(skills.items(), key=lambda kv: -len(kv[1])):
        with_tp = [r for r in used if r.get("tp") is not None]
        if len(with_tp) >= 0.8 * len(used):
            bucket = Counter(r["tp"] // 300 for r in with_tp).most_common(1)[0][0]
            used = [r for r in with_tp if r["tp"] // 300 == bucket]
        damages = [r["damage"] for r in used if r["damage"] < 99999]
        entry = {"name": name, "uses": len(skills[name]), "counted": len(damages), "typical": median(damages) if damages else None,
                 "steps": _steps(damages) if out["capped"] and len(damages) >= 15 else None}
        out["weapon_skills"].append(entry)
    return out


def benchmarks(rows, wanted=None):
    """Every benchmark in a player's own rows. wanted: {monster name} to look at (None for all).
    Fights on the same monster with the same weapon, job and gear set are one benchmark. The set
    is the one the swings were made in: a weapon skill goes with the swings around it, whatever
    it was made in, so swinging in two different sets gives two benchmarks to compare."""
    fights = defaultdict(list)
    for r in rows:
        if r.get("is_me") and r.get("kind") in KINDS and r.get("target") and r.get("t") is not None \
                and (wanted is None or r["target"] in wanted):
            fights[(r["target"], r.get("main_weapon") or r.get("weapon"), r.get("main_dmg"), r.get("job"))].append(r)
    groups = defaultdict(list)
    for key, fight in fights.items():
        fight.sort(key=lambda r: (r["t"], r.get("id") or 0))
        worn = next((r.get("gear") for r in fight if r["kind"] in ("melee", "melee_miss")), None)
        for r in fight:
            if r["kind"] in ("melee", "melee_miss"):
                worn = r.get("gear")
            groups[key + (worn,)].append(r)
    out = []
    for (*_, worn), group in groups.items():
        found = benchmark(group)
        if found and (found["capped"] or found["flagged"]):
            found["gear"] = worn
            out.append(found)
    return sorted(out, key=lambda b: -b["end"])
