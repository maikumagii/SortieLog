import time
from datetime import datetime

from fastapi.testclient import TestClient

import sortielog.app as app_module
import sortielog.engine as engine_module
from sortielog.engine import Engine, Progress, Settings
from sortielog.store import TALLY_KINDS, Store
from tests.test_report import swing


def test_a_job_is_asked_for_once_and_a_waiting_page_moves_it_up(tmp_path):
    store = Store(str(tmp_path / "j.db"))
    first = store.job_request("monster", "k", ["a"], lane="background", sig="1")
    again = store.job_request("monster", "k", ["a"], lane="now", sig="1")
    assert first["id"] == again["id"] and again["state"] == "queued" and again["lane"] == "now"
    assert store.job_claim("background") is None and store.job_claim("now")["key"] == "k"
    # Asked for again while running: only when what it should be built from has moved on.
    assert store.job_request("monster", "k", ["a"], lane="now", sig="1")["again"] == 0
    assert store.job_request("monster", "k", ["a"], lane="now", sig="2")["again"] == 1
    store.job_progress(again["id"], "working out Bat", 0.9, 3)
    store.job_finish(again["id"])
    requeued = store.job_get("monster", "k")
    assert requeued["state"] == "queued" and requeued["fraction"] == 0 and requeued["stage"] is None   # once more, from the start
    store.job_finish(store.job_claim("now")["id"])
    assert store.job_get("monster", "k")["state"] == "done"
    # Asked again for what it just made (the asker looked before it was saved): it stays done.
    assert store.job_request("monster", "k", ["a"], lane="now", sig="2")["state"] == "done"
    assert store.job_request("monster", "k", ["a"], lane="now", sig="3")["state"] == "queued"
    store.close()


def test_a_failed_job_is_not_asked_for_again_straight_away(tmp_path):
    store = Store(str(tmp_path / "e.db"))
    job = store.job_request("fit", "k", [None, None, None, None])
    store.job_finish(store.job_claim("background")["id"], "broke")
    assert store.job_request("fit", "k", [None, None, None, None])["state"] == "error"
    store.close()


def test_jobs_that_were_running_when_the_engine_stopped_run_again(tmp_path):
    store = Store(str(tmp_path / "r.db"))
    store.job_request("overview", "k", ["kalali", "s"], lane="now")
    assert store.job_claim("now")["state"] == "running"
    store.jobs_reset()
    assert store.job_get("overview", "k")["state"] == "queued" and store.job_claim("now") is not None
    store.close()


def test_progress_never_goes_backwards_and_says_how_long_is_left(tmp_path):
    store = Store(str(tmp_path / "p.db"))
    job = store.job_request("monster", "k", ["a"], lane="now", units=1000)
    job = store.job_claim("now")
    store.saved_put("rate", "monster", "", 0.01)   # 10 ms a row last time: 10 s for this one
    progress = Progress(store, job)
    progress.update(0.0, "reading the run's rows", force=True)
    assert 9 <= store.job_get("monster", "k")["eta"] <= 10
    progress.update(0.5, force=True)
    progress.update(0.3, force=True)
    found = store.job_get("monster", "k")
    assert found["fraction"] == 0.5 and found["stage"] == "reading the run's rows" and found["eta"] is not None
    part = progress.part(0.5, 1.0, "working out Locus Dire Bat")
    part(50, 100)
    progress.update(progress.fraction, force=True)
    assert store.job_get("monster", "k")["fraction"] == 0.75
    progress.learn()
    assert store.saved_get("rate", "monster")[1] < 0.01   # this one went faster, so the next estimate is lower
    store.close()


