"""A player's run, benchmarked against what's known about each monster.

The point: twenty swings can't tell you whether you're at the hit cap, and neither can a handful
of weapon skills tell you whether you reached the pDIF cap. But the server knows each monster's
DEF and EVA from thousands of hits, and the addon logs your Attack and Accuracy with every hit.
So every suggestion here comes from arithmetic on those two (your logged stats against the
monster's profile, with the debuffs that were up at that moment), never from counting misses
or eyeballing damage in one run. The observed numbers are shown next to it only as a check.

build_report(rows, profiles) takes one player's rows for one session (their own hits, weapon
skills and status rows, plus party actions for Dia) and returns per-monster sections:
weapon skills, melee, accuracy per hand, and plain-language suggestions.
"""

import math
from collections import Counter, defaultdict
from statistics import median

from .advice import CAP_MARGIN, DEFAULT_MODES, MAGIC_WS, _matches, defense_now
from .events import classify
from .foods import foods_eaten
from .conditions import conditions, fight_support, group_damage, group_support, healed_during
from .estimate import HIT_CAP, HIT_FLOOR, RATIO_CAP, WEAPON_CLASS
from .model import (DEF_PATTERNS, DOT_SECONDS, FILL_WINDOW, PDIF_CAP, eva_offset, fill_accuracy, infer_cast_debuffs,
                    relevant_tags)
from .party import PARTY_KINDS as LANDED, measure, people
from .schema import split_list
from .variants import target_label, with_levels

DAMAGE_CAP = 99999
MIN_SAMPLES = 5        # a section needs this many logged hits to say anything
MOSTLY = 0.8           # share of hits at (or below) the cap for a flat verdict
Z99 = 2.576
CHECK_SWINGS = 100     # observed hit rate is compared with the expected one from this many swings
REPORT_KINDS = ["ws", "ws_miss", "party_melee", "party_damage", "melee", "melee_miss", "state", "party_action", "food",
                "party_taken", "party_heal", "status_on", "status_off", "mob_level"] + LANDED


def _quantile(values, q):
    ordered = sorted(values)
    if not ordered:
        return None
    pos = q * (len(ordered) - 1)
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def _wilson(hits, n, z=Z99):
    if not n:
        return None, None
    p = hits / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(centre - half, 0.0) * 100, min(centre + half, 1.0) * 100


def _round_to(value, step):
    return int(math.ceil(value / step) * step)


class _Variable:
    """The measured strength of a variable debuff (Frailty, Distract III) at a row: the
    application on that monster covering that moment, or None if that one wasn't measured.
    One per profile and kind ('def' or 'eva'), with the applications split by monster once."""

    def __init__(self, profile, kind="def"):
        self.key = "pct" if kind == "def" else "offset"
        self.by_tag = {}
        for tag, seen in ((profile or {}).get(f"{kind}_variable") or {}).items():
            if seen:
                by_mob = self.by_tag[tag] = defaultdict(list)
                for found in seen["applications"]:   # oldest first, as stored
                    by_mob[found.get("mob")].append(found)

    def __call__(self, tag, row):
        by_mob = self.by_tag.get(tag)
        if by_mob is None or row.get("t") is None:
            return None
        t = row["t"]
        for found in by_mob.get(row.get("target_id"), ()):
            if found["start"] - 60 <= t <= found["end"] + 60:
                return found[self.key]
        return None

    def at(self, row, tags):
        """(tag, strength) for each of tags a measurement could cover: with the tags themselves,
        all that a row's DEF or Evasion depends on."""
        return tuple((tag, self(tag, row)) for tag in tags if tag in self.by_tag)


