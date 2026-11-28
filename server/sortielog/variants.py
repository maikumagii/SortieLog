"""Monsters that share a name but not their stats get separate targets:

- Variant flags you set in game before the fight (`//slog flag hard`, `//slog flag v25`): flags
  named `hard`, `normal` or `v<number>` become "Aminon [hard]", "Ironclad Pulverizer [v25]".
- Zone: a name seen in more than one zone gets the zone appended ("Locus Dire Bat @ Qufim Island"),
  since the same monster family has different levels in different areas.

The addon builds the same label to look up the in-game profile.
"""

import re
from collections import defaultdict

from .schema import split_list

VARIANT_FLAG = re.compile(r"^(hard|normal|v\d{1,2})$", re.I)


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
