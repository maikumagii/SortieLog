"""pDIF-cap heuristics from logged damage.

At the pDIF cap both pDIF bounds clamp to the cap and only the final 1.00-1.05
randomizer remains, so same-condition damage spreads by roughly 5%. Below the cap
the lower/upper bounds sit apart and the spread is visibly wider. A second signal
is attack sensitivity: if damage rises with more attack buffs, you are not capped.
"""

from bisect import bisect_right
from collections import defaultdict
from statistics import median

from .benchmark import candidates, flagged
from .hp import combine_estimates, fight_estimates
from .rates import debuff_rates
from .variants import variant_of, with_levels
from .estimate import damage_taken
from .model import (batch_anomalies, cast_timelines, defense_samples, evasion_samples, fill_accuracy, fit_defense,
                    fit_evasion, infer_cast_debuffs, plan_refits, summarize)
from .schema import split_list

DAMAGE_CAP = 99999

# fTP at 1000/2000/3000 TP, plus summed fTP of the extra non-replicating hits.
# Only WS whose values are well established are listed; others fall back to TP bands.
FTP_TABLE = {
    "Black Halo": ((3.0, 7.25, 9.75), 1.0),
    "Savage Blade": ((4.0, 10.25, 13.75), 1.0),
    "Rudra's Storm": ((5.0, 10.19, 13.0), 0.0),
    "Judgment": ((3.5, 8.75, 12.0), 0.0),
    "Origin": ((3.0, 6.0, 9.0), 0.0),
}

ATTACK_BUFFS = {
    "attack boost", "berserk", "warcry", "chaos roll", "last resort", "blood rage",
    "souleater", "focus", "minuet",
}

MIN_SAMPLES = 8
CAPPED_SPREAD = 1.06     # p90/p10 at or below: consistent with the 1.00-1.05 randomizer only
UNCAPPED_SPREAD = 1.10   # above: pDIF bounds are still apart
ATTACK_SENSITIVE = 0.03  # median damage gain between lowest and highest attack-buff score


def parse_tp_bonus(text):
    """'Black Halo=250,Savage Blade=250' -> {'Black Halo': 250, ...}"""
    bonus = {}
    for part in (text or "").split(","):
        if "=" in part:
            name, value = part.split("=", 1)
            try:
                bonus[name.strip()] = int(value)
            except ValueError:
                continue
    return bonus


def ftp_at(ws, tp, tp_bonus=0):
    entry = FTP_TABLE.get(ws)
    if entry is None or tp is None:
        return None
    (f1, f2, f3), extra = entry
    effective = max(1000, min(3000, tp + tp_bonus))
    if effective <= 2000:
        value = f1 + (f2 - f1) * (effective - 1000) / 1000
    else:
        value = f2 + (f3 - f2) * (effective - 2000) / 1000
    return value + extra


def quantile(sorted_values, q):
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = q * (len(sorted_values) - 1)
    low = int(pos)
    high = min(low + 1, len(sorted_values) - 1)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (pos - low)


def spread_verdict(spread, n):
    if n < MIN_SAMPLES or spread is None:
        return "need more data"
    if spread <= CAPPED_SPREAD:
        return "likely capped"
    if spread > UNCAPPED_SPREAD:
        return "likely below cap"
    return "borderline"


def spread_stats(values):
    ordered = sorted(values)
    n = len(ordered)
    p10, p50, p90 = (quantile(ordered, q) for q in (0.1, 0.5, 0.9))
    spread = (p90 / p10) if p10 else None
    return {
        "n": n,
        "p10": p10,
        "p50": p50,
        "p90": p90,
        "min": ordered[0] if ordered else None,
        "max": ordered[-1] if ordered else None,
        "spread": spread,
        "verdict": spread_verdict(spread, n),
    }


def attack_score(buffs):
    score = 0
    for name in split_list(buffs):
        lowered = name.lower()
        if lowered in ATTACK_BUFFS or "minuet" in lowered:
            score += 1
    return score


