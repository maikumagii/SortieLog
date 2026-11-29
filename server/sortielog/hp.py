"""How much HP a monster has, from the damage logged while its HP% fell.

Every hit row carries the monster's HP% at that moment. Over one fight, the damage logged
between the first and last reading divided by the share of HP that disappeared is its max HP:

    HP = damage logged / ((HP% at start - HP% at end) / 100)

Any damage that wasn't logged makes that number too low, never too high. So a fight is "full"
only when the addon totals every source the game reports (schema 5: weapon skills, melee,
magic, abilities, pets, skillchains, additional effects); those give an estimate. Older fights
only give "at least this much". Damage over time (Dia, Bio, helixes, poison) is never reported
by the game, and neither is damage from people outside the party, so even a full fight reads a
little low where those were significant.
"""

from collections import defaultdict
from statistics import median

from .schema import split_list

HP_KINDS = ["ws", "ws_other", "ws_miss", "melee", "melee_miss", "state", "party_melee", "party_damage", "party_action"]
FULL_SCHEMA = 5          # from this addon schema on, every reported source of party damage is logged
MIN_DROP = 20            # HP% that must disappear in a fight; below this the 1% steps are too coarse
RESET_RISE = 3           # HP% going back up by more than this is a new monster (or it reset)
GAP_SECONDS = 600
SAME_FIGHT_SECONDS = 300 # two uploaders' fights with the same monster starting this close are one fight
# Messages that carry damage, for kinds whose `damage` column isn't always damage.
DAMAGE_MESSAGES = {1, 2, 67, 77, 110, 157, 185, 187, 197, 227, 252, 264, 265, 274, 281, 317, 352, 353, 379, 413,
                   522, 576, 577, 648, 650, 736, 747, 748, 749, 802, 803}


def _seconds(row):
    for part in split_list(row.get("detail")):
        key, _, value = part.partition("=")
        if key == "seconds":
            try:
                return float(value)
            except ValueError:
                return 0.0
    return 0.0


def _damage(row):
    """(damage, seconds it was dealt over) for a row, or None if it isn't damage on the monster."""
    kind, damage = row.get("kind"), row.get("damage")
    if not damage:
        return None
    if kind in ("ws", "melee"):
        return damage, 0.0
    if kind in ("party_melee", "party_damage"):
        return damage, _seconds(row)
    if kind == "ws_other" and row.get("msg") in DAMAGE_MESSAGES:
        return damage, 0.0
    # Older addons logged spell and ability damage as party_action rows; newer ones total it instead.
    if kind == "party_action" and (row.get("v") or 0) < FULL_SCHEMA and row.get("msg") in DAMAGE_MESSAGES:
        return damage, 0.0
    return None


def _fights(rows):
    """Splits one monster's rows (oldest first) into fights: HP% only falls within a fight."""
    fights, current, low, last_t = [], [], None, None
    for row in rows:
        hpp, t = row.get("target_hpp"), row["t"]
        new = last_t is not None and t - last_t > GAP_SECONDS
        if hpp is not None and low is not None and hpp > low + RESET_RISE:
            new = True
        if new and current:
            fights.append(current)
            current, low = [], None
        current.append(row)
        if hpp is not None:
            low = hpp if low is None else min(low, hpp)
        last_t = t
    if current:
        fights.append(current)
    return fights


def _estimate(fight):
    readings = [(r["t"], r["target_hpp"]) for r in fight if r.get("target_hpp") is not None]
    if len(readings) < 2:
        return None
    (start, high), (end, low) = readings[0], min(readings, key=lambda reading: (reading[1], reading[0]))
    drop = high - low
    if drop < MIN_DROP or end <= start:
        return None
    total = 0.0
    for row in fight:
        found = _damage(row)
        if not found:
            continue
        damage, seconds = found
        t = row["t"]
        if seconds > 0:   # a 30-second total: count the part of it inside the window
            overlap = max(min(t, end) - max(t - seconds, start), 0.0)
            total += damage * overlap / seconds
        elif start <= t < end:   # a row's HP% is read before its own hit lands, so the hit at
            total += damage      # `end` (often the killing blow, with its overkill) isn't counted
    if total <= 0:
        return None
    full = all((r.get("v") or 0) >= FULL_SCHEMA for r in fight)
    return {"hp": total / (drop / 100), "drop": drop, "full": full, "damage": total, "start": start}


def fight_estimates(rows, label=lambda row: row.get("target")):
    """One estimate per fight in these rows: [(monster id, label, estimate), ...]. Fights never
    span sessions, so this can be worked out per session and kept."""
    by_monster = defaultdict(list)
    for row in rows:
        if row.get("target") and row.get("target_id") is not None and row.get("t") is not None:
            by_monster[(row.get("uploader"), row.get("session"), row["target_id"], label(row))].append(row)
    found = []
    for (_, _, target_id, name), group in by_monster.items():
        group.sort(key=lambda r: r["t"])
        for fight in _fights(group):
            estimate = _estimate(fight)
            if estimate:
                found.append((target_id, name, estimate))
    return found


def combine_estimates(estimates):
    """[(monster id, name, estimate)] from any number of sessions and uploaders ->
    {monster: {hp, hp_low, hp_high, hp_basis ('estimate' or 'at least'), hp_fights}}."""
    seen = defaultdict(list)
    for target_id, name, estimate in estimates:
        seen[(target_id, name)].append(estimate)
    # Several people in the party each log the same fight. It's one fight, so keep one account of
    # it: a full one if there is one, then whoever logged the most damage (missing damage only
    # ever reads low). Clocks differ between PCs, so "the same fight" is a start within minutes.
    found = defaultdict(list)
    for (_, name), group in seen.items():
        group.sort(key=lambda e: e["start"])
        fights = []
        for estimate in group:
            if fights and estimate["start"] - fights[-1][0]["start"] <= SAME_FIGHT_SECONDS:
                fights[-1].append(estimate)
            else:
                fights.append([estimate])
        for accounts in fights:
            found[name].append(max(accounts, key=lambda e: (e["full"], e["damage"])))
    out = {}
    for name, estimates in found.items():
        full = [e["hp"] for e in estimates if e["full"]]
        if full:
            out[name] = {"hp": median(full), "hp_low": min(full), "hp_high": max(full), "hp_basis": "estimate",
                         "hp_fights": len(full)}
        else:
            # Each one is a lower bound, so a high one is the best guide. Not the very highest:
            # HP% readings lag a little, which scatters single fights both ways.
            ordered = sorted(e["hp"] for e in estimates)
            best = ordered[min(int(0.75 * len(ordered)), len(ordered) - 1)]
            out[name] = {"hp": best, "hp_low": best, "hp_high": None, "hp_basis": "at least", "hp_fights": len(estimates)}
    return out


def estimate_hp(rows, label=lambda row: row.get("target")):
    """rows: HP_KINDS rows, oldest first, any number of uploaders and sessions.
    Returns {monster: {hp, hp_low, hp_high, hp_basis ('estimate' or 'at least'), hp_fights}}."""
    return combine_estimates(fight_estimates(rows, label))
