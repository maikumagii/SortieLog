import random

from sortielog.estimate import pdif_bounds
from sortielog.model import fill_accuracy, fit_defense, fit_evasion, summarize


DIA3 = 1 - 208 / 1024   # what Dia III leaves of DEF


def hits(n, base_def, attack_values, tags="", effect=1.0, double=0.0, base=150, seed=1, target="Locus Dire Bat",
         hidden_effect=1.0, t0=0):
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        attack = rng.choice(attack_values)
        defense = base_def * effect * hidden_effect
        lower, upper = pdif_bounds(attack / defense)
        damage = int(int(base * rng.uniform(lower, upper)) * rng.uniform(1, 1.05))
        if rng.random() < double:
            damage *= 2
        rows.append({"kind": "melee", "is_me": 1, "actor": "Kalali", "target": target, "crit": 0, "hand": 0,
                     "damage": damage, "attack": attack, "weapon": "Dagger", "mob_status": tags, "t": t0 + i})
    return rows


def test_defense_fit_recovers_base_effect_and_double_damage():
    rows = hits(150, 1120, [1650, 1700, 1760], tags="", double=0.22, seed=1)
    rows += hits(250, 1120, [1650, 1700, 1760], tags="Box Step lv5;Sleep", effect=0.88, double=0.22, seed=2)
    (fit,) = fit_defense(rows)
    assert fit["status"] == "estimate"
    assert abs(fit["base_def"] - 1120) / 1120 < 0.05
    assert abs(fit["double_damage_pct"] - 22) < 7
    (effect,) = fit["effects"]                       # Sleep is ignored: it can't change DEF
    assert effect["tag"] == "Box Step lv5" and abs(effect["pct"] - (-12)) < 4
    assert all(c["check"] == "fits" for c in fit["contexts"])


def test_segment_with_unlogged_debuff_does_not_fit():
    rows = hits(200, 1120, [1650, 1760], seed=3)
    rows += hits(150, 1120, [1650, 1760], tags="Box Step lv5", effect=0.88, seed=4)
    rows += hits(120, 1120, [1650, 1760], tags="Dia III", effect=DIA3, hidden_effect=0.7, seed=5)   # unseen DEF down
    rows += hits(120, 1120, [1650, 1760], tags="Dia III;Box Step lv5", effect=DIA3 * 0.88, seed=6)
    (fit,) = fit_defense(rows)
    checks = {c["context"]: c["check"] for c in fit["contexts"]}
    assert checks["Dia III"] == "doesn't fit (excluded)"
    assert checks["none"] == "fits" and checks["Box Step lv5"] == "fits"
    assert abs(fit["base_def"] - 1120) / 1120 < 0.05        # base not dragged by the bad segment


def test_defense_needs_enough_hits_and_folds_constant_debuffs():
    assert fit_defense(hits(10, 1120, [1700]))[0]["status"] == "need more hits"
    (fit,) = fit_defense(hits(200, 1120, [1650, 1760], tags="Box Step lv5", effect=0.88, seed=7))
    assert fit["folded"] == ["Box Step lv5"]            # always up: part of the base
    assert abs(fit["base_def"] - 1120 * 0.88) / (1120 * 0.88) < 0.05


def swings(n, eva, acc_main, acc_sub, seed=1, tags="", buffs="Food;Haste", accuracy_known=True, t0=0):
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        hand = i % 2
        acc = acc_main if hand == 0 else acc_sub
        cap = 99 if hand == 0 else 95
        rate = min(max(75 + (acc - eva) / 2, 20), cap) / 100
        rows.append({"kind": "melee" if rng.random() < rate else "melee_miss", "is_me": 1, "actor": "Kalali",
                     "target": "Locus Dire Bat", "hand": hand, "weapon": "Dagger", "damage": 1, "crit": 0,
                     "accuracy": acc_main if accuracy_known else None, "acc_sub": acc_sub if accuracy_known else None,
                     "mob_status": tags, "buffs": buffs, "session": "s", "t": t0 + i})
    return rows