def _attack_sample(row, profile, correction, aria=None, variable=None, memo=None):
    """aria: (low, high) PDL an Aria of Passion is likely giving, counted when it's up on this row.
    variable: a _Variable for profile's DEF. memo: a dict shared by one monster's rows, so DEF is
    worked out once per set of debuffs (and variable strengths) instead of once per row."""
    weapon_class = WEAPON_CLASS.get(row.get("weapon") or "", "1h")
    variable = variable or _Variable(profile)
    memo = {} if memo is None else memo
    tags = split_list(row.get("mob_status"))
    key = (row.get("mob_status"), variable.at(row, tags))
    if key not in memo:
        memo[key] = defense_now(profile, tags, lambda tag: variable(tag, row))
    defense, unmeasured = memo[key]
    unmeasured = list(unmeasured)
    cap, cap_ratio = PDIF_CAP.get(weapon_class, 3.25), RATIO_CAP.get(weapon_class, 3.625)
    ratio = row["attack"] / defense - correction
    need = (cap_ratio + correction) * defense
    if ratio >= cap_ratio * (1 + CAP_MARGIN):
        where = "capped"
    elif ratio <= cap_ratio * (1 - CAP_MARGIN):
        where = "below"
    else:
        where = "edge"
    worn = row.get("gear_pdl")   # damage limit listed on the set this hit was made in
    return {"attack": row["attack"], "defense": defense, "need": need, "short": need - row["attack"], "where": where,
            "pdl": max((ratio - 0.375) / cap - 1, 0.0) * 100, "set_pdl": worn,
            # Attack it would take for every point of that damage limit to count.
            "full": None if worn is None else (cap * (1 + worn / 100) + 0.375 + correction) * defense - row["attack"],
            "def_cut": max(1 - row["attack"] / need, 0.0) * 100,
            **_with_aria(row, aria, worn, cap, correction, defense),
            "context": ", ".join(sorted(relevant_tags(row, DEF_PATTERNS))) or "no DEF debuffs",
            "unmeasured": unmeasured, "damage": row.get("damage"), "ws": row.get("ws")}


def _with_aria(row, aria, worn, cap, correction, defense):
    """Aria of Passion's likely PDL on this row, and the Attack it'd take for it and the gear's
    PDL all to count: {"aria": (low, high), "full_aria": (with the low, with the high)}."""
    if not aria or not any(b.startswith("Aria of Passion") for b in split_list(row.get("buffs"))):
        return {"aria": None, "full_aria": None}
    need = lambda pdl: (cap * (1 + ((worn or 0) + pdl) / 100) + 0.375 + correction) * defense - row["attack"]
    return {"aria": (aria[0], aria[1]), "full_aria": (need(aria[0]), need(aria[1]))}


def _attack_section(samples):
    """How a set of hits (weapon skills, or melee swings) sat against the pDIF cap."""
    n = len(samples)
    if n < MIN_SAMPLES:
        return {"n": n, "verdict": "few"}
    below = [s for s in samples if s["where"] == "below"]
    capped = [s for s in samples if s["where"] == "capped"]
    out = {"n": n, "below": len(below), "capped": len(capped), "edge": n - len(below) - len(capped),
           "attack": median(s["attack"] for s in samples), "need": median(s["need"] for s in samples),
           "defense": median(s["defense"] for s in samples)}
    if below:
        out.update(short=median(s["short"] for s in below), short_low=_quantile([s["short"] for s in below], 0.1),
                   short_high=_quantile([s["short"] for s in below], 0.9),
                   def_cut=median(s["def_cut"] for s in below))
    if capped:
        # The lowest tenth: PDL up to this much paid off on nearly every capped hit.
        out.update(pdl=median(s["pdl"] for s in capped), pdl_floor=_quantile([s["pdl"] for s in capped], 0.1))
    worn = [s for s in samples if s["set_pdl"] is not None]
    if len(worn) >= MOSTLY * n:   # what the gear lists, when nearly every hit says which set it was made in
        out.update(set_pdl=median(s["set_pdl"] for s in worn), full=median(s["full"] for s in worn))
    sung = [s for s in samples if s["aria"]]
    if len(sung) >= MOSTLY * n:   # Aria of Passion up on nearly every hit
        out.update(aria=list(sung[0]["aria"]), full_aria=[median(s["full_aria"][0] for s in sung),
                                                          median(s["full_aria"][1] for s in sung)])
    if len(below) >= MOSTLY * n:
        out["verdict"] = "below"
    elif len(capped) >= MOSTLY * n:
        out["verdict"] = "capped"
    elif len(below) + len(capped) < 0.5 * n:
        out["verdict"] = "edge"
    else:
        out["verdict"] = "mixed"
    return out


