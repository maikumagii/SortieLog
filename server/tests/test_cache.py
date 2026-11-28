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