def test_evasion_uses_off_hand_when_main_is_hit_capped():
    rows = swings(800, 1220, acc_main=1476, acc_sub=1250, seed=8)
    (fit,) = fit_evasion(rows)
    assert fit["status"] == "estimate"
    assert abs(fit["base_eva"] - 1220) < 15
    assert fit["hands"] == {"main": 400, "off": 400}


def test_evasion_hit_capped_everywhere_gives_upper_bound():
    (fit,) = fit_evasion(swings(400, 1100, acc_main=1476, acc_sub=1400, seed=9))
    assert fit["status"].startswith("hit-capped") and fit["eva_max"] >= 1100


def test_fill_accuracy_ignores_finishing_moves():
    measured = swings(10, 1220, 1476, 1250, buffs="Food;Finishing Move 2;Haste", t0=0)
    missing = swings(10, 1220, 1476, 1250, buffs="Food;Finishing Move (6+);Haste", accuracy_known=False, t0=20)
    other = swings(10, 1220, 1476, 1250, buffs="Food;Haste;March", accuracy_known=False, t0=40)
    rows, filled = fill_accuracy(measured + missing + other)
    assert filled == 10
    assert all(r["accuracy"] == 1476 for r in rows[10:20])
    assert all(r["accuracy"] is None for r in rows[20:])     # different real buffs: not filled


def test_summary_per_target():
    rows = hits(150, 1120, [1650, 1760], seed=10) + hits(150, 1120, [1650, 1760], tags="Box Step lv5",
                                                         effect=0.88, seed=11)
    for r in rows:
        r["main_dmg"] = 130   # base 150 = 130 DMG + fSTR 20; without DMG this data is ambiguous
    def_fits = fit_defense(rows)
    eva_fits = fit_evasion(swings(800, 1220, 1476, 1250, seed=12))
    (row,) = summarize(def_fits, eva_fits)
    assert row["target"] == "Locus Dire Bat"
    assert row["def"]["low"] <= row["def"]["value"] <= row["def"]["high"]
    assert row["eva"]["status"] == "estimate" and row["eva"]["swings"] == 800


def test_current_state_and_attack_for_cap():
    rows = hits(200, 1120, [1650, 1760], seed=13)
    rows += hits(200, 1120, [1650, 1760], tags="Box Step lv5", effect=0.88, seed=14, t0=1000)   # latest hits
    (fit,) = fit_defense(rows)
    now = fit["now"]
    assert now["context"] == "Box Step lv5"
    assert abs(now["defense"] - 1120 * 0.88) / (1120 * 0.88) < 0.06
    assert abs(now["ratio"] - now["attack"] / now["defense"]) < 1e-9
    assert now["pdif_low"] < now["pdif_high"] <= now["pdif_cap"] == 3.25
    assert abs(now["attack_for_cap"] - 3.625 * now["defense"]) < 1e-6 and not now["capped"]
    (row,) = summarize([fit], [])
    assert row["now"]["player"] == "Kalali" and row["now"]["context"] == "Box Step lv5"


def test_per_row_weapon_dmg_fits_fstr_across_a_weapon_swap():
    rows = hits(200, 1120, [1650, 1760], base=150, seed=15)                   # 130 DMG + fSTR 20
    rows += hits(200, 1120, [1650, 1760], base=120, seed=16, t0=1000)         # swap to a 100 DMG dagger
    for r in rows[:200]:
        r["main_dmg"] = 130
    for r in rows[200:]:
        r["main_dmg"] = 100
    (fit,) = fit_defense(rows)
    assert fit["dmg_known"] and abs(fit["fstr"] - 20) < 6
    assert abs(fit["base_def"] - 1120) / 1120 < 0.05