def test_a_report_answers_with_its_progress_and_then_with_the_cards(tmp_path):
    rows = [swing(i, t=time.time() + i) for i in range(8)]
    app = app_module.create_app(db_path=str(tmp_path / "b.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={},
                                engine="external", job_wait=0)   # nothing runs the jobs until the test does
    ask = {"uploader": "kalali", "session": "s~1"}
    with TestClient(app) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        overview = client.get("/api/report/overview", params=ask).json()
        assert overview["building"]["state"] == "queued" and overview["monsters"] == []
        monster = client.get("/api/report/monster", params=dict(ask, target="Locus Dire Bat")).json()
        assert monster["entries"] == [] and monster["building"]["fraction"] == 0.0
        store = client.app.state.store
        engine = Engine(store, Settings(store._path, {}, 0, False))
        while engine.run_one("now") or engine.run_one("background"):
            pass
        overview = client.get("/api/report/overview", params=ask).json()
        assert overview["building"] is None and overview["rows"] == 8
        (bat,) = client.get("/api/report/monster", params=dict(ask, target="Locus Dire Bat")).json()["entries"]
        assert bat["swings"] == 8
        jobs = client.get("/api/timings").json()["recent_jobs"]
        assert {"overview", "monster"} <= {j["kind"] for j in jobs}


def test_a_web_request_never_prepares_a_run_itself(tmp_path, monkeypatch):
    import threading
    prepared_in = []
    real = engine_module.prepare_run
    monkeypatch.setattr(engine_module, "prepare_run",
                        lambda *a, **k: prepared_in.append(threading.current_thread().name) or real(*a, **k))
    with TestClient(app_module.create_app(db_path=str(tmp_path / "w.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=[swing(i, t=time.time() + i) for i in range(8)], headers={"X-Token": "k1"})
        assert client.get("/api/report", params={"uploader": "kalali", "session": "s~1"}).json()["targets"]
    assert prepared_in and all(name.startswith("engine-") for name in prepared_in)


def test_preparing_recent_runs_steps_aside_for_a_waiting_fit(tmp_path):
    store = Store(str(tmp_path / "y.db"))
    store.insert([swing(i, t=time.time() + i) for i in range(8)], "kalali")
    engine = Engine(store, Settings(store._path, {}, 0, False))
    store.job_request("prebuild", "latest", lane="background")
    job = store.job_claim("background")
    store.job_request("fit", repr((None, None, None, None)), [None, None, None, None], lane="background", sig="new data")
    engine.prebuild(job, Progress(store, job))
    store.job_finish(job["id"])
    assert store.job_get("prebuild", "latest")["state"] == "queued"   # it comes back after the fit
    assert store.job_claim("background")["kind"] == "fit"
    assert store.saved_all("piece") == {}                              # and it built nothing meanwhile
    store.close()


def test_a_run_with_nothing_of_yours_to_judge_is_not_listed(tmp_path):
    now = time.time()
    standing = [{"kind": "state", "is_me": 1, "actor": "Kalali", "target": "Locus Dire Bat", "session": "idle", "seq": i,
                 "t": now + i, "zone": "King Ranperre's Tomb", "attack": 1667} for i in range(5)]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "n.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=standing + [swing(i, t=now + 100 + i) for i in range(3)], headers={"X-Token": "k1"})
        (run,) = client.get("/api/runs").json()   # the idle session isn't listed
        assert run["session"] == "s~1" and run["swings"] == 3
        assert [p["runs"] for p in client.get("/api/players").json()] == [1]


def test_a_run_where_you_only_healed_is_listed(tmp_path):
    now = time.time()
    heal = dict(swing(0, t=now), kind="party_heal", damage=900, crit=0, target=None, target_id=None,
                detail="source=magic;swings=1;hits=1;best=900;seconds=0;name=Cure IV;to=Xismal")
    with TestClient(app_module.create_app(db_path=str(tmp_path / "h.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        debuff = dict(swing(1, t=now + 1), kind="status_on", damage=None, detail="Dia III")   # a monster about
        client.post("/ingest", json=[heal, debuff], headers={"X-Token": "k1"})
        (run,) = client.get("/api/runs").json()
        assert run["heals"] == 1 and run["swings"] == 0


def test_a_run_where_only_the_party_fought_is_listed(tmp_path):
    now = time.time()
    theirs = dict(swing(0, t=now), kind="party_melee", is_me=0, actor="Valsur", damage=9000, crit=3,
                  detail="swings=20;hits=16;best=900;seconds=30")
    standing = dict(swing(1, t=now + 1), kind="state", target=None, damage=None)
    with TestClient(app_module.create_app(db_path=str(tmp_path / "o.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=[standing, theirs], headers={"X-Token": "k1"})
        (run,) = client.get("/api/runs").json()
        assert run["swings"] == 0 and run["party"] == 1 and run["targets"] == ["Locus Dire Bat"]
        overview = client.get("/api/report/overview", params={"run": run["slug"]}).json()
        assert [p["player"] for p in overview["group"]["players"]] == ["Valsur"]   # and its page shows what they did


def test_a_monster_only_the_party_fought_is_in_the_run(tmp_path):
    now = time.time()
    rows = [swing(i, t=now + i) for i in range(3)]
    rows.append(dict(swing(10, t=now + 10), kind="party_melee", is_me=0, actor="Valsur", target="Aita", damage=9000, crit=3,
                     detail="swings=20;hits=16;best=900;seconds=30"))
    rows.append(dict(swing(11, t=now + 11), kind="party_taken", target="Aita", damage=400, crit=0,
                     detail="source=ability;swings=1;hits=1;best=400;seconds=0;name=Flashflood"))
    with TestClient(app_module.create_app(db_path=str(tmp_path / "a.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        overview = client.get("/api/report/overview", params={"uploader": "kalali", "session": "s~1"}).json()
        assert {m["name"]: m.get("yours", True) for m in overview["monsters"]} == {"Locus Dire Bat": True, "Aita": False}
        assert overview["group"]["targets"]["Aita"]["total"] == 9000


def test_a_run_where_you_only_healed_says_who_and_when(tmp_path):
    now = time.time()
    rows = [dict(swing(0, t=now), kind="party_heal", damage=900, crit=0, target=None, target_id=None,
                 detail="source=magic;swings=1;hits=1;best=900;seconds=0;name=Cure IV;to=Xismal"),
            dict(swing(1, t=now + 1), kind="party_melee", is_me=0, actor="Valsur", target="Aita", damage=9000, crit=3,
                 detail="swings=20;hits=16;best=900;seconds=30")]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "q.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        overview = client.get("/api/report/overview", params={"uploader": "kalali", "session": "s~1"}).json()
        assert overview["player"] == "Kalali" and overview["support"]["healing"]["total"] == 900
        assert [m["name"] for m in overview["monsters"]] == ["Aita"]


def test_each_fight_has_the_healing_done_during_it_and_the_damage_taken_from_it():
    from sortielog.conditions import fight_support
    heal = lambda t, amount: {"kind": "party_heal", "t": t, "actor": "Kalali", "is_me": 1, "damage": amount,
                              "detail": "source=magic;hits=1;best=900;seconds=0;name=Cure IV;to=Xismal"}
    rows = [{"kind": "party_melee", "t": 130, "target": "Aita", "actor": "Valsur", "damage": 9000, "detail": "seconds=30"},
            {"kind": "party_taken", "t": 120, "target": "Aita", "actor": "Kalali", "is_me": 1, "damage": 400,
             "detail": "source=ability;swings=1;hits=1;best=400;seconds=0;name=Flashflood"},
            {"kind": "melee", "t": 500, "target": "Ghatjot", "actor": "Kalali", "is_me": 1, "damage": 300},
            heal(110, 900), heal(300, 700)]   # one during Aita; one between the fights, in neither
    fights = fight_support(rows)
    assert fights["Aita"]["healing"]["total"] == 900 and fights["Aita"]["taken"]["total"] == 400
    assert fights["Ghatjot"]["healing"]["total"] == 0 and fights["Ghatjot"]["taken"]["players"] == []


def test_debuff_uptime_counts_from_landing_to_wearing_off():
    from sortielog.conditions import fight_support
    hit = lambda t, status: {"kind": "melee", "t": t, "target": "Aita", "target_id": 7, "actor": "Kalali", "is_me": 1,
                             "damage": 300, "mob_status": status}
    rows = [hit(0, ""), hit(100, "Distract III+Saboteur"),
            {"kind": "status_on", "t": 10, "target": "Aita", "target_id": 7, "actor": "Xismal", "detail": "Distract II"},
            {"kind": "status_on", "t": 20, "target": "Aita", "target_id": 7, "actor": "Xismal", "detail": "Distract III+Saboteur"},
            {"kind": "status_off", "t": 60, "target": "Aita", "target_id": 7, "detail": "Distract III+Saboteur"},
            {"kind": "status_on", "t": 30, "target": "Aita", "target_id": 7, "actor": "Valsur", "detail": "Box Step lv1 <- Box Step"},
            hit(50, "Box Step lv1;Distract III+Saboteur"), hit(70, ""),   # Box Step gone by 70 without a wear-off
            {"kind": "party_action", "t": 0, "target": "Aita", "target_id": 7, "actor": "Kalali", "detail": "Dia II"}]
    debuffs = {d["name"]: d for d in fight_support(rows)["Aita"]["debuffs"]}
    assert debuffs["Distract"]["seconds"] == 50 + 0 and debuffs["Distract"]["by"] == ["Xismal"]   # 10 to 60; seen again only at the last hit
    assert debuffs["Box Step"]["seconds"] == 40   # 30 to 70
    assert debuffs["Dia"]["uptime"] == 1.0        # a 120 s Dia over a 100 s fight



def test_the_group_card_can_be_narrowed_to_the_bosses_or_the_bosses_and_nms(tmp_path):
    now, zone = time.time(), "Outer Ra'Kaznar [U2]"
    melee = lambda t, target, damage: dict(swing(int(t), t=now + t), zone=zone, kind="party_melee", is_me=0, actor="Valsur",
                                           target=target, damage=damage, crit=0, detail="swings=10;hits=8;best=900;seconds=5")
    rows = [dict(swing(0, t=now), zone=zone, target="Abject Thief"), melee(10, "Abject Thief", 1000),
            melee(100, "Abject Obdella", 20000), melee(200, "Ghatjot", 300000),
            dict(swing(201, t=now + 198), zone=zone, kind="party_heal", damage=900, crit=0, target=None, target_id=None,
                 detail="source=magic;swings=1;hits=1;best=900;seconds=0;name=Cure IV;to=Valsur")]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "s.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        sets = client.get("/api/report/overview", params={"uploader": "kalali", "session": "s~1"}).json()["sets"]
        assert sets["bosses"]["monsters"] == ["Ghatjot"] and sets["bosses"]["group"]["total"] == 300000
        assert sets["bosses_nms"]["group"]["total"] == 320000
        assert sets["bosses"]["support"]["healing"]["total"] == 900   # healed during the Ghatjot fight


def test_box_step_lowers_def_by_its_published_amount_not_a_measured_one():
    from sortielog.advice import build_profiles, defense_now
    result = {"targets": [{"target": "Aita", "def": {"value": 1000}, "eva": {}}],
              "def_fits": [{"target": "Aita", "status": "estimate", "folded": [],
                            "effects": [{"tag": "Box Step lv6", "pct": -5.5}, {"tag": "Angon", "pct": -18.0}]}]}
    profile = build_profiles(result)["Aita"]
    assert profile["def_effects"] == {"Angon": -18.0}   # the measured -5.5% for Box Step lv6 is set aside
    assert defense_now(profile, ["Box Step lv6"])[0] == 850.0     # 5% at level 1, 2% more each level: 15%
    assert defense_now(profile, ["Box Step lv10"])[0] == 770.0


def test_a_checked_level_keeps_temenos_monsters_apart_by_level():
    from sortielog.variants import with_levels
    hit = lambda t, mob, zone="Temenos": {"kind": "melee", "t": t, "target": "Temenos Euvhi", "target_id": mob, "zone": zone, "session": "s"}
    check = lambda t, mob, level, zone="Temenos": {"kind": "mob_level", "t": t, "target": "Temenos Euvhi", "target_id": mob,
                                                   "zone": zone, "session": "s", "detail": str(level)}
    rows = [check(0, 1, 150), hit(5, 1), check(8, 1, 135), hit(10, 1),   # 150 before engaging, then 135
            hit(20, 2), check(25, 2, 145),                                # hit before its check: still 145
            hit(30, 3),                                                   # never checked
            check(40, 4, 120, zone="Qufim Island"), hit(41, 4, zone="Qufim Island")]   # levels aren't picked there
    flags = [r.get("flags") for r in with_levels(rows) if r["kind"] == "melee"]
    assert flags == ["lv135", "lv135", "lv145", None, None]


def test_a_run_lists_a_checked_monster_under_its_level(tmp_path):
    now, zone = time.time(), "Temenos"
    rows = [dict(swing(i, t=now + i), zone=zone, target="Temenos Euvhi", target_id=77) for i in range(4)]
    rows.append(dict(swing(9, t=now + 9), zone=zone, kind="mob_level", target="Temenos Euvhi", target_id=77, detail="135", damage=None))
    with TestClient(app_module.create_app(db_path=str(tmp_path / "l.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        overview = client.get("/api/report/overview", params={"uploader": "kalali", "session": "s~1"}).json()
        assert [m["target"] for m in overview["monsters"]] == ["Temenos Euvhi [lv135]"]


def test_an_admin_can_say_what_level_a_temenos_run_was(tmp_path):
    from sortielog.admin import main
    now, path = time.time(), str(tmp_path / "a.db")
    rows = [dict(swing(i, t=now + i), zone="Temenos", target="Temenos Euvhi", target_id=77) for i in range(4)]
    rows += [dict(swing(20 + i, t=now + 4000 + i), zone="Temenos", target="Temenos Euvhi", target_id=77) for i in range(3)]   # respawned, same id
    rows.append(dict(swing(9, t=now + 9), zone="Temenos", kind="party_melee", is_me=0, actor="Valsur", target="Temenos Aern",
                     target_id=78, damage=900, crit=0, detail="swings=3;hits=3;best=400;seconds=5"))
    with TestClient(app_module.create_app(db_path=path, udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        (run,) = client.get("/api/runs").json()
        assert main(["--db", path, "set-level", "--run", f"https://example/#/run/{run['slug']}", "--level", "140"]) == 0
        assert main(["--db", path, "set-level", "--run", run["slug"], "--level", "135"]) == 0   # said again: replaces it
        overview = client.get("/api/report/overview", params={"run": run["slug"]}).json()
        assert sorted(m["target"] for m in overview["monsters"]) == ["Temenos Aern [lv135]", "Temenos Euvhi [lv135]"]
        # The run goes on after it was said: a monster logged later takes it too.
        client.post("/ingest", json=[dict(swing(40 + i, t=now + 4100 + i), zone="Temenos", target="Temenos Ghrah", target_id=79)
                                     for i in range(3)], headers={"X-Token": "k1"})
        overview = client.get("/api/report/overview", params={"run": run["slug"]}).json()
        assert "Temenos Ghrah [lv135]" in [m["target"] for m in overview["monsters"]]


def test_sortie_monsters_are_placed_by_sector_and_name():
    from sortielog.families import family_of
    found = {name: family_of(name) for name in ("Demisang White Mage", "Haughty Warrior", "Abject Acuex", "Abject Leech",
                                                "Biune Fire Elemental", "Gyvewrapped Vampyr", "Esurient Flan [lv135]",
                                                "Abject Obdella", "Abject Bat", "Locus Dire Bat")}
    assert found == {"Demisang White Mage": "Fomor", "Haughty Warrior": "Fomor", "Abject Acuex": "Acuex", "Abject Leech": "Leech",
                     "Biune Fire Elemental": "Elemental", "Gyvewrapped Vampyr": "Vampyr", "Esurient Flan [lv135]": "Flan",
                     "Abject Obdella": "Not Listed", "Abject Bat": "Not Listed", "Locus Dire Bat": "Not Listed"}
    assert family_of("Abject Obdella", wiki={"Abject Obdella": {"family": "Leech"}}) == "Leech"   # an NM is the wiki's


def test_a_level_said_for_a_run_lasts_until_the_session_leaves_the_zone():
    from sortielog.variants import with_levels
    hit = lambda t, zone="Temenos": {"kind": "melee", "t": t, "target": "Temenos Euvhi", "target_id": 5, "zone": zone, "session": "s"}
    rows = [{"kind": "mob_level", "t": 0, "zone": "Temenos", "session": "s", "detail": "135"},
            hit(10), hit(5000), hit(6000, zone="Port Jeuno"), hit(7000),            # back in after leaving: a new run
            {"kind": "mob_level", "t": 6500, "zone": "Temenos", "session": "s", "target_id": 5, "detail": "145"}, hit(6600)]
    flags = [r.get("flags") for r in with_levels(rows) if r["kind"] == "melee"]
    assert flags == ["lv135", "lv135", None, "lv145", "lv145"]   # the new run's own /check counts, not the old one's


def test_a_rolls_numbers_are_one_buff_with_how_often_each_was_up():
    from sortielog.conditions import conditions
    rows = ([swing(i, buffs="Haste;Samurai Roll 2") for i in range(30)] + [swing(30 + i, buffs="Haste;Samurai Roll 8") for i in range(10)]
            + [swing(40 + i, buffs="Haste") for i in range(40)])
    (roll,) = [b for b in conditions(rows)["buffs"] if b["name"] == "Samurai Roll"]
    assert roll["share"] == 0.5 and [(r["number"], r["share"]) for r in roll["rolls"]] == [(2, 0.75), (8, 0.25)]   # of the time it was up
    assert roll["effect"]["average"] == 0.75 * 32 + 0.25 * 20 and roll["effect"]["per_plus_average"] == 4
    assert not any(b["name"].startswith("Samurai Roll ") for b in conditions(rows)["buffs"])


def _answers_app(tmp_path, rows):
    client = TestClient(app_module.create_app(db_path=str(tmp_path / "q.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={}))
    client.__enter__()
    client.post("/ingest", json=rows, headers={"X-Token": "k1"})
    (run,) = client.get("/api/runs").json()
    return client, run["slug"]


def test_a_run_asks_only_what_its_logs_couldnt_settle_and_keeps_answers_unverified(tmp_path):
    rows = [swing(i, buffs="Haste;Samurai Roll 2") for i in range(30)] + [swing(30 + i, buffs="Haste") for i in range(10)]
    client, slug = _answers_app(tmp_path, rows)
    found = client.get("/api/report/answers", params={"run": slug}).json()
    asked = {(q["question"], q["subject"]) for q in found["questions"]}
    assert asked == {("roll_plus", ""), ("roll_job", "Samurai Roll")} and found["can_answer"]   # nothing about songs or Geomancy
    assert client.post("/api/report/answer", json={"run": slug, "question": "roll_plus", "value": 5, "player": "Valsur"}).json()["ok"]
    assert client.post("/api/report/answer", json={"run": slug, "question": "roll_job", "subject": "Samurai Roll", "value": "yes"}).json()["ok"]
    (plus,) = [q for q in client.get("/api/report/answers", params={"run": slug}).json()["questions"] if q["question"] == "roll_plus"]
    assert plus["answer"]["value"] == "5" and plus["answer"]["state"] == "unverified"
    (bat,) = client.get("/api/report/monster", params={"run": slug, "target": "Locus Dire Bat"}).json()["entries"]
    (roll,) = [b for b in bat["conditions"]["buffs"] if b["name"] == "Samurai Roll"]
    assert roll["effect"]["stated"] == {"plus": 5, "job_bonus": True, "state": "unverified", "average": 32 + 4 * 5 + 10}
    client.__exit__(None, None, None)


def test_an_answer_is_checked_against_the_gear_and_results():
    from sortielog.answers import check
    class Store:
        def items(self):
            return {"Regal Necklace": 'Phantom Roll"+7', "Chasseur's Gants": "", "Idris": "Geomancy+10"}
        def gear_pieces(self, uploader):
            return {"a": {"neck": "Regal Necklace", "hands": "Chasseur's Gants"}, "b": {"main": "Idris"}}
    import sortielog.answers as answers
    answers._uploaders_of = lambda store, player: {"valsur"} if player == "Valsur" else set()
    roll = {"question": "roll_plus", "measured": None}
    assert check(Store(), roll, {"value": "7", "player": "Valsur"})[0] == "verified_gear"
    assert check(Store(), roll, {"value": "7", "player": None})[0] == "unverified"
    assert check(Store(), dict(roll, measured=6), {"value": "7", "player": None})[0] == "contradicted"
    song = {"question": "song_plus", "measured": None, "span": (3, 5)}
    assert check(Store(), song, {"value": "4", "player": None})[0] == "verified_results"
    state, note = check(Store(), song, {"value": "8", "player": None})
    assert state == "unverified" and "skill" in note                    # lower than it'd be: maybe skill, not wrong
    assert check(Store(), song, {"value": "1", "player": None})[0] == "contradicted"   # stronger than it can be
    geo = {"question": "geo_piece", "measured": None, "fury": ("Dunna or Nepote Bell", "")}
    assert check(Store(), geo, {"value": "Idris", "player": "Valsur"})[0] == "verified_gear"
    assert check(Store(), geo, {"value": "Idris", "player": None})[0] == "contradicted"
    assert check(Store(), dict(geo, fury=(None, "low")), {"value": "Idris", "player": None})[0] == "unverified"


def test_saying_a_temenos_runs_level_on_its_page_sets_it(tmp_path):
    now = time.time()
    rows = [dict(swing(i, t=now + i), zone="Temenos", target="Temenos Euvhi", target_id=77) for i in range(4)]
    client, slug = _answers_app(tmp_path, rows)
    asked = [q["question"] for q in client.get("/api/report/answers", params={"run": slug}).json()["questions"]]
    assert "run_level" in asked
    client.post("/api/report/answer", json={"run": slug, "question": "run_level", "value": "135"})
    overview = client.get("/api/report/overview", params={"run": slug}).json()
    assert [m["target"] for m in overview["monsters"]] == ["Temenos Euvhi [lv135]"]
    (level,) = [q for q in client.get("/api/report/answers", params={"run": slug}).json()["questions"] if q["question"] == "run_level"]
    assert level["answer"]["state"] == "unverified"   # said, not /checked
    client.__exit__(None, None, None)


def test_a_failed_write_doesnt_leave_the_connection_stuck(tmp_path):
    """A write that fails ("database is locked" in production) is rolled back, so the thread's next
    write works instead of failing with "cannot start a transaction within a transaction"."""
    import pytest
    store = Store(str(tmp_path / "stuck.db"))
    with pytest.raises(RuntimeError):
        with store._writing() as conn:
            conn.execute("UPDATE meta SET value = value + 1 WHERE key = 'revision'")
            raise RuntimeError("the insert failed")
    assert not store._conn.in_transaction
    assert store.revision() == 0   # the failed write's change was taken back
    assert store.job_request("fit", "k")["state"] == "queued"


def test_a_connection_left_in_a_transaction_recovers_on_its_next_write(tmp_path):
    store = Store(str(tmp_path / "left.db"))
    store._conn.execute("UPDATE meta SET value = value WHERE key = 'revision'")   # opens one, never closed
    assert store._conn.in_transaction
    assert store.job_request("fit", "k")["state"] == "queued"
    assert store.job_claim("background")["key"] == "k"


def test_saying_one_runs_level_only_redoes_that_run(tmp_path):
    """A run's level (said by an admin or answered on the run page) edits that run's rows only:
    its report pieces and digest are redone, and the fits, but no other run's saved pieces."""
    from sortielog.admin import main
    from sortielog.analysis import collect_digests
    from sortielog.engine import overview_sig, signature
    now, path = time.time(), str(tmp_path / "two.db")
    rows = [dict(swing(i, t=now + i), session=s, seq=i, zone="Temenos", target="Temenos Euvhi", target_id=77)
            for s in ("a", "b") for i in range(4)]
    with TestClient(app_module.create_app(db_path=path, udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        runs = {r["session"].partition("~")[0]: r for r in client.get("/api/runs").json()}
        store = Store(path)
        collect_digests(store)
        before = {s: overview_sig(store, "kalali", r["session"]) for s, r in runs.items()}
        fits_before = signature(store)
        assert main(["--db", path, "set-level", "--run", runs["a"]["slug"], "--level", "135"]) == 0
        after = {s: overview_sig(store, "kalali", r["session"]) for s, r in runs.items()}
        assert after["b"] == before["b"]                # the other run's pieces stay current
        assert after["a"] != before["a"]                # this run's are redone
        assert signature(store) != fits_before          # and the monster fits run again
        assert collect_digests(store)[1] == 1           # only the edited session is read again


def test_a_total_sent_after_zoning_stays_in_the_run_it_happened_in(tmp_path):
    """Before addon 0.9.3, totals still open when you zoned were sent with the new zone: damage
    taken in Temenos's last seconds came up as Mhaura, splitting the run in two around it."""
    store = Store(str(tmp_path / "zone.db"))
    rows = [dict(swing(i, t=1000.0 + i), zone="Temenos", target="Temenos Euvhi", target_id=77) for i in range(10)]
    rows.append({"kind": "party_taken", "t": 1005.5, "session": "s", "seq": 50, "zone": "Mhaura", "is_me": 1,
                 "actor": "Kalali", "target": "Temenos Euvhi", "target_id": 77, "damage": 900,
                 "detail": "source=melee;swings=3;hits=3;best=400;seconds=20"})
    rows += [dict(swing(60 + i, t=2000.0 + i), kind="state", zone="Mhaura", damage=None) for i in range(2)]
    store.insert(rows, "kalali")
    runs = sorted(store.runs(), key=lambda r: r["start"])
    assert [r["zones"] for r in runs] == [["Temenos"], ["Mhaura"]]
    taken = [r for r in store.run_rows(["party_taken"], "kalali", runs[0]["session"])]
    assert [(r["zone"], r["damage"]) for r in taken] == [("Temenos", 900)]
    assert store.run_rows(["party_taken"], "kalali", runs[1]["session"]) == []
    # The stored zone itself is put right, so everything reading the session sees Temenos too.
    assert {r["zone"] for r in store.session_rows("kalali", "s") if r["kind"] == "party_taken"} == {"Temenos"}
    assert store.session_edits() == {("kalali", "s"): 1}   # only this session is worked out again
    store.close()


def test_totals_stored_in_the_wrong_zone_before_are_put_right_once(tmp_path):
    path = str(tmp_path / "old.db")
    store = Store(path)
    store.insert([dict(swing(i, t=1000.0 + i), zone="Temenos", target="Temenos Euvhi", target_id=77) for i in range(5)], "kalali")
    store.insert([{"kind": "party_taken", "t": 1003.5, "session": "s", "seq": 50, "zone": "Temenos", "is_me": 1, "actor": "Kalali",
                   "target": "Temenos Euvhi", "target_id": 77, "damage": 900, "detail": "source=melee;seconds=5"}], "kalali")
    with store._writing():   # as an older server stored it
        store._conn.execute("UPDATE events SET zone = 'Mhaura' WHERE kind = 'party_taken'")
        store._conn.execute("DELETE FROM meta WHERE key = 'tally_zones'")
    store.close()
    store = Store(path)
    assert [r["zone"] for r in store.session_rows("kalali", "s") if r["kind"] == "party_taken"] == ["Temenos"]
    store.close()


def _temenos(seqs, start):
    return [dict(swing(i, t=start + n), zone="Temenos", target="Temenos Euvhi", target_id=77) for n, i in enumerate(seqs)]


def _taken(seq, t, zone):
    return {"kind": "party_taken", "t": t, "session": "s", "seq": seq, "zone": zone, "is_me": 1, "actor": "Kalali",
            "target": "Temenos Euvhi", "target_id": 77, "damage": 900, "detail": "source=melee;seconds=5"}


def _temenos_runs(store):
    return sorted((r for r in store.runs() if r["zones"] == ["Temenos"]), key=lambda r: r["start"])


def test_zoning_out_and_back_into_the_same_zone_starts_a_new_run(tmp_path):
    """Temenos, a minute in Mhaura with nothing logged, Temenos again: addon 0.9.4 logs each zone
    change, and that's two runs, not one."""
    store = Store(str(tmp_path / "again.db"))
    rows = _temenos(range(10), 1000.0)
    rows += [{"kind": "zone", "t": 1050.0, "session": "s", "seq": 10, "zone": "Mhaura", "is_me": 1, "actor": "Kalali"},
             {"kind": "zone", "t": 1100.0, "session": "s", "seq": 11, "zone": "Temenos", "is_me": 1, "actor": "Kalali"}]
    rows += _temenos(range(12, 22), 1110.0)
    store.insert(rows, "kalali")
    runs = _temenos_runs(store)
    assert [(r["swings"], r["start"]) for r in runs] == [(10, 1000.0), (10, 1100.0)]
    assert engine_module.runs_list(store) == sorted(runs, key=lambda r: -r["last"])   # the stop in Mhaura isn't a run
    # Straight from Temenos into Temenos again: the zone row alone says so.
    rows = [dict(r, session="t") for r in _temenos(range(10), 3000.0) + _temenos(range(11, 21), 3100.0)]
    rows.append({"kind": "zone", "t": 3050.0, "session": "t", "seq": 10, "zone": "Temenos", "is_me": 1, "actor": "Kalali"})
    store.insert(rows, "kalali")
    assert [r["swings"] for r in sorted(store.runs(session="t"), key=lambda r: r["start"])] == [10, 10]
    store.close()


def test_an_older_addon_zoning_out_and_back_still_makes_two_runs(tmp_path):
    """Before 0.9.4 nothing says you zoned, except the totals still open when you did: before
    0.9.3 they were sent with the new zone. They're put back in Temenos, but where they were sent
    from still splits the run."""
    store = Store(str(tmp_path / "older.db"))
    store.insert(_temenos(range(10), 1000.0) + [_taken(10, 1008.5, "Mhaura")], "kalali")
    store.insert([_taken(11, 1009.5, "Mhaura")], "kalali")   # the same zone change, in the next upload
    store.insert(_temenos(range(12, 22), 1100.0), "kalali")
    runs = _temenos_runs(store)
    assert [r["swings"] for r in runs] == [10, 10]
    taken = store.run_rows(["party_taken"], "kalali", runs[0]["session"])
    assert [(r["zone"], r["t"]) for r in taken] == [("Temenos", 1008.5), ("Temenos", 1009.5)]
    assert store.run_rows(["party_taken"], "kalali", runs[1]["session"]) == []
    assert len(store.query(["zone"])) == 1   # one zone change, one row for it
    # A total sent from the zone it happened in (addon 0.9.3) doesn't split anything.
    store.insert([_taken(22, 1105.5, "Temenos")], "kalali")
    assert [r["swings"] for r in _temenos_runs(store)] == [10, 10]
    store.close()


def _heal(seq, t, zone, session="s"):
    return {"kind": "party_heal", "t": t, "session": session, "seq": seq, "zone": zone, "is_me": 1, "actor": "Kalali",
            "damage": 300, "detail": "source=spell;swings=1;hits=1;best=300;seconds=0;name=Cure IV;to=Kalali"}


def _zoned(seq, t, zone, session="s"):
    return {"kind": "zone", "t": t, "session": session, "seq": seq, "zone": zone, "is_me": 1, "actor": "Kalali"}


def test_healing_in_town_after_a_run_stays_in_town_and_isnt_a_run(tmp_path):
    """Addon 0.9.4 logs each zone change. A Cure in Mhaura after Temenos is Mhaura's: it isn't
    moved into Temenos (no zone row put in for it), and a run with only healing isn't listed."""
    store = Store(str(tmp_path / "town.db"))
    store.insert(_temenos(range(10), 1000.0) + [_zoned(10, 1050.0, "Mhaura")], "kalali")
    store.insert([_heal(11, 1070.0, "Mhaura")], "kalali")
    assert [r["zone"] for r in store.session_rows("kalali", "s") if r["kind"] == "party_heal"] == ["Mhaura"]
    assert len(store.query(["zone"])) == 1
    runs = sorted(store.runs(), key=lambda r: r["start"])
    assert [(r["zones"], r["heals"]) for r in runs] == [(["Temenos"], 0), (["Mhaura"], 1)]
    assert [r["zones"] for r in engine_module.runs_list(store)] == [["Temenos"]]
    store.close()


def test_town_healing_an_older_server_moved_is_put_back_once(tmp_path):
    """What the server did before: the Cure in Mhaura went into Temenos and a zone row was put in
    where it was sent, making Mhaura two runs. Opening the store puts it right once, and the
    Temenos run after keeps its link and answers under its new number."""
    path = str(tmp_path / "moved.db")
    store = Store(path)
    store.insert(_temenos(range(10), 1000.0) + [_zoned(10, 1050.0, "Mhaura"), _heal(11, 1070.0, "Mhaura"),
                                                 _zoned(12, 1100.0, "Temenos")] + _temenos(range(13, 23), 1110.0), "kalali")
    with store._writing():   # as the older server left it
        store._conn.execute("UPDATE events SET zone = 'Temenos' WHERE kind = 'party_heal'")
        store._conn.execute("INSERT INTO events (received, uploader, session, t, zone, kind, is_me) "
                            "VALUES (0, 'kalali', 's', 1070.001, 'Mhaura', 'zone', 0)")
        store._conn.execute("DELETE FROM meta WHERE key = 'logged_zones'")
    # s~3 is the zone row alone (not yours, so not one of runs()); the Temenos after it is s~4.
    assert [r["session"] for r in sorted(store.runs(), key=lambda r: r["start"])] == ["s~1", "s~2", "s~4"]
    store.run_slugs("kalali", ["s~1", "s~3", "s~4"], iter(["one", "gone", "four"]).__next__)
    store.answer_put("kalali", "s~4", "run_level", "", None, "135")
    store.close()

    store = Store(path)
    assert [r["zone"] for r in store.session_rows("kalali", "s") if r["kind"] == "party_heal"] == ["Mhaura"]
    runs = sorted(store.runs(), key=lambda r: r["start"])
    assert [(r["session"], r["zones"], r["swings"]) for r in runs] == [
        ("s~1", ["Temenos"], 10), ("s~2", ["Mhaura"], 0), ("s~3", ["Temenos"], 10)]
    assert store.run_for_slug("one") == ("kalali", "s~1")
    assert store.run_for_slug("four") == ("kalali", "s~3")
    assert store.run_for_slug("gone") is None
    assert [a["run"] for a in store.answers("kalali", "s~3")] == ["s~3"]
    assert store.session_edits() == {("kalali", "s"): 1}
    store.close()


def _sortie(seqs, start, zone, session="s"):
    return [dict(swing(i, t=start + n), session=session, zone=zone, target="Ghatjot", target_id=9)
            for n, i in enumerate(seqs)]


def test_sortie_shards_are_one_zone(tmp_path):
    """Outer Ra'Kaznar [U2] and [U3] are the same place: a monster fought in both is one monster,
    not "Ghatjot @ Outer Ra'Kaznar [U2]" and "@ [U3]". The open field keeps its own name."""
    store = Store(str(tmp_path / "shards.db"))
    store.insert(_sortie(range(5), 1000.0, "Outer Ra'Kaznar [U2]") + [_zoned(5, 1100.0, "Outer Ra'Kaznar [U3]")]
                 + _sortie(range(6, 11), 1110.0, "Outer Ra'Kaznar [U3]")
                 + [dict(swing(20, t=3000.0), session="f", zone="Outer Ra'Kaznar")], "kalali")
    assert {r["zone"] for r in store.session_rows("kalali", "s")} == {"Outer Ra'Kaznar [U]"}
    assert {r["zone"] for r in store.session_rows("kalali", "f")} == {"Outer Ra'Kaznar"}
    assert [r["swings"] for r in sorted(store.runs(session="s"), key=lambda r: r["start"])] == [5, 5]
    store.close()


def test_shards_stored_before_are_joined_once_and_still_split_runs(tmp_path):
    """Rows stored with their shard become the one zone when the store opens. An older addon
    logged no zone change, so where it went from [U2] to [U3] a zone row goes in: still two runs."""
    path = str(tmp_path / "joined.db")
    store = Store(path)
    store.insert(_sortie(range(5), 1000.0, "Outer Ra'Kaznar [U2]") + _sortie(range(5, 10), 1100.0, "Outer Ra'Kaznar [U3]"), "kalali")
    with store._writing():   # as an older server stored them
        store._conn.execute("UPDATE events SET zone = 'Outer Ra''Kaznar [U3]' WHERE t >= 1100")
        store._conn.execute("UPDATE events SET zone = 'Outer Ra''Kaznar [U2]' WHERE t < 1100")
        store._conn.execute("DELETE FROM meta WHERE key = 'whole_zones'")
    store.close()
    store = Store(path)
    assert {r["zone"] for r in store.session_rows("kalali", "s")} == {"Outer Ra'Kaznar [U]"}
    assert [r["swings"] for r in sorted(store.runs(session="s"), key=lambda r: r["start"])] == [5, 5]
    assert len(store.query(["zone"])) == 1
    store.close()


def test_an_admin_can_split_a_run_that_is_really_two(tmp_path):
    """A run stored with nothing to say you zoned out and back (addon 0.9.3, or before this was
    fixed) is split at its pause. Later runs keep their links and answers."""
    from sortielog import admin
    path = str(tmp_path / "split.db")
    store = Store(path)
    rows = _temenos(range(10), 1000.0) + _temenos(range(10, 20), 1200.0)
    rows += [dict(swing(i, t=2000.0 + i), zone="Mhaura", kind="state", damage=None) for i in range(20, 22)]
    store.insert(rows, "kalali")
    merged, mhaura = sorted(store.runs(), key=lambda r: r["start"])
    slugs = store.run_slugs("kalali", [merged["session"], mhaura["session"]], iter(["first", "later"]).__next__)
    store.answer_put("kalali", mhaura["session"], "food", "", "Kalali", "yes")
    store.close()

    store = Store(path)
    assert admin.find_run(store, "first") == admin.find_run(store, "https://x/#/run/first") == ("kalali", "s~1")
    gaps, span = admin.run_gaps(store, "kalali", "s~1")
    assert ([(start, round(seconds)) for start, seconds in gaps], span) == ([(1009.0, 191)], (1000.0, 1209.0))
    store.close()
    assert admin.main(["--db", path, "split-run", "--run", "first", "--at", "1970-01-01 00:00:00"]) == 1   # not in the run
    store = Store(path)
    assert store.split_run("kalali", "s~1", 1010.0) == "s~2"
    runs = sorted(store.runs(), key=lambda r: r["start"])
    assert [(r["session"], r["zones"], r["swings"]) for r in runs] == [("s~1", ["Temenos"], 10), ("s~2", ["Temenos"], 10),
                                                                      ("s~3", ["Mhaura"], 0)]
    assert store.run_for_slug("first") == ("kalali", "s~1") and store.run_for_slug("later") == ("kalali", "s~3")
    assert [a["run"] for a in store.answers("kalali")] == ["s~3"]
    assert store.session_edits() == {("kalali", "s"): 1}
    store.close()


def test_every_players_paused_runs_are_listed_and_split_without_a_link(tmp_path, capsys):
    """You only see your own runs' links, so other players' runs are listed and split by player
    and id. --dry-run shows the runs a split would make and changes nothing."""
    from sortielog import admin
    path = str(tmp_path / "others.db")
    store = Store(path)
    store.insert(_temenos(range(10), 1000.0) + _temenos(range(10, 20), 1200.0), "kalali")
    store.insert([dict(r, actor="Ayla") for r in _temenos(range(10), 5000.0) + _temenos(range(10, 20), 5300.0)], "ayla")
    store.insert([dict(r, session="t") for r in _temenos(range(20), 9000.0)], "ayla")   # no pause: not listed
    assert [(run["uploader"], run["session"], [round(g) for _, g in gaps]) for run, gaps in admin.paused_runs(store)] == \
        [("ayla", "s~1", [291]), ("kalali", "s~1", [191])]
    assert admin.paused_runs(store, least=200) == [admin.paused_runs(store)[0]]
    assert admin.find_run(store, "ayla s~1") == ("ayla", "s~1")
    for missing in ("ayla s~2", "nobody s~1", "noslug"):
        try:
            admin.find_run(store, missing)
            raise AssertionError(missing)
        except SystemExit:
            pass
    store.close()

    assert admin.main(["--db", path, "split-run"]) == 0
    listed = capsys.readouterr().out
    assert '--run "ayla s~1"' in listed and '--run "kalali s~1"' in listed and "ayla t~1" not in listed
    when = datetime.fromtimestamp(5009.0).strftime("%Y-%m-%d %H:%M:%S")
    assert admin.main(["--db", path, "split-run", "--run", "ayla s~1", "--at", when, "--dry"]) == 0
    preview = capsys.readouterr().out
    assert "s~2" in preview and "(new)" in preview and "nothing changed" in preview
    store = Store(path)
    assert len(store.runs("ayla", "s")) == 1 and store.query(["zone"]) == [] and store.session_edits() == {}
    store.close()

    assert admin.main(["--db", path, "split-run", "--run", "ayla s~1", "--at", when]) == 0
    store = Store(path)
    assert [r["swings"] for r in sorted(store.runs("ayla", "s"), key=lambda r: r["start"])] == [10, 10]
    store.close()


def test_a_runs_rows_found_in_one_pass_are_the_ones_the_sql_numbers(tmp_path):
    """store._part_ids does in Python what _PARTS does in SQL: same rows, same zone, on messy sessions."""
    import random
    store = Store(str(tmp_path / "parts.db"))
    kinds = ["melee", "ws", "points", "zone", "party_melee", "party_heal"]
    for seed in range(40):
        rng, rows, zone = random.Random(seed), [], "A"
        for i in range(60):
            if rng.random() < 0.12:
                zone = rng.choice(["A", "B", "C", None])
            rows.append({"kind": rng.choices(kinds, [6, 2, 1, 1, 2, 1])[0], "session": f"s{seed}", "seq": i, "is_me": 1, "actor": "K",
                         "t": None if rng.random() < 0.03 else float(rng.randrange(40)), "zone": zone})
        store.insert(rows, "kalali")
        sql = store._PARTS.format(where="WHERE uploader = ? AND session = ?", columns="*") + "SELECT * FROM parts ORDER BY id"
        wanted = {}
        for row in store._conn.execute(sql, ["kalali", f"s{seed}"]).fetchall():
            row = dict(row)
            del row["changed"]
            part, part_zone = row.pop("part"), row.pop("part_zone")
            if part_zone and row["kind"] in TALLY_KINDS:
                row["zone"] = part_zone
            wanted.setdefault(part, []).append(row)
        for part in range(1, max(wanted) + 2):
            for some in (kinds, ["points"], ["party_melee", "ws"], ["mob_level"]):
                expected = [r for r in wanted.get(part, []) if r["kind"] in some]
                assert store.run_rows(some, "kalali", f"s{seed}~{part}") == expected
                assert store.run_ids(some, "kalali", f"s{seed}~{part}") == [r["id"] for r in expected]
    plan = " ".join(r[3] for r in store._conn.execute(
        "EXPLAIN QUERY PLAN SELECT id, zone, kind FROM events WHERE uploader = ? AND session = ? ORDER BY t, id", ["kalali", "s1"]))
    assert "COVERING INDEX events_run" in plan and "TEMP B-TREE" not in plan      # reads no rows and sorts nothing
    store.close()
