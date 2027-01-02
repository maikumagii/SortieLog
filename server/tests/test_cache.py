import time

from fastapi.testclient import TestClient

import sortielog.engine as engine_module

from sortielog.model import FIRST_FIT, MODEL, fit_defense, fit_evasion, plan_refits
from sortielog.rates import debuff_rates
from sortielog.store import Store
from sortielog.variants import apply_variants
from tests.test_model import hits


def test_variants_from_flags_and_zones():
    rows = [{"target": "Aminon", "flags": "hard", "zone": "Outer Ra'Kaznar [U3]"},
            {"target": "Aminon", "flags": "frailty", "zone": "Outer Ra'Kaznar [U3]"},
            {"target": "Locus Dire Bat", "zone": "Qufim Island"},
            {"target": "Locus Dire Bat", "zone": "King Ranperre's Tomb"},
            {"target": "Ironclad Pulverizer", "flags": "V25;aria", "zone": "Walk of Echoes"}]
    labels = [r["target"] for r in apply_variants(rows)]
    assert labels == ["Aminon [hard]", "Aminon", "Locus Dire Bat @ Qufim Island",
                      "Locus Dire Bat @ King Ranperre's Tomb", "Ironclad Pulverizer [v25]"]


def test_debuff_rates_classify_messages():
    rows = [{"kind": "party_action", "target": "Bat", "detail": "Sleep", "msg": m} for m in (236, 236, 236, 653)]
    rows += [{"kind": "party_action", "target": "Bat", "detail": "Provoke", "msg": 119}] * 3
    rates = {r["action"]: r for r in debuff_rates(rows)}
    assert rates["Sleep"]["land_rate"] == 75.0 and rates["Sleep"]["resisted"] == 1
    assert rates["Provoke"]["land_rate"] is None and rates["Provoke"]["other"] == 3


def test_restart_serves_saved_analysis_without_refitting(tmp_path, monkeypatch):
    import sortielog.app as app_module
    from tests.test_sortielog import wait_for_analysis
    path = str(tmp_path / "r.db")
    rows = [{"kind": "melee", "is_me": 1, "actor": "Kalali", "target": "Bat", "damage": 100, "session": "s",
             "seq": i, "t": time.time()} for i in range(5)]
    with TestClient(app_module.create_app(db_path=path, udp_port=0, keys={}, tp_bonus={})) as client:
        client.post("/ingest", json=rows)
        first = wait_for_analysis(client)
    calls = []
    real = engine_module.analyze
    monkeypatch.setattr(engine_module, "analyze", lambda *a, **k: calls.append(1) or real(*a, **k))
    with TestClient(app_module.create_app(db_path=path, udp_port=0, keys={}, tp_bonus={})) as client:
        again = client.get("/api/analysis").json()
        time.sleep(0.3)
        assert again.get("status") != "fitting" and again["rows"] == first["rows"]
        assert calls == []                                       # served from the saved result


def test_unfitted_filter_shows_all_data_result_meanwhile(tmp_path):
    import sortielog.app as app_module
    from tests.test_sortielog import wait_for_analysis
    rows = [{"kind": "melee", "is_me": 1, "actor": "Kalali", "target": "Bat", "damage": 100, "session": "s",
             "seq": i, "t": time.time()} for i in range(5)]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "f.db"), udp_port=0, keys={}, tp_bonus={})) as client:
        client.post("/ingest", json=rows)
        full = wait_for_analysis(client)
        first = client.get("/api/analysis", params={"session": "s"}).json()
        assert first.get("fallback") == "all data" and first["rows"] == full["rows"]


