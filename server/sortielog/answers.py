"""What a run can't tell from its logs, asked of its uploader after the fact, and how far each
answer can be trusted.

A run is only asked about something that changes a number on its page and that the logs didn't
settle: a Corsair's Phantom Roll+ when no Chaos Roll measured it, a bard's Song+ when a song's
strength fits more than one, a Geomancer's handbell when a Fury didn't pin it down, and the level
of a Temenos or Apollyon run whose monsters weren't /checked.

An answer is never taken as fact on its say-so. Each time it's read it's checked against:

    results   what the logs measured, in this run or a later one: a Chaos Roll that fits a
              Phantom Roll+, a Minuet's Attack, a Fury's strength, a /check
    gear      the answering about player's own logged gear sets, when they use the addon with
              an account: the handbell they wore, the "Phantom Roll" and song bonuses on their gear

and is "verified" (by results or by gear), "unverified", or "contradicted" (the logs show it
can't be right). Song and Geomancy strength also need capped Singing, instrument and Geomancy
skill: a measurement below what an answer gives at capped skill could be low skill, so it asks
about skill rather than calling the answer wrong; only a measurement above what's possible does.
"""

import re

from .potency import FURY_GEAR, ROLL_MAX_PLUS, ROLLS
from .variants import LEVEL_FLAG, LEVEL_ZONES

STATES = ("verified_gear", "verified_results", "unverified", "contradicted")
SAID_BY_UPLOADER = "(said by uploader)"
GEO_PIECES = [name for _, name in FURY_GEAR]
ROLL_TEXT = re.compile(r'"?Phantom Roll"?\s*(?:effect)?\s*\+\s*(\d+)', re.I)
SONG_TEXT = re.compile(r"All songs\s*\+\s*(\d+)", re.I)


def _question(key, subject, title, why, kind, options=None, measured=None, role=None):
    return {"question": key, "subject": subject, "title": title, "why": why, "kind": kind, "options": options,
            "measured": measured, "role": role}


def _buffs(entries):
    return [b for e in entries for b in ((e.get("conditions") or {}).get("buffs") or [])]


def _rolls(buffs):
    """{roll name: merged roll entry}, keeping the one with a measurement where there are several."""
    found = {}
    for b in buffs:
        if b.get("rolls") and b.get("effect") and (b["name"] not in found or (b["effect"].get("measured") and not found[b["name"]]["effect"].get("measured"))):
            found[b["name"]] = b
    return found


def _song_range(buffs):
    """(low, high) Song+ every measured song agrees with, or None with nothing measured."""
    low, high = 0, None
    for b in buffs:
        for part in b.get("song") or []:
            tier = part.get("tier") or {}
            if tier.get("likely") is not None:
                low = max(low, tier["low"])
                high = tier["high"] if high is None else min(high, tier["high"])
    return None if high is None else (low, high)


def _fury(buffs):
    """The handbell a measured Fury points to: (piece or None, note) or None with no Fury measured."""
    for b in buffs:
        fury = (b.get("potency") or {}).get("fury")
        if fury:
            return fury.get("likely"), fury.get("note")
    return None


def _geo_seen(overview, entries, buffs):
    return (any("Fury" in b["name"] or b["name"] == "Attack Boost" for b in buffs)
            or any(d["name"].startswith(("Geo-", "Indi-")) for e in entries for d in ((e.get("conditions") or {}).get("debuffs") or []))
            or any(d["name"].startswith(("Geo-", "Indi-")) for f in (overview.get("fights") or {}).values() for d in f.get("debuffs") or []))


