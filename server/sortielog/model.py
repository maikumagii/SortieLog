"""Per-target likelihood fits for effective DEF and evasion, using every hit and swing.

DEF: each non-crit main-hand hit is modeled as
    damage = M x B x U(LL(w), UL(w)) x U(1.00, 1.05),  w = Attack / DEF - 0.05 x levels
where M is 1, 2 or 3 (weapons that "occasionally deal double/triple damage", e.g. relics)
with frequencies fitted from the data
with LL/UL from BG-Wiki's pDIF bounds, B the hit's base damage (weapon + fSTR, constant for
a player, weapon and target), and DEF = baseDEF x product of each DEF-relevant debuff's
multiplier for the debuffs up at that hit. Each hit's own Attack is used, so Attack changes
help the fit instead of splitting the data into small groups.

EVA: each main- or off-hand swing hits with probability
    clamp(75 + (ACC - EVA) / 2 - 2 x levels, 20, cap)
with ACC the hand's measured Accuracy and EVA = baseEVA + each EVA-relevant debuff's offset.

Dia's DEF Down is fixed by the game, so it's held at its known rate instead of fitted, and the
base DEF is always the one without Dia. Debuffs that can't change DEF (or EVA) are ignored by
that fit; other debuffs up for nearly every hit are folded into the base; rare ones are left
out (with their hits) until there's data.
Each fight segment is checked against the fit, so data that doesn't match stands out.
"""

from bisect import bisect_left, bisect_right
from functools import lru_cache
import hashlib
import json
import math
import random
import re
from collections import Counter, defaultdict

from .aggregate import chi2_p
from .estimate import HIT_CAP, HIT_FLOOR, RATIO_CAP, WEAPON_CLASS, damage_taken, pdif_bounds
from .rules import RULES
from .schema import split_list

Z90 = 1.645
NLL_90 = 1.35            # profile-likelihood drop for a 90% interval
OUTLIER_SHARE = 0.02     # hits allowed to come from something else (procs, odd swings)
MIN_DEF_HITS = 30
MIN_EVA_SWINGS = 40
MIN_TAG_HITS = 10
FOLD_SHARE = 0.95
R_LO, R_HI = 1.0, 1.05

DEF_PATTERNS = [r"^Dia", r"^Box Step", r"Frailty", r"Defense Down", r"Armor Break", r"Angon",
                r"Swooping", r"Light Shot", r"Shell Crusher", r"Corrosive", r"Acid Mist"]
EVA_PATTERNS = [r"^Distract", r"^Quick Step", r"Torpor", r"Evasion Down", r"Feint"]
# A monster's own buffs that raise its DEF or EVA (an Apollyon Crawler's Cocoon gives it Defense
# Boost; addon 0.9.6 logs them). Hits and swings while one is up are left out of that fit, as the
# base would be read as the boosted value.
DEF_RAISERS = [r"^Defense Boost", r"^Protect"]
EVA_RAISERS = [r"^Evasion Boost"]
# Distract and Quick Step stack with each other and with these; Torpor and the rest don't stack
# among themselves: only the strongest one up counts.
EVA_EXCLUSIVE = [r"Torpor", r"Evasion Down", r"Feint"]


def eva_exclusive(tag):
    return any(re.search(p, tag, re.I) for p in EVA_EXCLUSIVE)


def eva_offset(offsets):
    """Total Evasion change from (tag, offset) pairs for the debuffs up: the stacking ones added,
    plus only the strongest (most negative) of the ones that don't stack."""
    stacking, exclusive = 0.0, []
    for tag, offset in offsets:
        if eva_exclusive(tag):
            exclusive.append(offset)
        else:
            stacking += offset
    return stacking + (min(exclusive) if exclusive else 0.0)


def relevant_tags(row, patterns):
    return _relevant_tags(row.get("mob_status") or "", row.get("flags") or "", tuple(patterns))


@lru_cache(maxsize=20000)   # the same few debuff strings repeat on thousands of rows
def _relevant_tags(mob_status, flags, patterns):
    tags = split_list(mob_status) + ["flag:" + f for f in split_list(flags)]
    return frozenset(t for t in tags if any(re.search(p, t.replace("flag:", ""), re.I) for p in patterns))


def _label(tags):
    return ";".join(sorted(tags)) or "none"


# ---------------------------------------------------------------- numerical helpers

def nelder_mead(f, start, step, iters=500, tol=1e-6):
    n = len(start)
    simplex = [list(start)]
    for i in range(n):
        point = list(start)
        point[i] += step[i]
        simplex.append(point)
    values = [f(p) for p in simplex]
    for _ in range(iters):
        order = sorted(range(n + 1), key=values.__getitem__)
        simplex = [simplex[i] for i in order]
        values = [values[i] for i in order]
        if abs(values[-1] - values[0]) < tol:
            break
        centroid = [sum(column) / n for column in zip(*simplex[:-1])]
        worst = simplex[-1]
        reflected = [c + (c - w) for c, w in zip(centroid, worst)]
        fr = f(reflected)
        if fr < values[0]:
            expanded = [c + 2 * (c - w) for c, w in zip(centroid, worst)]
            fe = f(expanded)
            simplex[-1], values[-1] = (expanded, fe) if fe < fr else (reflected, fr)
        elif fr < values[-2]:
            simplex[-1], values[-1] = reflected, fr
        else:
            contracted = [c + 0.5 * (w - c) for c, w in zip(centroid, worst)]
            fc = f(contracted)
            if fc < values[-1]:
                simplex[-1], values[-1] = contracted, fc
            else:
                best = simplex[0]
                simplex = [best] + [[b + 0.5 * (p - b) for b, p in zip(best, point)] for point in simplex[1:]]
                values = [values[0]] + [f(p) for p in simplex[1:]]
    i = min(range(n + 1), key=values.__getitem__)
    return simplex[i], values[i]


def _invert(matrix):
    n = len(matrix)
    a = [list(row) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            return None
        a[col], a[pivot] = a[pivot], a[col]
        scale = a[col][col]
        a[col] = [v / scale for v in a[col]]
        for r in range(n):
            if r != col and a[r][col]:
                factor = a[r][col]
                a[r] = [v - factor * w for v, w in zip(a[r], a[col])]
    return [row[n:] for row in a]


def standard_errors(f, point, steps):
    """SEs from a finite-difference Hessian of the negative log-likelihood (None if not identifiable)."""
    n = len(point)
    f0 = f(point)
    hessian = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i, n):
            hi, hj = steps[i], steps[j]
            def at(di, dj):
                p = list(point)
                p[i] += di
                p[j] += dj
                return f(p)
            if i == j:
                value = (at(hi, 0) - 2 * f0 + at(-hi, 0)) / (hi * hi)
            else:
                value = (at(hi, hj) - at(hi, -hj) - at(-hi, hj) + at(-hi, -hj)) / (4 * hi * hj)
            hessian[i][j] = hessian[j][i] = value
    inverse = _invert(hessian)
    if inverse is None:
        return [None] * n
    return [math.sqrt(inverse[i][i]) if inverse[i][i] > 0 else None for i in range(n)]