def _contexts(samples):
    """The same hits split by which DEF debuffs were up: what each combination did to the cap."""
    groups = defaultdict(list)
    for s in samples:
        groups[s["context"]].append(s)
    out = []
    for label, group in groups.items():
        if len(group) < MIN_SAMPLES:
            continue
        below = sum(1 for s in group if s["where"] == "below")
        capped = sum(1 for s in group if s["where"] == "capped")
        out.append({"context": label, "n": len(group), "defense": median(s["defense"] for s in group),
                    "need": median(s["need"] for s in group), "attack": median(s["attack"] for s in group),
                    "below": below, "capped": capped})
    return sorted(out, key=lambda c: -c["n"])


def _hand_section(samples, swings, hits, weapon_class, hand, basis):
    cap = HIT_CAP.get(weapon_class, 95.0) if hand == "main" else 95.0
    out = {"hand": hand, "n": len(samples), "cap": cap, "basis": basis, "swings": swings, "hits": hits}
    if swings:
        low, high = _wilson(hits, swings)
        out.update(observed=hits / swings * 100, observed_low=low, observed_high=high)
    if len(samples) < MIN_SAMPLES:
        out["verdict"] = "few"
        return out
    rates = [min(max(75 + (acc - eva) / 2 - shift, HIT_FLOOR), cap) for acc, eva, shift in samples]
    shorts = [eva + 2 * (cap - 75 + shift) - acc for acc, eva, shift in samples]
    under = [s for s in shorts if s > 0]
    over = [-s for s in shorts if s <= 0]
    out.update(accuracy=median(acc for acc, _, _ in samples), evasion=median(eva for _, eva, _ in samples),
               expected=sum(rates) / len(rates), at_cap=len(over))
    if under:
        out.update(short=median(under), short_high=_quantile(under, 0.9))
    if over:
        out["spare"] = _quantile(over, 0.1)   # spare on nearly every swing, not just the best-buffed ones
    out["verdict"] = "capped" if len(over) >= MOSTLY * len(shorts) else ("short" if len(under) >= MOSTLY * len(shorts)
                                                                        else "mixed")
    # The check: with enough swings, the observed rate should sit near the expected one.
    if swings >= CHECK_SWINGS and not (out["observed_low"] - 1 <= out["expected"] <= out["observed_high"] + 1):
        out["mismatch"] = True
    return out


def _fmt(value):
    return f"{value:,.0f}"


