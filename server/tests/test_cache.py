import time

from fastapi.testclient import TestClient

import sortielog.engine as engine_module

from sortielog.model import fit_defense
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


def test_fit_cache_reuses_unchanged_and_locked_fits(tmp_path):
    store = Store(str(tmp_path / "c.db"))
    rows = hits(320, 1320, [1650, 1760], seed=5)
    for i, r in enumerate(rows):
        r.update(main_dmg=130, target_id=1, t=i)
    (first,) = fit_defense(rows, cache=store)
    assert first["cache"]["cached"] is False and first["cache"]["locked"] is True
    (again,) = fit_defense(rows, cache=store)
    assert again["cache"]["cached"] is True and again["base_def"] == first["base_def"]
    more = rows + [dict(r, t=r["t"] + 1000) for r in rows[:50]]
    (locked,) = fit_defense(more, cache=store)
    assert locked["cache"]["cached"] is True and locked["cache"]["new_since_lock"] == 50
    lots = rows + [dict(r, t=r["t"] + 1000 + i) for i, r in enumerate(rows[:250])]
    (final,) = fit_defense(lots, cache=store)                   # locked is final: more hits change nothing
    assert final["cache"]["cached"] is True and final["base_def"] == first["base_def"]
    assert store.forget_fits("Locus Dire Bat") >= 1
    store.close()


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


def test_a_locked_def_fit_closes_the_monster_for_everyone(tmp_path):
    store = Store(str(tmp_path / "pin.db"))
    pinned = hits(320, 1320, [1650, 1760], seed=5)
    for i, r in enumerate(pinned):
        r.update(main_dmg=130, target_id=1, t=i)
    me = pinned[0]["actor"]
    # Someone else on the same monster with no weapon DMG logged: that fit can never lock.
    other = [dict(r, actor="Friend", main_dmg=None, t=5000 + i) for i, r in enumerate(hits(120, 1320, [1650, 1760], seed=9))]
    by = lambda fits: {f["player"]: f for f in fits}
    first = by(fit_defense(pinned + other, cache=store))
    assert first[me]["cache"]["locked"] is True and first["Friend"]["cache"]["cached"] is False
    # More hits from all three: mine is final, the friend's stays as it is, and a newcomer isn't fitted.
    more = [dict(r, t=r["t"] + 9000) for r in pinned + other] + [dict(r, actor="Late", t=r["t"] + 20000) for r in other]
    again = by(fit_defense(pinned + other + more, cache=store))
    assert again[me]["cache"]["cached"] is True and again[me]["cache"]["refresh_after"] is None
    assert again["Friend"]["cache"]["frozen"] is True
    assert again["Late"]["status"].startswith("not fitted") and store.fit_get("DEF|Late|Locus Dire Bat|Dagger|0|0") is None
    store.close()


def test_evasion_needs_two_players_who_agree_before_it_closes():
    from sortielog.model import _is_pinned
    pins = {"Bat": {"Kalali": [1200.0]}}
    assert _is_pinned(pins, "EVA", "Bat", "Kalali") == 1 and _is_pinned(pins, "EVA", "Bat", "Friend") == 0
    pins["Bat"]["Stale"] = [1290.0]   # two locks that disagree: someone's Accuracy is off
    assert _is_pinned(pins, "EVA", "Bat", "Friend") == 0
    pins["Bat"]["Erin"] = [1210.0]
    assert _is_pinned(pins, "EVA", "Bat", "Friend") == 2
    assert _is_pinned({"Bat": {"Kalali": [1320.0]}}, "DEF", "Bat", "Friend") == 2   # Attack is read from a packet


def test_an_unlocked_fit_waits_for_enough_new_data(tmp_path):
    store = Store(str(tmp_path / "u.db"))
    rows = [dict(r, main_dmg=None, t=i) for i, r in enumerate(hits(200, 1320, [1650, 1760], seed=3))]
    (first,) = fit_defense(rows, cache=store)
    assert first["cache"]["locked"] is False
    (few,) = fit_defense(rows + [dict(r, t=r["t"] + 5000) for r in rows[:20]], cache=store)      # +20: reuse
    assert few["cache"]["cached"] is True and few["cache"]["frozen"] is False
    (many,) = fit_defense(rows + [dict(r, t=r["t"] + 5000) for r in rows[:80]], cache=store)     # +80 (over 25%): refit
    assert many["cache"]["cached"] is False
    store.close()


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


def test_while_rows_only_arrive_the_all_data_fit_waits_its_gap(tmp_path):
    """Someone playing uploads every few seconds; a fit straight after the last one would read the
    session again to find nothing new. So while only rows arrive, it starts at most every fit_gap
    (counted from when the last one started); an edit still gets one 15 s after the last."""
    import sortielog.app as app_module
    from sortielog.engine import FULL, RESULT_VERSION, signature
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
