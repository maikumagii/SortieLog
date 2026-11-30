"""How strong the party's buffs on you were, and what gear that points to.

Attack works as (base + flat Attack) x (1 + the sum of Attack % buffs). A Minuet is flat and a
Chaos Roll or Fury is a percentage, so one can't be read on its own while the other is up: a
Minuet measured under Chaos Roll comes out about a third too big. So the Attack you logged in each
set of buffs is fitted all at once:

    fit_attack(rows)   {buff: ("flat", Attack) or ("pct", percent)} for the buffs that came and
                       went while everything else stayed the same

and each fitted value is matched to the gear that would give it, with bg-wiki's numbers:

    song_tier(name, stat, value)     Song+ for a Minuet, Madrigal or Honor March
    roll_tier(label, percent)        Phantom Roll+ for a Chaos Roll ("Chaos Roll 11+CC")
    fury_tier(label, percent)        the Geomancy+ piece behind a Fury ("Geo-Fury+Bolster")

Buffs the fit doesn't model (Berserk, food, ...) are held fixed: only moments with the same ones up
are compared, so they can't be mistaken for a song or a roll.
"""

import math
import re
from collections import defaultdict
from functools import lru_cache
from statistics import median

from .model import nelder_mead
from .schema import split_list

# Songs: (stat, potency with no Song+ gear, potency at the most Song+ gear, that most Song+,
# the most merits and job points add on top). bg-wiki: each Song+ adds 10% of the base.
SONG_TIERS = {
    ("Valor Minuet", "Attack"): (32, 57, 8, 25), ("Valor Minuet II", "Attack"): (64, 115, 8, 25),
    ("Valor Minuet III", "Attack"): (96, 172, 8, 25), ("Valor Minuet IV", "Attack"): (112, 201, 8, 25),
    ("Valor Minuet V", "Attack"): (124, 223, 8, 25),
    ("Sword Madrigal", "Accuracy"): (45, 85, 9, 5), ("Blade Madrigal", "Accuracy"): (60, 114, 9, 5),
    ("Honor March", "Attack"): (168, 232, 4, 0), ("Honor March", "Accuracy"): (42, 58, 4, 0),
}
# Chaos Roll, percent Attack by roll number (bg-wiki, 1024ths): each Phantom Roll+ adds 32/1024,
# a Dark Knight in the party adds 100/1024, and Crooked Cards multiplies it all by 1.2.
CHAOS_ROLL = {1: 6.25, 2: 7.8125, 3: 9.375, 4: 25.0, 5: 10.9375, 6: 12.5, 7: 15.625, 8: 3.125, 9: 17.1875,
              10: 18.75, 11: 31.25}
ROLL_PLUS, ROLL_JOB_BONUS, ROLL_MAX_PLUS = 3.125, 9.765625, 8
CROOKED_CARDS = 1.2   # +20% on the roll it's used on (bg-wiki)