def test_the_engine_can_run_in_its_own_process(tmp_path):
    """The Docker setup: the web app only asks, `python -m sortielog.engine` does the work."""
    import os
    import subprocess
    import sys
    import sortielog.app as app_module
    from tests.test_sortielog import wait_for_analysis
    path = str(tmp_path / "p.db")
    rows = [{"kind": "melee", "is_me": 1, "actor": "Kalali", "target": "Bat", "damage": 100, "session": "s",
             "seq": i, "t": time.time()} for i in range(5)]
    app = app_module.create_app(db_path=path, udp_port=0, keys={}, tp_bonus={}, engine="external", job_wait=0)
    with TestClient(app) as client:
        client.post("/ingest", json=rows)
        assert client.get("/api/analysis").json()["status"] == "fitting"   # nothing runs it yet
        engine = subprocess.Popen([sys.executable, "-m", "sortielog.engine"], env=dict(os.environ, SORTIELOG_DB=path),
                                  cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        try:
            full = wait_for_analysis(client)
            assert full["rows"] == 5 and full.get("status") != "error"
        finally:
            engine.terminate()
            engine.wait(10)


def test_evasion_needs_two_players_who_agree_before_it_closes():
    from sortielog.model import _is_pinned
    pins = {"Bat": {"Kalali": [1200.0]}}
    assert _is_pinned(pins, "EVA", "Bat", "Kalali") == 1 and _is_pinned(pins, "EVA", "Bat", "Friend") == 0
    pins["Bat"]["Stale"] = [1290.0]   # two locks that disagree: someone's Accuracy is off
    assert _is_pinned(pins, "EVA", "Bat", "Friend") == 0
    pins["Bat"]["Erin"] = [1210.0]
    assert _is_pinned(pins, "EVA", "Bat", "Friend") == 2
    assert _is_pinned({"Bat": {"Kalali": [1320.0]}}, "DEF", "Bat", "Friend") == 2   # Attack is read from a packet


def test_timings_endpoint_lists_slow_requests_and_fits(tmp_path, monkeypatch):
    import sortielog.app as app_module
    from tests.test_sortielog import wait_for_analysis
    monkeypatch.setattr(app_module, "SLOW_SECONDS", 0.0)
    rows = [{"kind": "melee", "is_me": 1, "actor": "Kalali", "target": "Bat", "damage": 100, "session": "s",
             "seq": i, "t": time.time()} for i in range(5)]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "t.db"), udp_port=0, keys={}, tp_bonus={})) as client:
        client.post("/ingest", json=rows)
        wait_for_analysis(client)
        found = client.get("/api/timings").json()
        assert any(r["path"].startswith("/api/analysis") for r in found["slow_requests"])
        assert found["fits"][0]["rows"] == 5 and found["fits"][0]["stages"]


def test_only_sessions_with_new_rows_are_read_again(tmp_path):
    from sortielog.analysis import analyze, collect_digests
    store = Store(str(tmp_path / "d.db"))
    first = [dict(r, session="one", seq=i, zone="Tomb") for i, r in enumerate(hits(60, 1320, [1650, 1760], seed=2))]
    second = [dict(r, session="two", seq=i, zone="Tomb", t=r["t"] + 9000) for i, r in enumerate(hits(60, 1320, [1650, 1760], seed=3))]
    store.insert(first + second, "kalali")
    digests, read = collect_digests(store)
    assert read == 2
    merged = analyze(None, digests=digests)
    whole = analyze(store.query())
    assert merged["def_fits"][0]["n"] == 120 and merged["def_fits"][0]["base_def"] == whole["def_fits"][0]["base_def"]
    assert collect_digests(store)[1] == 0                      # nothing new: no rows are read
    store.insert([dict(second[0], seq=999, t=second[0]["t"] + 500)], "kalali")
    digests, read = collect_digests(store)
    assert read == 1 and sum(d["rows"] for d in digests) == 121   # only the session that grew
    assert Store(str(tmp_path / "d.db")).saved_get("digest", "kalali\ntwo")[1]["rows"] == 61   # and it's on disk
    store.close()


def test_only_rows_the_estimates_use_start_a_fit_and_by_default_once_a_week(tmp_path, monkeypatch):
    monkeypatch.delenv("SORTIELOG_FIT_GAP", raising=False)
    import sortielog.app as app_module
    from sortielog.engine import FULL, RESULT_VERSION, fit_signature
    row = lambda seq, kind, ago=0: {"kind": kind, "is_me": 1, "actor": "Kalali", "target": "Bat", "damage": 100,
                                    "session": "s", "seq": seq, "t": time.time() - ago}
    app = app_module.create_app(db_path=str(tmp_path / "play.db"), udp_port=0, keys={}, tp_bonus={}, engine="external",
                                job_wait=0)
    with TestClient(app) as client:
        store = client.app.state.store
        saved_at = lambda ago: (store._conn.execute("UPDATE analysis_cache SET saved = ?", [time.time() - ago]), store._conn.commit())
        asked = lambda: store.job_get("fit", FULL)
        client.post("/ingest", json=[row(0, "melee", 900)])
        store.save_result(FULL, fit_signature(store), {"version": RESULT_VERSION, "rows": 1})

        client.post("/ingest", json=[row(1, "state"), row(2, "party_damage")])
        saved_at(30 * 86400)
        assert client.get("/api/analysis").json()["stale"] is False and asked() is None   # nothing for the estimates

        client.post("/ingest", json=[row(3, "melee")])
        saved_at(6 * 86400)
        found = client.get("/api/analysis").json()
        assert found["stale"] is True and found["progress"] is None and asked() is None   # within the week: not yet
        saved_at(8 * 86400)
        client.get("/api/analysis")
        assert asked()["state"] == "queued"