def profile_range(f, point, value, index, steps, drop, first, limit, slide=None, iters=150, evals=7, tol=0.1):
    """Profile-likelihood interval for point[index]: how far it can move each way before f, with
    every other parameter refitted, rises `drop` above `value` (f's minimum, at point).
    Returns [low, high], with None for a side still inside at `limit` from the point.

    Each side starts `first` out and steps toward the crossing, solving on sqrt(rise), which is
    close to linear in the offset. Each refit starts from the better of the path so far carried
    on in a straight line and slide(theta, x): the nearest refit moved to x the way the other
    parameters are expected to follow (by default, they stay put)."""
    others = [i for i in range(len(point)) if i != index]
    sub_steps = [steps[i] for i in others]
    target = math.sqrt(drop)
    slide = slide or (lambda theta, x: theta[:index] + [x] + theta[index + 1:])

    def refit(x, starts):
        def g(sub):
            theta = list(point)
            theta[index] = x
            for i, v in zip(others, sub):
                theta[i] = v
            return f(theta)
        start = min(([theta[i] for i in others] for theta in starts), key=g)
        sub, v = nelder_mead(g, start, sub_steps, iters=iters)
        sub, v = nelder_mead(g, sub, sub_steps, iters=iters // 2)   # a fresh simplex: one can stall on the ridge
        theta = list(point)
        theta[index] = x
        for i, w in zip(others, sub):
            theta[i] = w
        return theta, max(v - value, 0.0)

    ends = []
    for sign in (-1, 1):
        path = [(0.0, 0.0, list(point))]   # (offset, rise, refitted parameters), by offset
        offset, end = first, None
        for _ in range(evals):
            x = point[index] + sign * offset
            near = sorted(path, key=lambda p: abs(p[0] - offset))[:2]
            starts = [slide(list(near[0][2]), x)]
            if len(near) == 2 and near[0][0] != near[1][0]:
                (o1, _, t1), (o2, _, t2) = near
                starts.append([a + (b - a) * (offset - o1) / (o2 - o1) for a, b in zip(t1, t2)])
            theta, r = refit(x, starts)
            path = sorted(path + [(offset, r, theta)], key=lambda p: p[0])
            if abs(r - drop) < tol:
                end = offset
                break
            inside = max((p for p in path if p[1] < drop), key=lambda p: p[0])
            outside = [p for p in path if p[1] >= drop]
            if outside:
                out = min(outside, key=lambda p: p[0])
                a, b = math.sqrt(inside[1]), math.sqrt(out[1])
                offset = inside[0] + (target - a) * (out[0] - inside[0]) / (b - a)
                end = offset
                if out[0] - inside[0] < 1e-3:
                    break
            else:
                if inside[0] >= limit:
                    break
                grow = target / math.sqrt(inside[1]) if inside[1] > 0 else 4.0
                offset = min(inside[0] * min(max(grow, 1.25), 4.0), limit)
        ends.append(None if end is None else point[index] + sign * end)
    return ends


def ks_p(values):
    """p-value that values look uniform on [0, 1] (Kolmogorov-Smirnov, asymptotic)."""
    n = len(values)
    if n < 5:
        return None
    ordered = sorted(values)
    d = max(max((i + 1) / n - v, v - i / n) for i, v in enumerate(ordered))
    lam = (math.sqrt(n) + 0.12 + 0.11 / math.sqrt(n)) * d
    p = 2 * sum((-1) ** (k - 1) * math.exp(-2 * k * k * lam * lam) for k in range(1, 101))
    return min(max(p, 0.0), 1.0)


def _within_5pct(se_log):
    return math.erf(math.log(1.05) / (se_log * math.sqrt(2))) * 100 if se_log else None


# ---------------------------------------------------------------- shared tag handling

def _select_tags(samples, tag_of):
    """Folds near-universal tags into the base and drops rare ones (with their samples)."""
    counts = Counter(t for s in samples for t in tag_of(s))
    n = len(samples)
    folded = sorted(t for t, c in counts.items() if c >= FOLD_SHARE * n)
    rare = {t for t, c in counts.items() if c < MIN_TAG_HITS}
    kept = [s for s in samples if not (tag_of(s) & rare)]
    params = sorted({t for s in kept for t in tag_of(s)} - set(folded))
    return kept, folded, params, n - len(kept)


# ---------------------------------------------------------------- DEF

def _pdif_density(x, lower, upper):
    if upper <= lower or x <= 0:
        return 0.0
    r_lo = max(R_LO, x / upper)
    r_hi = min(R_HI, x / lower) if lower > 0 else R_HI
    if r_hi <= r_lo:
        return 0.0
    return math.log(r_hi / r_lo) / ((upper - lower) * (R_HI - R_LO))


def _pdif_cdf(x, lower, upper, steps=24):
    total = 0.0
    for k in range(steps):
        r = R_LO + (R_HI - R_LO) * (k + 0.5) / steps
        total += min(max((x / r - lower) / (upper - lower), 0.0), 1.0)
    return total / steps


def _bounds(w):
    lower, upper = pdif_bounds(max(w, 0.05))
    return lower, max(upper, lower + 1e-6)


MULTIPLIERS = (1.0, 2.0, 3.0)


# The most hits, x2 and x3 together, a fit may take as multiplied. Nothing in the game doubles
# most hits, but "nearly every hit was doubled, off half the base damage" looks much like the
# truth to the likelihood, and it put real Locus Dire Bat fits at 1,700-2,600 DEF instead of 1,320.
MAX_MULTIPLIED = 0.5


def _mix(theta_a2, theta_a3):
    """Shares of x1, x2 and x3 hits, x2 and x3 together under MAX_MULTIPLIED."""
    top = max(theta_a2, theta_a3, 0.0)   # taken out of every term, so no exp can overflow
    one, two, three = math.exp(-top), math.exp(theta_a2 - top), math.exp(theta_a3 - top)
    scale = MAX_MULTIPLIED / (one + two + three)
    return [1 - scale * (two + three), scale * two, scale * three]


# Dia's DEF Down, as shares of DEF, from the ruleset the advice and the addon's HUD use too.
_DEF_DOWN = {tag: -float(pct) / 100 for tag, pct in RULES["maps"]["def_down"].items()}
DIA_DOWN = {tag: _DEF_DOWN[tag] for tag in ("Dia", "Dia II", "Dia III", "Diaga")}
LIGHT_SHOT_DOWN = _DEF_DOWN["Light Shot"]


def held_dia(tags):
    """(the tags left to fit, what Dia multiplies DEF by). The strongest Dia counts, and Light
    Shot adds to it: DEF x (1 - dia - shot). With no Dia up, Light Shot does nothing."""
    names = {tag: tag.split("+")[0] for tag in tags}
    dia = max((DIA_DOWN[name] for name in names.values() if name in DIA_DOWN), default=0.0)
    if dia and "Light Shot" in names.values():
        dia += LIGHT_SHOT_DOWN
    return frozenset(tag for tag, name in names.items() if name not in DIA_DOWN and name != "Light Shot"), 1 - dia


def _known_effects(fit):
    """({tag: what it multiplies DEF by}, split) for a DEF fit. split(tags) gives the tags to look
    up there and the multiplier held for the rest. Fits stored before Dia was held have it among
    their own effects, or folded into their base."""
    folded = set(fit.get("folded") or [])
    effects = {e["tag"]: 1 + e["pct"] / 100 for e in fit.get("effects") or [] if not e.get("held")}

    def split(tags):
        tags, held = held_dia(tags) if fit.get("dia_held") else (tags, 1.0)
        return set(tags) - folded, held
    return effects, split


MAX_EXCLUDED_SEGMENTS = 3
BAD_FIT_P = 0.01


PDIF_CAP = {"1h": 3.25, "h2h": 3.5, "gkt": 3.5, "2h": 3.75, "scythe": 4.0}   # non-crit, no PDL gear

# Plausible base damage (weapon DMG + fSTR) per weapon type, used when rows don't say which
# weapon was equipped. Deliberately generous; it only rules out impossible readings (like a
# dagger hitting for base 225), which is what makes some damage spreads ambiguous.
TYPE_BASE_RANGE = {
    "Dagger": (60, 190), "Sword": (80, 240), "Club": (80, 240), "Axe": (90, 250), "Katana": (80, 230),
    "Hand-to-Hand": (20, 260), "Great Katana": (120, 330), "Great Sword": (140, 400),
    "Great Axe": (140, 420), "Polearm": (140, 400), "Scythe": (140, 420), "Staff": (90, 330),
}
EFFECT_FLOOR = math.log(0.35)   # no DEF-down combination from one tag cuts more than this


FSTR_EDGE = 1.5   # a fitted fSTR this close to the end of its range is held there, not measured


def fstr_range(weapon_dmg):
    """fSTR allowed when each hit's weapon DMG is known (base damage = DMG + fSTR). FFXI caps
    fSTR by weapon rank (about DMG / 9): roughly -rank to rank + 8. A few points of slack are
    allowed on each side rather than trusting the exact cap formula."""
    rank = int(weapon_dmg // 9)
    return -(rank + 4.0), rank + 12.0

# Search effort for the DEF fit (starting ratios, double-damage starts, iterations per stage).
SEARCH_RATIOS = (0.55, 0.75, 0.95, 1.15, 1.35, 1.6, 1.9, 2.3, 2.8, 3.4)
SEARCH_DOUBLE_STARTS = (-1.4,)
SEARCH_ITERS = (160, 400, 250)
SEARCH_POLISH = 2
SEARCH_SAMPLE = 300   # the broad search runs on this many hits; refinement uses all of them
# Rise in -log-likelihood at the ends of the stated 90% DEF range. Textbook is 1.35, but the pDIF
# range's hard edges make small fits' likelihood ratio heavier-tailed than that assumes: in
# simulated fights 1.35 held the true DEF 83% of the time at 150 hits, and 1.7 does 88-95%
# from 150 hits on.
DEF_RANGE_DROP = 1.7
PROFILE_LIMIT = math.log(1.5)   # a DEF range end further than this from the fit is left open


def fit_defense_one(samples, level_diff=0, weapon=None, report=None):
    """Fits, then refits without the worst segment that doesn't fit (up to 3 times), so one
    segment with an unseen debuff can't drag the base and make good segments look bad.
    report(text, fraction) is called as it goes, for progress display."""
    everything, excluded = samples, []
    say = (lambda text: (lambda f: report(text, f))) if report else (lambda text: None)
    fit = _fit_defense_core(samples, level_diff, weapon, say("fitting"))
    for _ in range(MAX_EXCLUDED_SEGMENTS):
        if fit.get("status") != "estimate":
            break
        bad = [c for c in fit["contexts"] if c["fit_p"] is not None and c["fit_p"] < BAD_FIT_P]
        if not bad:
            break
        if len(bad) < len(fit["contexts"]):
            candidates = [min(bad, key=lambda c: c["fit_p"])]
        elif len(fit["contexts"]) >= 3:
            # Everything misfits: one bad segment may have pulled the whole fit off. Try leaving
            # each segment out and keep the refit where the most remaining segments fit.
            candidates = [c for c in fit["contexts"] if c["n"] >= 15]
        else:
            break
        best = None
        for number, candidate in enumerate(candidates, 1):
            remaining = [s for s in samples if _label(s["tags"] - set(fit["folded"])) != candidate["context"]]
            refit = _fit_defense_core(remaining, level_diff, weapon,
                                      say(f"refitting without a segment that doesn't fit ({number}/{len(candidates)})"))
            if refit.get("status") != "estimate":
                continue
            good = sum(1 for c in refit["contexts"] if c["fit_p"] is not None and c["fit_p"] >= BAD_FIT_P)
            score = (good, -candidate["n"], -refit["nll"] / refit["n"])   # most fitting, then keep the most data
            if best is None or score > best[0]:
                best = (score, candidate, remaining, refit)
        if best is None:
            break
        _, candidate, remaining, refit = best
        excluded.append(dict(candidate, check="doesn't fit (excluded)"))
        samples, fit = remaining, refit
    if fit.get("status") == "estimate":
        fit["contexts"] = fit["contexts"] + excluded
        fit["excluded_hits"] = sum(c["n"] for c in excluded)
        fit["own_check"] = verify_defense(fit, everything, level_diff)
        fit["poor"] = poor_fit(fit)
    return fit


def poor_fit(fit):
    """Why a DEF estimate can't be trusted however well later hits agree with it, or None. Hits
    from the same weapon share the same mistake, so checking against more of them doesn't show it."""
    if fit.get("status") != "estimate":
        return None
    multiplied = (fit.get("double_damage_pct") or 0) + (fit.get("triple_damage_pct") or 0)
    if multiplied > 98 * MAX_MULTIPLIED:
        return "it takes too many hits as doubled or tripled"
    if fit.get("fstr") is not None and fit.get("fstr_range"):
        low, high = fit["fstr_range"]
        if fit["fstr"] > high - FSTR_EDGE or fit["fstr"] < low + FSTR_EDGE:
            return "its base damage is at the edge of what the weapon allows"
    elif fit.get("base_range") and fit.get("base_damage"):
        low, high = fit["base_range"]
        if not low * 1.01 < fit["base_damage"] < high / 1.01:
            return "its base damage is at the edge of what the weapon allows"
    if fit.get("own_check") and not fit["own_check"]["ok"]:
        return "it doesn't match the hits it was made from"
    return None


ANOMALY_MIN = 20          # hits (or swings) a group needs to be tested
ANOMALY_ALPHA = 0.01      # family-wise false-alarm rate across all groups tested
ANOMALY_GAP = 45          # seconds without a hit on that monster: a new engagement
DEF_GRID = [x / 100 for x in range(-40, 41, 2)]   # extra log-multiplier on DEF, about -33% .. +49%
EVA_GRID = list(range(-300, 301, 10))             # extra EVA
SINCE_BUCKETS = [(0, 30), (30, 60), (60, 90), (90, 120), (120, 180), (180, None)]
MIN_CASTS = 5             # an action needs this many casts on the target type to be a factor


def _curve_summary(curve, grid):
    """Best extra change on a likelihood curve, its 90% range, and the gain over no change."""
    best_value = min(curve)
    best = grid[curve.index(best_value)]
    inside = [g for v, g in zip(curve, grid) if v <= best_value + NLL_90]
    zero = curve[min(range(len(grid)), key=lambda i: abs(grid[i]))]
    return best, min(inside), max(inside), zero - best_value


def _engagements(samples):
    """Start time of the engagement (no gap longer than ANOMALY_GAP on that monster) for each sample."""
    order = sorted(range(len(samples)), key=lambda i: (samples[i].get("mob") or 0, samples[i]["t"]))
    start, previous = {}, None
    for i in order:
        s = samples[i]
        if previous is None or s.get("mob") != previous[0] or s["t"] - previous[1] > ANOMALY_GAP:
            began = s["t"]
        start[i] = began
        previous = (s.get("mob"), s["t"])
    return start


def _bucket(seconds):
    for low, high in SINCE_BUCKETS:
        if high is None or seconds < high:
            return f"{low}+ s" if high is None else f"{low}-{high} s"
    return None


def _factor_groups(samples, casts):
    """Groups samples by observed factors that could hide a missing debuff: seconds since each
    party action on that monster, the monster's HP, and seconds into the engagement."""
    groups = defaultdict(list)
    names = Counter(name for history in casts.values() for _, name in history)
    started = _engagements(samples)
    for i, s in enumerate(samples):
        history = casts.get(s.get("mob"), [])
        for name, count in names.items():
            if count < MIN_CASTS:
                continue
            landed = [t for t, n in history if n == name and t <= s["t"]]
            label = _bucket(s["t"] - landed[-1]) if landed else "never on this monster"
            groups[(f"since {name}", label)].append(i)
        hpp = s.get("hpp")
        if hpp is not None:
            groups[("monster HP", f"{min(hpp // 25 * 25, 75)}-{min(hpp // 25 * 25, 75) + 25}%")].append(i)
        groups[("into the fight", _bucket(s["t"] - started[i]))].append(i)
    return groups


def scan_factors(samples, hit_curves, grid, casts, to_size):
    """Tests every factor group for an extra DEF/EVA change. Groups are formed from observed
    factors only (never from which samples look odd), and the bar is corrected for the number of
    groups tested, so chance deviations aren't reported."""
    groups = {k: v for k, v in _factor_groups(samples, casts).items() if len(v) >= ANOMALY_MIN}
    if not groups:
        return []
    found = []
    for (factor, bucket), members in groups.items():
        curve = [sum(hit_curves[i][j] for i in members) for j in range(len(grid))]
        best, low, high, gain = _curve_summary(curve, grid)
        p = math.erfc(math.sqrt(max(gain, 0.0)))   # 2 x gain is chi-square with 1 degree of freedom
        if p * len(groups) < ANOMALY_ALPHA:
            found.append({"factor": factor, "bucket": bucket, "n": len(members), "size": to_size(best),
                          "low": to_size(low), "high": to_size(high), "p": p * len(groups),
                          "context": ";".join(sorted({t for i in members for t in samples[i]["tags"]})) or "none"})
    found.sort(key=lambda a: a["p"])
    return found


def _fit_defense_core(samples, level_diff=0, weapon=None, report=None):
    """samples: dicts with damage, attack, tags (frozenset) and dmg (weapon DMG or None).

    With every hit's weapon DMG known, base damage per hit is DMG + fSTR (one fitted fSTR), so
    weapon swaps are handled. Otherwise one base damage is fitted, held to the weapon type's
    plausible range."""
    kept, folded, params, dropped = _select_tags(samples, lambda s: held_dia(s["tags"])[0])
    if len(kept) < MIN_DEF_HITS:
        return {"status": "need more hits", "n": len(kept), "dropped": dropped, "folded": folded}
    use_dmg = all(s.get("dmg") for s in kept)
    b_range = None if use_dmg else TYPE_BASE_RANGE.get(weapon)
    correction = 0.05 * level_diff
    index = {t: i for i, t in enumerate(params)}
    # Attack over what Dia leaves of DEF: the ratio comes out the same as lowering DEF would make it.
    data = [(s["damage"], s["attack"] / held_dia(s["tags"])[1], [index[t] for t in s["tags"] if t in index],
             s.get("dmg") or 0.0) for s in kept]
    uniform = OUTLIER_SHARE / (max(d[0] for d in data) * 1.3)
    min_dmg = min(d[3] for d in data)
    dmgs = sorted(d[3] for d in data)
    typical_dmg = dmgs[len(dmgs) // 2]
    f_range = fstr_range(typical_dmg) if use_dmg else None
    n_tags = len(params)

    def base_of(theta, dmg):
        return dmg + theta[0] if use_dmg else math.exp(theta[0])

    def make_nll(dataset):
        # Hits at the same Attack, debuffs and weapon DMG share their pDIF range, so that part is
        # worked out once per group instead of once per hit. This loop is where a fit spends its time.
        grouped = defaultdict(list)
        for damage, attack, tag_ids, dmg in dataset:
            grouped[(attack, tuple(tag_ids), dmg)].append(damage)
        grouped = list(grouped.items())

        def nll(theta):
            return _penalty(theta) + _data_nll(theta, grouped)
        return nll

    def _penalty(theta):
        total = 0.0
        # Every tag fitted here lowers DEF, so an effect can't raise it (or cut more than ~65%).
        # Without this, a debuff that's up for nearly the whole fight trades off against the base
        # DEF and the search can settle on nonsense like "Box Step raises DEF 80%".
        for k in range(n_tags):
            effect = theta[2 + k]
            if effect > 0:
                total += 2e4 * effect ** 2
            elif effect < EFFECT_FLOOR:
                total += 2e4 * (EFFECT_FLOOR - effect) ** 2
        if use_dmg:
            if min_dmg + theta[0] <= 1:
                return 1e12
            if theta[0] < f_range[0]:
                total += 1e3 * ((f_range[0] - theta[0]) / 5) ** 2
            elif theta[0] > f_range[1]:
                total += 1e3 * ((theta[0] - f_range[1]) / 5) ** 2
        elif b_range:
            log_b = theta[0]
            if log_b < math.log(b_range[0]):
                total += 1e4 * (math.log(b_range[0]) - log_b) ** 2
            elif log_b > math.log(b_range[1]):
                total += 1e4 * (log_b - math.log(b_range[1])) ** 2
        return total

    def _data_nll(theta, grouped):
        log_def = theta[1]
        mix = _mix(theta[2 + n_tags], theta[3 + n_tags])
        keep, log, exp = 1 - OUTLIER_SHARE, math.log, math.exp
        total = 0.0
        for (attack, tag_ids, dmg), damages in grouped:
            base = base_of(theta, dmg)
            lower, upper = _bounds(attack / exp(log_def + sum(theta[2 + k] for k in tag_ids)) - correction)
            scale = 1.0 / ((upper - lower) * (R_HI - R_LO))
            parts = [(q * scale / (m * base), m * base * upper, m * base * lower) for q, m in zip(mix, MULTIPLIERS)]
            for damage in damages:
                density = 0.0
                for weight, top, bottom in parts:   # _pdif_density(damage / (m * base), lower, upper) / (m * base)
                    r_lo = damage / top
                    if r_lo < R_LO:
                        r_lo = R_LO
                    r_hi = R_HI
                    if bottom > 0 and damage < R_HI * bottom:
                        r_hi = damage / bottom
                    if r_hi > r_lo:
                        density += weight * log(r_hi / r_lo)
                total -= log(keep * density + uniform)
        return total

    nll = make_nll(data)
    sample = random.Random(1).sample(data, SEARCH_SAMPLE) if len(data) > SEARCH_SAMPLE else data
    search_nll = make_nll(sample) if sample is not data else nll
    steps_total = len(SEARCH_RATIOS) * len(SEARCH_DOUBLE_STARTS) + SEARCH_POLISH + 3 + 3
    steps_done = [0]

    def tick():
        steps_done[0] += 1
        if report:
            report(min(steps_done[0] / steps_total, 1.0))

    damages = sorted(d[0] for d in data)
    low_damage = damages[len(damages) // 4]   # lower quartile: mostly x1 hits
    median_attack = sorted(d[1] for d in data)[len(data) // 2]
    step0 = (8.0, 3.0, 1.0) if use_dmg else (0.15, 0.05, 0.02)
    # The likelihood has local dips (the damage spread can fit two different ratios), so search
    # from many ratios and both a low and a high double-damage share, then polish the best three.
    candidates = []
    for ratio in SEARCH_RATIOS:
        lower, upper = _bounds(ratio)
        base_start = low_damage / ((lower + upper) / 2 * 1.025)
        if use_dmg:
            first = min(max(base_start - typical_dmg, f_range[0]), f_range[1])
        else:
            if b_range:
                base_start = min(max(base_start, b_range[0]), b_range[1])
            first = math.log(base_start)
        for double in SEARCH_DOUBLE_STARTS:
            start = [first, math.log(median_attack / (ratio + correction))] + [0.0] * n_tags + [double, -4.0]
            candidates.append(nelder_mead(search_nll, start, [step0[0], 0.15] + [0.1] * n_tags + [0.5, 0.5],
                                          iters=SEARCH_ITERS[0]))
            tick()
    candidates.sort(key=lambda c: c[1])
    polished = []
    for candidate, _ in candidates[:SEARCH_POLISH]:
        polished.append(nelder_mead(nll, candidate, [step0[1], 0.05] + [0.05] * n_tags + [0.3, 0.3],
                                    iters=SEARCH_ITERS[1]))
        tick()
    point, value = min(polished, key=lambda c: c[1])
    point, value = nelder_mead(nll, point, [step0[2], 0.02] + [0.02] * n_tags + [0.1, 0.1], iters=SEARCH_ITERS[2])
    tick()
    # Next-best basins, judged on all hits, for the ambiguity check below.
    others = []
    for candidate, _ in candidates[SEARCH_POLISH:SEARCH_POLISH + 3]:
        others.append(nelder_mead(nll, candidate, [step0[1], 0.05] + [0.05] * n_tags + [0.3, 0.3], iters=120))
        tick()
    # A clearly different DEF that fits about as well means the spread alone can't decide.
    def at_bound(theta):
        # Pinned to the edge of the plausible base-damage range: its real optimum lies outside.
        if use_dmg:
            return min(abs(theta[0] - f_range[0]), abs(theta[0] - f_range[1])) < 1.0
        if b_range:
            return min(abs(theta[0] - math.log(b_range[0])), abs(theta[0] - math.log(b_range[1]))) < 0.01
        return False

    alternatives = []
    for other, other_value in sorted(polished + others, key=lambda c: c[1]):
        if at_bound(other):
            continue
        if other_value - value < 2.0 and abs(other[1] - point[1]) > math.log(1.15):
            if all(abs(other[1] - math.log(a["def"])) > math.log(1.05) for a in alternatives):
                alternatives.append({"def": math.exp(other[1]), "base_damage": base_of(other, typical_dmg),
                                     "nll_gap": other_value - value})
    mix = _mix(point[2 + n_tags], point[3 + n_tags])
    # Debuff effects' uncertainties, with the x2/x3 frequencies held at their fit (a share fitted
    # to ~0 sits on a boundary and would make the full Hessian singular).
    fixed_tail = point[2 + n_tags:]
    ses = standard_errors(lambda core: nll(list(core) + fixed_tail), point[:2 + n_tags],
                          [0.5 if use_dmg else 2e-2] + [2e-2] * (1 + n_tags))
    tick()
    # The DEF range comes from the profile likelihood, not that Hessian. Base damage and DEF
    # trade off almost exactly (more base and more DEF give the same average hit, only the
    # spread's width tells them apart), and along that ridge the likelihood is kinked by the
    # pDIF range's hard edges. A finite-difference Hessian misjudges the ridge: in simulated
    # fights it stated about +/-0.7% where the real error was +/-3-5% (the 90% range held the
    # true DEF about a quarter of the time), or came out unusable. The profile follows the ridge.
    def slide(theta, log_def):
        # Along the ridge an average hit stays put: base damage changes as DEF does.
        scale = math.exp(log_def - theta[1])
        moved = (typical_dmg + theta[0]) * scale - typical_dmg if use_dmg else theta[0] + log_def - theta[1]
        return [moved, log_def] + theta[2:]

    low_def, high_def = profile_range(nll, point, value, 1, [step0[2], 0.02] + [0.02] * n_tags + [0.3, 0.3],
                                      DEF_RANGE_DROP, 0.02, PROFILE_LIMIT, slide)
    tick()

    log_def = point[1]
    se = (high_def - low_def) / (2 * Z90) if low_def is not None and high_def is not None else None
    base_def = math.exp(log_def)
    ratios = sorted(d[1] / math.exp(log_def + sum(point[2 + k] for k in d[2])) - correction for d in data)
    median_ratio = ratios[len(ratios) // 2]

    effects = []
    for tag, k in index.items():
        theta, se_k = point[2 + k], ses[2 + k]
        effects.append({
            "tag": tag, "hits": sum(1 for d in data if k in d[2]),
            "pct": (math.exp(theta) - 1) * 100,
            "low": (math.exp(theta - Z90 * se_k) - 1) * 100 if se_k else None,
            "high": (math.exp(theta + Z90 * se_k) - 1) * 100 if se_k else None,
        })
    # Dia's fixed rates are listed with the rest, marked as held.
    seen = Counter(t for s in kept for t in s["tags"] - held_dia(s["tags"])[0])
    for tag, count in sorted(seen.items()):
        pct = -100 * _DEF_DOWN[tag.split("+")[0]]
        effects.append({"tag": tag, "hits": count, "pct": pct, "low": pct, "high": pct, "held": True})

    contexts = []
    by_context = defaultdict(list)
    for item, s in zip(data, kept):
        by_context[_label(s["tags"] - set(folded))].append((item, s))
    for label, found in sorted(by_context.items(), key=lambda kv: -len(kv[1])):
        items, held = [item for item, _ in found], held_dia(found[0][1]["tags"])[1]
        defense = math.exp(log_def + sum(point[2 + k] for k in items[0][2]))   # with Dia in each hit's Attack
        pits = []
        for damage, attack, _, dmg in items:
            base = base_of(point, dmg)
            lower, upper = _bounds(attack / defense - correction)
            pits.append(sum(q * _pdif_cdf(damage / (m * base), lower, upper) for q, m in zip(mix, MULTIPLIERS)))
        p = ks_p(pits)
        contexts.append({
            "context": label, "n": len(items), "predicted_def": defense * held,
            "attack": sorted(s["attack"] for _, s in found)[len(items) // 2],
            "fit_p": p, "check": None if p is None else ("fits" if p >= 0.01 else "doesn't fit"),
        })

    def hit_logdensity(item, extra):
        damage, attack, tag_ids, dmg = item
        base = base_of(point, dmg)
        defense = math.exp(log_def + extra + sum(point[2 + k] for k in tag_ids))
        lower, upper = _bounds(attack / defense - correction)
        density = sum(q * _pdif_density(damage / (m * base), lower, upper) / (m * base)
                      for q, m in zip(mix, MULTIPLIERS))
        return math.log((1 - OUTLIER_SHARE) * density + uniform)

    hit_curves = [[-hit_logdensity(item, extra) for extra in DEF_GRID] for item in data]

    return {
        "status": "estimate", "n": len(kept), "dropped": dropped, "folded": folded, "dia_held": True,
        "_kept": kept, "_hit_curves": hit_curves,
        "base_def": base_def,
        "low": math.exp(low_def) if se else None,
        "high": math.exp(high_def) if se else None,
        "se_log": se, "confidence": _within_5pct(se),
        "base_damage": base_of(point, typical_dmg), "median_ratio": median_ratio,
        "weapon_dmg": typical_dmg if use_dmg else None, "fstr": point[0] if use_dmg else None,
        "base_range": b_range, "fstr_range": f_range,
        "double_damage_pct": mix[1] * 100, "triple_damage_pct": mix[2] * 100,
        "effects": effects, "contexts": contexts, "nll": value, "alternatives": alternatives,
    }


# Debuffs whose strength depends on who cast them (a geomancer's Frailty runs from about -15%
# to past -40% with their gear and abilities), so there's no single number to learn. Hits under
# one never go into the base fit. Each application is measured on its own against the base DEF
# from the hits around it, and the monster carries the range of what's been seen.
VARIABLE_PATTERNS = [r"Frailty"]
VARIABLE_GRID = [-x / 100 for x in range(0, 91)]   # log change in DEF: none .. about -59%
VARIABLE_GAP = 120       # seconds without a hit under it: a new application
VARIABLE_MIN = 20        # hits an application needs to be measured


# Same for Evasion: Distract III scales with the caster's enfeebling skill and MND.
EVA_VARIABLE_PATTERNS = [r"^Distract III"]
EVA_VARIABLE_GRID = list(range(0, -451, -3))   # change in Evasion: none .. -450 (Saboteur and full gear on a normal monster)


def variable_tags(tags, patterns=VARIABLE_PATTERNS):
    return frozenset(t for t in tags if any(re.search(p, t.replace("flag:", ""), re.I) for p in patterns))


def _applications(samples, patterns):
    """Splits swings or hits under a variable debuff into applications: one stretch of it on one monster."""
    groups, current = [], []
    for s in sorted(samples, key=lambda s: (s.get("mob") or 0, s["t"])):
        tag = _label(variable_tags(s["tags"], patterns))
        if current and (s.get("mob") != current[-1][1].get("mob") or tag != current[-1][0]
                        or s["t"] - current[-1][1]["t"] > VARIABLE_GAP):
            groups.append(current)
            current = []
        current.append((tag, s))
    if current:
        groups.append(current)
    return groups


def measure_variable_evasion(fit, samples, level_diff=0):
    """Each application of a variable Evasion debuff against a fitted base Evasion:
    {tag, mob, start, end, n, offset, low, high}. Swings at the hit cap only say "at least this
    much", so an application whose range runs off the scale is marked open."""
    if fit.get("base_eva") is None or not samples:
        return []
    steady = {e["tag"]: e["offset"] for e in fit.get("effects") or []}
    folded = set(fit.get("folded") or [])
    shift = 2 * level_diff
    out = []
    for group in _applications(samples, EVA_VARIABLE_PATTERNS):
        usable = [s for _, s in group
                  if (s["tags"] - variable_tags(s["tags"], EVA_VARIABLE_PATTERNS) - folded) <= steady.keys()]
        if len(usable) < VARIABLE_MIN:
            continue
        curve = []
        for extra in EVA_VARIABLE_GRID:
            total = 0.0
            for s in usable:
                evasion = fit["base_eva"] + extra + eva_offset((t, steady[t]) for t in s["tags"] if t in steady)
                rate = min(max(75 + (s["acc"] - evasion) / 2 - shift, HIT_FLOOR), s["cap"]) / 100
                total -= math.log(rate if s["hit"] else 1 - rate)
            curve.append(total)
        best = min(curve)
        inside = [g for v, g in zip(curve, EVA_VARIABLE_GRID) if v <= best + NLL_90]
        out.append({"tag": group[0][0], "mob": group[0][1].get("mob"), "start": group[0][1]["t"],
                    "end": group[-1][1]["t"], "n": len(usable), "offset": EVA_VARIABLE_GRID[curve.index(best)],
                    "low": min(inside), "high": max(inside), "open": min(inside) == EVA_VARIABLE_GRID[-1]})
    return out


def measure_variable(fit, samples, level_diff=0):
    """Measures each application of a variable debuff against a fitted base DEF.
    samples: this player's hits on the monster with a variable debuff up. Returns one entry per
    application: {tag, mob, start, end, n, pct, low, high} (pct: change in DEF, 90% range)."""
    if not fit.get("base_def") or not samples:
        return []
    steady, split = _known_effects(fit)
    double, triple = (fit.get("double_damage_pct") or 0) / 100, (fit.get("triple_damage_pct") or 0) / 100
    mix = (1 - double - triple, double, triple)
    use_dmg = fit.get("fstr") is not None
    log_def, correction = math.log(fit["base_def"]), 0.05 * level_diff

    groups = _applications(samples, VARIABLE_PATTERNS)

    out = []
    for group in groups:
        tag = group[0][0]
        usable = [(s, held * math.prod(steady[t] for t in tags)) for s, (tags, held) in
                  ((s, split(s["tags"] - variable_tags(s["tags"]))) for _, s in group)
                  if tags <= steady.keys() and (s.get("dmg") or not use_dmg)]
        if len(usable) < VARIABLE_MIN:
            continue
        uniform = OUTLIER_SHARE / (max(s["damage"] for s, _ in usable) * 1.3)
        curve = []
        for extra in VARIABLE_GRID:
            total = 0.0
            for s, others in usable:
                base = s["dmg"] + fit["fstr"] if use_dmg else fit["base_damage"]
                lower, upper = _bounds(s["attack"] / (math.exp(log_def + extra) * others) - correction)
                density = sum(q * _pdif_density(s["damage"] / (m * base), lower, upper) / (m * base)
                              for q, m in zip(mix, MULTIPLIERS) if q > 0)
                total -= math.log((1 - OUTLIER_SHARE) * density + uniform)
            curve.append(total)
        best = min(curve)
        inside = [g for v, g in zip(curve, VARIABLE_GRID) if v <= best + NLL_90]
        to_pct = lambda g: (math.exp(g) - 1) * 100
        out.append({"tag": tag, "mob": group[0][1].get("mob"), "start": group[0][1]["t"], "end": group[-1][1]["t"],
                    "n": len(usable), "pct": to_pct(VARIABLE_GRID[curve.index(best)]),
                    "low": to_pct(min(inside)), "high": to_pct(max(inside))})
    return out


def current_state(fit, samples, level_diff, weapon_class):
    """DEF under the debuffs up at your most recent hit, with your Attack then, the resulting
    Attack/DEF ratio and pDIF range, and the Attack you'd need to reach the pDIF cap."""
    latest = max(samples, key=lambda s: s["t"])
    effects, split = _known_effects(fit)
    tags, held = split(latest["tags"])
    unknown = sorted(t for t in tags if t not in effects)
    state = {"context": _label(latest["tags"]), "attack": latest["attack"], "t": latest["t"], "unknown": unknown}
    if unknown:
        return state   # a debuff with no measured effect yet: DEF unknown
    defense = fit["base_def"] * held * math.prod(effects[tag] for tag in tags)
    correction = 0.05 * level_diff
    ratio = latest["attack"] / defense - correction
    lower, upper = pdif_bounds(max(ratio, 0.05))
    cap = PDIF_CAP.get(weapon_class, 3.25)
    cap_ratio = RATIO_CAP.get(weapon_class, 3.625)
    state.update(defense=defense, ratio=ratio, pdif_low=min(lower, cap), pdif_high=min(upper, cap),
                 pdif_cap=cap, capped=ratio >= cap_ratio, attack_for_cap=(cap_ratio + correction) * defense)
    return state


# ---------------------------------------------------------------- when fits run
#
# A fit is made once there's enough data for a good estimate, then checked rather than refined.
# Each stored fit is in one of these states:
#   collecting  fewer than FIRST_FIT samples: not fitted at all, as a smaller fit is too unreliable.
#   verifying   fitted, and waiting for as many samples again from runs that weren't in it. Then
#               the fit is checked against them, held as it is (verify_defense, verify_evasion):
#               it passes when the new data agrees with its estimate within TOLERANCE, and is
#               verified. If it fails, it's fitted again on everything and checked the same way.
#   waiting     the fit gave no estimate (only a bound, or nothing identifiable): it's tried
#               again once there are twice the samples.
#   poor        a DEF estimate that can't be trusted (poor_fit): it doesn't match its own hits, or
#               sits at the edge of its limits. Never verified, and tried again like "waiting".
#   verified    locked: reused as it is from then on (`admin unlock` reopens it).
# A fit stored under older formulas (MODEL) is checked against its own data as the current
# formulas read it, the same way, and fitted again only if that shows it wrong. Those refits run
# one per analysis pass, the fit with the most data first (plan_refits). An older DEF fit is also
# fitted again if it's poor, or if it measured Dia or folded it into its base.

FIRST_FIT = {"DEF": 150, "EVA": 400}
# DEF: in simulated fights, about 90% of fits from 150 hits land within 5% of the true DEF, and
# more hits barely improve that: the misses are fits that settled on a wrong answer, which the
# check against other runs catches. EVA: from 400 swings a fit is within 20 Evasion most of the
# time where Accuracy varies around the monster's, and about 70% of the time near the hit cap,
# where it more often gives only a bound and waits for twice the swings.
UNITS = {"DEF": "hits", "EVA": "swings"}
TOLERANCE = {"DEF": math.log(1.05), "EVA": 20.0}   # a good estimate: within 5% DEF, 20 Evasion
VERIFY_P, VERIFY_Z = 0.01, 2.576
MODEL = {"DEF": 6, "EVA": 4}
# Bump a kind's MODEL when a change to how its samples are read or fitted could make a stored fit
# wrong. Fits stored before it was kept count as older. 4: Temenos and Apollyon's Damage Taken,
# variable debuffs kept out of the base, Evasion debuffs that don't stack, and hits under a
# monster's own DEF or Evasion boost left out. DEF 5: the stated 90% range from the profile
# likelihood (a fit the check passes keeps its estimate; its range is new once it's refitted).
# DEF 6: Dia held at its known rate, and a limit on how many hits count as doubled or tripled.
FIT_MAX_HITS = 1500        # a DEF fit uses at most this many hits, the earliest; fit time grows with hits


def _src(sample):
    """The run a sample came from: a session, split where it changed zone."""
    return str(sample.get("src"))


def _pieces(items, size):
    """items (each with "t") in time order, cut into pieces of `size`; a short last piece joins the one before."""
    ordered = sorted(items, key=lambda item: item[0]["t"])
    pieces = [ordered[i:i + size] for i in range(0, len(ordered), size)]
    if len(pieces) > 1 and len(pieces[-1]) < size:
        short = pieces.pop()
        pieces[-1] = pieces[-1] + short
    return pieces


def _check(items, size, passes):
    """Most pieces must pass. A test of a thousand hits at once would fail a fit over any small
    misfit of shape; in pieces the size of a first fit, it fails only a fit that's wrong."""
    pieces = _pieces(items, size)
    if not pieces:
        return None
    passed = sum(1 for piece in pieces if passes(piece))
    return {"pieces": len(pieces), "passed": passed, "samples": len(items), "ok": passed * 2 > len(pieces)}


def verify_defense(fit, samples, level_diff=0):
    """Whether hits agree with a stored DEF fit, held as it is (its base damage, double damage
    and debuff effects) except for DEF, which may be anywhere within TOLERANCE of its estimate.
    Each piece passes if some DEF there leaves its hits' place in their pDIF range uniform (KS).
    Hits under a debuff the fit has no number for are left out. None if it has no DEF to check."""
    if not fit.get("base_def") or fit.get("status") != "estimate":
        return None
    effects, split = _known_effects(fit)
    double, triple = (fit.get("double_damage_pct") or 0) / 100, (fit.get("triple_damage_pct") or 0) / 100
    mix = (1 - double - triple, double, triple)
    correction = 0.05 * level_diff
    items = []
    for s in samples:
        tags, held = split(s["tags"])
        if any(t not in effects for t in tags):
            continue
        base = s["dmg"] + fit["fstr"] if fit.get("fstr") is not None and s.get("dmg") else fit.get("base_damage")
        if base:
            items.append((s, base, held * math.prod(effects[t] for t in tags)))
    steps = [TOLERANCE["DEF"] * k / 5 for k in range(-5, 6)]

    def passes(piece):
        for step in steps:
            defense = fit["base_def"] * math.exp(step)
            pits = []
            for s, base, effect in piece:
                lower, upper = _bounds(s["attack"] / (defense * effect) - correction)
                pits.append(sum(q * _pdif_cdf(s["damage"] / (m * base), lower, upper) for q, m in zip(mix, MULTIPLIERS)))
            p = ks_p(pits)
            if p is None or p >= VERIFY_P:
                return True
        return False
    return _check(items, FIRST_FIT["DEF"], passes)


def verify_evasion(fit, samples, level_diff=0):
    """verify_defense for Evasion: each piece passes if, with Evasion somewhere within TOLERANCE
    of the estimate, the hits it counts are within VERIFY_Z standard deviations of expected."""
    if fit.get("base_eva") is None or fit.get("status") != "estimate":
        return None
    effects = {e["tag"]: e["offset"] for e in fit.get("effects") or []}
    folded = set(fit.get("folded") or [])
    shift = 2 * level_diff
    items = []
    for s in samples:
        tags = set(s["tags"]) - folded
        if all(t in effects for t in tags):
            items.append((s, eva_offset([(t, effects[t]) for t in tags])))

    def passes(piece):
        observed = sum(1 for s, _ in piece if s["hit"])
        for step in range(-int(TOLERANCE["EVA"]), int(TOLERANCE["EVA"]) + 1, 5):
            rates = [min(max(75 + (s["acc"] - (fit["base_eva"] + step + offset)) / 2 - shift, HIT_FLOOR), s["cap"]) / 100
                     for s, offset in piece]
            variance = sum(r * (1 - r) for r in rates)
            if variance <= 0 or abs(observed - sum(rates)) / math.sqrt(variance) < VERIFY_Z:
                return True
        return False
    return _check(items, FIRST_FIT["EVA"], passes)


class RefitPlan:
    """Fits shown wrong under the current formulas, most data first: one is fitted again per pass."""

    def __init__(self, queue=()):
        self.queue = sorted(queue, reverse=True)   # [(samples, key)]
        self.taken = None

    def take(self, key):
        if self.taken is None and self.queue and self.queue[0][1] == key:
            self.taken = key
            return True
        return False

    def position(self, key):
        keys = [k for _, k in self.queue if k != self.taken]
        return keys.index(key) + 1 if key in keys else None

    def waiting(self):
        return sum(1 for _, k in self.queue if k != self.taken)


def _superseded(fit):
    """Why an older DEF fit has to go even if its hits agree with it, or None."""
    if fit.get("status") != "estimate" or fit.get("dia_held"):
        return None
    dia = [t for t in (fit.get("folded") or []) + [e["tag"] for e in fit.get("effects") or []]
           if t.split("+")[0] in DIA_DOWN]
    return "Dia is part of its base or was measured, not held at its known rate" if dia else poor_fit(fit)


def _outdated(cache, key, kind, entry, samples, verify):
    """Whether a stored fit made under older formulas is shown wrong by its data as the current
    formulas read it. One that isn't is stamped current and kept (locked or not); the verdict on
    one that is is kept on it, so it isn't checked again every pass."""
    fit = entry["fit"]
    if fit.get("model") == MODEL[kind]:
        return False
    found = fit.get("model_check")
    if not found or found.get("model") != MODEL[kind]:
        check = verify(fit, samples)
        why = _superseded(fit) if kind == "DEF" else None
        if why:
            check = dict(check or {}, ok=False, why=why)
        if check is None or check["ok"]:
            fit["model"] = MODEL[kind]
            fit.pop("model_check", None)
        else:
            fit["model_check"] = dict(check, model=MODEL[kind])
        if not getattr(cache, "read_only", False):
            cache.fit_put(key, "", entry["n"], entry["locked"], entry["locked_n"], fit)
        found = fit.get("model_check")
    return bool(found) and fit.get("model") != MODEL[kind]


def _too_small(entry, kind):
    """A fit made by an older version from too few samples to rely on: treated as if there were
    none, so it's neither served nor queued to be fitted again."""
    return not entry["locked"] and entry["n"] < FIRST_FIT[kind]


def plan_refits(cache, def_groups, eva_groups, level_diff=0):
    """Checks every stored fit made under older formulas (_outdated) and lists those shown wrong,
    so they're fitted again one per pass, the one with the most data first."""
    if cache is None or getattr(cache, "read_only", False):
        return RefitPlan()
    queue = []
    for kind, inputs, verify in (("DEF", _def_inputs(def_groups, level_diff), verify_defense),
                                 ("EVA", _eva_inputs(eva_groups, level_diff), verify_evasion)):
        for key, _, _, _, samples in inputs:
            entry = cache.fit_get(key)
            if entry and not _too_small(entry, kind) and _outdated(cache, key, kind, entry, samples, lambda f, s, v=verify: v(f, s, level_diff)):
                queue.append((len(samples), key))
    return RefitPlan(queue)


def _hash_samples(key, samples):
    digest = hashlib.sha1(key.encode())
    for s in sorted(samples, key=lambda s: (s["t"], s.get("damage") or 0, s.get("hand") or 0)):
        digest.update(repr((s["t"], s.get("damage"), s.get("attack"), s.get("dmg"), s.get("hit"), s.get("acc"),
                            s.get("cap"), s.get("hand"), sorted(s["tags"]), s.get("mob"), s.get("hpp"))).encode())
    return digest.hexdigest()


PIN_AGREE = {"DEF": lambda a, b: abs(math.log(a / b)) <= math.log(1.05), "EVA": lambda a, b: abs(a - b) <= 20}


def _pinned_targets(cache, kind, level_diff=0):
    """Locked fits of this kind ('DEF' or 'EVA') made under the current level correction:
    {target: {player: [value, ...]}}."""
    out = defaultdict(lambda: defaultdict(list))
    if cache is None or not hasattr(cache, "locked_fits"):
        return out
    for key, *_ in cache.locked_fits():
        parts = key.split("|")
        if parts[0] != kind or len(parts) <= 2 or parts[-1] != str(level_diff):
            continue   # (a fit under another level correction isn't being served, so it settles nothing)
        fit = (cache.fit_get(key) or {}).get("fit") or {}
        out[parts[2]][parts[1]].append(fit.get("base_def" if kind == "DEF" else "base_eva"))
    return out


def _verified(locked, kind):
    """Whether locked fits ({player: [values]}) settle the monster for everyone.

    DEF: one locked fit is enough. Attack comes straight from the game's status packet and the
    fit is anchored on weapon DMG, so there's little a player can get wrong.
    Evasion: two different players' locked fits must agree. Accuracy isn't in any packet; it
    comes from /checkparam or is typed in, so one player's can be stale without anyone knowing."""
    values = [(name, v) for name, found in locked.items() for v in found if v]
    if kind == "DEF":
        return bool(values)
    return any(a != b and PIN_AGREE[kind](x, y) for a, x in values for b, y in values)


def _is_pinned(pins, kind, target, player):
    """How settled the monster is for this player's fits of this kind:
      2  verified (see _verified): closed to everyone.
      1  measured by this player: they have a locked fit of their own, so their other fits on it
         stop too. For Evasion that never stops anyone else: if their Accuracy was wrong, another
         player's data is the only thing that can show it.
      0  still learning."""
    locked = pins.get(target) or {}
    return 2 if _verified(locked, kind) else 1 if player in locked else 0


_USABLE = ("estimate", "near cap", "hit-capped", "pDIF-capped", "at hit floor")


def _cached_fit(cache, key, kind, samples, compute, verify, pinned=0, plan=None):
    """The fit for one player and monster, run only when it's due (see "when fits run" above).
    `samples` is everything there is; `compute()` fits (on at most FIT_MAX_HITS of them);
    `verify(fit, samples)` checks a stored fit; `pinned` is _is_pinned's answer for this player
    and monster; `plan` the pass's RefitPlan. A cache marked read_only (a filtered analysis) is
    only read: its fits are served as they are, and one it lacks is fitted but not stored."""
    n, unit, first = len(samples), UNITS[kind], FIRST_FIT[kind]
    if cache is None:
        return compute(), {"cached": False, "locked": False}
    read_only = getattr(cache, "read_only", False)
    entry = cache.fit_get(key)
    if entry and _too_small(entry, kind):
        entry = None

    def fresh(why):
        fit = compute()
        fit.update(model=MODEL[kind], sources=sorted({_src(s) for s in samples}))
        if not read_only:
            cache.fit_put(key, "", n, False, None, fit)
        state = "poor" if fit.get("poor") else "verifying" if fit.get("status") == "estimate" else "waiting"
        return fit, {"cached": False, "locked": False, "state": state, "why": why, "fitted_n": n,
                     **({"have": 0, "need": min(n, FIT_MAX_HITS)} if state == "verifying" else {"need": 2 * n})}

    def served(fit, state, **more):
        return fit, {"cached": True, "locked": entry["locked"], "state": state, "fitted_n": entry["n"],
                     "locked_n": entry["locked_n"], **more}

    if entry is None:
        if pinned == 2:
            return ({"status": "not fitted: this monster is already verified", "n": n, "swings": n},
                    {"cached": True, "locked": False, "state": "settled by others", "fitted_n": 0})
        if n < first:
            return ({"status": f"need more {unit}: {n} of {first} for a first fit", "n": n, "swings": n},
                    {"cached": False, "locked": False, "state": "collecting", "have": n, "need": first})
        return fresh("first fit")
    if _outdated(cache, key, kind, entry, samples, verify):
        if plan is not None and plan.take(key) and not read_only:
            return fresh("fitted again: the current formulas show the old fit wrong")
        entry = cache.fit_get(key) or entry
        return served(entry["fit"], "refit queued", position=plan.position(key) if plan else None,
                      check=entry["fit"].get("model_check"))
    fit = entry["fit"]
    if entry["locked"]:
        return served(fit, "verified", check=fit.get("verified"))
    if pinned == 2 or (pinned and fit.get("status", "").startswith(_USABLE)):
        return served(fit, "settled by others" if pinned == 2 else "settled by your other fit")
    if fit.get("status") != "estimate" or fit.get("poor"):
        again = max(2 * entry["n"], first)
        if n >= again and not read_only:
            return fresh(f"fitted again: twice the {unit} since a fit that gave no {'reliable ' if fit.get('poor') else ''}estimate")
        return served(fit, "poor" if fit.get("poor") else "waiting", have=n, need=again)
    if not fit.get("sources"):
        # Stored before runs were kept with it: everything there is now counts as its own data.
        fit["sources"] = sorted({_src(s) for s in samples})
        if not read_only:
            cache.fit_put(key, "", entry["n"], False, None, fit)
    own = set(fit["sources"])
    new = [s for s in samples if _src(s) not in own]
    need = min(entry["n"], FIT_MAX_HITS) if kind == "DEF" else entry["n"]
    if len(new) < need or read_only:
        return served(fit, "verifying", have=len(new), need=need)
    check = verify(fit, new)
    if check is None or check["samples"] < need:
        # Not enough of them can be checked yet (under a debuff the fit has no number for).
        return served(fit, "verifying", have=check["samples"] if check else 0, need=need)
    if check["ok"]:
        fit["verified"] = check
        cache.fit_put(key, "", entry["n"], True, n, fit)
        entry = dict(entry, locked=True, locked_n=n)
        return served(fit, "verified", check=check)
    result = fresh("fitted again: other runs didn't agree with it")
    result[1]["failed_check"] = check
    return result


def _cached_variable(cache, key, fit, varied, level_diff, measure=None):
    """measure_variable (or `measure`), reused while the base fit and the hits under the debuff are unchanged."""
    measure = measure or measure_variable
    if cache is None or not hasattr(cache, "saved_get"):
        return measure(fit, varied, level_diff)
    base = f"{fit.get('base_def')}|{fit.get('base_eva')}|{fit.get('fstr')}|{fit.get('base_damage')}"
    sig = _hash_samples(f"{key}|{base}", varied)
    saved = cache.saved_get("variable", key)
    if saved and saved[0] == sig:
        return saved[1]
    found = measure(fit, varied, level_diff)
    cache.saved_put("variable", key, sig, found)
    return found


def _with_findings(fit, casts, grid, to_size):
    """Runs the anomaly scan while the per-sample curves exist, then drops them (they're large
    and only needed here), so the fit can be stored."""
    kept, curves = fit.pop("_kept", None), fit.pop("_hit_curves", None)
    fit["anomaly_findings"] = scan_factors(kept, curves, grid, casts, to_size) if kept else []
    return fit


def defense_samples(rows):
    """Own non-critical main-hand hits, grouped for the DEF fits:
    {(player, target, weapon, has weapon DMG): [sample, ...]}. Damage is as dealt, before the
    monster's zone-wide Damage Taken (see DAMAGE_TAKEN)."""
    groups = defaultdict(list)
    for row in rows:
        if (row.get("kind") != "melee" or not row.get("is_me") or row.get("crit")
                or not row.get("damage") or not row.get("attack")):
            continue
        weapon = row.get("weapon") or "?"
        hand = row.get("hand") or 0
        if not (hand == 0 or (weapon == "Hand-to-Hand" and hand == 1)) or relevant_tags(row, DEF_RAISERS):
            continue
        dmg = row.get("main_dmg")
        key = (row.get("actor") or row.get("uploader") or "?", row.get("target") or "?", weapon, bool(dmg))
        groups[key].append({"damage": float(row["damage"]) / damage_taken(row.get("zone")), "attack": float(row["attack"]),
                            "tags": relevant_tags(row, DEF_PATTERNS), "t": row.get("t") or 0,
                            "dmg": float(dmg) if dmg else None, "mob": row.get("target_id"),
                            "hpp": row.get("target_hpp"), "src": row_source(row)})
    return groups


def row_source(row):
    """A row's run, near enough from the row alone: its session and zone. (The all-data analysis
    splits sessions at every zone change, a 'zone' row included; see analysis.py.)"""
    return f"{row.get('uploader') or row.get('actor')}\n{row.get('session')}\n{row.get('zone')}"


def _def_inputs(groups, level_diff=0):
    """(key, group key, every hit, hits under a variable debuff, the hits a base fit may use) per group."""
    for (player, target, weapon, has_dmg) in sorted(groups):
        everything = groups[(player, target, weapon, has_dmg)]
        varied = [s for s in everything if variable_tags(s["tags"])]
        samples = [s for s in everything if not variable_tags(s["tags"])] if varied else everything
        yield (f"DEF|{player}|{target}|{weapon}|{int(has_dmg)}|{level_diff}", (player, target, weapon, has_dmg),
               everything, varied, samples)


def fit_defense(rows, level_diff=0, progress=None, cache=None, casts=None, groups=None, plan=None):
    """One fit per player, target and weapon type. Hits with and without weapon DMG on the row
    are fitted separately (the DMG ones as DMG + fSTR, the others within the type's range).
    With a cache, a fit runs only when it's due (_cached_fit). `groups` (from defense_samples)
    can be passed instead of rows; `plan` is the pass's RefitPlan."""
    casts = cast_timelines(rows) if casts is None else casts
    groups = defense_samples(rows) if groups is None else groups
    out = []
    inputs = list(_def_inputs(groups, level_diff))
    pinned = _pinned_targets(cache, "DEF", level_diff)
    for number, (key, (player, target, weapon, has_dmg), everything, varied, samples) in enumerate(inputs, 1):
        taken = min((s.get("taken", 1.0) for s in samples), default=1.0)
        report = None
        if progress:
            label = f"DEF fit {number}/{len(inputs)}: {target} ({player}, {len(samples)} hits)"
            report = lambda text, fraction, label=label, number=number: progress(
                f"{label}: {text}", (number - 1 + fraction) / len(inputs))
        # At most FIT_MAX_HITS, the earliest, so later hits don't change what's fitted.
        fitted = sorted(samples, key=lambda s: s["t"])[:FIT_MAX_HITS] if len(samples) > FIT_MAX_HITS else samples
        fit, cache_info = _cached_fit(
            cache, key, "DEF", samples,
            lambda fitted=fitted, weapon=weapon, report=report, taken=taken: dict(
                _with_findings(fit_defense_one(fitted, level_diff, weapon, report) or {}, casts, DEF_GRID,
                               lambda g: (math.exp(g) - 1) * 100),
                **({"damage_taken": taken} if taken != 1.0 else {})),
            lambda f, found: verify_defense(f, found, level_diff),
            pinned=_is_pinned(pinned, "DEF", target, player), plan=plan)
        fit.update(player=player, target=target, weapon=weapon, dmg_known=has_dmg, cache=cache_info)
        if varied:
            fit["variable_hits"] = len(varied)
            if fit.get("status", "").startswith("need more hits"):
                fit["status"] = "need more hits without Frailty: its strength varies, so it can't set the base DEF"
            elif fit.get("status") == "estimate":
                fit["variable"] = _cached_variable(cache, key, fit, varied, level_diff)
        samples = everything
        weapon_class = WEAPON_CLASS.get(weapon, "1h")
        cap = RATIO_CAP.get(weapon_class, 3.625)
        if fit.get("status") == "estimate" and fit.get("alternatives"):
            others = ", ".join(f"{a['def']:,.0f}" for a in fit["alternatives"])
            fit["status"] = (f"ambiguous: DEF {others} fits about as well; "
                             "record weapon DMG (sortielog.admin set-weapon) to decide")
        if fit.get("fstr") is not None and fit.get("fstr_range"):
            low, high = fit["fstr_range"]
            if fit["fstr"] > high - FSTR_EDGE:
                fit["warning"] = ("fSTR is at its plausible maximum: base damage looks higher than the recorded "
                                  "weapon DMG allows (DMG augment, relic upgrade or aftermath?). DEF may read high.")
            elif fit["fstr"] < low + FSTR_EDGE:
                fit["warning"] = ("fSTR is at its plausible minimum: base damage looks lower than the recorded "
                                  "weapon DMG allows. Check the DMG entered. DEF may read low.")
        if fit.get("poor") and not fit.get("warning"):
            fit["warning"] = f"This DEF isn't reliable: {fit['poor']}. It won't be verified."
        if fit.get("status") == "estimate" or (fit.get("status", "").startswith("ambiguous")):
            fit["now"] = current_state(fit, samples, level_diff, weapon_class)
            if fit["median_ratio"] >= cap:
                attack = sorted(s["attack"] for s in samples)[len(samples) // 2]
                fit.update(status="pDIF-capped: upper bound only", def_max=attack / (cap + 0.05 * level_diff))
            elif fit["median_ratio"] > cap - 0.75:
                fit["status"] = "near cap: DEF may read low"
        out.append(fit)
    return out


# ---------------------------------------------------------------- Debuffs reported as damage

# Dia lands as a damage message ("takes N points of damage"), not an "is afflicted with" status
# message, so addons before 0.5 never tagged it. Rebuild it from the logged casts: a hit counts
# as Dia'd if a Dia landed on that same monster within the spell's duration before the hit.
DOT_SECONDS = {"Dia": 60, "Dia II": 120, "Dia III": 180, "Diaga": 60}


def infer_cast_debuffs(rows):
    """Returns (rows, hits_tagged). Rows already tagged with a Dia are left alone."""
    casts = defaultdict(list)
    for row in rows:
        name = row.get("detail")
        if (row.get("kind") == "party_action" and name in DOT_SECONDS and row.get("target_id") is not None
                and row.get("t") is not None):
            casts[row["target_id"]].append((row["t"], name))
    if not casts:
        return rows, 0
    for history in casts.values():
        history.sort()
    out, tagged = [], 0
    for row in rows:
        history = casts.get(row.get("target_id"))
        if history and row.get("kind") in ("melee", "melee_miss", "ws") and row.get("t") is not None:
            tags = split_list(row.get("mob_status"))
            if not any(t.startswith("Dia") for t in tags):
                landed = bisect_right(history, (row["t"], "\uffff"))   # casts at or before this hit
                if landed:
                    t, name = history[landed - 1]
                    if row["t"] - t < DOT_SECONDS[name]:
                        row = dict(row, mob_status=";".join(sorted(tags + [name])))
                        tagged += 1
        out.append(row)
    return out, tagged


# ---------------------------------------------------------------- Accuracy fill-in

# Buffs that come and go constantly but can't change Accuracy (same list as the addon's).
VOLATILE_BUFFS = [r"^Finishing Move", r"^Copy Image", r"Samba", r"Saber Dance", r"Fan Dance", r"^Haste",
                  r"^Flurry", r"^Refresh", r"^Regen", r"^Protect", r"^Shell", r"^Phalanx", r"^Stoneskin",
                  r"^Blink", r"^Aquaveil", r"^Reraise", r"^Sneak", r"^Invisible", r"^Deodorize", r"Spikes$",
                  r"^Third Eye", r"^Seigan", r"^Sublimation", r"^Presto", r"^Contradance", r"^Grand Pas",
                  r"^Climactic", r"^Striking", r"^Ternary", r"^Building", r"^Wild Flourish", r"^Healing",
                  r"^Dedication", r"^Commitment", r"^Weakness"]
FILL_WINDOW = 600


_VOLATILE = re.compile("|".join(f"(?:{p})" for p in VOLATILE_BUFFS))


@lru_cache(maxsize=4096)
def _volatile(buff):
    return _VOLATILE.search(buff) is not None


@lru_cache(maxsize=20000)
def accuracy_state(buffs):
    return tuple(sorted(b for b in split_list(buffs) if not _volatile(b)))


def _nearest(options, times, t):
    """The option logged closest to t (the earlier one on a tie). times: options' times, ascending."""
    i = bisect_left(times, t)   # the first reading at or after t
    if i == 0:
        return options[0]
    before = bisect_left(times, times[i - 1])   # the first reading at the moment just before t
    if i == len(times) or t - times[before] <= times[i] - t:
        return options[before]
    return options[i]


def fill_accuracy(rows):
    """Copies Accuracy onto rows that lack it from the nearest row (same session and player,
    within 10 minutes) whose Accuracy-relevant buffs match. Older addons re-measure on every
    Finishing Move change, so most of their rows arrive without Accuracy.
    Returns (rows, filled_count); input rows are not modified."""
    known = defaultdict(list)
    for row in rows:
        if row.get("is_me") and row.get("accuracy") is not None and row.get("t") is not None:
            key = (row.get("session"), row.get("actor"), accuracy_state(row.get("buffs")))
            known[key].append((row["t"], row["accuracy"], row.get("acc_sub")))
    times = {}
    for key, options in known.items():
        options.sort(key=lambda o: o[0])   # stable: same-time readings keep their logged order
        times[key] = [o[0] for o in options]
    out, filled = [], 0
    for row in rows:
        if (row.get("is_me") and row.get("accuracy") is None and row.get("t") is not None
                and row.get("kind") in ("melee", "melee_miss")):
            key = (row.get("session"), row.get("actor"), accuracy_state(row.get("buffs")))
            options = known.get(key)
            if options:
                t, acc, sub = _nearest(options, times[key], row["t"])
                if abs(t - row["t"]) <= FILL_WINDOW:
                    row = dict(row, accuracy=acc, acc_sub=sub, acc_filled=1)
                    filled += 1
        out.append(row)
    return out, filled


# ---------------------------------------------------------------- EVA

TRACK_SWINGS = 100       # swings needed at both the lower and the higher Accuracy
TRACK_GAP = 4.0          # the two must be expected to differ by this many points of hit rate
TRACK_Z = 3.0


def _accuracy_check(data, point, shift, offset=lambda point, tags: sum(point[1 + k] for k in tags)):
    """Whether hit rate moves with the logged Accuracy the way it must (0.5% per point).

    Accuracy isn't in any packet: it's read from /checkparam or typed in, and can be stale. If
    the log says Accuracy changed, the hit rate has to change with it. Swings are split at the
    median Accuracy; when the two halves should differ by a few points of hit rate and don't
    (or differ far too much), the Accuracy on these rows isn't what the player really had.
    Returns 'tracks', "doesn't track", or 'not checkable' (one Accuracy value, too few swings,
    or everything at the hit cap or floor)."""
    accs = sorted(acc for _, acc, _, _ in data)
    middle = accs[len(accs) // 2]
    halves = ([], [])
    for hit, acc, cap, tags in data:
        rate = 75 + (acc - (point[0] + offset(point, tags))) / 2 - shift
        if HIT_FLOOR + 2 < rate < cap - 2:   # at a cap or the floor Accuracy changes nothing
            halves[acc >= middle].append((hit, rate / 100))
    if accs[0] == accs[-1] or min(len(h) for h in halves) < TRACK_SWINGS:
        return "not checkable"
    expected = [sum(r for _, r in h) / len(h) for h in halves]
    if (expected[1] - expected[0]) * 100 < TRACK_GAP:
        return "not checkable"
    observed = [sum(1 for hit, _ in h if hit) / len(h) for h in halves]
    variance = sum(sum(r * (1 - r) for _, r in h) / len(h) ** 2 for h in halves)
    z = ((observed[1] - observed[0]) - (expected[1] - expected[0])) / math.sqrt(variance)
    return "tracks" if abs(z) < TRACK_Z else "doesn't track"


def fit_evasion_one(samples, level_diff=0):
    kept, folded, params, dropped = _select_tags(samples, lambda s: s["tags"])
    if len(kept) < MIN_EVA_SWINGS:
        return {"status": "need more swings", "swings": len(kept), "dropped": dropped, "folded": folded}
    index = {t: i for i, t in enumerate(params)}
    data = [(s["hit"], s["acc"], s["cap"], [index[t] for t in s["tags"] if t in index]) for s in kept]
    shift = 2 * level_diff
    exclusive = {k for t, k in index.items() if eva_exclusive(t)}

    def offset(theta, tag_ids):   # eva_offset, by parameter index
        mins = [theta[1 + k] for k in tag_ids if k in exclusive]
        return sum(theta[1 + k] for k in tag_ids if k not in exclusive) + (min(mins) if mins else 0.0)

    # The tally: swings and hits at each (Accuracy, hit cap, debuffs up). The fit needs nothing
    # else, so its cost depends on how many different Accuracy values there were, not on swings.
    tally = defaultdict(lambda: [0, 0])
    for hit, acc, cap, tag_ids in data:
        tally[(acc, cap, tuple(tag_ids))][0 if hit else 1] += 1
    cells = [(acc, cap, tag_ids, hits, misses) for (acc, cap, tag_ids), (hits, misses) in tally.items()]

    def nll(theta):
        total = 0.0
        for acc, cap, tag_ids, hits, misses in cells:
            evasion = theta[0] + offset(theta, tag_ids)
            rate = min(max(75 + (acc - evasion) / 2 - shift, HIT_FLOOR), cap) / 100
            total -= hits * math.log(rate) + misses * math.log(1 - rate)
        return total

    accs = [a for _, a, _, _ in data]
    grid = range(int(min(accs)) - 400, int(max(accs)) + 400, 4)
    start = min(grid, key=lambda e: nll([e] + [0.0] * len(params)))
    point, value = nelder_mead(nll, [float(start)] + [0.0] * len(params), [20.0] + [15.0] * len(params), iters=600)

    # Profile scan for the base: hit-capped (or floored) data only bounds it on one side.
    others = point[1:]
    scan = [(e, nll([float(e)] + others)) for e in range(int(point[0]) - 500, int(point[0]) + 501, 2)]
    inside = [e for e, v in scan if v <= value + NLL_90]
    low, high = min(inside), max(inside)
    open_low, open_high = low <= scan[0][0], high >= scan[-1][0]
    ses = standard_errors(nll, point, [4.0] * len(point)) if len(point) > 1 else [None]

    effects = []
    for tag, k in index.items():
        se_k = ses[1 + k] if len(ses) > 1 + k else None
        effects.append({"tag": tag, "hits": sum(1 for *_, t in data if k in t), "offset": point[1 + k],
                        "low": point[1 + k] - Z90 * se_k if se_k else None,
                        "high": point[1 + k] + Z90 * se_k if se_k else None})

    contexts = []
    by_context = defaultdict(list)
    for item, s in zip(data, kept):
        by_context[_label(s["tags"] - set(folded))].append(item)
    for label, items in sorted(by_context.items(), key=lambda kv: -len(kv[1])):
        rates = [min(max(75 + (acc - (point[0] + offset(point, t))) / 2 - shift, HIT_FLOOR), cap) / 100
                 for _, acc, cap, t in items]
        expected = sum(rates)
        variance = sum(r * (1 - r) for r in rates)
        observed = sum(1 for hit, *_ in items if hit)
        z = (observed - expected) / math.sqrt(variance) if variance > 0 else None
        contexts.append({"context": label, "swings": len(items), "expected_hits": expected, "hits": observed,
                         "z": z, "check": None if z is None else ("fits" if abs(z) < 2.5 else "doesn't fit")})

    def swing_nll(item, extra):
        hit, acc, cap, t = item
        evasion = point[0] + extra + offset(point, t)
        rate = min(max(75 + (acc - evasion) / 2 - shift, HIT_FLOOR), cap) / 100
        return -math.log(rate if hit else 1 - rate)

    curves = {}   # one curve per distinct swing, shared by every swing like it
    hit_curves = []
    for item in data:
        key = (item[0], item[1], item[2], tuple(item[3]))
        if key not in curves:
            curves[key] = [swing_nll(item, extra) for extra in EVA_GRID]
        hit_curves.append(curves[key])

    result = {"swings": len(kept), "dropped": dropped, "folded": folded, "effects": effects,
              "accuracy_check": _accuracy_check(data, point, shift, offset),
              "contexts": contexts, "hit_rate": sum(1 for d in data if d[0]) / len(data) * 100,
              "_kept": kept, "_hit_curves": hit_curves}
    if open_low and open_high:
        result.update(status="not identifiable", base_eva=None)
    elif open_low:
        result.update(status="hit-capped: upper bound only", base_eva=None, eva_max=high)
    elif open_high:
        result.update(status="at hit floor: lower bound only", base_eva=None, eva_min=low)
    else:
        half = (high - low) / 2
        result.update(status="estimate", base_eva=point[0], low=low, high=high,
                      confidence=math.erf(0.05 * abs(point[0]) / (half / Z90 * math.sqrt(2))) * 100 if half else None)
    return result


def evasion_samples(rows):
    """Own melee swings with Accuracy logged, grouped for the Evasion fits: {(player, target): [sample, ...]}."""
    groups = defaultdict(list)
    for row in rows:
        kind = row.get("kind")
        if kind not in ("melee", "melee_miss") or not row.get("is_me") or relevant_tags(row, EVA_RAISERS):
            continue
        weapon = row.get("weapon") or "?"
        hand = row.get("hand") or 0
        if weapon == "Hand-to-Hand" and hand in (0, 1):
            acc, cap = row.get("accuracy"), HIT_CAP["h2h"]
        elif hand == 0:
            acc, cap = row.get("accuracy"), HIT_CAP.get(WEAPON_CLASS.get(weapon, "1h"), 95.0)
        elif hand == 1:
            acc, cap = row.get("acc_sub"), 95.0
        else:
            continue
        if acc is None:
            continue
        key = (row.get("actor") or row.get("uploader") or "?", row.get("target") or "?")
        groups[key].append({"hit": kind == "melee", "acc": float(acc), "cap": cap, "hand": hand,
                            "tags": relevant_tags(row, EVA_PATTERNS), "t": row.get("t") or 0,
                            "mob": row.get("target_id"), "hpp": row.get("target_hpp"), "src": row_source(row)})
    return groups


def _eva_inputs(groups, level_diff=0):
    """_def_inputs for Evasion: Distract III's strength varies, so swings under it set no base."""
    is_variable = lambda tags: variable_tags(tags, EVA_VARIABLE_PATTERNS)
    for (player, target) in sorted(groups):
        everything = groups[(player, target)]
        varied = [s for s in everything if is_variable(s["tags"])]
        samples = [s for s in everything if not is_variable(s["tags"])] if varied else everything
        yield f"EVA|{player}|{target}|{level_diff}", (player, target), everything, varied, samples


def fit_evasion(rows, level_diff=0, progress=None, cache=None, casts=None, groups=None, plan=None):
    casts = cast_timelines(rows) if casts is None else casts
    groups = evasion_samples(rows) if groups is None else groups
    out = []
    inputs = list(_eva_inputs(groups, level_diff))
    pinned = _pinned_targets(cache, "EVA", level_diff)
    for number, (key, (player, target), everything, varied, samples) in enumerate(inputs, 1):
        if progress:
            progress(f"EVA fit {number}/{len(inputs)}: {target} ({player}, {len(samples)} swings)",
                     (number - 1) / len(inputs))
        fit, cache_info = _cached_fit(
            cache, key, "EVA", samples,
            lambda samples=samples: _with_findings(fit_evasion_one(samples, level_diff), casts, EVA_GRID, lambda g: g),
            lambda f, found: verify_evasion(f, found, level_diff),
            pinned=_is_pinned(pinned, "EVA", target, player), plan=plan)
        fit.update(player=player, target=target, cache=cache_info,
                   hands={"main": sum(1 for s in everything if s["hand"] == 0),
                          "off": sum(1 for s in everything if s["hand"] == 1)})
        if varied:
            fit["variable_swings"] = len(varied)
            if fit.get("status", "").startswith("need more swings"):
                fit["status"] = "need more swings without Distract III: its strength varies, so it can't set the base Evasion"
            elif fit.get("status") == "estimate":
                fit["variable"] = _cached_variable(cache, key, fit, varied, level_diff, measure_variable_evasion)
        out.append(fit)
    return out


# ---------------------------------------------------------------- per-target summary

OUTLIER_Z = 3.0          # a player this far from everyone else is left out
DISAGREE_P = 0.05
DEF_FLOOR, EVA_FLOOR = 0.02, 8.0   # players closer than this (2% DEF, 8 Evasion) aren't "disagreeing"


def _pool(items):
    weights = [1 / se ** 2 for _, se in items]
    mean = sum(w * v for w, (v, _) in zip(weights, items)) / sum(weights)
    return mean, math.sqrt(1 / sum(weights))


def _agree(measurements, floor):
    """Combines one monster's fits across players, guarding against one player's bad numbers.

    A fit can be tight and wrong: thousands of swings logged with the wrong Accuracy give a
    confident, wrong Evasion. So players are compared with each other first. With three or more,
    a player far from the rest (OUTLIER_Z) is left out. If those left still disagree more than
    chance allows (two players who can't both be right), nobody can say who's wrong, so the
    range is widened to cover them instead. measurements: [(value, se, fit)].
    Returns (mean, se, {"players", "left_out", "disagree"})."""
    by_player = defaultdict(list)
    for value, se, fit in measurements:
        by_player[fit.get("player") or "?"].append((value, se))
    players = {name: _pool(items) for name, items in by_player.items()}
    wide = lambda name: (players[name][0], max(players[name][1], floor))
    left_out = []
    while len(players) >= 3:
        scores = {}
        for name in players:
            mean, se = _pool([wide(other) for other in players if other != name])
            value, own = wide(name)
            scores[name] = abs(value - mean) / math.sqrt(own ** 2 + se ** 2)
        worst = max(scores, key=scores.get)
        if scores[worst] < OUTLIER_Z:
            break
        left_out.append(worst)
        del players[worst]
    mean, se = _pool(list(players.values()))
    disagree = False
    if len(players) >= 2:
        chi2 = sum(((v - mean) / s) ** 2 for v, s in map(wide, players))
        dof = len(players) - 1
        if chi2_p(chi2, dof) < DISAGREE_P:
            disagree = True
            spread = max(abs(v - mean) for v, _ in players.values())
            se = max(se * math.sqrt(chi2 / dof), spread / Z90)   # the range covers every player left
    for *_, fit in measurements:
        fit["left_out"] = (fit.get("player") or "?") in left_out
    return mean, se, {"players": len(players), "left_out": sorted(left_out), "disagree": disagree}


def _state(fits, kind):
    """Where a monster stands: 'verified' (final, closed: see _verified), 'measured' (one player
    has a locked fit, waiting for a second to agree) or 'learning'. Also who measured it."""
    locked = defaultdict(list)
    for fit in fits:
        if (fit.get("cache") or {}).get("locked") and not fit.get("left_out"):
            locked[fit.get("player") or "?"].append(fit.get("base_def" if kind == "DEF" else "base_eva"))
    state = "verified" if _verified(locked, kind) else "measured" if locked else "learning"
    return {"state": state, "measured_by": sorted(locked)}


CALIBRATION = {"DEF": lambda value, ref: abs(math.log(value / ref)) > math.log(1.10),
               "EVA": lambda value, ref: abs(value - ref) > 40}


def _untrusted(def_fits, eva_fits):
    """Players whose numbers fail a known answer: {(kind, player): reason}.

    A monster two other players' locked fits agree on is a reference. Someone whose own fit of
    it lands well away (10% DEF, 40 Evasion) is reading their Attack or Accuracy wrong, and that
    won't be limited to one monster, so their fits of that kind aren't used anywhere."""
    out = {}
    for kind, fits, field in (("DEF", def_fits, "base_def"), ("EVA", eva_fits, "base_eva")):
        by_target = defaultdict(list)
        for fit in fits:
            if fit.get(field) and fit.get("status", "").startswith(("estimate", "near cap")):
                by_target[fit["target"]].append(fit)
        for target, found in by_target.items():
            for fit in found:
                player = fit.get("player") or "?"
                others = defaultdict(list)
                for other in found:
                    if (other.get("player") or "?") != player and (other.get("cache") or {}).get("locked"):
                        others[other.get("player") or "?"].append(other[field])
                values = [(name, v) for name, seen in others.items() for v in seen]
                agreeing = [x for a, x in values for b, y in values if a != b and PIN_AGREE[kind](x, y)]
                if agreeing and CALIBRATION[kind](fit[field], sum(agreeing) / len(agreeing)):
                    out.setdefault((kind, player), f"their {'DEF' if kind == 'DEF' else 'Evasion'} for {target} "
                                                   "doesn't match what two other players agree on")
    return out


def summarize(def_fits, eva_fits):
    """Combines players per target (inverse-variance on log DEF / on EVA), after setting aside
    fits that fail a data check. Each row lists those under "not_used"."""
    targets = defaultdict(lambda: {"def": [], "eva": [], "def_bounds": [], "eva_bounds": [], "def_ambiguous": [],
                                   "not_used": []})
    untrusted = _untrusted(def_fits, eva_fits)

    def set_aside(kind, fit):
        reason = untrusted.get((kind, fit.get("player") or "?"))
        if not reason and kind == "EVA" and fit.get("accuracy_check") == "doesn't track":
            reason = "their hit rate doesn't follow the Accuracy logged for them"
        if reason:
            fit["left_out"], fit["left_out_reason"] = True, reason
            targets[fit["target"]]["not_used"].append(
                {"kind": kind, "player": fit.get("player") or "?", "reason": reason})
        return bool(reason)

    # Fits anchored on weapon DMG are far more reliable; when a target has any, ignore the rest.
    anchored = {f["target"] for f in def_fits if f.get("dmg_known") and f.get("se_log")
                and f.get("status", "").startswith(("estimate", "near cap"))}
    # A poor fit (poor_fit) only counts while a target has nothing sounder.
    sound = {f["target"] for f in def_fits if not f.get("poor") and f.get("se_log")
             and (f.get("dmg_known") or f["target"] not in anchored)
             and f.get("status", "").startswith(("estimate", "near cap"))}
    for fit in def_fits:
        if fit["target"] in anchored and not fit.get("dmg_known"):
            continue
        if fit.get("poor") and fit["target"] in sound:
            continue
        t = targets[fit["target"]]
        if set_aside("DEF", fit):
            continue
        if fit.get("status", "").startswith(("estimate", "near cap")) and fit.get("se_log"):
            t["def"].append((math.log(fit["base_def"]), fit["se_log"], fit))
        elif fit.get("def_max"):
            t["def_bounds"].append(fit["def_max"])
        elif fit.get("status", "").startswith("ambiguous"):
            t["def_ambiguous"].append(fit)
    for fit in eva_fits:
        t = targets[fit["target"]]
        if set_aside("EVA", fit):
            continue
        if fit.get("status") == "estimate" and fit.get("low") is not None:
            t["eva"].append((fit["base_eva"], (fit["high"] - fit["low"]) / (2 * Z90) or 1.0, fit))
        elif fit.get("eva_max") is not None:
            t["eva_bounds"].append(fit["eva_max"])

    out = []
    for target, t in sorted(targets.items()):
        row = {"target": target, "not_used": t["not_used"]}
        nows = [fit["now"] for *_, fit in t["def"] if fit.get("now")]
        row["now"] = dict(max(nows, key=lambda n: n["t"])) if nows else None
        if row["now"]:
            row["now"]["player"] = next(fit["player"] for *_, fit in t["def"] if fit.get("now") is not None
                                        and fit["now"]["t"] == row["now"]["t"])
        if t["def"]:
            mean, se, checked = _agree(t["def"], DEF_FLOOR)
            folded = sorted({f for *_, fit in t["def"] for f in fit.get("folded", [])})
            variable = defaultdict(list)
            for *_, fit in t["def"]:
                if not fit.get("left_out"):
                    for seen in fit.get("variable") or []:
                        variable[seen["tag"]].append(dict(seen, player=fit.get("player")))
            row["def_variable"] = {
                tag: {"strongest": min(a["pct"] for a in seen), "weakest": max(a["pct"] for a in seen),
                      "applications": sorted(seen, key=lambda a: a["start"])}
                for tag, seen in variable.items()}
            row["def"] = {"value": math.exp(mean), "low": math.exp(mean - Z90 * se), "high": math.exp(mean + Z90 * se),
                          "confidence": _within_5pct(se), "hits": sum(fit["n"] for *_, fit in t["def"]),
                          "base_includes": folded, "status": "estimate", **checked,
                          **_state([fit for *_, fit in t["def"]], "DEF")}
        elif t["def_bounds"]:
            row["def"] = {"value": None, "upper_bound": min(t["def_bounds"]), "status": "pDIF-capped: upper bound only"}
        elif t["def_ambiguous"]:
            fit = t["def_ambiguous"][0]
            row["def"] = {"value": None, "status": fit["status"],
                          "candidates": [fit["base_def"]] + [a["def"] for a in fit["alternatives"]]}
        else:
            row["def"] = {"value": None, "status": "need more hits"}
        if t["eva"]:
            mean, se, checked = _agree(t["eva"], EVA_FLOOR)
            folded = sorted({f for *_, fit in t["eva"] for f in fit.get("folded", [])})
            variable = defaultdict(list)
            for *_, fit in t["eva"]:
                if not fit.get("left_out"):
                    for seen in fit.get("variable") or []:
                        variable[seen["tag"]].append(dict(seen, player=fit.get("player")))
            row["eva_variable"] = {
                tag: {"strongest": min(a["offset"] for a in seen), "weakest": max(a["offset"] for a in seen),
                      "applications": sorted(seen, key=lambda a: a["start"])}
                for tag, seen in variable.items()}
            row["eva"] = {"value": mean, "low": mean - Z90 * se, "high": mean + Z90 * se,
                          "confidence": math.erf(0.05 * abs(mean) / (se * math.sqrt(2))) * 100,
                          "swings": sum(fit["swings"] for *_, fit in t["eva"]),
                          "base_includes": folded, "status": "estimate", **checked,
                          **_state([fit for *_, fit in t["eva"]], "EVA")}
        elif t["eva_bounds"]:
            row["eva"] = {"value": None, "upper_bound": min(t["eva_bounds"]), "status": "hit-capped: upper bound only"}
        else:
            row["eva"] = {"value": None, "status": "need more swings"}
        out.append(row)
    return out


# ---------------------------------------------------------------- anomaly batches

def _candidates(effects, combine):
    """Single measured effects and every pair of them, as (label, size)."""
    out = [(tag, size) for tag, size in effects]
    for i, (a, x) in enumerate(effects):
        for b, y in effects[i + 1:]:
            out.append((f"{a} + {b}", combine(x, y)))
    return out


def _explain(size, low, high, logged, effects, kind):
    """Most likely cause of an anomaly: a measured debuff missing from the logs, a logged
    debuff that wasn't really up, or unknown."""
    if kind == "DEF":
        tolerance = 3.0
        combine = lambda x, y: ((1 + x / 100) * (1 + y / 100) - 1) * 100
        undo = lambda x: (1 / (1 + x / 100) - 1) * 100
    else:
        tolerance = 15.0
        combine = lambda x, y: x + y
        undo = lambda x: -x
    missing = [(t, v) for t, v in effects if t not in logged]
    present = [(t, v) for t, v in effects if t in logged]
    options = [(f"{label} not logged", value) for label, value in _candidates(missing, combine)]
    options += [(f"{tag} logged but not actually up", undo(value)) for tag, value in present]
    fits = [(abs(value - size), label) for label, value in options if low - tolerance <= value <= high + tolerance]
    if fits:
        return min(fits)[1]
    direction = "down" if size < 0 else "up"
    return f"unknown {kind} {direction} of about {abs(size):.0f}{'%' if kind == 'DEF' else ''}"


def _factor_cause(found, kind, measured):
    """Cause stated in terms of a 'since <action>' factor, when the pattern points at that action."""
    if not found["factor"].startswith("since "):
        return None
    action = found["factor"][len("since "):]
    bucket = found["bucket"]
    if bucket == "never on this monster":
        return None
    start = int(bucket.split("-")[0].split("+")[0])
    higher = found["size"] > 0
    unit = "%" if kind == "DEF" else ""
    tracked = any(tag == action or tag.startswith(action + "+") for tag in measured)
    reads = f"{kind} reads {abs(found['size']):.0f}{unit} {'higher' if higher else 'lower'}"
    if not tracked and higher and start >= 60:
        return f"{action} likely lowers {kind} and isn't tracked: {reads} once it's {bucket} old (worn off)"
    if not tracked and not higher and start < 60:
        return f"{action} likely lowers {kind} and isn't tracked: {reads} shortly after it lands"
    if tracked and higher and start >= 60:
        return f"{action} is counted for longer than it lasts: {reads} once it's {bucket} old"
    if tracked and not higher and start < 60:
        return f"{action} is stronger than measured right after it lands: {reads}"
    return None


def cast_timelines(rows):
    """Party actions on each monster, in time order: {monster id: [(time, name), ...]}."""
    casts = defaultdict(list)
    for row in rows:
        if (row.get("kind") == "party_action" and row.get("target_id") is not None and row.get("t") is not None
                and row.get("detail")):
            casts[row["target_id"]].append((row["t"], row["detail"]))
    for history in casts.values():
        history.sort()
    return casts


def batch_anomalies(def_fits, eva_fits, casts=None):
    """Groups of hits/swings, formed from observed factors (time since each party action,
    monster HP, time into the fight), whose DEF or EVA reads clearly different from the fit,
    each with a likely cause."""
    measured = defaultdict(lambda: {"DEF": {}, "EVA": {}})
    # Prefer effects measured by fits anchored on weapon DMG (the reliable ones).
    for fit in sorted(def_fits, key=lambda f: not f.get("dmg_known")):
        for e in fit.get("effects", []):
            measured[fit["target"]]["DEF"].setdefault(e["tag"], e["pct"])
    for fit in eva_fits:
        for e in fit.get("effects", []):
            measured[fit["target"]]["EVA"].setdefault(e["tag"], e["offset"])
    out = []
    for kind, fits in (("DEF", def_fits), ("EVA", eva_fits)):
        for fit in fits:
            effects = sorted(measured[fit["target"]][kind].items())
            for found in [dict(f) for f in fit.get("anomaly_findings", [])]:
                cause = _factor_cause(found, kind, dict(effects))
                if cause is None:
                    cause = _explain(found["size"], found["low"], found["high"],
                                     set(split_list(found["context"])), effects, kind)
                found.update(target=fit["target"], player=fit["player"], kind=kind, cause=cause)
                out.append(found)
    out.sort(key=lambda a: a["p"])
    return out