# Each roll's effect at 1-11, what one point of Phantom Roll+ adds, and the bonus when the job it
# names is in the party: bg-wiki's tables (Fighter's page warns its numbers come from an old JP site).
ROLLS = {
    "Samurai Roll": {"stat": "Store TP", "unit": "", "values": [8, 32, 10, 12, 14, 4, 16, 20, 22, 24, 40], "plus": 4, "job": ("Samurai", 10)},
    "Fighter's Roll": {"stat": "Double Attack", "unit": "%", "values": [1, 2, 3, 4, 10, 5, 6, 6, 1, 7, 15], "plus": 1, "job": ("Warrior", 5)},
    "Hunter's Roll": {"stat": "Accuracy", "unit": "", "values": [10, 13, 15, 40, 18, 20, 25, 5, 28, 30, 50], "plus": 5, "job": ("Ranger", 15)},
    "Rogue's Roll": {"stat": "Critical Hit Rate", "unit": "%", "values": [1, 2, 3, 4, 10, 5, 6, 7, 1, 8, 14], "plus": 1, "job": ("Thief", 5)},
    "Tactician's Roll": {"stat": "Regain", "unit": "", "values": [10, 10, 10, 10, 30, 10, 10, 0, 20, 20, 40], "plus": 2, "job": None},
    "Allies' Roll": {"stat": "Skillchain Damage", "unit": "%", "values": [2, 3, 20, 5, 7, 9, 11, 13, 15, 1, 25], "plus": 1, "job": None},
    "Chaos Roll": {"stat": "Attack", "unit": "%", "values": [CHAOS_ROLL[n] for n in range(1, 12)], "plus": ROLL_PLUS, "job": ("Dark Knight", ROLL_JOB_BONUS)},
    "Wizard's Roll": {"stat": "Magic Attack Bonus", "unit": "", "values": [4, 6, 8, 10, 25, 12, 14, 17, 2, 20, 30], "plus": 2, "job": ("Black Mage", 10)},
    "Warlock's Roll": {"stat": "Magic Accuracy", "unit": "", "values": [10, 13, 15, 40, 18, 20, 25, 5, 28, 30, 50], "plus": 5, "job": ("Red Mage", 15)},
}
# Song multipliers, applied after merits and job points: Marcato on the next song, Soul Voice on
# every song cast while it's up.
SONG_BOOST = {"SV": 2.0, "Marcato": 1.5}
# Fury, percent Attack at capped Geomancy skill, and the Geomancer's best Geomancy+ piece.
FURY_BASE = 34.7
FURY_GEAR = [(0.0, "no Geomancy+ gear"), (8.1, "Eminent Bell"), (13.5, "Dunna or Nepote Bell"),
             (16.2, "Bagua Charm +1"), (18.9, "Bagua Charm +2"), (27.0, "Idris")]
GEO_ONLY = {"Bagua Charm +1", "Bagua Charm +2"}   # bg-wiki lists these for Indi-Fury only

FLAT = (r"^Valor Minuet", r"^Honor March")
PCT = (r"^Chaos Roll", r"Fury", r"^Attack Boost$")
MIN_ROWS = 5   # logged moments a set of buffs needs before its Attack is used


@lru_cache(maxsize=4096)
def _modelled(name):
    if any(re.search(p, name) for p in FLAT):
        return "flat"
    if any(re.search(p, name) for p in PCT):
        return "pct"
    return None


def fit_attack(rows):
    """{buff: (kind, value)}: each flat buff's Attack and each % buff's percent, fitted together
    over every set of buffs you logged Attack in. Only buffs seen both up and down with the rest
    of your buffs, gear and weapon unchanged are fitted."""
    states = defaultdict(list)
    for r in rows:
        if r.get("buffs") is not None and r.get("attack"):
            states[(frozenset(split_list(r["buffs"])), r.get("gear"), r.get("weapon"))].append(r["attack"])
    cells = []   # (baseline, modelled buffs up, median Attack, moments)
    for (buffs, gear, weapon), values in states.items():
        if len(values) < MIN_ROWS:
            continue
        mine = frozenset(b for b in buffs if _modelled(b))
        cells.append(((gear, weapon, buffs - mine), mine, median(values), len(values)))

    # Keep only buffs seen both up and down within one baseline, and baselines with more than one
    # set of buffs; repeat until nothing more drops out.
    while True:
        by_base = defaultdict(list)
        for c in cells:
            by_base[c[0]].append(c[1])
        toggled = {b for sets in by_base.values() for b in set().union(*sets) if any(b not in s for s in sets)}
        kept = [c for c in cells if c[1] <= toggled and len(by_base[c[0]]) > 1]
        if len(kept) == len(cells):
            break
        cells = kept
    if not cells:
        return {}
    bases = sorted({c[0] for c in cells}, key=repr)
    buffs = sorted({b for c in cells for b in c[1]})
    base_index = {b: i for i, b in enumerate(bases)}
    buff_index = {b: len(bases) + i for i, b in enumerate(buffs)}

    # Each cell's places in theta, worked out once: the loss runs thousands of times. Same sums in
    # the same order as before, so the fit comes out exactly the same.
    terms = [(base_index[base], tuple(buff_index[b] for b in mine if _modelled(b) == "flat"),
              tuple(buff_index[b] for b in mine if _modelled(b) == "pct"), math.log(attack), n)
             for base, mine, attack, n in cells]
    log = math.log

    def loss(theta):
        total = 0.0
        at = theta.__getitem__
        for base, flats, pcts, log_attack, n in terms:
            flat = theta[base] + sum(map(at, flats))
            pct = sum(map(at, pcts)) / 100
            model = flat * (1 + pct)
            if model <= 0 or 1 + pct <= 0:
                return 1e12
            total += n * (log_attack - log(model)) ** 2
        return total

    start = [min(a for b, _, a, _ in cells if b == base) for base in bases] + \
            [100.0 if _modelled(b) == "flat" else 15.0 for b in buffs]
    steps = [50.0] * len(bases) + [30.0 if _modelled(b) == "flat" else 5.0 for b in buffs]
    point, _ = nelder_mead(loss, start, steps, iters=3000)
    point, _ = nelder_mead(loss, point, [s / 10 for s in steps], iters=3000)
    return {b: (_modelled(b), point[buff_index[b]]) for b in buffs}