def _attack_suggestions(kind, section, ws_stats, modes):
    """kind: 'ws' or 'melee'."""
    what = "Weapon skills" if kind == "ws" else "Melee hits"
    n = section.get("n", 0)
    if section["verdict"] == "few":
        return []
    out = []
    if section["verdict"] in ("below", "mixed", "edge") and section.get("below"):
        short = _round_to(section["short"], 10)
        text = (f"{section['below']} of {n} landed below the pDIF cap: about {_fmt(short)} Attack short "
                f"(you had {_fmt(section['attack'])}, the cap needed {_fmt(section['need'])}). "
                f"Damage limit (PDL) did nothing on those hits.")
        if section.get("set_pdl"):
            text += f" The set you made them in lists {section['set_pdl']:.0f}% PDL on its gear, and none of it counted."
        if section.get("aria"):
            low, high = section["aria"]
            text += f" Aria of Passion's PDL (likely {low:.1f}–{high:.1f}%) didn't count either."
        fix = f"Add about {_fmt(short)} Attack, or lower its DEF by another {section['def_cut']:.0f}%."
        if kind == "ws":
            fix += " If you can't, trade the PDL in your weapon skill set for Attack or WSD."
        # Melee below the cap is the normal state of a TP set, so it's a note, not a to-do.
        item = {"area": kind, "level": "warn" if kind == "ws" else "info",
                "title": f"{what}: about {_fmt(short)} Attack under the cap", "text": text,
                "fix": fix if kind == "ws" else "That's normal for a TP set. Just don't spend TP slots on PDL against this monster."}
        if kind == "ws" and section["verdict"] == "below":
            item["command"] = f"gs c set WeaponskillMode {modes['below']}"
        out.append(item)
    if section["verdict"] in ("capped", "mixed") and section.get("capped"):
        pdl = section["pdl_floor"]
        text = (f"{section['capped']} of {n} were at the pDIF cap. Up to {section['pdl']:.0f}% PDL counted on a "
                f"typical one (at least {pdl:.0f}% on nearly all), gear and buffs together.")
        fix = "More Attack adds nothing here. PDL past that amount is wasted too: spend those slots on WSD or stats."
        worn = section.get("set_pdl")
        if section.get("aria"):
            # Aria's PDL counts toward the cap like gear's: what's left to fill is for the gear.
            low, high = section["aria"]
            short_low, short_high = (max(v, 0) for v in section["full_aria"])
            text += f" Aria of Passion was up, likely giving {low:.1f}–{high:.1f}% of that."
            if short_high > 0:
                gear = f"your set's {worn:.0f}% and " if worn else ""
                fix = (f"About {_fmt(_round_to(short_low, 10))}–{_fmt(_round_to(short_high, 10))} more Attack would make "
                       f"{gear}Aria's all count. Otherwise trade the spare PDL for WSD or stats.")
            else:
                fix = "More Attack adds nothing here: your set's PDL and Aria's both count in full."
            worn = None   # said above, with Aria included
        if worn is not None and worn > section["pdl"] + 1:
            text += (f" The set you made them in lists {worn:.0f}% on its gear alone, so about {worn - section['pdl']:.0f}% of it "
                     f"went unused.")
            fix = (f"About {_fmt(_round_to(round(max(section['full'], 0), 3), 10))} more Attack would make all of it count. "
                   f"Otherwise trade the spare PDL for WSD or stats.")
        elif worn is not None:
            text += (f" The set you made them in lists {worn:.0f}% on its gear, and all of it counted"
                     + (f", with room for about {section['pdl'] - worn:.0f}% more." if section["pdl"] - worn >= 1 else "."))
            fix = "More Attack adds nothing here. More PDL still pays, up to the amount above; augments, traits and songs count toward it too."
        item = {"area": kind, "level": "good", "title": f"{what}: at the pDIF cap, up to {section['pdl']:.0f}% PDL useful",
                "text": text, "fix": fix}
        if kind == "ws" and section["verdict"] == "capped":
            item["command"] = f"gs c set WeaponskillMode {modes['capped']}"
        out.append(item)
    if section["verdict"] == "edge":
        out.append({"area": kind, "level": "info", "title": f"{what}: right at the pDIF cap",
                    "text": f"Most of {n} sat within 3% of the cap ({_fmt(section['attack'])} Attack against "
                            f"{_fmt(section['need'])} needed). Either weapon skill set is close to as good.",
                    "fix": ""})
    if kind == "ws" and ws_stats and ws_stats["damage_capped"] >= 0.2 * ws_stats["n"]:
        out.append({"area": "ws", "level": "info",
                    "title": f"{ws_stats['damage_capped']} of {ws_stats['n']} weapon skills hit 99,999",
                    "text": "Those can't go higher. Anything that only adds damage is wasted on them.", "fix": ""})
    return out


def _hand_suggestion(section):
    hand = "Hand-to-Hand" if section.get("both") else "Main hand" if section["hand"] == "main" else "Off hand"
    upper = section["basis"] == "upper bound"
    if section["verdict"] == "few":
        return None
    seen = ""
    if section.get("swings"):
        seen = (f" You hit {section['hits']:,} of {section['swings']:,} swings ({section['observed']:.0f}%); that count "
                f"alone only narrows it to {section['observed_low']:.0f}-{section['observed_high']:.0f}%.")
    if section["verdict"] == "capped":
        spare = int(section.get("spare") or 0)
        least = "at least " if upper else "about "
        text = (f"Your {_fmt(section['accuracy'])} Accuracy keeps it at its {section['cap']:.0f}% cap, "
                f"with {least}{_fmt(spare)} to spare.{seen}")
        fix = f"You can trade up to {_fmt(spare)} Accuracy for something else." if spare >= 10 else ""
        return {"area": "acc", "level": "good", "title": f"{hand}: hit rate capped, {least}{_fmt(spare)} Accuracy spare",
                "text": text, "fix": fix}
    short = _round_to(section["short"], 1)
    most = "at most " if upper else ""
    text = (f"Expected {section['expected']:.0f}% from your {_fmt(section['accuracy'])} Accuracy against its "
            f"{'at most ' if upper else ''}{_fmt(section['evasion'])} Evasion; the cap is {section['cap']:.0f}%.{seen}")
    return {"area": "acc", "level": "warn", "title": f"{hand}: {most}{_fmt(short)} more Accuracy reaches the cap",
            "text": text, "fix": f"Add {most}{_fmt(short)} Accuracy {'' if section.get('both') else 'on that hand '}to stop missing."}