def _attack_sensitivity(samples):
    by_score = defaultdict(list)
    for value, score in samples:
        by_score[score].append(value)
    usable = {score: vals for score, vals in by_score.items() if len(vals) >= 3}
    if len(usable) < 2:
        return None
    low, high = min(usable), max(usable)
    low_median, high_median = median(usable[low]), median(usable[high])
    gain = high_median / low_median - 1 if low_median else None
    return {
        "scores": {str(score): {"n": len(vals), "median": median(vals)} for score, vals in sorted(usable.items())},
        "gain": gain,
        "verdict": None if gain is None else ("attack-sensitive: below cap" if gain >= ATTACK_SENSITIVE else "flat: consistent with cap"),
    }


# ---------------------------------------------------------------- session digests
#
# Everything the analysis needs from a session's rows, worked out once and kept: the running
# tallies. Rows never change once a session is over, so its digest doesn't either. An analysis
# is then a merge of digests plus the fits, and a restart or a new upload only has to digest the
# sessions that got new rows instead of reading every row again.

DIGEST_VERSION = 4   # bump when digest_rows changes what it keeps (3: Damage Taken by zone, 4: levels)
SEP = "\x1f"


def _encode(row):
    """A monster as (name, variant flag, zone). Whether the zone becomes part of its label
    depends on every session together, so that's decided when digests are merged."""
    return SEP.join([row.get("target") or "?", variant_of(row.get("flags")) or "", row.get("zone") or ""])


def _labeller(digests):
    zones = defaultdict(set)
    for digest in digests:
        for name, zone in digest["zones"]:
            zones[name].add(zone)
    multi = {name for name, seen in zones.items() if len(seen) > 1}

    def label(code):
        name, variant, zone = (code.split(SEP) + ["", ""])[:3]
        if variant:
            name_out = f"{name} [{variant}]"
        else:
            name_out = name
        return f"{name_out} @ {zone}" if name in multi and zone else name_out
    return label