def accuracy_gain(rows, name):
    """What a buff added to Accuracy: logged Accuracy with it up against the same buffs, gear and
    weapon without it. Accuracy has no % buffs worth modelling here."""
    states = defaultdict(list)
    for r in rows:
        if r.get("buffs") is not None and r.get("accuracy") is not None:
            states[(frozenset(split_list(r["buffs"])), r.get("gear"), r.get("weapon"))].append(r["accuracy"])
    total, weight = 0.0, 0
    for (buffs, gear, weapon), values in states.items():
        if name in buffs and (buffs - {name}, gear, weapon) in states:
            without = states[(buffs - {name}, gear, weapon)]
            n = min(len(values), len(without))
            total += (median(values) - median(without)) * n
            weight += n
    return total / weight if weight else None


def song_tier(name, stat, value):
    """The Song+ that fits a song's measured value: {likely, low, high, note} or None.
    Merits and job points add a flat amount on top, so 'likely' assumes they're maxed and
    low-high is every Song+ that fits with any amount of them."""
    tier = SONG_TIERS.get((name.split("+")[0], stat))
    if tier is None or value is None:
        return None
    boost = max([SONG_BOOST[m] for m in name.split("+")[1:] if m in SONG_BOOST] or [1.0])
    value /= boost
    base, top, most, extra = tier
    potency = [base + (top - base) * k / most for k in range(most + 1)]
    slack = max(3.0, 0.03 * value)
    fits = [k for k, p in enumerate(potency) if p - slack <= value <= p + extra + slack]
    likely = min(range(most + 1), key=lambda k: abs(value - potency[k] - extra))
    if not fits:
        return {"likely": None, "note": f"doesn't match any Song+ (0 to {most} gives {base} to {top + extra})"}
    note = ", ".join(filter(None, ["merits and job points assumed maxed" if extra else "",
                                   f"divided by {boost:g} for {name.split('+', 1)[1]}" if boost != 1 else ""]))
    return {"likely": likely if likely in fits else fits[-1], "low": fits[0], "high": fits[-1], "note": note}