def questions_for(overview, entries):
    """Every question this run raises, with what the logs measured toward each (None if nothing)."""
    buffs, out = _buffs(entries), []
    rolls = _rolls(buffs)
    if rolls:
        measured = next((r["effect"]["measured"] for r in rolls.values() if r["effect"].get("measured")), None)
        out.append(_question("roll_plus", "", "The Corsair's Phantom Roll+",
                             f"Sets how much {' and '.join(sorted(rolls))} gave you.", "number",
                             list(range(ROLL_MAX_PLUS + 1)), measured and measured["plus"], role="COR"))
        for name, roll in sorted(rolls.items()):
            job = roll["effect"].get("job")
            if job:
                known = roll["effect"]["measured"]["job_bonus"] if roll["effect"].get("measured") else None
                out.append(_question("roll_job", name, f"Was a {job[0]} in the party for {name}?",
                                     f"A {job[0]} adds {job[1]:g}{roll['effect']['unit']} {roll['effect']['stat']}.", "yes_no",
                                     ["yes", "no"], None if known is None else ("yes" if known else "no")))
    songs = [b for b in buffs if b.get("song")]
    if songs:
        span = _song_range(songs)
        out.append(_question("song_plus", "", "The bard's Song+",
                             "Sets how much " + " and ".join(sorted({b["name"].split("+")[0] for b in songs})) + " gave you.",
                             "number", list(range(10)), None if span is None or span[0] != span[1] else span[0], role="BRD"))
    if _geo_seen(overview, entries, buffs):
        fury = _fury(buffs)
        out.append(_question("geo_piece", "", "The Geomancer's Geomancy+ piece",
                             "Sets how strong Fury, Frailty and Torpor were.", "choice", GEO_PIECES,
                             fury[0] if fury else None, role="GEO"))
    if LEVEL_ZONES.search(" ".join(overview.get("zones") or [])):
        unchecked = any("[lv" not in m["target"] for m in overview.get("monsters") or [])
        out.append(_question("run_level", "", "The level this run was set to",
                             "Monsters' stats change with it, so each level is measured apart.", "number", None,
                             None if unchecked else "every monster has one"))
    return out


def _uploaders_of(store, player):
    """The accounts whose own addon logged this character (their gear sets are theirs)."""
    from .engine import runs_list   # (engine imports a lot; only needed here)
    return {r["uploader"] for r in runs_list(store) if r.get("player") == player}


def _gear_values(store, player, pattern):
    """What a pattern reads from each of this player's logged gear sets, summed per set (their own
    addon with an account), or [] when they have none."""
    if not player:
        return []
    uploaders = _uploaders_of(store, player)
    texts, totals = store.items(), []
    for uploader in uploaders:
        for pieces in store.gear_pieces(uploader).values():
            totals.append(sum(int(m) for name in pieces.values() for m in pattern.findall(texts.get(name) or "")))
    return totals


def _gear_items(store, player):
    if not player:
        return set()
    return {name for uploader in _uploaders_of(store, player)
            for pieces in store.gear_pieces(uploader).values() for name in pieces.values()}