def digest_rows(rows, tp_bonus=None):
    """rows: every row of one session (or any set of rows), oldest first. Returns a JSON-able dict."""
    tp_bonus = tp_bonus or {}
    bench = candidates(rows)
    # A fight logged as a benchmark says nothing reliable about the monster, so it stays out of the rest.
    rows = with_levels([r for r in rows if not flagged(r)])   # a checked monster's level, as a variant flag
    zones = sorted({(r["target"], r["zone"]) for r in rows if r.get("target") and r.get("zone")})
    rows = [dict(r, target=_encode(r)) if r.get("target") else r for r in rows]
    rows, dia_tagged = infer_cast_debuffs(rows)
    hp = [[target_id, code, estimate] for target_id, code, estimate in fight_estimates(rows)]

    ws_groups = defaultdict(lambda: {"values": [], "samples": [], "capped_hits": 0})
    melee_groups = defaultdict(list)
    for row in rows:
        kind, damage = row.get("kind"), row.get("damage")
        if not row.get("is_me") or not damage or damage <= 0:
            continue
        target = row.get("target") or "?"
        player = row.get("actor") or row.get("uploader") or "?"
        if kind == "ws":
            ws = row.get("ws") or "?"
            wall = min(row.get("wall_same") or 0, 3)
            ftp = ftp_at(ws, row.get("tp"), tp_bonus.get(ws, 0))
            if ftp is not None:
                key = (player, target, ws, wall, "fTP-normalized")
            else:
                tp = row.get("tp")
                band = "TP ?" if tp is None else "TP %d-%d" % (tp // 250 * 250, tp // 250 * 250 + 249)
                key = (player, target, ws, wall, band)
            group = ws_groups[key]
            if damage >= DAMAGE_CAP:
                group["capped_hits"] += 1
                continue
            value = damage / ftp if ftp else float(damage)
            group["values"].append(value)
            group["samples"].append((value, attack_score(row.get("buffs"))))
        elif kind == "melee" and not row.get("crit"):
            melee_groups[(player, target, row.get("hand") or 0)].append(float(damage))

    rows, filled = fill_accuracy(rows)
    tags = lambda s: ";".join(sorted(s["tags"]))
    return {
        "v": DIGEST_VERSION, "bench": bench, "zones": zones, "dia": dia_tagged, "filled": filled, "hp": hp,
        "rows": sum(1 for r in rows if r.get("kind") in ("ws", "melee", "melee_miss", "party_action")),
        "ws": [list(key) + [g["values"], g["samples"], g["capped_hits"]] for key, g in ws_groups.items()],
        "melee": [list(key) + [values] for key, values in melee_groups.items()],
        "def": [list(key) + [[[s["t"], s["damage"], s["attack"], s["dmg"], tags(s), s["mob"], s["hpp"]] for s in found]]
                for key, found in defense_samples(rows).items()],
        "eva": [list(key) + [[[s["t"], int(s["hit"]), s["acc"], s["cap"], s["hand"], tags(s), s["mob"], s["hpp"]]
                              for s in found]] for key, found in evasion_samples(rows).items()],
        "casts": [[mob, history] for mob, history in cast_timelines(rows).items()],
        "actions": [{k: r.get(k) for k in ("kind", "target", "detail", "msg", "actor", "target_id", "t", "uploader", "is_me")}
                    for r in rows if r.get("kind") == "party_action" and r.get("target") and r.get("detail")],
    }


def _frozen(text):
    return frozenset(t for t in text.split(";") if t)


def analyze(rows, tp_bonus=None, level_diff=0, progress=None, cache=None, digests=None):
    """The whole analysis. Pass rows, or the saved digests of every session (then rows is ignored
    and the result also carries "hp"). progress(text, fraction) is called as it goes, for the
    dashboard's progress bar."""
    def stage(start, end):
        if not progress:
            return None
        return lambda text, fraction: progress(text, start + (end - start) * fraction)

    if progress:
        progress("weapon skill and melee spreads", 0.0)
    from_rows = digests is None
    if from_rows:
        digests = [digest_rows(list(rows), tp_bonus)]
    label = _labeller(digests)

    ws_groups = defaultdict(lambda: {"values": [], "samples": [], "capped_hits": 0})
    melee_groups = defaultdict(list)
    def_groups, eva_groups, casts, actions, hp = defaultdict(list), defaultdict(list), defaultdict(set), [], []
    # The run each hit came from: its session, split at every zone change (as store.runs does),
    # so a fit can be checked against runs it didn't see.
    marks = cache.zone_marks() if not from_rows and hasattr(cache, "zone_marks") else {}

    def run_of(digest, t):
        source = digest.get("source")
        return f"{source}\n{bisect_right(marks.get(source, ()), t or 0)}" if source else None
    seen = defaultdict(lambda: {"zones": set(), "last": 0, "hits": 0, "swings": 0})   # for the bestiary

    def note(code, found, field):
        info = seen[label(code)]
        zone = (code.split(SEP) + ["", ""])[2]
        if zone:
            info["zones"].add(zone)
        info[field] += len(found)
        info["last"] = max([info["last"]] + [sample[0] or 0 for sample in found])

    for digest in digests:
        for *_, code, _weapon, _has_dmg, found in digest["def"]:
            note(code, found, "hits")
        for _player, code, found in digest["eva"]:
            note(code, found, "swings")
        for player, code, ws, wall, basis, values, samples, capped in digest["ws"]:
            group = ws_groups[(player, label(code), ws, wall, basis)]
            group["values"] += values
            group["samples"] += [tuple(x) for x in samples]
            group["capped_hits"] += capped
        for player, code, hand, values in digest["melee"]:
            melee_groups[(player, label(code), hand)] += values
        for player, code, weapon, has_dmg, found in digest["def"]:
            share = damage_taken((code.split(SEP) + ["", ""])[2])   # already allowed for in the damage
            def_groups[(player, label(code), weapon, has_dmg)] += [
                {"t": t, "damage": damage, "attack": attack, "dmg": dmg, "tags": _frozen(tags), "mob": mob, "hpp": hpp,
                 "src": run_of(digest, t), **({"taken": share} if share != 1.0 else {})}
                for t, damage, attack, dmg, tags, mob, hpp in found]
        for player, code, found in digest["eva"]:
            eva_groups[(player, label(code))] += [
                {"t": t, "hit": bool(hit), "acc": acc, "cap": cap, "hand": hand, "tags": _frozen(tags), "mob": mob, "hpp": hpp,
                 "src": run_of(digest, t)}
                for t, hit, acc, cap, hand, tags, mob, hpp in found]
        for mob, history in digest["casts"]:
            casts[mob].update((t, name) for t, name in history)
        actions += [dict(a, target=label(a["target"])) for a in digest["actions"]]
        hp += [(target_id, label(code), estimate) for target_id, code, estimate in digest["hp"]]
    casts = {mob: sorted(history) for mob, history in casts.items()}

    ws_out = []
    for (player, target, ws, wall, basis), group in sorted(ws_groups.items()):
        entry = {"player": player, "target": target, "ws": ws, "wall_same": wall, "basis": basis,
                 "damage_capped": group["capped_hits"]}
        entry.update(spread_stats(group["values"]) if group["values"] else {"n": 0, "verdict": "only 99,999 hits" if group["capped_hits"] else "need more data"})
        entry["attack"] = _attack_sensitivity(group["samples"])
        ws_out.append(entry)

    melee_out = []
    for (player, target, hand), values in sorted(melee_groups.items()):
        entry = {"player": player, "target": target, "hand": "off" if hand == 1 else "main"}
        entry.update(spread_stats(values))
        melee_out.append(entry)

    # Fits made under older formulas that their data now shows wrong: one is fitted again per pass.
    plan = plan_refits(cache, def_groups, eva_groups, level_diff)
    def_fits = fit_defense(None, level_diff, stage(0.05, 0.85), cache, casts, groups=def_groups, plan=plan)
    eva_fits = fit_evasion(None, level_diff, stage(0.85, 1.0), cache, casts, groups=eva_groups, plan=plan)
    anomalies = batch_anomalies(def_fits, eva_fits)
    result = {
        "ws": ws_out,
        "melee": melee_out,
        "targets": summarize(def_fits, eva_fits),
        "anomalies": anomalies,
        "debuff_rates": debuff_rates(actions),
        "def_fits": def_fits,
        "eva_fits": eva_fits,
        "accuracy_filled": sum(d["filled"] for d in digests),
        "dia_inferred": sum(d["dia"] for d in digests),
        "level_diff": level_diff,
        "refits_waiting": plan.waiting(),
        "seen": {name: dict(info, zones=sorted(info["zones"])) for name, info in seen.items()},
    }
    if not from_rows:
        result["hp"] = combine_estimates(hp)
        result["rows"] = sum(d["rows"] for d in digests)
    return result


def collect_digests(store, tp_bonus=None, progress=None):
    """Every session's digest, reading rows only for sessions that are new or have grown.
    Returns (digests, sessions digested again)."""
    revision, edited = store.revision(), store.session_edits()
    suffix = lambda uploader, session: f".{edited[(uploader, session)]}" if edited.get((uploader, session)) else ""
    setting = ",".join(f"{k}={v}" for k, v in sorted((tp_bonus or {}).items()))
    saved, digests, redone = store.saved_all("digest"), [], 0
    # An account whose data has been set aside (admin exclude-account) isn't read at all.
    left_out = store.excluded_accounts() if hasattr(store, "excluded_accounts") else set()
    sizes = sorted((item for item in store.session_sizes() if item[0] not in left_out), key=lambda item: (str(item[0]), str(item[1])))
    for number, (uploader, session, count) in enumerate(sizes):
        key, wanted = f"{uploader}\n{session}", f"{count}:{revision}{suffix(uploader, session)}:{DIGEST_VERSION}:{setting}"
        entry = saved.get(key)
        if entry is None or entry[0] != wanted:
            if progress:
                progress(f"reading new rows: {session or 'no session'} ({count} rows)", number / len(sizes) * 0.05)
            entry = (wanted, digest_rows(store.session_rows(uploader, session), tp_bonus))
            store.saved_put("digest", key, *entry)
            # Kept on its own, small, so the benchmark page can find its sessions without the digests.
            store.saved_put("bench", key, wanted, entry[1]["bench"])
            redone += 1
        digests.append(dict(entry[1], source=f"{uploader}\n{session}"))   # whose: each hit's run is worked out from it
    return digests, redone