def roll_tier(label, percent):
    """Phantom Roll+ behind a Chaos Roll: label is the buff as the addon names it, 'Chaos Roll 11'
    or 'Chaos Roll 11+CC'. {likely, job_bonus, low, high} or None without a roll number."""
    found = re.match(r"^Chaos Roll (\d+)(\+CC)?", label)
    if not found or percent is None or int(found.group(1)) not in CHAOS_ROLL:
        return None
    number, crooked = int(found.group(1)), CROOKED_CARDS if found.group(2) else 1.0
    options = [(abs((CHAOS_ROLL[number] + ROLL_PLUS * plus + ROLL_JOB_BONUS * job) * crooked - percent), plus, job)
               for plus in range(ROLL_MAX_PLUS + 1) for job in (0, 1)]
    options.sort()
    close = [o for o in options if o[0] <= ROLL_PLUS * crooked / 2 + 0.5]
    best = options[0]
    if not close:
        return {"likely": None, "note": "doesn't match any Phantom Roll+ for that number"}
    return {"likely": best[1], "job_bonus": bool(best[2]), "low": min(o[1] for o in close),
            "high": max(o[1] for o in close)}


def fury_scale(label):
    """(multiplier, gear counts) for a Fury as cast: Bolster doubles it; otherwise Blaze of Glory
    (+50%) and Ecliptic Attrition (+25%) add up (assumed: bg-wiki doesn't say how they combine).
    Entrusted, neither Bolster nor the Geomancer's gear applies."""
    mods = set(label.split("+")[1:])
    if "Entrust" in mods:
        return 1.0, False
    if "Bolster" in mods:
        return 2.0, True
    return 1 + 0.5 * ("BoG" in mods) + 0.25 * ("EA" in mods), True


def fury_tier(label, percent):
    """The Geomancy+ piece that fits a Fury's measured percent: {likely, note} or None."""
    if percent is None or "Fury" not in label:
        return None
    scale, gear_counts = fury_scale(label)
    pieces = [(g, name) for g, name in FURY_GEAR if gear_counts or g == 0]
    if label.startswith("Geo-"):
        pieces = [(g, name) for g, name in pieces if name not in GEO_ONLY]
    best = min(pieces, key=lambda p: abs((FURY_BASE + p[0]) * scale - percent))
    expected = (FURY_BASE + best[0]) * scale
    if abs(expected - percent) > 4:
        return {"likely": None, "note": f"doesn't match capped skill with any Geomancy+ piece ({expected:.1f}% is closest)"}
    return {"likely": best[1], "expected": expected, "note": "assumes capped Geomancy skill"}


# Aria of Passion: physical damage limit by its total song bonus (bg-wiki, +2 to +7). Only
# Loughnashade can sing it (+2, +3 or +4 by its stage), plus the Moonbow Whistle (+3 for the +1);
# no armor adds to it.
ARIA_PDL = {2: 15.6, 3: 16.9, 4: 18.2, 5: 19.5, 6: 20.8, 7: 22.1}
LOUGHNASHADE = (2, 3, 4)


def aria_range(honor=None, minuet=None):
    """(low, high, why): the PDL an Aria of Passion is most likely giving, in percent.

    honor: the Song+ Honor March fitted to. Marsyas adds nothing to it, so that's the singer's
    gear without the instrument: +4 means the Moonbow Whistle +1 (+3) and an armor piece (+1);
    +3 means one of those is missing, so the whistle is +2 or +3. With no Honor March to go by,
    the whistle is taken as the +1 (+3).
    minuet: the Song+ a Minuet fitted to. Less the gear Honor March shows, that's the instrument;
    +4 there can only be a Loughnashade at its last stage."""
    whistle, why = (3,), "Moonbow Whistle +1 assumed"
    if honor is not None:
        whistle = tuple(w for w in (honor - 1, honor) if 0 <= w <= 3) or (3,)
        why = f"Honor March fits Song+{honor}"
    stage = LOUGHNASHADE
    if minuet is not None and honor is not None and minuet - honor == 4:
        stage, why = (4,), why + f", and Minuet's Song+{minuet} needs a +4 instrument"
    bonuses = [min(max(s + w, 2), 7) for s in stage for w in whistle]
    return ARIA_PDL[min(bonuses)], ARIA_PDL[max(bonuses)], why