def test_the_fit_history_lists_only_monsters_that_were_fitted(tmp_path):
    from sortielog.engine import FULL, Engine, Settings
    store = Store(str(tmp_path / "h.db"))
    engine = Engine(store, Settings(db_path=str(tmp_path / "h.db"), tp_bonus={}, level_diff=0))
    few = [dict(r, session="few", seq=i, zone="Tomb", target="Crab") for i, r in enumerate(hits(20, 1320, [1650, 1760], seed=2))]
    many = [dict(r, session="many", seq=i, zone="Tomb") for i, r in enumerate(hits(300, 1320, [1650, 1760], seed=3))]
    store.insert(few + many, "kalali")
    for first in (True, False):
        store.job_request("fit", FULL, [None] * 4)
        while (store.job_get("fit", FULL) or {}).get("state") == "queued":
            engine.run_one("background")
        listed = store.saved_get("history", "fits")[1][0]["refitted"]
        assert not any("Crab" in name for name in listed)   # still collecting hits
        assert bool(listed) is first                        # fitted once, then reused
    store.close()


def test_while_rows_only_arrive_the_all_data_fit_waits_its_gap(tmp_path):
    """Someone playing uploads every few seconds; a fit straight after the last one would read the
    session again to find nothing new. So while only rows arrive, it starts at most every fit_gap
    (counted from when the last one started); an edit still gets one 15 s after the last."""
    import sortielog.app as app_module
    from sortielog.engine import FULL, RESULT_VERSION, fit_signature as signature
    rows = lambda first: [{"kind": "melee", "is_me": 1, "actor": "Kalali", "target": "Bat", "damage": 100, "session": "s",
                           "seq": i, "t": time.time()} for i in range(first, first + 5)]
    app = app_module.create_app(db_path=str(tmp_path / "gap.db"), udp_port=0, keys={}, tp_bonus={}, engine="external",
                                job_wait=0, fit_gap=600)
    with TestClient(app) as client:
        store = client.app.state.store
        client.post("/ingest", json=rows(0))
        store.save_result(FULL, signature(store), {"version": RESULT_VERSION, "rows": 5})
        saved_at = lambda ago: (store._conn.execute("UPDATE analysis_cache SET saved = ?", [time.time() - ago]), store._conn.commit())
        asked = lambda: store.job_get("fit", FULL)
        forget = lambda: (store._conn.execute("DELETE FROM jobs"), store._conn.commit())

        client.post("/ingest", json=rows(5))
        saved_at(100)
        client.get("/api/analysis")
        assert asked() is None                     # only rows, 100 s after the last: not yet

        with store._writing():
            store._session_edited(None, "s")       # an edit: 15 s is enough
        client.get("/api/analysis")
        assert asked()["state"] == "queued"
        forget()
        store.save_result(FULL, signature(store), {"version": RESULT_VERSION, "rows": 10})

        client.post("/ingest", json=rows(10))
        saved_at(700)
        client.get("/api/analysis")
        assert asked()["state"] == "queued"        # only rows, but the gap has passed

        store.job_finish(store.job_claim("background")["id"])   # ran (started) just now, then
        store.save_result(FULL, (signature(store)[0] - 5, signature(store)[1]), {"version": RESULT_VERSION, "rows": 10})
        saved_at(700)                              # its result looks old, but it only just started
        client.get("/api/analysis")
        assert asked()["state"] == "done"           # not asked for again


def run(n, session, def_=1320, seed=5, actor="Kalali", start=0.0, dmg=130):
    """n hits on one monster in one run (a session), at true DEF def_."""
    return [dict(r, main_dmg=dmg, target_id=1, t=start + i, session=session, actor=actor, uploader=actor.lower())
            for i, r in enumerate(hits(n, def_, [1650, 1760], seed=seed))]


