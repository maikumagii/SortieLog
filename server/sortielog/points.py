"""Points earned in a run (experience, capacity, exemplar, limit) and how fast they came.

The addon (0.9.8) logs a 'points' row each time you gain some: the amount in 'damage', the kind
('xp', 'lp', 'cp' or 'ep', from the ruleset's 'map points') in 'detail'. Only one kind matters at
a time: whoever is earning EP doesn't care about the CP or XP that comes with it, and CP beats
XP. So a run shows the best kind it earned and nothing else.

Rates count the time between kills, not just the fights: a monster that took 20 s to kill, 30 s
after the one before it, is 30 s of farming.

- current: the newest kill's points over the time since the kill before it.
- stable: the points of the last hour (or of the whole run, if it's shorter) over that time.
  A run's first kill took time too, so a run shorter than an hour is counted from one typical
  kill-to-kill gap before its first kill.
"""

from statistics import median

ORDER = ("ep", "cp", "xp", "lp")   # the first one a run earned is the one it's about
NAMES = {"ep": "Exemplar Points", "cp": "Capacity Points", "xp": "Experience Points", "lp": "Limit Points"}
SAME_KILL = 2.0    # gains this close together are one pull (monsters that died to the same AoE)
HOUR = 3600.0


def kills(gains):
    """[(t, points)] of one kind, oldest first, with gains SAME_KILL apart or less put together."""
    out = []
    for t, amount in sorted(gains):
        if out and t - out[-1][2] <= SAME_KILL:
            out[-1] = (out[-1][0], out[-1][1] + amount, t)
        else:
            out.append((t, amount, t))
    return [(last, amount) for _, amount, last in out]


def summarize(rows):
    """The points a run's own 'points' rows add up to, or None if it has none."""
    by_kind = {}
    for r in rows:
        kind = (r.get("detail") or "").strip().lower()
        if r.get("kind") == "points" and r.get("is_me") in (1, "1", True) and kind in ORDER \
                and r.get("t") is not None and (r.get("damage") or 0) > 0:
            by_kind.setdefault(kind, []).append((float(r["t"]), int(r["damage"])))
    kind = next((k for k in ORDER if k in by_kind), None)
    if kind is None:
        return None
    found = kills(by_kind[kind])
    gaps = [b[0] - a[0] for a, b in zip(found, found[1:])]
    total, last = sum(p for _, p in found), found[-1][0]

    current = None
    if gaps and gaps[-1] > 0:
        current = {"points": found[-1][1], "seconds": gaps[-1], "per_hour": found[-1][1] * HOUR / gaps[-1]}

    stable = None
    if gaps:
        start = found[0][0] - median(gaps)            # when the first kill's fight began, near enough
        if last - start >= HOUR:
            seconds = HOUR
            earned = sum(p for t, p in found if t > last - HOUR)
        else:
            seconds, earned = last - start, total
        if seconds > 0:
            stable = {"points": earned, "seconds": seconds, "per_hour": earned * HOUR / seconds}

    return {"kind": kind, "name": NAMES[kind], "total": total, "kills": len(found), "first": found[0][0], "last": last,
            "kill_seconds": median(gaps) if gaps else None, "current": current, "stable": stable,
            "recent": [{"t": t, "points": p, "seconds": gap}
                       for (t, p), gap in list(zip(found, [None] + gaps))[-20:]]}
