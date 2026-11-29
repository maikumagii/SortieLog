"""build_report on a fixed run must come out the same as it did before report.build_target was
sped up (caching per set of debuffs, the precomputed Attack fit). The expected report is
report_golden.json, made by the code from before; regenerate it only on purpose:

    python -m tests.test_report_golden
"""

import json
import math
import random
from pathlib import Path

from sortielog.report import build_report

GOLDEN = Path(__file__).with_name("report_golden.json")
BUFFS = ["Valor Minuet V", "Valor Minuet IV", "Honor March", "Chaos Roll 11", "Chaos Roll 11+CC", "Aria of Passion",
         "Geo-Fury+Bolster", "Berserk", "Haste", "Food", "Sword Madrigal", "Hunter's Roll 9", "Victory March"]
# One Dia only: with two, which one Light Shot upgrades depends on set order, which varies by process.
DEBUFFS = ["Dia II", "Frailty", "Indi-Frailty+EA", "Box Step", "Distract III", "Distract III+Saboteur", "Torpor",
           "Geo-Torpor+Bolster", "Light Shot", "Quick Step", "Defense Down", "Slow", "Feint", "Evasion Down", "Angon"]


def fixed_run(n=3000, seed=7):
    rnd = random.Random(seed)
    rows, mob = [], 1
    buffs, status = rnd.sample(BUFFS, 6), rnd.sample(DEBUFFS, 3)
    for i in range(n):
        if i % 150 == 0:
            mob += 1
        if rnd.random() < 0.03:
            buffs = rnd.sample(BUFFS, rnd.randint(3, 8))
        if rnd.random() < 0.05:
            status = rnd.sample(DEBUFFS, rnd.randint(0, 5))
        attack = 1500 + 120 * ("Valor Minuet V" in buffs) + 100 * ("Honor March" in buffs)
        attack = int(attack * (1 + 0.3 * ("Chaos Roll 11" in buffs) + 0.5 * ("Geo-Fury+Bolster" in buffs)))
        kind = rnd.choices(["melee", "melee_miss", "ws", "state"], [70, 10, 8, 2])[0]
        row = {"kind": kind, "is_me": 1, "actor": "Kalali", "target": "Locus Dire Bat" if mob % 3 else "Locus Wivre",
               "target_id": mob, "session": "s", "seq": i, "t": 1000.0 + i * 0.7,
               "hand": None if kind == "ws" else rnd.choice([0, 1]),
               "damage": rnd.randint(200, 600) if kind == "melee" else None, "attack": attack + rnd.randint(-20, 20),
               "accuracy": 1300 + rnd.randint(-30, 30) + 40 * ("Sword Madrigal" in buffs),
               "acc_sub": 1200 + rnd.randint(-30, 30), "weapon": "Dagger", "mob_status": ";".join(status),
               "buffs": ";".join(buffs), "gear": rnd.choice(["g1", "g2"]), "zone": "Outer Ra'Kaznar", "job": "DNC/SAM"}
        if kind == "ws":
            row.update(ws=rnd.choice(["Ruthless Stroke", "Rudra's Storm", "Aeolian Edge"]), attack=attack + 600,
                       damage=rnd.randint(20000, 99999), tp=rnd.randint(1000, 3000))
        rows.append(row)

    def measured(tags, key, low, high):
        out = {}
        for tag in tags:
            seen = sorted(({"tag": tag, "mob": m, "start": 1000 + (m - 2) * 105 + k * 40, "n": 30, key: rnd.uniform(low, high)}
                           for m in range(2, mob + 1) for k in range(rnd.randint(0, 2))), key=lambda a: a["start"])
            for a in seen:
                a["end"] = a["start"] + 30
            out[tag] = {"strongest": min(a[key] for a in seen), "weakest": max(a[key] for a in seen), "applications": seen}
        return out

    profile = {"target": "Locus Dire Bat", "def": 1322.5, "def_low": 1300, "def_high": 1340, "def_confidence": 95,
               "def_status": "estimate", "eva": 1200.0, "eva_max": None, "eva_status": "estimate", "level_diff": 0,
               "confident": False, "def_effects": {"Dia II": -15.8, "Box Step": -13.0},
               "eva_effects": {"Torpor": -60.0, "Quick Step": -20.0, "Feint": -150.0}, "base_includes": ["Angon"],
               "flagged": {"Kalali": [{"kind": "EVA", "reason": "their Accuracy looks stale"}]},
               "def_variable": measured(["Frailty", "Indi-Frailty+EA"], "pct", -30, -10),
               "eva_variable": measured(["Distract III", "Distract III+Saboteur"], "offset", -300, -100)}
    # The other monster: DEF not known yet, Evasion only as an upper bound.
    other = {"target": "Locus Wivre", "def": None, "def_status": "need more hits", "eva": None, "eva_max": 1100.0,
             "eva_effects": {"Torpor": -55.0}}
    return rows, {"Locus Dire Bat": profile, "Locus Wivre": other}


def _rounded(value):
    """Floats to 9 significant figures: the Attack fit sums in set order, which varies by process
    in the last bits."""
    if isinstance(value, float):
        return float(f"{value:.9g}") if math.isfinite(value) else value
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_rounded(v) for v in value]
    return value


def report():
    rows, profiles = fixed_run()
    return _rounded(json.loads(json.dumps(build_report(rows, profiles))))


def test_report_on_a_fixed_run_is_unchanged():
    assert report() == json.loads(GOLDEN.read_text())


if __name__ == "__main__":
    GOLDEN.write_text(json.dumps(report(), indent=1, sort_keys=True) + "\n")
