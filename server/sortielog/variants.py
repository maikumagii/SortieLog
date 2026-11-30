"""Monsters that share a name but not their stats get separate targets:

- Variant flags you set in game before the fight (`//slog flag hard`, `//slog flag v25`): flags
  named `hard`, `normal` or `v<number>` become "Aminon [hard]", "Ironclad Pulverizer [v25]".
- Level, where you choose it: in Temenos and Apollyon a run sets every monster's level, and its
  stats with it. The addon logs what /check says ('mob_level' rows) and that monster's rows get a
  level flag, so Temenos Euvhi at 135 is "Temenos Euvhi [lv135]" and kept apart from it at 145.
- Zone: a name seen in more than one zone gets the zone appended ("Locus Dire Bat @ Qufim Island"),
  since the same monster family has different levels in different areas.

The addon builds the same label to look up the in-game profile.
"""

import re
from collections import defaultdict

from .schema import split_list

VARIANT_FLAG = re.compile(r"^(hard|normal|v\d{1,2}|lv\d{2,3})$", re.I)
LEVEL_FLAG = re.compile(r"^lv\d{2,3}$", re.I)
# Zones where the run picks the monsters' level. Before a monster is engaged it checks as 150
# whatever was picked, so a 150 followed by another reading for it soon after is ignored.
LEVEL_ZONES = re.compile(r"^(Temenos|Apollyon)\b")
UNENGAGED_LEVEL, LEVEL_REACH = 150, 3600


def variant_of(flags):
    found = sorted(f.lower() for f in split_list(flags) if VARIANT_FLAG.match(f))
    return found[0] if found else None


def multi_zone_names(rows):
    zones = defaultdict(set)
    for row in rows:
        if row.get("target") and row.get("zone"):
            zones[row["target"]].add(row["zone"])
    return {name for name, seen in zones.items() if len(seen) > 1}


def target_label(row, multi_zone):
    name = row.get("target")
    if not name:
        return name
    label = name
    variant = variant_of(row.get("flags"))
    if variant:
        label += f" [{variant}]"
    if name in multi_zone and row.get("zone"):
        label += f" @ {row['zone']}"
    return label


def apply_variants(rows):
    """Returns rows with variant-qualified target names (the original name kept as base_target)."""
    multi = multi_zone_names(rows)
    out = []
    for row in rows:
        label = target_label(row, multi)
        out.append(row if label == row.get("target") else dict(row, target=label, base_target=row.get("target")))
    return out


def _levels(rows):
    """{(session, monster id): [(time, level), ...]} from the /check readings in rows."""
    found = defaultdict(list)
    for r in rows:
        if r.get("kind") == "mob_level" and r.get("target_id") and LEVEL_ZONES.search(r.get("zone") or ""):
            try:
                level = int(str(r.get("detail")).strip())
            except ValueError:
                continue
            found[(r.get("session"), r["target_id"])].append((r.get("t") or 0, level))
    for key, readings in found.items():
        readings.sort()
        found[key] = [(t, level) for i, (t, level) in enumerate(readings)
                      if not (level == UNENGAGED_LEVEL and any(other != UNENGAGED_LEVEL and 0 <= t2 - t <= 600
                                                               for t2, other in readings[i + 1:]))]
    return found


def _run_levels(rows):
    """{session: [(start, end, zone, level), ...]}: levels said for a whole run ('mob_level' rows
    naming no monster, from `admin set-level`). Each holds from its time until the session next
    leaves that zone, so rows uploaded after it was said take it too."""
    found = defaultdict(list)
    said = [r for r in rows if r.get("kind") == "mob_level" and not r.get("target_id")
            and LEVEL_ZONES.search(r.get("zone") or "") and r.get("t") is not None]
    if not said:
        return found
    for r in said:
        try:
            level = int(str(r.get("detail")).strip())
        except ValueError:
            continue
        away = [x["t"] for x in rows if x.get("session") == r.get("session") and x.get("t") is not None
                and x["t"] > r["t"] and x.get("zone") and x["zone"] != r["zone"]]
        found[r.get("session")].append((r["t"], min(away, default=float("inf")), r["zone"], level))
    for readings in found.values():
        readings.sort()
    return found


def with_levels(rows):
    """rows, each row on a Temenos or Apollyon monster whose level is known carrying it as a flag
    ('lv135'): the monster's /check at or before the row, else the level said for its run (admin
    set-level), else its first /check after the row (a monster is usually checked once it's
    engaged, after the first hits). A /check more than an hour away doesn't count."""
    levels, run_levels = _levels(rows), _run_levels(rows)
    if not levels and not run_levels:
        return list(rows)
    out = []
    for r in rows:
        if not r.get("target_id") or not LEVEL_ZONES.search(r.get("zone") or ""):
            out.append(r)   # only monsters where the run picks the level
            continue
        readings = levels.get((r.get("session"), r.get("target_id")))
        flags = [f for f in split_list(r.get("flags")) if not LEVEL_FLAG.match(f)]
        if readings and r.get("t") is not None:
            before = [lv for t, lv in readings if t <= r["t"] and r["t"] - t <= LEVEL_REACH]
            after = [lv for t, lv in readings if t > r["t"] and t - r["t"] <= LEVEL_REACH]
        else:
            before = after = []
        # A /check at or before the row, else what was said for its run, else the monster's next /check.
        run = next((lv for start, end, zone, lv in reversed(run_levels.get(r.get("session"), []))
                    if r.get("t") is not None and start <= r["t"] < end and zone == r.get("zone")), None)
        level = before[-1] if before else run if run is not None else after[0] if after else None
        if level is not None:
            r = dict(r, flags=";".join(sorted(flags + [f"lv{level}"])))
        out.append(r)
    return out
