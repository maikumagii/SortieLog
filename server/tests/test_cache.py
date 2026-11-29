import time

from fastapi.testclient import TestClient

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
    (locked,) = fit_defense(more, cache=store)                  # 50 new hits < 200: still locked
    assert locked["cache"]["cached"] is True and locked["cache"]["new_since_lock"] == 50
    lots = rows + [dict(r, t=r["t"] + 1000 + i) for i, r in enumerate(rows[:250])]
    (refit,) = fit_defense(lots, cache=store)                   # 250 new hits: rechecked
    assert refit["cache"]["cached"] is False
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
    real = app_module.analyze
    monkeypatch.setattr(app_module, "analyze", lambda *a, **k: calls.append(1) or real(*a, **k))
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


def test_fits_can_run_in_their_own_process(tmp_path):
    import sortielog.app as app_module
    from tests.test_sortielog import wait_for_analysis
    rows = [{"kind": "melee", "is_me": 1, "actor": "Kalali", "target": "Bat", "damage": 100, "session": "s",
             "seq": i, "t": time.time()} for i in range(5)]
    app = app_module.create_app(db_path=str(tmp_path / "p.db"), udp_port=0, keys={}, tp_bonus={}, fit_process=True)
    with TestClient(app) as client:
        client.post("/ingest", json=rows)
        full = wait_for_analysis(client)
        assert full["rows"] == 5 and full.get("status") != "error"


def test_a_pinned_monster_is_not_refitted_for_other_players(tmp_path):
    store = Store(str(tmp_path / "pin.db"))
    pinned = hits(320, 1320, [1650, 1760], seed=5)
    for i, r in enumerate(pinned):
        r.update(main_dmg=130, target_id=1, t=i)
    # Someone else on the same monster with no weapon DMG logged: that fit can never lock.
    other = [dict(r, actor="Friend", main_dmg=None, t=5000 + i) for i, r in enumerate(hits(120, 1320, [1650, 1760], seed=9))]
    fits = {f["player"]: f for f in fit_defense(pinned + other, cache=store)}
    mine = next(p for p in fits if p != "Friend")
    assert fits[mine]["cache"]["locked"] is True and fits["Friend"]["cache"]["cached"] is False
    # The friend doubles their hits. Without the pin that's a refit; with it the stored fit stays.
    more = other + [dict(r, t=r["t"] + 9000) for r in other]
    again = {f["player"]: f for f in fit_defense(pinned + more, cache=store)}
    assert again["Friend"]["cache"]["cached"] is True and again["Friend"]["cache"]["frozen"] is True
    store.close()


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