def check(store, question, answer, levels=None):
    """(state, note) for an answer to a question."""
    key, value, measured = question["question"], answer["value"], question.get("measured")
    if key == "run_level":
        checked = set(levels or [])
        if not checked:
            return "unverified", "Not /checked in game yet."
        return ("verified_results", "Matches a /check.") if int(value) in checked else (
            "contradicted", f"A /check said {', '.join(map(str, sorted(checked)))}.")
    if key == "roll_plus":
        totals = _gear_values(store, answer.get("player"), ROLL_TEXT)
        if int(value) in totals:
            return "verified_gear", f"{answer['player']}'s logged gear adds up to it."
        if measured is not None:
            return ("verified_results", "A measured Chaos Roll fits it.") if int(value) == measured else (
                "contradicted", f"A measured Chaos Roll fits Phantom Roll+{measured}.")
        return "unverified", (f"{answer['player']}'s logged gear gives at most +{max(totals)}." if totals else "")
    if key == "roll_job":
        if measured is not None:
            return ("verified_results", "A measured Chaos Roll agrees.") if value == measured else (
                "contradicted", f"A measured Chaos Roll says {measured}.")
        return "unverified", ""
    if key == "song_plus":
        totals = _gear_values(store, answer.get("player"), SONG_TEXT)
        if int(value) in totals:
            return "verified_gear", f"{answer['player']}'s logged gear adds up to it."
        span = question.get("span")
        if span:
            low, high = span
            if low <= int(value) <= high:
                return "verified_results", "The songs' measured strength fits it."
            if int(value) > high:
                return "unverified", (f"The songs measured below Song+{value} at capped skill (they fit Song+{low}–{high}):"
                                      " lower Singing or instrument skill would explain it.")
            return "contradicted", f"The songs measured stronger than Song+{value} can give (they fit Song+{low}–{high})."
        return "unverified", ""
    if key == "geo_piece":
        names = {n.strip() for n in value.split(" or ")}
        if names & _gear_items(store, answer.get("player")):
            return "verified_gear", f"{answer['player']}'s logged gear has it."
        fury = question.get("fury")
        if fury:
            piece, note = fury
            if piece == value:
                return "verified_results", "A measured Fury fits it."
            if piece is None:
                return "unverified", f"The Fury measured {note}: lower Geomancy skill would explain it."
            return "contradicted", f"A measured Fury fits {piece}."
        return "unverified", ""
    return "unverified", ""


def run_answers(store, uploader, run_id, overview, entries, rows_levels=None):
    """The questions a run raises that matter, each with its answer (and how far that's borne out).
    A question the logs already settled is left out unless it was answered."""
    asked = questions_for(overview, entries)
    buffs = _buffs(entries)
    answers = {(a["question"], a["subject"]): a for a in store.answers(uploader, run_id)}
    latest = {}
    for a in store.answers(uploader):   # what was said last time, offered again
        latest.setdefault((a["question"], a["subject"]), a)
    out = []
    for q in asked:
        if q["question"] == "song_plus":
            q["span"] = _song_range([b for b in buffs if b.get("song")])
        if q["question"] == "geo_piece":
            q["fury"] = _fury(buffs)
        answer = answers.get((q["question"], q["subject"]))
        if q["measured"] is not None and not answer:
            continue   # settled by the logs
        if answer:
            state, note = check(store, q, answer, rows_levels)
            q["answer"] = {"value": answer["value"], "player": answer["player"], "state": state, "note": note}
        else:
            before = latest.get((q["question"], q["subject"]))
            if before:
                q["suggested"] = {"value": before["value"], "player": before["player"]}
        q.pop("fury", None)
        out.append(q)
    return out


def stated_roll(roll, answers):
    """A merged roll's average with the uploader's answers (Phantom Roll+ and job bonus) when
    nothing measured it, or None. answers: {(question, subject): answer with "state"}."""
    effect = roll.get("effect")
    plus = answers.get(("roll_plus", ""))
    if not effect or effect.get("measured") or not plus or plus.get("state") == "contradicted":
        return None
    job = answers.get(("roll_job", roll["name"]))
    bonus = effect["job"][1] if effect.get("job") and job and job["value"] == "yes" and job.get("state") != "contradicted" else 0
    crooked = effect["per_plus_average"] / effect["per_plus"] if effect["per_plus"] else 1
    return {"plus": int(plus["value"]), "job_bonus": bool(bonus), "state": plus["state"],
            "average": effect["average"] + effect["per_plus_average"] * int(plus["value"]) + bonus * crooked}


def level_readings(rows):
    """Levels the addon's own /checks found in a run's rows (not ones said by hand)."""
    return {int(r["detail"]) for r in rows if r.get("kind") == "mob_level" and r.get("target_id")
            and str(r.get("detail") or "").isdigit() and not str(r.get("actor") or "").startswith("(")}


__all__ = ["run_answers", "questions_for", "check", "stated_roll", "level_readings", "STATES", "SAID_BY_UPLOADER", "LEVEL_FLAG"]