def zone_split(profiles):
    """Monster names with a profile per zone, whose cards are split by zone."""
    return {name.split(" @ ")[0].split(" [")[0] for name in profiles if " @ " in name}


# A hit's Dia is the latest cast within its duration before it, and its filled-in Accuracy the
# nearest reading within FILL_WINDOW, so a row can only be changed by rows this close in time.
REACH = max(FILL_WINDOW, max(DOT_SECONDS.values()))


def _rebuilt(raw):
    """raw with Dia rebuilt from casts and Accuracy filled in (one row out per row in, same order)."""
    rows, _ = infer_cast_debuffs(list(raw))
    rows, _ = fill_accuracy(rows)
    return rows


def prepare_run(rows, profiles, foods=None, gear_pdl=None):
    """The part of a run's report every section shares: the rows with Dia rebuilt from casts and
    Accuracy filled in, split by monster. rows: one uploader's rows for one run (REPORT_KINDS),
    oldest first. foods: {name: {"stats"}} from the store. gear_pdl: {gear signature: damage
    limit listed on that set}, so each hit knows what the set it was made in carries."""
    raw = with_levels(rows)   # a checked monster's level, as a variant flag
    return _finish(raw, _rebuilt(raw), zone_split(profiles), foods, gear_pdl)


def extend_run(prep, new_rows, profiles, foods=None, gear_pdl=None):
    """prepare_run(the rows prep was made from + new_rows), without going over the whole run
    again: only the new rows, and the rows near them in time that they can change, are rebuilt.
    None when the monster profiles split monsters differently now, so it has to start over."""
    multi = zone_split(profiles)
    if multi != prep["multi"] or any(r.get("kind") == "mob_level" for r in new_rows):
        return None   # (a new /check can relabel rows already prepared)
    old = len(prep["raw"])
    raw = prep["raw"] + with_levels(prep["raw"] + list(new_rows))[old:]
    rows = list(prep["rows"])
    times = [r["t"] for r in new_rows if r.get("t") is not None]
    low, high = (min(times) - REACH, max(times) + REACH) if times else (math.inf, -math.inf)
    # Rows near the new ones, with everything within REACH of them for the rebuild to read.
    near = [i for i, r in enumerate(raw) if i >= old or (r.get("t") is not None and low - REACH <= r["t"] <= high + REACH)]
    rebuilt = _rebuilt([raw[i] for i in near])
    rows += [None] * len(new_rows)
    for i, row in zip(near, rebuilt):
        if i >= old or low <= raw[i]["t"] <= high:
            rows[i] = row
    return _finish(raw, rows, multi, foods, gear_pdl)


# What the party's own rows say was fought: weapon skills (anyone's), the others' melee and other
# damage, and damage taken from a monster.
PARTY_KINDS = ("ws", "ws_miss", "party_melee", "party_damage", "party_taken")


def _finish(raw, rows, multi, foods, gear_pdl):
    eaten = foods_eaten(rows, foods or {})
    for row in rows:
        row["gear_pdl"] = (gear_pdl or {}).get(row.get("gear"))
    mine = [r for r in rows if r.get("is_me") and r.get("target") and r.get("kind") in ("ws", "melee", "melee_miss", "state")]
    by_target = defaultdict(list)
    for row in mine:
        by_target[target_label(row, multi)].append(row)
    # Monsters only the rest of the party fought (a healer may never hit one): listed, with no card of yours.
    theirs = defaultdict(list)
    for row in rows:
        if row.get("target") and row.get("t") and row.get("kind") in PARTY_KINDS:
            label = target_label(row, multi)
            if label not in by_target:
                theirs[label].append(row)
    # Who and when: from your hits, or from anything of yours when you never hit a monster.
    own = mine or [r for r in rows if r.get("is_me") and r.get("t")]
    head = {}
    if own:
        head = dict(player=Counter(r.get("actor") for r in own).most_common(1)[0][0],
                    job=Counter(r.get("job") for r in own if r.get("job")).most_common(1)[0][0] if any(r.get("job") for r in own) else None,
                    start=min(r["t"] for r in own if r.get("t")), end=max(r["t"] for r in own if r.get("t")),
                    zones=[z for z, _ in Counter(r.get("zone") for r in own if r.get("zone")).most_common()])
    return {"raw": raw, "rows": rows, "mine": mine, "multi": multi, "food": eaten, "by_target": by_target, "theirs": theirs, "head": head}