def test_no_fit_before_enough_hits_then_checked_against_other_runs_not_refined(tmp_path):
    store = Store(str(tmp_path / "c.db"))
    first = run(FIRST_FIT["DEF"] - 1, "a")
    (fit,) = fit_defense(first, cache=store)
    assert fit["status"].startswith("need more hits") and fit["cache"]["state"] == "collecting"
    assert store.fit_get("DEF|Kalali|Locus Dire Bat|Dagger|1|0") is None           # too few to fit at all
    a = run(160, "a")
    (fit,) = fit_defense(a, cache=store)
    assert fit["cache"]["cached"] is False and fit["cache"]["state"] == "verifying" and fit["cache"]["need"] == 160
    base = fit["base_def"]
    more_of_a = a + run(400, "a", seed=6, start=1000)                                 # the same run carries on
    (fit,) = fit_defense(more_of_a, cache=store)
    assert fit["cache"]["cached"] is True and fit["cache"]["have"] == 0 and fit["base_def"] == base
    some_of_b = more_of_a + run(100, "b", seed=7, start=5000)                         # another run, not enough yet
    (fit,) = fit_defense(some_of_b, cache=store)
    assert fit["cache"]["state"] == "verifying" and fit["cache"]["have"] == 100
    b = more_of_a + run(160, "b", seed=7, start=5000)
    (fit,) = fit_defense(b, cache=store)
    assert fit["cache"]["state"] == "verified" and fit["cache"]["locked"] is True and fit["base_def"] == base
    (fit,) = fit_defense(b + run(900, "c", def_=1700, seed=8, start=9000), cache=store)   # verified is final
    assert fit["cache"]["cached"] is True and fit["base_def"] == base
    store.close()


def test_a_fit_other_runs_disagree_with_is_fitted_again_on_everything(tmp_path):
    store = Store(str(tmp_path / "d.db"))
    a = run(160, "a")
    (first,) = fit_defense(a, cache=store)
    rows = a + run(160, "b", def_=1600, seed=9, start=5000)                           # 20% off: not the same DEF
    (again,) = fit_defense(rows, cache=store)
    assert again["cache"]["cached"] is False and again["cache"]["failed_check"]["ok"] is False
    # One DEF can't match both runs, so the new fit is poor: no later run verifies it as it is.
    assert again["cache"]["state"] == "poor" and again["n"] == 320 and "doesn't match" in again["poor"]
    assert store.fit_get("DEF|Kalali|Locus Dire Bat|Dagger|1|0")["fit"]["sources"] == sorted(
        {f"kalali\na\nNone", f"kalali\nb\nNone"})
    store.close()


def test_a_fit_with_no_estimate_is_tried_again_at_twice_the_data(tmp_path):
    store = Store(str(tmp_path / "e.db"))
    key = "EVA|Kalali|Bat|0"
    store.fit_put(key, "", 400, False, None, {"status": "hit-capped: upper bound only", "base_eva": None, "eva_max": 1100,
                                              "swings": 400, "model": MODEL["EVA"]})
    swings = lambda n: {("Kalali", "Bat"): [{"hit": True, "acc": 1400.0, "cap": 95.0, "hand": 0, "tags": frozenset(),
                                             "t": i, "src": "a"} for i in range(n)]}
    (fit,) = fit_evasion(None, cache=store, casts={}, groups=swings(700))
    assert fit["cache"]["state"] == "waiting" and fit["cache"]["need"] == 800 and fit["eva_max"] == 1100
    (fit,) = fit_evasion(None, cache=store, casts={}, groups=swings(800))
    assert fit["cache"]["cached"] is False
    store.close()


def test_old_fits_are_fitted_again_only_if_the_current_formulas_show_them_wrong_largest_first(tmp_path):
    store = Store(str(tmp_path / "f.db"))
    from sortielog.model import defense_samples
    groups = {}
    for target, n, seed in (("Small", 200, 1), ("Large", 400, 2), ("Right", 300, 3)):
        found = defense_samples([dict(r, target=target) for r in run(n, "a", seed=seed)])
        groups.update(found)
    key = lambda target: f"DEF|Kalali|{target}|Dagger|1|0"
    # Stored by an older version (no MODEL on them): two far off what their hits now say, one right.
    for target, base, n in (("Small", 2400, 200), ("Large", 2400, 400), ("Right", 1320, 300)):
        right, = [f for f in fit_defense(None, casts={}, groups={k: v for k, v in groups.items() if k[1] == target})]
        old = dict(right, base_def=base)
        old.pop("model", None)
        store.fit_put(key(target), "", n, True, n, old)
    plan = plan_refits(store, groups, {})
    assert [k for _, k in plan.queue] == [key("Large"), key("Small")] and plan.waiting() == 2
    assert store.fit_get(key("Right"))["fit"]["model"] == MODEL["DEF"] and store.fit_get(key("Right"))["locked"]
    fits = {f["target"]: f for f in fit_defense(None, cache=store, casts={}, groups=groups, plan=plan)}
    assert fits["Large"]["cache"]["cached"] is False and abs(fits["Large"]["base_def"] - 1320) / 1320 < 0.05
    assert fits["Small"]["cache"]["state"] == "refit queued" and fits["Small"]["cache"]["position"] == 1
    assert fits["Right"]["cache"]["state"] == "verified" and plan.waiting() == 1      # kept, lock and all
    plan = plan_refits(store, groups, {})                                             # the next pass: the other one
    fits = {f["target"]: f for f in fit_defense(None, cache=store, casts={}, groups=groups, plan=plan)}
    assert fits["Small"]["cache"]["cached"] is False and plan.waiting() == 0
    assert plan_refits(store, groups, {}).waiting() == 0
    store.close()


