import math

from fastapi.testclient import TestClient

from sortielog.rules import RULES, RULES_TEXT, decode, encode, parse_rules, version_tuple
from sortielog.schema import COLUMNS, normalize


def rows_for_a_fight():
    base = {"v": 6, "session": "20261129-010203", "zone": "Outer Ra'Kaznar [U2]", "flags": None}
    me = dict(base, actor="Kalali", actor_id=1, is_me=1, job="DNC/SAM", buffs="Haste;Food", attack=2100, accuracy=1480, acc_sub=1380,
              weapon="Dagger", main_weapon="Mandau", main_dmg=130, sub_weapon="Centovente", sub_dmg=38, target="Aminon", target_id=500)
    rows = [dict(me, kind="melee", t=1000.125, seq=1, damage=412, crit=0, hand=0, msg=1, tp=640, target_hpp=91, mob_status="Dia II;Box Step lv3"),
            dict(me, kind="melee_miss", t=1000.125, seq=2, damage=0, crit=0, hand=1, msg=15, tp=640, target_hpp=91, mob_status="Dia II;Box Step lv3"),
            dict(me, kind="ws", t=1003.5, seq=3, ws="Rudra's Storm", damage=48211, msg=185, tp=1840, wall_same=1, wall_distinct=2, target_hpp=88, mob_status="Dia II"),
            dict(base, kind="ws", t=1004.0, seq=4, actor="Rdm", actor_id=2, is_me=0, target="Aminon", target_id=500, ws="Savage Blade", damage=30111, msg=185,
                 tp=2100, wall_same=0, wall_distinct=1, target_hpp=87, mob_status="Dia II"),
            dict(me, kind="melee", t=1005.0, seq=5, damage=388, crit=1, hand=0, msg=67, tp=700, target_hpp=86, mob_status="Dia II", buffs="Haste"),   # Food wore off
            dict(base, kind="party_melee", t=1030.0, seq=6, actor="Rdm", actor_id=2, is_me=0, target="Aminon", target_id=500, target_hpp=80, damage=9000, crit=3,
                 detail="source=melee;swings=40;hits=36;best=410;seconds=30;rounds=22"),
            dict(base, kind="party_damage", t=1030.0, seq=7, actor="Kalali", actor_id=1, is_me=1, target="Aminon", target_id=500, target_hpp=80, damage=77, crit=0,
                 detail="source=added;swings=1;hits=1;best=77;seconds=0;name=Enthunder"),   # mine, but with none of my context
            dict(base, kind="note", t=1031.0, seq=8, actor="", actor_id=1, is_me=1, detail="tab\there, newline\nthere, back\\slash"),            # fits no layout
            dict(base, kind="status_on", t=1032.0, seq=9, actor="Rdm", actor_id=2, is_me=0, target="Aminon", target_id=500, target_hpp=79,
                 detail="Distract III+Saboteur <- Distract III", mob_status="Dia II;Distract III+Saboteur", flags="hard")]
    return rows


def same(sent, got):
    for col in COLUMNS:
        a, b = sent.get(col), got.get(col)
        if col == "t":
            assert math.isclose(a, b, abs_tol=0.0011), (col, a, b)
        else:
            assert (a if a != "" else None) == b, (sent["kind"], col, a, b)