def run_measured(prep, nearby=()):
    """party.measure over the run, worked out once for all its cards."""
    if "measured" not in prep:
        prep["measured"] = measure(prep["rows"], nearby)
    return prep["measured"]


def run_overview(prep, before=(), nearby=()):
    """Everything about the run that isn't one monster's card: who and when, the food, the group's
    damage, and which monsters there are (with their plain names, as the run list has them)."""
    out = {"rows": len(prep["mine"]), "group": group_damage(prep["rows"], lambda r: target_label(r, prep["multi"])),
           "monsters": [{"target": label, "name": group[0].get("target"),
                         "start": min(r["t"] for r in group if r.get("t")), "end": max(r["t"] for r in group if r.get("t")),
                         "weapon_skills": sum(1 for r in group if r["kind"] == "ws"),
                         "swings": sum(1 for r in group if r["kind"] in ("melee", "melee_miss"))}
                        for label, group in prep["by_target"].items()]}
    out["monsters"] += [{"target": label, "name": group[0].get("target"), "start": min(r["t"] for r in group),
                         "end": max(r["t"] for r in group), "weapon_skills": 0, "swings": 0, "yours": False}
                        for label, group in prep.get("theirs", {}).items()]
    if prep["head"]:
        out["food"] = prep["food"]
        out.update(prep["head"])
        # In a Dynamis or Sortie run, which monsters are bosses, which are trash, and which wave each was in.
        out["support"] = group_support(prep["rows"])
        out["fights"] = fight_support(prep["rows"], lambda r: target_label(r, prep["multi"]))
        out["event"] = classify((prep["head"].get("zones") or [None])[0], out["monsters"])
        # The party's jobs, who cast what on you, and what your Attack said about it.
        measured = run_measured(prep, nearby)
        out["party"] = dict(people(prep["rows"], before), furies=measured["furies"])
        sets = monster_sets(prep, out)
        if sets:
            out["sets"] = sets
    return out


# The group's numbers over some of a run's monsters, for the card's picker: the bosses alone, and
# the bosses with the event's lesser NMs. Only offered when the run has them.
SETS = (("bosses", "Bosses Only", {"boss"}), ("bosses_nms", "Bosses + NMs", {"boss", "nm"}))


def monster_sets(prep, out):
    label = lambda r: target_label(r, prep["multi"])
    roles = {m["target"]: m.get("role") for m in out["monsters"]}
    found, seen = {}, set()
    for key, name, wanted in SETS:
        labels = frozenset(t for t, role in roles.items() if role in wanted)
        if not labels or labels in seen:   # Bosses + NMs with no NMs is just Bosses Only
            continue
        seen.add(labels)
        rows = [r for r in prep["rows"] if r.get("target") and label(r) in labels]
        spans = [(f["start"], f["end"]) for t, f in out.get("fights", {}).items() if t in labels]
        heals = [r for r in prep["rows"] if r.get("kind") == "party_heal" and r.get("t") is not None
                 and any(healed_during(r, a, b) for a, b in spans)]
        found[key] = {"name": name, "monsters": sorted(labels), "group": group_damage(rows, label),
                      "support": group_support([r for r in rows if r.get("kind") == "party_taken"] + heals)}
    return found