def test_a_verified_def_fit_closes_the_monster_for_everyone(tmp_path):
    store = Store(str(tmp_path / "pin.db"))
    mine = run(160, "a") + run(160, "b", seed=6, start=5000)
    other = run(160, "f", actor="Friend", seed=9, start=7000, dmg=None)
    by = lambda fits: {f["player"]: f for f in fit_defense(fits, cache=store)}
    by(mine + other)                                                                  # first fits
    second = by(mine + other)
    assert second["Kalali"]["cache"]["state"] == "verifying"                         # runs a and b were both in my first fit
    later = mine + run(320, "c", seed=7, start=9000) + other                         # as many as the fit had
    third = by(later)
    assert third["Kalali"]["cache"]["state"] == "verified"
    fourth = by(later + run(200, "l", actor="Late", seed=10, start=12000))
    assert fourth["Friend"]["cache"]["state"] == "settled by others"
    assert fourth["Late"]["status"].startswith("not fitted") and store.fit_get("DEF|Late|Locus Dire Bat|Dagger|1|0") is None
    store.close()


def test_in_the_all_data_pass_a_zone_change_starts_another_run_to_check_against(tmp_path):
    """One session (the addon stayed loaded) holding two Temenos runs: a 'zone' row between them
    makes the second a different run, so it can verify a fit made from the first."""
    from sortielog.analysis import analyze, collect_digests
    store = Store(str(tmp_path / "z.db"))
    first = [dict(r, session="evening", seq=i, zone="Tomb", main_dmg=130, target_id=1)
             for i, r in enumerate(hits(160, 1320, [1650, 1760], seed=2))]
    store.insert(first, "kalali")
    (fit,) = analyze(None, cache=store, digests=collect_digests(store)[0])["def_fits"]
    assert fit["cache"]["state"] == "verifying"
    zoned = {"kind": "zone", "t": 5000.0, "session": "evening", "seq": 500, "zone": "Tomb", "is_me": 1, "actor": "Kalali"}
    second = [dict(r, session="evening", seq=600 + i, zone="Tomb", main_dmg=130, target_id=2, t=r["t"] + 6000)
              for i, r in enumerate(hits(160, 1320, [1650, 1760], seed=3))]
    store.insert([zoned] + second, "kalali")
    result = analyze(None, cache=store, digests=collect_digests(store)[0])
    (fit,) = result["def_fits"]
    assert fit["cache"]["state"] == "verified" and result["refits_waiting"] == 0
    store.close()


def test_only_hits_the_fit_can_judge_count_toward_its_check(tmp_path):
    store = Store(str(tmp_path / "g.db"))
    a = run(160, "a")
    fit_defense(a, cache=store)
    unknown = [dict(r, mob_status="Angon") for r in run(200, "b", seed=4, start=5000)]   # a debuff it has no number for
    (fit,) = fit_defense(a + unknown, cache=store)
    assert fit["cache"]["state"] == "verifying" and fit["cache"]["have"] == 0 and fit["cache"]["locked"] is False
    store.close()


def test_an_older_fit_from_too_few_hits_is_set_aside(tmp_path):
    store = Store(str(tmp_path / "h.db"))
    store.fit_put("DEF|Kalali|Locus Dire Bat|Dagger|1|0", "", 60, False, None, {"status": "estimate", "base_def": 900.0})
    (fit,) = fit_defense(run(100, "a"), cache=store)
    assert fit["cache"]["state"] == "collecting" and fit["status"].startswith("need more hits")
    (fit,) = fit_defense(run(160, "a"), cache=store)
    assert fit["cache"]["cached"] is False and abs(fit["base_def"] - 1320) / 1320 < 0.05
    store.close()