def test_rows_with_and_without_dmg_are_fitted_separately():
    rows = hits(150, 1120, [1650, 1760], base=150, seed=17)
    for r in rows[:75]:
        r["main_dmg"] = 130
    fits = fit_defense(rows)
    assert sorted(f["dmg_known"] for f in fits) == [False, True]


def test_type_range_rules_out_impossible_base_damage():
    from sortielog.model import TYPE_BASE_RANGE
    rows = hits(300, 1120, [1650, 1760], base=150, double=0.2, seed=18)
    (fit,) = fit_defense(rows)
    low, high = TYPE_BASE_RANGE["Dagger"]
    assert low <= fit["base_damage"] <= high
    assert all(low <= a["base_damage"] <= high + 1 for a in fit["alternatives"])


def test_dia_rebuilt_from_casts_and_fitted_as_its_own_effect():
    from sortielog.model import infer_cast_debuffs
    rows = [{"kind": "party_action", "detail": "Dia II", "target_id": 7, "t": 100, "msg": 2},
            {"kind": "melee", "target_id": 7, "t": 150, "mob_status": "Box Step lv5"},
            {"kind": "melee", "target_id": 7, "t": 230, "mob_status": ""},            # 130 s later: expired
            {"kind": "melee", "target_id": 8, "t": 150, "mob_status": ""},            # different bat
            {"kind": "melee", "target_id": 7, "t": 160, "mob_status": "Dia III"}]     # already tagged
    out, tagged = infer_cast_debuffs(rows)
    assert tagged == 1
    assert [r.get("mob_status") for r in out[1:]] == ["Box Step lv5;Dia II", "", "", "Dia III"]

    # A fit where Dia II was up but untagged reads low; with the casts it recovers the clean DEF.
    hits_rows, t = [], 0
    for i, (tags, effect, dia) in enumerate([("", 1.0, False), ("", 0.85, True),
                                             ("Box Step lv5", 0.88, False), ("Box Step lv5", 0.88 * 0.85, True)]):
        block = hits(220, 1320, [1650, 1760], tags=tags, effect=effect, seed=40 + i, t0=t)
        for r in block:
            r.update(target_id=i, main_dmg=130)
        if dia:
            hits_rows.append({"kind": "party_action", "detail": "Dia II", "target_id": i, "t": t - 1})
        hits_rows += block
        t += 1000
    for r in hits_rows:
        if r["kind"] == "melee":
            r["t"] = r["t"] % 1000 / 10 + (r["t"] // 1000) * 1000   # keep every hit within 100 s of the cast
    rebuilt, _ = infer_cast_debuffs(hits_rows)
    (fit,) = fit_defense([r for r in rebuilt if r["kind"] == "melee"])
    assert abs(fit["base_def"] - 1320) / 1320 < 0.05
    dia = next(e for e in fit["effects"] if e["tag"] == "Dia II")
    assert dia["held"] and abs(dia["pct"] - (-15.234)) < 0.001      # the game's rate, not a measurement


def _fight(dia_effect=0.85, dia_tracked=True, seed=70, kills=12):
    """Kills of ~60 s, each Dia II'd at the start; hits run 0-200 s after the cast."""
    import random
    from sortielog.model import infer_cast_debuffs
    rng = random.Random(seed)
    rows = []
    for k in range(kills):
        t0 = k * 1000
        rows.append({"kind": "party_action", "detail": "Dia II", "target_id": k, "t": t0, "msg": 2})
        for i in range(40):
            t = t0 + 2 + i * 5
            effect = dia_effect if t - t0 < 120 else 1.0
            (hit,) = hits(1, 1320, [1650, 1760], effect=effect, seed=rng.randrange(10**6), t0=t)
            hit.update(target_id=k, main_dmg=130, target_hpp=max(5, 100 - i * 2))
            rows.append(hit)
    if dia_tracked:
        rows, _ = infer_cast_debuffs(rows)
    return rows


def test_anomaly_scan_points_at_untracked_dia_and_stays_quiet_when_tracked():
    from sortielog.model import batch_anomalies, cast_timelines
    for tracked in (False, True):
        rows = _fight(dia_tracked=tracked)
        fits = fit_defense([r for r in rows if r["kind"] == "melee"], casts=cast_timelines(rows))
        found = batch_anomalies(fits, [])
        if tracked:
            assert found == []                                   # no false alarms
        else:
            late = [a for a in found if a["factor"] == "since Dia II" and a["size"] > 10]
            assert late and "Dia II likely lowers DEF and isn't tracked" in late[0]["cause"]


def _measured(player, value, se):
    return (value, se, {"player": player})


def test_a_player_whose_numbers_disagree_with_the_rest_is_left_out():
    from sortielog.model import EVA_FLOOR, _agree
    # Three players agree on about 1200 Evasion. A fourth logged thousands of swings with the wrong
    # Accuracy: a very tight fit, 90 too high, that would otherwise outweigh everyone.
    good = [_measured("Kalali", 1198, 9), _measured("Erin", 1206, 12), _measured("Valsur", 1201, 15)]
    bad = _measured("Stale", 1290, 2)
    mean, se, info = _agree(good + [bad], EVA_FLOOR)
    assert info == {"players": 3, "left_out": ["Stale"], "disagree": False} and abs(mean - 1200) < 6
    assert bad[2]["left_out"] is True and good[0][2]["left_out"] is False


def test_two_players_who_disagree_widen_the_range_instead_of_picking_one():
    from sortielog.model import EVA_FLOOR, Z90, _agree
    mean, se, info = _agree([_measured("Kalali", 1200, 9), _measured("Stale", 1290, 2)], EVA_FLOOR)
    assert info["disagree"] and info["left_out"] == [] and mean - Z90 * se <= 1200 and mean + Z90 * se >= 1290
    # Close enough to be the same monster: left alone.
    _, tight, same = _agree([_measured("Kalali", 1200, 3), _measured("Erin", 1207, 3)], EVA_FLOOR)
    assert not same["disagree"] and tight < 3


def test_def_is_verified_by_one_locked_fit_and_evasion_by_two_players_who_agree():
    def_fit = {"player": "Kalali", "target": "Bat", "status": "estimate", "base_def": 1320.0, "se_log": 0.01, "n": 400,
               "dmg_known": True, "cache": {"locked": True}}
    eva = lambda player, value, locked: {"player": player, "target": "Bat", "status": "estimate", "base_eva": value,
                                         "low": value - 10, "high": value + 10, "swings": 900, "cache": {"locked": locked}}
    (row,) = summarize([dict(def_fit)], [eva("Kalali", 1200.0, True), eva("Erin", 1206.0, False)])
    assert row["def"]["state"] == "verified" and row["def"]["measured_by"] == ["Kalali"]
    assert row["eva"]["state"] == "measured" and row["eva"]["measured_by"] == ["Kalali"]
    (row,) = summarize([dict(def_fit, cache={"locked": False})], [eva("Kalali", 1200.0, True), eva("Erin", 1206.0, True)])
    assert row["def"]["state"] == "learning" and row["eva"]["state"] == "verified"


def test_frailty_is_measured_per_application_and_never_moves_the_base():
    clean = hits(320, 1320, [1650, 1760], seed=5)
    weak = hits(80, 1320, [1650, 1760], tags="Geo-Frailty", effect=0.85, seed=6, t0=1000)     # one geomancer
    strong = hits(80, 1320, [1650, 1760], tags="Geo-Frailty", effect=0.65, seed=7, t0=5000)   # a better-geared one
    rows = clean + weak + strong
    for r in rows:
        r.update(main_dmg=130, target_id=1)
    (fit,) = fit_defense(rows)
    (alone,) = fit_defense([r for r in rows if not r["mob_status"]])
    assert fit["base_def"] == alone["base_def"] and abs(fit["base_def"] - 1320) < 40   # Frailty hits didn't touch it
    assert not any("Frailty" in e["tag"] for e in fit["effects"])
    first, second = fit["variable"]
    assert (first["n"], second["n"]) == (80, 80) and first["start"] == 1000
    assert abs(first["pct"] + 15) < 4 and abs(second["pct"] + 35) < 4
    (row,) = summarize([fit], [])
    seen = row["def_variable"]["Geo-Frailty"]
    assert seen["strongest"] == second["pct"] and seen["weakest"] == first["pct"] and len(seen["applications"]) == 2


def test_hits_that_all_have_frailty_cannot_set_a_base_def():
    rows = hits(200, 1320, [1650, 1760], tags="Geo-Frailty", effect=0.8, seed=8)
    (fit,) = fit_defense(rows)
    assert fit["status"].startswith("need more hits without Frailty") and fit["variable_hits"] == 200


def _swings(n, logged, real, evasion=1200, seed=1):
    """n swings each at the logged Accuracy values, with hits rolled from the real ones."""
    rng = random.Random(seed)
    return [(rng.random() < (75 + (actual - evasion) / 2) / 100, float(shown), 95.0, [])
            for shown, actual in zip(logged, real) for _ in range(n)]


def test_hit_rate_has_to_follow_the_logged_accuracy():
    from sortielog.model import _accuracy_check
    assert _accuracy_check(_swings(600, [1150, 1190], [1150, 1190]), [1200.0], 0) == "tracks"
    # The log says Accuracy went up 40 (a song, food) but the hit rate never moved: it's stale.
    assert _accuracy_check(_swings(600, [1150, 1190], [1170, 1170]), [1200.0], 0) == "doesn't track"
    assert _accuracy_check(_swings(600, [1170, 1170], [1170, 1170]), [1200.0], 0) == "not checkable"
    assert _accuracy_check(_swings(600, [1300, 1340], [1300, 1340]), [1200.0], 0) == "not checkable"   # hit-capped


def test_a_player_who_misses_a_known_answer_is_not_used_anywhere():
    eva = lambda player, target, value, locked=True, **extra: dict(
        {"player": player, "target": target, "status": "estimate", "base_eva": value, "low": value - 6,
         "high": value + 6, "swings": 900, "cache": {"locked": locked}}, **extra)
    fits = [eva("Kalali", "Bat", 1200.0), eva("Erin", "Bat", 1208.0), eva("Stale", "Bat", 1290.0),
            eva("Stale", "Ghost", 1010.0), eva("Kalali", "Ghost", 930.0, locked=False),
            eva("Erin", "Leech", 880.0, accuracy_check="doesn't track")]
    rows = {row["target"]: row for row in summarize([], fits)}
    # Bat is the known answer (Kalali and Erin agree). Stale is 85 off it, so Stale's Ghost isn't used either.
    assert abs(rows["Bat"]["eva"]["value"] - 1204) < 3 and rows["Bat"]["eva"]["state"] == "verified"
    assert abs(rows["Ghost"]["eva"]["value"] - 930) < 0.01 and rows["Ghost"]["not_used"][0]["player"] == "Stale"
    assert rows["Leech"]["eva"]["value"] is None and "doesn't follow" in rows["Leech"]["not_used"][0]["reason"]


def test_distract_iii_is_measured_per_application_and_never_moves_the_base():
    rng = random.Random(4)
    def swings(n, acc, evasion, tags, t0, mob=1):
        return [{"kind": "melee" if rng.random() < (75 + (acc - evasion) / 2) / 100 else "melee_miss", "is_me": 1,
                 "actor": "Kalali", "target": "Leech", "target_id": mob, "hand": 0, "weapon": "Dagger", "damage": 100,
                 "accuracy": acc, "mob_status": tags, "t": t0 + i} for i in range(n)]
    clean = swings(1500, 1150, 1200, "", 0)                       # 50% hit rate: well inside the caps
    weak = swings(500, 1150, 1200 - 40, "Distract III", 5000)     # one red mage
    strong = swings(500, 1150, 1200 - 75, "Distract III", 9000)   # a better-skilled one
    (fit,) = fit_evasion(clean + weak + strong)
    (alone,) = fit_evasion(clean)
    assert fit["base_eva"] == alone["base_eva"] and abs(fit["base_eva"] - 1200) < 12
    assert not any("Distract" in e["tag"] for e in fit["effects"])
    first, second = fit["variable"]
    assert abs(first["offset"] + 40) < 14 and abs(second["offset"] + 75) < 14 and not first["open"]
    (row,) = summarize([], [fit])
    seen = row["eva_variable"]["Distract III"]
    assert seen["strongest"] == second["offset"] and seen["weakest"] == first["offset"]


def test_only_the_strongest_of_torpor_feint_and_evasion_down_counts():
    from sortielog.model import eva_offset
    assert eva_offset([("Distract III", -130), ("Quick Step lv5", -50), ("Geo-Torpor", -100), ("Feint", -150)]) == -330
    assert eva_offset([("Geo-Torpor", -100), ("Evasion Down", -40)]) == -100
    assert eva_offset([]) == 0


def test_the_evasion_fit_counts_only_the_strongest_of_overlapping_torpor_and_feint():
    from sortielog.model import fit_evasion_one
    rng, samples, t = random.Random(3), [], 0
    for tags, offset in [((), 0), (("Geo-Torpor",), -100), (("Feint",), -150), (("Geo-Torpor", "Feint"), -150),
                         (("Distract III",), -130), (("Distract III", "Geo-Torpor"), -230)]:
        for acc in (1150, 1200, 1250):
            for _ in range(250):
                t += 1
                rate = max(min(75 + (acc - (1300 + offset)) / 2, 95), 20) / 100
                samples.append({"hit": rng.random() < rate, "acc": float(acc), "cap": 95.0, "tags": frozenset(tags), "t": t})
    fit = fit_evasion_one(samples)
    effects = {e["tag"]: e["offset"] for e in fit["effects"]}
    assert abs(fit["base_eva"] - 1300) < 10 and abs(effects["Feint"] + 150) < 10 and abs(effects["Geo-Torpor"] + 100) < 10


def test_a_temenos_monster_taking_half_damage_still_fits_its_real_def():
    rows = [dict(r, damage=r["damage"] // 2, zone="Temenos") for r in hits(250, 1120, [1650, 1700, 1760], seed=11)]
    (fit,) = fit_defense(rows)
    assert fit["status"] == "estimate" and abs(fit["base_def"] - 1120) / 1120 < 0.05   # not read as about double
    (elsewhere,) = fit_defense([dict(r, zone="Apollyon") for r in rows])
    assert abs(elsewhere["base_def"] - fit["base_def"]) < 1


def test_hits_while_a_monster_has_raised_its_own_def_are_left_out():
    """An Apollyon Crawler's Cocoon gives it Defense Boost: hits under it would pull its base DEF up."""
    rows = [dict(r, zone="Apollyon") for r in hits(250, 1120, [1650, 1700, 1760], seed=13)]
    rows += [dict(r, zone="Apollyon") for r in hits(150, 1120, [1650, 1700, 1760], tags="Defense Boost", effect=1.5,
                                                    seed=14, t0=1000)]
    (fit,) = fit_defense(rows)
    assert fit["status"] == "estimate" and abs(fit["base_def"] - 1120) / 1120 < 0.05
    assert not fit["effects"]


def test_stated_def_range_holds_the_true_def_about_90_percent_of_the_time():
    # Simulated first fits: 150 hits, Dia III on 40% of them, 20% double damage, weapon DMG known.
    # The range used to come from a Hessian that missed how base damage and DEF trade off: it
    # stated about +/-0.7% and held the true DEF about a quarter of the time.
    held, widths = 0, []
    for seed in range(10):
        rows = hits(90, 1300, [3400, 3600, 3800], double=0.2, seed=200 + seed)
        rows += hits(60, 1300, [3500, 3700, 3900], tags="Dia III", effect=DIA3, double=0.2, seed=300 + seed, t0=90)
        for r in rows:
            r["main_dmg"] = 130
        (fit,) = fit_defense(rows)
        assert fit["low"] < fit["base_def"] < fit["high"]
        held += fit["low"] <= 1300 <= fit["high"]
        widths.append((fit["high"] - fit["low"]) / 2 / fit["base_def"])
    assert held >= 8
    assert 0.02 < sorted(widths)[5] < 0.08     # about +/-4%, as the real error is at 150 hits


def test_dia_is_held_at_its_known_rate_and_never_part_of_the_base():
    from sortielog.model import held_dia
    assert held_dia({"Dia III", "Box Step lv5"}) == (frozenset({"Box Step lv5"}), 1 - 208 / 1024)
    assert held_dia({"Dia II", "Dia III+Saboteur", "Light Shot"}) == (frozenset(), 1 - 236 / 1024)   # the strongest, plus the shot
    assert held_dia({"Light Shot"}) == (frozenset(), 1.0)                                       # nothing to add to
    rows = [dict(r, main_dmg=130) for r in hits(300, 1320, [1650, 1760], tags="Dia III", effect=DIA3, seed=21)]
    (fit,) = fit_defense(rows)                                     # Dia up on every hit, which used to fold it in
    assert fit["folded"] == [] and abs(fit["base_def"] - 1320) / 1320 < 0.05 and fit["poor"] is None
    assert abs(fit["now"]["defense"] / fit["base_def"] - DIA3) < 1e-9 and fit["now"]["unknown"] == []
    assert abs(fit["contexts"][0]["predicted_def"] / fit["base_def"] - DIA3) < 1e-9
    assert fit["contexts"][0]["attack"] in (1650, 1760)            # as logged, not adjusted for Dia


def test_the_share_of_multiplied_hits_is_limited_and_never_overflows():
    from sortielog.model import MAX_MULTIPLIED, _mix
    for a, b in ((-1.4, -4.0), (0.0, 0.0), (900.0, 5.0), (-900.0, 2000.0), (-900.0, -900.0)):
        mix = _mix(a, b)
        assert abs(sum(mix) - 1) < 1e-9 and all(q >= 0 for q in mix) and mix[1] + mix[2] <= MAX_MULTIPLIED + 1e-9


def test_an_estimate_at_the_edge_of_its_limits_or_off_its_own_hits_is_poor():
    from sortielog.model import poor_fit
    good = {"status": "estimate", "double_damage_pct": 22, "triple_damage_pct": 3, "fstr": 10, "fstr_range": (-18, 26),
            "own_check": {"ok": True}}
    assert poor_fit(good) is None
    assert "doubled" in poor_fit(dict(good, double_damage_pct=30, triple_damage_pct=19.9))
    assert "edge" in poor_fit(dict(good, fstr=25.5)) and "edge" in poor_fit(dict(good, fstr=-17))
    assert "doesn't match" in poor_fit(dict(good, own_check={"ok": False}))
    assert poor_fit({"status": "need more hits"}) is None


def test_a_poor_fit_counts_only_while_there_is_no_sound_one():
    fit = lambda weapon, base, poor: {"player": "Kalali", "target": "Bat", "weapon": weapon, "dmg_known": True, "n": 300,
                                      "status": "estimate", "base_def": base, "se_log": 0.01, "folded": [], "poor": poor}
    sound, poor = fit("Sword", 1320.0, None), fit("Hand-to-Hand", 2268.0, "it takes too many hits as doubled or tripled")
    assert abs(summarize([sound, poor], [])[0]["def"]["value"] - 1320) < 0.01
    assert abs(summarize([poor], [])[0]["def"]["value"] - 2268) < 0.01
