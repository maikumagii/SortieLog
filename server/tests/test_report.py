import time

from fastapi.testclient import TestClient

from sortielog.report import build_report

PROFILE = {"target": "Locus Dire Bat", "def": 1322.5, "eva": 1200.0, "eva_max": None, "level_diff": 0,
           "confident": True, "def_effects": {"Dia II": -15.8}, "eva_effects": {}, "base_includes": []}


def swing(i, hit=True, hand=0, **extra):
    row = {"kind": "melee" if hit else "melee_miss", "is_me": 1, "actor": "Kalali", "target": "Locus Dire Bat",
           "target_id": 1, "session": "s", "seq": i, "t": 1000.0 + i, "hand": hand, "damage": 240 if hit else None,
           "attack": 1667, "accuracy": 1300, "acc_sub": 1200, "weapon": "Dagger", "mob_status": "Dia II",
           "zone": "King Ranperre's Tomb", "job": "DNC/SAM"}
    row.update(extra)
    return row


def weapon_skill(i, attack, **extra):
    return swing(i, **dict({"kind": "ws", "ws": "Ruthless Stroke", "attack": attack, "damage": 26000, "hand": None}, **extra))


def test_weapon_skills_below_cap_say_how_much_attack_and_drop_pdl():
    rows = [swing(i) for i in range(40)] + [weapon_skill(100 + i, 2275) for i in range(10)]
    (target,) = build_report(rows, {"Locus Dire Bat": PROFILE})["targets"]
    need = 3.625 * 1322.5 * (1 - 0.158)
    assert target["ws"]["verdict"] == "below" and round(target["ws"]["need"]) == round(need)
    assert round(target["ws"]["short"]) == round(need - 2275)
    first = target["suggestions"][0]
    assert first["area"] == "ws" and first["level"] == "warn" and "Match" in first["command"]
    melee = next(s for s in target["suggestions"] if s["area"] == "melee")
    assert melee["level"] == "info"                      # a TP set below the cap is normal, not a to-do


def test_capped_weapon_skills_say_how_much_pdl_counts():
    rows = [weapon_skill(i, 5200) for i in range(10)]
    (target,) = build_report(rows, {"Locus Dire Bat": PROFILE})["targets"]
    assert target["ws"]["verdict"] == "capped" and target["ws"]["pdl"] > 0
    assert "HighBuff" in target["suggestions"][0]["command"]


def test_accuracy_advice_comes_from_logged_accuracy_not_from_the_miss_count():
    # 2 misses in 20 swings on a hand that is comfortably capped: no "add Accuracy" advice.
    rows = [swing(i, hit=i >= 2, accuracy=1400) for i in range(20)]
    # Off hand never missed in 20 swings, but its Accuracy is 40 short of the cap: say so anyway.
    rows += [swing(100 + i, hand=1, accuracy=1400) for i in range(20)]
    (target,) = build_report(rows, {"Locus Dire Bat": PROFILE})["targets"]
    main, off = target["accuracy"]
    assert main["verdict"] == "capped" and main["hits"] == 18 and main["observed_low"] < 80
    assert off["verdict"] == "short" and round(off["short"]) == 40 and off["hits"] == 20
    titles = [s["title"] for s in target["suggestions"] if s["area"] == "acc"]
    assert any("Off hand: 40 more Accuracy" in t for t in titles) and any("Main hand: hit rate capped" in t for t in titles)


def test_unknown_monster_says_it_is_still_learning():
    report = build_report([swing(i) for i in range(10)], {})
    assert report["targets"][0]["known"] is None
    assert "Still learning" in report["targets"][0]["suggestions"][0]["title"] and report["headline"] == []


def test_players_runs_report_and_key_check_endpoints(tmp_path):
    import sortielog.app as app_module
    rows = [swing(i, t=time.time() + i) for i in range(8)]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "p.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        assert client.get("/api/whoami", headers={"X-Token": "nope"}).status_code == 401
        assert client.get("/api/whoami", headers={"X-Token": "k1"}).json()["events"] == 0
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        who = client.get("/api/whoami", headers={"X-Token": "k1"}).json()
        assert who["uploader"] == "kalali" and who["events"] == 8 and who["player"] == "Kalali"
        (player,) = client.get("/api/players").json()
        assert player["player"] == "Kalali" and player["runs"] == 1
        (run,) = client.get("/api/runs", params={"uploader": "kalali"}).json()
        assert run["swings"] == 8 and run["targets"] == ["Locus Dire Bat"] and run["zones"] == ["King Ranperre's Tomb"]
        report = client.get("/api/report", params={"uploader": "kalali", "session": "s"}).json()
        assert report["player"] == "Kalali" and report["targets"][0]["swings"] == 8
        assert client.get("/api/config").json()["keys_required"] is True


def test_magic_weapon_skills_are_not_judged_by_attack():
    rows = [weapon_skill(i, 2100, ws="Sanguine Blade") for i in range(12)]
    (target,) = build_report(rows, {"Locus Dire Bat": PROFILE})["targets"]
    assert target["ws"]["verdict"] == "few" and target["ws"]["magic"] == {"Sanguine Blade": 12}
    assert [s["level"] for s in target["suggestions"] if s["area"] == "ws"] == ["info"]
    from sortielog.advice import advise
    state = {"attack": 1900, "weapon": "Sword", "mob_status": ""}
    assert "ws_mode" not in advise(PROFILE, state, {"name": "Sanguine Blade", "attack": 2100})
