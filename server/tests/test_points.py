import time

from fastapi.testclient import TestClient

from sortielog.points import summarize
from sortielog.rules import RULES, decode, encode
from sortielog.schema import normalize


def gain(t, amount, kind="ep", msg=809, **extra):
    row = {"kind": "points", "is_me": 1, "actor": "Kalali", "actor_id": 1, "session": "s", "seq": int(t), "t": float(t),
           "damage": amount, "msg": msg, "detail": kind, "zone": "Ruhotz Silvermines"}
    row.update(extra)
    return row


def test_the_current_rate_counts_the_time_since_the_last_kill_not_the_fight():
    # A fight of 20 s, 30 s after the kill before it: 600 EP in 30 s is 72k/hr, not 108k/hr.
    p = summarize([gain(1000, 600), gain(1030, 600)])
    assert p["kind"] == "ep" and p["total"] == 1200 and p["kills"] == 2
    assert p["current"]["seconds"] == 30 and p["current"]["per_hour"] == 72000


def test_the_stable_rate_is_the_whole_run_until_it_is_an_hour_long():
    # 30 minutes of a kill every 36 s, 50k in all: 100k/hr (the first kill's fight counts too).
    p = summarize([gain(1000 + 36 * i, 1000) for i in range(50)])
    assert p["stable"]["seconds"] == 1800 and p["stable"]["per_hour"] == 100000
    assert p["kill_seconds"] == 36


def test_past_an_hour_only_the_last_hour_counts():
    # An hour and a half: 500 a kill for the first half hour, then 1000 a kill, every 30 s.
    rows = [gain(1000 + 30 * i, 500 if i < 60 else 1000) for i in range(180)]
    p = summarize(rows)
    assert p["stable"]["seconds"] == 3600 and p["stable"]["points"] == 120 * 1000
    assert p["stable"]["per_hour"] == 120000 and p["total"] == 60 * 500 + 120 * 1000


def test_only_the_best_kind_counts_and_only_your_own():
    rows = [gain(1000, 300, "xp", 8), gain(1000, 40, "cp", 718), gain(1030, 300, "xp", 8), gain(1030, 40, "cp", 718),
            gain(1030, 999, "cp", 718, is_me=0)]
    p = summarize(rows)
    assert p["kind"] == "cp" and p["total"] == 80 and p["name"] == "Capacity Points"
    assert summarize([gain(1000, 300, "xp", 8)])["kind"] == "xp"
    assert summarize([gain(1000, 300, "xp", 8), gain(1010, 50, "ep")])["kind"] == "ep"
    assert summarize([]) is None and summarize([gain(1000, 300, "xp", 8, is_me=0)]) is None


def test_monsters_that_die_together_are_one_kill():
    # Three monsters to one AoE, 60 s after the pull before: 1800 EP in 60 s, not 600 in a moment.
    p = summarize([gain(1000, 600), gain(1060, 600), gain(1060.4, 600), gain(1061, 600)])
    assert p["kills"] == 2 and p["current"]["points"] == 1800 and round(p["current"]["seconds"]) == 61


def test_the_ruleset_names_the_point_messages_and_lays_out_the_row():
    assert RULES["maps"]["points"]["809"] == "ep" and RULES["maps"]["points"]["718"] == "cp" and RULES["maps"]["points"]["8"] == "xp"
    sent = gain(1000.25, 612)
    body = encode([sent])
    assert "\nR21\t" in body and "\nG\t" not in body    # fits its layout: no row spelled out in full
    (got,) = [normalize(r) for r in decode(body)]
    assert (got["kind"], got["damage"], got["msg"], got["detail"], got["is_me"]) == ("points", 612, 809, "ep", 1)


def test_a_runs_overview_carries_its_points(tmp_path):
    import sortielog.app as app_module
    now = time.time()
    swings = [{"kind": "melee", "is_me": 1, "actor": "Kalali", "actor_id": 1, "target": "Locus Dire Bat", "target_id": 7,
               "session": "s", "seq": 100 + i, "t": now - 100 + i, "damage": 240, "hand": 0, "attack": 1667,
               "zone": "Ruhotz Silvermines", "job": "DNC/SAM"} for i in range(5)]
    gains = [gain(now - 60, 600, seq=1), gain(now - 30, 600, seq=2), gain(now - 25, 50, "cp", 718, seq=3)]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "pts.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=swings + gains, headers={"X-Token": "k1"})
        (run,) = client.get("/api/runs", params={"uploader": "kalali"}).json()
        overview = client.get("/api/report/overview", params={"run": run["slug"]}).json()
        points = overview["points"]
        assert points["kind"] == "ep" and points["total"] == 1200 and points["current"]["per_hour"] == 72000
