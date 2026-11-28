"""How often each party debuff (or step, or ability) lands on each target, from the result
message the game sent for every cast. Message ids follow Windower's action_messages; anything
unrecognized is counted as "other" and shown with its raw id so it can be classified later."""

from collections import Counter, defaultdict

LANDED = {2, 236, 237, 252, 264, 268, 270, 271, 519, 520, 521, 591}      # status/daze applied, or Dia's damage
RESISTED = {85, 284, 653, 654, 655, 656}                                  # resists / completely resists
NO_EFFECT = {75, 156, 283}                                                # no effect / immune
MISSED = {158, 324}                                                       # ability or step missed
MIN_CASTS = 3


def outcome(message):
    if message in LANDED:
        return "landed"
    if message in RESISTED:
        return "resisted"
    if message in NO_EFFECT:
        return "no effect"
    if message in MISSED:
        return "missed"
    return "other"


def debuff_rates(rows):
    """Per target and action: casts, outcome counts, land rate (landed out of the casts with a
    recognized outcome) and the raw message ids seen."""
    counts = defaultdict(Counter)
    messages = defaultdict(Counter)
    for row in rows:
        if row.get("kind") != "party_action" or not row.get("target") or not row.get("detail"):
            continue
        key = (row["target"], row["detail"])
        counts[key][outcome(row.get("msg"))] += 1
        messages[key][row.get("msg")] += 1
    out = []
    for (target, action), c in sorted(counts.items()):
        casts = sum(c.values())
        if casts < MIN_CASTS:
            continue
        judged = casts - c["other"]
        out.append({"target": target, "action": action, "casts": casts,
                    "landed": c["landed"], "resisted": c["resisted"], "no_effect": c["no effect"],
                    "missed": c["missed"], "other": c["other"],
                    "land_rate": c["landed"] / judged * 100 if judged else None,
                    "messages": {str(k): v for k, v in sorted(messages[(target, action)].items(), key=str)}})
    return out