def test_an_older_fit_from_too_few_samples_is_not_queued_for_a_refit(tmp_path):
    """The plan and the fits must agree on which stored fits count. A fit the plan queues but the
    fits set aside is never taken, and the engine then asks for another pass forever."""
    from sortielog.model import defense_samples
    store = Store(str(tmp_path / "q.db"))
    swings = lambda n: {("Kalali", "Bat"): [{"t": float(i), "hit": i % 10 != 0, "acc": 1400.0, "cap": 95.0, "hand": 0,
                                             "tags": frozenset(), "mob": 1, "hpp": 50, "src": "a"} for i in range(n)]}

    def passes(kind, groups):
        """Two passes over the same data: [(refits left waiting, the fit)]."""
        out = []
        for _ in range(2):
            plan = plan_refits(store, *((groups, {}) if kind == "DEF" else ({}, groups)))
            fit = fit_defense if kind == "DEF" else fit_evasion
            (found,) = fit(None, cache=store, casts={}, groups=groups, plan=plan)
            out.append((plan.waiting(), found))
        return out

    # Both far from what their data says, so a check under the current formulas fails them.
    store.fit_put("DEF|Kalali|Locus Dire Bat|Dagger|1|0", "", 60, False, None,
                  {"status": "estimate", "base_def": 900.0, "base_damage": 100.0})
    store.fit_put("EVA|Kalali|Bat|0", "", 100, False, None, {"status": "estimate", "base_eva": 1500.0})
    for kind, few, enough in (("DEF", defense_samples(run(100, "a")), defense_samples(run(160, "a"))),
                              ("EVA", swings(200), swings(400))):
        for waiting, fit in passes(kind, few):
            assert waiting == 0 and fit["cache"]["state"] == "collecting"
        first, again = passes(kind, enough)          # with enough data it's fitted, once
        assert first[0] == 0 and first[1]["cache"]["why"] == "first fit"
        assert again[0] == 0 and again[1]["cache"]["cached"] is True
    store.close()


KEY = "DEF|Kalali|Locus Dire Bat|Dagger|1|0"


def test_a_poor_fit_is_never_verified_and_waits_for_twice_the_hits(tmp_path):
    store = Store(str(tmp_path / "p.db"))
    a = run(160, "a")
    fit_defense(a, cache=store)
    entry = store.fit_get(KEY)
    store.fit_put(KEY, "", entry["n"], False, None, dict(entry["fit"], poor="its base damage is at the edge"))
    (fit,) = fit_defense(a + run(159, "b", seed=6, start=5000), cache=store)      # agrees, but that proves nothing
    assert fit["cache"]["state"] == "poor" and not fit["cache"]["locked"] and "won't be verified" in fit["warning"]
    (fit,) = fit_defense(a + run(160, "b", seed=6, start=5000), cache=store)
    assert fit["cache"]["cached"] is False and fit["poor"] is None and fit["cache"]["state"] == "verifying"
    store.close()


def test_older_verified_fits_that_are_poor_or_include_dia_are_fitted_again_once(tmp_path):
    from sortielog.model import defense_samples
    dia = 1 - 156 / 1024
    rows = [dict(r, mob_status="Dia II") for r in run(300, "a", def_=1320 * dia)]
    groups = defense_samples(rows)
    (good,) = fit_defense(rows)
    old = {k: v for k, v in good.items() if k not in ("dia_held", "own_check", "poor", "model")}
    for name, changes in (("folded", {"base_def": 1320 * dia, "folded": ["Dia II"], "effects": []}),
                          ("measured", {"effects": [{"tag": "Dia II", "pct": -15.0}]}),
                          ("poor", {"effects": [], "folded": [], "double_damage_pct": 99.0})):
        store = Store(str(tmp_path / f"{name}.db"))
        store.fit_put(KEY, "", 300, True, 300, dict(old, model=5, **changes))
        waiting = []
        for _ in range(3):
            plan = plan_refits(store, groups, {})
            waiting.append(len(plan.queue))
            (fit,) = fit_defense(None, cache=store, casts={}, groups=groups, plan=plan)
        assert waiting == [1, 0, 0]                                             # once, not every pass
        assert fit["dia_held"] and fit["folded"] == [] and abs(fit["base_def"] - 1320) / 1320 < 0.05
        store.close()