def test_an_upload_decodes_to_exactly_the_rows_that_went_in():
    rows = rows_for_a_fight()
    body = encode(rows)
    decoded = [normalize(row) for row in decode(body)]
    assert len(decoded) == len(rows)
    for sent, got in zip(rows, decoded):
        same(normalize(sent), got)
    kinds = [line.split("\t")[0] for line in body.splitlines()]
    assert kinds.count("G") == 1 and kinds.count("C1") == 3      # only the note needs spelling out; my context is sent 3 times
    # A real batch is mostly swings: a few hundred of them come to a fraction of the CSV.
    swings = [dict(rows[0], t=2000 + i * 0.7, seq=100 + i, damage=380 + i % 60, target_hpp=90 - i // 10) for i in range(300)]
    wide = sum(len(",".join("" if r.get(c) is None else str(r[c]) for c in COLUMNS)) + 1 for r in swings)
    assert len(encode(swings)) < 0.35 * wide
    assert [normalize(r)["damage"] for r in decode(encode(swings))] == [r["damage"] for r in swings]


def test_the_ruleset_says_what_the_addon_needs():
    assert RULES["version"] >= 1 and RULES["nums"]["tally_seconds"] == 30
    assert 288 in RULES["sets"]["skillchain"] and RULES["maps"]["skillchain_name"]["288"] == "Light"
    assert "Sanguine Blade" in RULES["names"]["magic_ws"] and RULES["maps"]["dot_seconds"]["Dia II"] == "120"
    assert RULES["layouts"]["melee"][1][:4] == ["t", "seq", "actor_id", "target_id"] and "zone" in RULES["context"]
    assert version_tuple(RULES["addon_latest"]) >= version_tuple(RULES["addon_minimum"]) > (0, 6, 5)
    assert parse_rules(RULES_TEXT) == RULES


def test_the_server_takes_compact_uploads_and_serves_the_ruleset(tmp_path):
    import sortielog.app as app_module
    with TestClient(app_module.create_app(db_path=str(tmp_path / "v2.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        assert client.get("/api/rules.txt").text == RULES_TEXT
        body = encode(rows_for_a_fight())
        assert client.post("/ingest/v2", content=body, headers={"X-Token": "nope"}).status_code == 401
        assert client.post("/ingest/v2", content=body, headers={"X-Token": "k1"}).json() == {"received": 9, "accepted": 9}
        assert client.post("/ingest/v2", content=body, headers={"X-Token": "k1"}).json()["accepted"] == 0     # a retry stores nothing twice
        assert client.post("/ingest/v2", content="hello", headers={"X-Token": "k1"}).status_code == 400
        stored = client.get("/api/events", params={"session": "20261129-010203", "kind": "ws"}).json()
        mine = next(r for r in stored if r["is_me"])
        assert (mine["ws"], mine["damage"], mine["tp"], mine["attack"], mine["main_weapon"], mine["zone"]) == (
            "Rudra's Storm", 48211, 1840, 2100, "Mandau", "Outer Ra'Kaznar [U]")   # its shard taken off


def test_the_server_passes_on_the_newest_addon_for_slog_update(tmp_path, monkeypatch):
    import sortielog.app as app_module
    replies = [b"_addon.name = 'SortieLog'\n_addon.version = '0.9.6'\n", OSError("no network"), b"<html>rate limited</html>"]
    calls = []

    def fetch():
        calls.append(1)
        reply = replies[min(len(calls), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply

    clock = [1000.0]
    monkeypatch.setattr(app_module.time, "time", lambda: clock[0])
    with TestClient(app_module.create_app(db_path=str(tmp_path / "a.db"), udp_port=0, keys={}, tp_bonus={},
                                          addon_fetch=fetch)) as client:
        first = client.get("/api/addon.lua")
        assert first.status_code == 200 and first.headers["x-addon-version"] == "0.9.6"
        assert client.get("/api/addon.lua").content == first.content and len(calls) == 1   # kept a while
        clock[0] += app_module.ADDON_SECONDS + 1
        assert client.get("/api/addon.lua").content == first.content and len(calls) == 2   # GitHub down: last good copy
        clock[0] += app_module.ADDON_SECONDS + 1
        assert client.get("/api/addon.lua").content == first.content and len(calls) == 3   # not the addon: last good copy


def test_no_addon_to_pass_on_says_so(tmp_path):
    import sortielog.app as app_module

    def fetch():
        raise OSError("no network")

    with TestClient(app_module.create_app(db_path=str(tmp_path / "b.db"), udp_port=0, keys={}, tp_bonus={},
                                          addon_fetch=fetch)) as client:
        assert client.get("/api/addon.lua").status_code == 502