def build_target(label, group, profiles, level_diff=0, modes=None, player=None, on_step=None, measured=None):
    """One monster's card: where this player's hits on it sat against the caps, and what to change.
    on_step(done, total), if given, is told how far along it is: three passes over the rows.
    measured: the strength of your buffs over the whole run (run_measured)."""
    modes = dict(DEFAULT_MODES, **(modes or {}))
    step, size = on_step or (lambda done, total: None), len(group)
    profile = profiles.get(label) or profiles.get(group[0].get("target"))
    level = (profile or {}).get("level_diff") or level_diff or 0
    entry = {"target": label, "start": min(r["t"] for r in group if r.get("t")),
             "end": max(r["t"] for r in group if r.get("t")),
             "weapon_skills": sum(1 for r in group if r["kind"] == "ws"),
             "swings": sum(1 for r in group if r["kind"] in ("melee", "melee_miss")),
             "suggestions": [], "known": None}
    weapon_class = WEAPON_CLASS.get(Counter(r.get("weapon") or "" for r in group).most_common(1)[0][0], "1h")
    entry["weapon_class"] = weapon_class
    entry["conditions"] = conditions(group, profile, measured)
    step(size, 3 * size)
    if profile:
        entry["known"] = {k: profile.get(k) for k in ("def", "def_low", "def_high", "def_confidence", "def_status",
                                                      "eva", "eva_max", "eva_status", "confident",
                                                      "hp", "hp_low", "hp_high", "hp_basis", "hp_fights")}

    # pDIF cap: weapon skills (WS-set Attack) and melee (TP-set Attack) separately.
    if profile and profile.get("def"):
        correction = 0.05 * level
        aria = entry["conditions"].get("aria")
        variable, memo = _Variable(profile), {}
        ws = [_attack_sample(r, profile, correction, aria, variable, memo) for r in group
              if r["kind"] == "ws" and r.get("attack") and r.get("ws") not in MAGIC_WS]
        melee = [_attack_sample(r, profile, correction, aria, variable, memo) for r in group
                 if r["kind"] in ("melee", "melee_miss", "state") and r.get("attack")]
        step(2 * size, 3 * size)
        entry["ws"], entry["melee"] = _attack_section(ws), _attack_section(melee)
        hits = [r for r in group if r["kind"] == "ws" and r.get("damage") and r.get("ws") not in MAGIC_WS]
        ws_stats = {"n": len(hits), "damage_capped": sum(1 for r in hits if r["damage"] >= DAMAGE_CAP)} if hits else None
        names = defaultdict(list)
        for s in ws:
            names[s["ws"] or "?"].append(s)
        entry["ws"]["by_name"] = [
            {"ws": name, "n": len(g), "below": sum(1 for s in g if s["where"] == "below"),
             "capped": sum(1 for s in g if s["where"] == "capped"),
             "damage": median(s["damage"] for s in g if s["damage"]) if any(s["damage"] for s in g) else None}
            for name, g in sorted(names.items(), key=lambda kv: -len(kv[1]))]
        entry["contexts"] = {"ws": _contexts(ws), "melee": _contexts(melee)}
        entry["unmeasured"] = sorted({t for s in ws + melee for t in s["unmeasured"]})
        entry["suggestions"] += _attack_suggestions("ws", entry["ws"], ws_stats, modes)
        entry["suggestions"] += _attack_suggestions("melee", entry["melee"], None, modes)
        magic = Counter(r.get("ws") for r in group if r["kind"] == "ws" and r.get("ws") in MAGIC_WS)
        if magic:
            used = ", ".join(f"{name} ({n})" for name, n in magic.most_common())
            entry["ws"]["magic"] = dict(magic)
            entry["suggestions"].append({
                "area": "ws", "level": "info", "title": f"Not judged: {used}",
                "text": "Magic and hybrid weapon skills don't depend on Attack, the pDIF cap or PDL, so there's "
                        "nothing to check them against here. Magic Attack Bonus, magic damage and the stat "
                        "modifiers decide them.", "fix": ""})
        if not profile.get("confident"):
            entry["suggestions"].append({
                "area": "data", "level": "info", "title": "DEF is still a rough estimate",
                "text": f"{label}'s DEF isn't pinned down yet, so the Attack numbers here can move as more hits come in.",
                "fix": ""})
    elif entry["weapon_skills"] + entry["swings"] >= MIN_SAMPLES:
        status = (profile or {}).get("def_status") or "no profile yet"
        entry["suggestions"].append({
            "area": "data", "level": "info", "title": "Still learning this monster's DEF",
            "text": f"Not enough is known about {label} to say where the pDIF cap is ({status}). "
                    "Keep logging and this fills in.", "fix": ""})

    # Hit rate per hand, from logged Accuracy against EVA with the debuffs that were up.
    evasion, basis = None, "estimate"
    if profile:
        evasion = profile.get("eva")
        if evasion is None and profile.get("eva_max") is not None:
            evasion, basis = profile["eva_max"], "upper bound"
    if evasion is not None:
        shift = 2 * level
        both = weapon_class == "h2h"   # one weapon: both fists hit with your main Accuracy
        samples = {"main": [], "off": []}
        effects, variable, offsets = profile.get("eva_effects") or {}, _Variable(profile, "eva"), {}
        for i, r in enumerate(group):
            if i % 250 == 0:
                step(2 * size + i, 3 * size)
            if r["kind"] not in ("melee", "melee_miss", "state"):
                continue
            tags = split_list(r.get("mob_status"))
            key = (r.get("mob_status"), variable.at(r, tags))   # rows with the same key have the same offset
            if key not in offsets:
                found = []
                for tag in tags:
                    effect = _matches(tag, effects)
                    if effect is None:
                        effect = variable(tag, r)
                    if effect is not None:
                        found.append((tag, effect))
                offsets[key] = eva_offset(found)   # Torpor, Feint and Evasion Down: only the strongest counts
            eva = evasion + offsets[key]
            state = r["kind"] == "state"
            if r.get("accuracy") is not None and (state or both or r.get("hand") != 1):
                samples["main"].append((r["accuracy"], eva, shift))
            if r.get("acc_sub") is not None and not both and (state or r.get("hand") == 1):
                samples["off"].append((r["acc_sub"], eva, shift))
        entry["accuracy"] = []
        for hand in ("main",) if both else ("main", "off"):
            is_hand = (lambda r: r.get("hand") == 1) if hand == "off" else (lambda r: both or r.get("hand") != 1)
            swings = [r for r in group if r["kind"] in ("melee", "melee_miss") and is_hand(r)]
            if not swings and not samples[hand]:
                continue
            section = _hand_section(samples[hand], len(swings), sum(1 for r in swings if r["kind"] == "melee"),
                                    weapon_class, hand, basis)
            if both:
                section["both"] = True
            entry["accuracy"].append(section)
            suggestion = _hand_suggestion(section)
            if suggestion:
                entry["suggestions"].append(suggestion)
            if section.get("mismatch"):
                entry["suggestions"].append({
                    "area": "acc", "level": "info",
                    "title": f"{'Hand-to-Hand' if both else 'Main hand' if hand == 'main' else 'Off hand'}: misses don't match the estimate",
                    "text": f"Expected {section['expected']:.0f}% but you hit {section['observed']:.0f}% of "
                            f"{section['swings']:,} swings. An Accuracy or Evasion effect probably wasn't logged.",
                    "fix": ""})
    for flag in ((profile or {}).get("flagged") or {}).get(player, []):
        what = "Attack or weapon DMG" if flag["kind"] == "DEF" else "Accuracy"
        how = ("Check the weapon DMG recorded for you." if flag["kind"] == "DEF" else
               "Let the addon read it with /checkparam after every buff, food or gear change, "
               "and don't type it in with //slog acc unless it's current.")
        entry["suggestions"].append({
            "area": "data", "level": "warn", "title": f"Your logged {what} looks wrong",
            "text": f"Your hits on {label} aren't being used for its {'DEF' if flag['kind'] == 'DEF' else 'Evasion'}: "
                    f"{flag['reason'].replace('their', 'your').replace('them', 'you')}. "
                    "The advice here is based on other players' numbers.", "fix": how})
    order = {"warn": 0, "good": 1, "info": 2}
    entry["suggestions"].sort(key=lambda s: order[s["level"]])
    step(3 * size, 3 * size)
    return entry


def build_report(rows, profiles, level_diff=0, modes=None, foods=None, gear_pdl=None):
    """The whole report for a run: the overview plus every monster's card."""
    prep = prepare_run(rows, profiles, foods, gear_pdl)
    out = run_overview(prep)
    del out["monsters"]
    out["targets"] = []
    if not prep["mine"]:
        return out
    for label, group in prep["by_target"].items():
        out["targets"].append(build_target(label, group, profiles, level_diff, modes, out["player"], measured=run_measured(prep)))

    out["targets"].sort(key=lambda e: -(e["weapon_skills"] * 5 + e["swings"]))
    out["headline"] = [dict(s, target=e["target"]) for e in out["targets"] for s in e["suggestions"]
                       if s["level"] == "warn"][:3]
    return out
