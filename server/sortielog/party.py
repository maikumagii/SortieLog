"""Who cast the party's buffs on you, what jobs they are, and how strong the buffs were: read from
the run's logs, so nobody has to be asked.

Who cast what comes from, best first:

    party_buff   a song, roll or Fury landing on you, with its caster (addon 0.9.11 on)
    party_job    each party member's job, as the game tells it (addon 0.9.11 on)
    party_action what they did to the monsters: only a Geomancer casts a Geo- spell, whoever used
                 Light Shot has Corsair, and only a Samurai uses Konzen-ittai

There can be more than one of a job, so every role is a list of names.

The strengths are fitted over the whole run rather than one monster's hits (potency.py): a Fury
is often put up between fights, and it's as strong on the next monster as on the last.
"""

import re
from collections import Counter, defaultdict

from .potency import fit_attack, fury_tier, split_list, unmeasured, unnamed_furies, unnamed_tier

PARTY_KINDS = ["party_buff", "party_job"]
NEARBY = 3 * 3600   # seconds either side of a run in which your own stats are taken to be the same
SHORT = {"Dark Knight": "DRK", "Samurai": "SAM", "Warrior": "WAR", "Ranger": "RNG", "Thief": "THF", "Black Mage": "BLM", "Red Mage": "RDM"}
# What someone did that says what they are, where only one job (or that job as a sub) can.
CAST_ON_YOU = ((re.compile(r"^(Geo|Indi)-"), "GEO"), (re.compile(r" Roll\b"), "COR"))
ON_MONSTERS = ((re.compile(r"^(Geo|Indi)-"), "GEO"), (re.compile(r"^(Light|Dark|Fire|Ice|Wind|Earth|Thunder|Water) Shot$"), "COR"),
               (re.compile(r"^(Foe|Horde) (Lullaby|Requiem)|(Lullaby|Elegy|Threnody|Requiem|Finale|Nocturne|Virelai)( I+| IV| V)?$"), "BRD"),
               (re.compile(r"^Konzen-ittai$"), "SAM"))


def _role(table, name):
    return next((role for pattern, role in table if pattern.search(name)), None)


def people(rows, before=()):
    """{"roles": {role: [names]}, "jobs": {name: main job}} for a run. before: the session's earlier
    party_buff rows, for songs and rolls that were already on you when the run began."""
    roles, jobs = defaultdict(Counter), {}
    worn = {re.sub(r" \d+$", "", b.split("+")[0]) for r in rows if r.get("is_me") and r.get("buffs") for b in split_list(r["buffs"])}
    acted = {r.get("actor") for r in rows}
    for r in list(before) + list(rows):
        kind, who, what = r.get("kind"), r.get("actor"), str(r.get("detail") or "").split(" <- ")[0].split("+")[0]
        if not who:
            continue
        if r.get("is_me") and r.get("job") and who in acted:
            jobs[who] = r["job"].split("/")[0]
        if kind == "party_job":
            jobs[who] = what.split("/")[0]
        elif kind == "party_buff" and what in worn:
            roles[_role(CAST_ON_YOU, what) or "BRD"][who] += 1   # (songs are the only other buffs logged)
        elif kind == "party_action" and _role(ON_MONSTERS, what):
            roles[_role(ON_MONSTERS, what)][who] += 1
    for who, job in jobs.items():
        if job in ("GEO", "COR", "BRD"):
            roles[job][who] += 1
    # Where someone's main job is that, whoever only has it as a sub isn't who is meant.
    found = {}
    for role, names in roles.items():
        mains = [n for n in names if jobs.get(n) == role]
        found[role] = mains or [n for n, _ in names.most_common()]
    return {"roles": found, "jobs": jobs}


def luopan_elsewhere(rows):
    """Whether the run's Geo- bubbles were all on something other than Fury."""
    spells = {str(r.get("detail") or "").split(" ")[0].split("+")[0] for r in rows
              if r.get("kind") in ("party_action", "party_buff") and str(r.get("detail") or "").startswith("Geo-")}
    return bool(spells) and "Geo-Fury" not in spells


def measure(rows, nearby=()):
    """What the run's own Attack says about the buffs on you. nearby() or a list: see fit_attack."""
    mine = [r for r in rows if r.get("is_me") and r.get("buffs") is not None and r.get("attack")]
    fitted = fit_attack(mine)
    if nearby and unmeasured(mine, fitted):
        fitted = fit_attack(mine, nearby() if callable(nearby) else nearby)
    indi = luopan_elsewhere(rows)
    furies = [{"name": None, "value": round(value, 1), "readings": n, "fury": unnamed_tier(value, indi)}
              for value, n in unnamed_furies(mine, fitted)]
    furies += [{"name": name, "value": round(value, 1), "readings": None, "fury": fury_tier(name, value)}
               for name, (_, value) in sorted(fitted.items()) if "Fury" in name and "#" not in name]
    return {"fitted": {b: v for b, v in fitted.items() if "#" not in b}, "furies": furies}


def fury_piece(furies):
    """(piece or None, note, sure) the run's Furies point to, or None with none measured. An
    Entrusted one says nothing about the Geomancer's gear, so the strongest other one decides."""
    told = [f for f in furies or [] if f["fury"] and "+Entrust" not in (f["name"] or "")]
    if not told:
        return None
    settled = [f for f in told if f["fury"].get("likely")]
    best = max(settled or told, key=lambda f: f["value"])
    return best["fury"].get("likely"), f"at +{best['value']:g}% {best['fury'].get('note') or ''}".strip(), bool(settled)


def job_present(party, job, players=()):
    """True or False when the logs say whether a job was in the party, None when they can't."""
    short, jobs = SHORT.get(job, job), (party or {}).get("jobs") or {}
    if short in jobs.values() or ((party or {}).get("roles") or {}).get(short):
        return True
    everyone = set(players) | {n for names in ((party or {}).get("roles") or {}).values() for n in names}
    return False if len(jobs) > 1 and everyone <= set(jobs) else None


__all__ = ["PARTY_KINDS", "NEARBY", "people", "measure", "fury_piece", "job_present", "luopan_elsewhere"]
