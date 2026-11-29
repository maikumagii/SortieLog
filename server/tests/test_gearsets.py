import time

from fastapi.testclient import TestClient

from sortielog.gearsets import gear_pdl, gear_sets, listed, parse_gear_text, split_gearset, split_item
from sortielog.report import build_report
from tests.test_report import swing, weapon_skill

NYAME = "DEF:136 Haste+6% / Physical damage limit+9% / Pet: Accuracy+30 / Physical damage limit+5%"
ITEMS = {"Mandau": "DMG:130 Delay:176 / Physical damage limit +10%", "Nyame Mail": NYAME,
         "Mpu Gandring": "DMG:38 / Sortie: Ruthless Stroke / Aftermath: Physical damage limit+", "Gleti's Cuirass": "DEF:120 STR+30"}
TP = {"main": "Mandau", "sub": "Mpu Gandring", "body": "Gleti's Cuirass"}
WS = {"main": "Mandau", "sub": "Mpu Gandring", "body": "Nyame Mail"}


def test_damage_limit_is_read_from_item_text():
    assert parse_gear_text("DEF:100\nPhysical damage limit +10%") == {"pdl": 10}
    assert parse_gear_text(NYAME) == {"pdl": 9}                                   # the pet's share isn't the wearer's
    assert parse_gear_text(ITEMS["Mpu Gandring"]) == {"pdl": 0, "aftermath_pdl": True}   # only under an aftermath, amount not listed
    assert parse_gear_text('"Magic Def. Bonus"+4 Haste+3% Physical damage limit +4%') == {"pdl": 4}
    assert parse_gear_text("DMG:286 / Domain Invasion: DMG:+132 / Physical damage limit +30%") == {"pdl": 0}
    assert parse_gear_text("") == {"pdl": 0} and parse_gear_text(None) == {"pdl": 0}
    assert split_item("Nyame Mail|" + NYAME) == ("Nyame Mail", NYAME)
    assert split_gearset("1a2b3c4d5e6f|main=Mandau;body=Nyame Mail;bogus=x") == ("1a2b3c4d5e6f", {"main": "Mandau", "body": "Nyame Mail"})
    pieces, total, aftermath = listed(WS, ITEMS)
    assert [(p["slot"], p["pdl"]) for p in pieces] == [("Main", 10), ("Sub", 0), ("Body", 9)] and total == 19 and aftermath
    assert listed({"main": "Mandau", "head": "Unknown Hat"}, ITEMS)[1] is None    # a piece with no text yet: no total, rather than a low one
    assert gear_pdl({"tp": TP, "ws": WS, "half": {"head": "Unknown Hat"}}, ITEMS) == {"tp": 10, "ws": 19}


def test_sets_are_told_apart_and_compared_under_the_same_buffs():
    use = lambda gear, kind, n, attack, buffs="Haste;Minuet", ws=None, job="DNC/SAM": {
        "job": job, "gear": gear, "kind": kind, "ws": ws, "buffs": buffs, "n": n, "attack": attack, "last": 100.0}
    usage = [use("tp", "melee", 900, 1700), use("tp", "melee", 300, 1500, "Haste"),            # the TP set, in two buff states
             use("ws", "ws", 60, 2300, ws="Rudra's Storm"), use("ws", "ws", 20, 2000, "Haste", ws="Evisceration"),
             use("ws", "melee", 12, 2300),                                                        # a few swings landed before the swap back
             use("other", "ws", 10, 2600, "Berserk", ws="Rudra's Storm"),                         # never seen under buffs the TP set had
             use("stray", "melee", 2, 1900)]                                                      # a swap caught mid-way
    (job,) = gear_sets(usage, {"tp": TP, "ws": WS}, ITEMS, {("DNC/SAM", "tp"): 11.5})
    tp, ws, other = job["sets"]
    assert job["job"] == "DNC/SAM" and [s["gear"] for s in job["sets"]] == ["tp", "ws", "other"]
    assert tp["main"] and tp["role"] == "tp" and tp["swings"] == 1200 and tp["attack"] == 1700 and tp["versus"] is None
    assert tp["listed_pdl"] == 10 and tp["measured_pdl"] == 11.5 and ws["measured_pdl"] is None
    assert ws["role"] == "ws" and ws["weapon_skills"] == [{"name": "Rudra's Storm", "uses": 60}, {"name": "Evisceration", "uses": 20}]
    # +600 with both buffs (60 uses), +500 with Haste alone (20 uses): weighted by how often each was seen.
    assert ws["versus"]["states"] == 2 and 570 <= ws["versus"]["attack"] <= 590 and 34 <= ws["versus"]["percent"] <= 35.5
    assert ws["listed_pdl"] == 19 and ws["aftermath_pdl"] and ws["changed"] == [{"slot": "Body", "name": "Nyame Mail", "instead_of": "Gleti's Cuirass"}]
    assert other["versus"] is None and other["listed_pdl"] is None and other["pieces"] == [] and other["changed"] is None


def test_a_run_says_how_much_of_the_sets_damage_limit_counted():
    profiles = {"Locus Dire Bat": {"target": "Locus Dire Bat", "def": 500.0, "def_low": 495.0, "def_high": 505.0, "eva": None, "eva_max": 1000.0,
                                   "level_diff": 0, "confident": True, "def_effects": {}, "eva_effects": {}, "base_includes": []}}
    # 1h cap ratio 3.625: 2,100 Attack on 500 DEF is 4.2, which uses (4.2 - 0.375) / 3.25 - 1 = 17.7% damage limit.
    rows = [weapon_skill(i, 2100, gear="ws", mob_status="") for i in range(12)]
    def cap_card(listed_on_gear):
        (target,) = build_report(rows, profiles, gear_pdl={"ws": listed_on_gear})["targets"]
        return next(s for s in target["suggestions"] if s["area"] == "ws")
    spare = cap_card(30)
    assert "lists 30% on its gear alone, so about 12% of it went unused" in spare["text"] and "more Attack would make all of it count" in spare["fix"]
    # (3.25 x 1.30 + 0.375) x 500 = 2,300: 200 more Attack.
    assert "About 200 more Attack" in spare["fix"]
    used = cap_card(10)
    assert "lists 10% on its gear, and all of it counted, with room for about 8% more" in used["text"]
    (plain,) = build_report(rows, profiles)["targets"]                       # rows from before the addon logged gear: as before
    assert "on its gear" not in next(s for s in plain["suggestions"] if s["area"] == "ws")["text"]
    below = [weapon_skill(i, 1200, gear="ws", mob_status="") for i in range(12)]
    (target,) = build_report(below, profiles, gear_pdl={"ws": 19})["targets"]
    assert "lists 19% PDL on its gear, and none of it counted" in next(s for s in target["suggestions"] if s["area"] == "ws")["text"]


def test_gear_rows_reach_the_gear_sets_page(tmp_path):
    import sortielog.app as app_module
    now = time.time()
    rows = [swing(i, t=now + i, gear="tp00tp00tp00", buffs="Haste") for i in range(30)]
    rows += [weapon_skill(100 + i, 2300, t=now + 100 + i, gear="ws00ws00ws00", buffs="Haste") for i in range(6)]
    extra = lambda seq, kind, detail: {"kind": kind, "is_me": 1, "actor": "Kalali", "session": "s", "seq": seq, "t": now + seq, "detail": detail}
    rows += [extra(200, "gearset", "tp00tp00tp00|main=Mandau;body=Gleti's Cuirass"), extra(201, "gearset", "ws00ws00ws00|main=Mandau;body=Nyame Mail")]
    rows += [extra(210 + i, "item", f"{name}|{text}") for i, (name, text) in enumerate(ITEMS.items())]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "gear.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        assert client.post("/ingest", json=rows, headers={"X-Token": "k1"}).json()["accepted"] == len(rows)
        (job,) = client.get("/api/gearsets", params={"uploader": "kalali", "player": "Kalali"}).json()["jobs"]
        tp, ws = job["sets"]
        assert tp["main"] and tp["listed_pdl"] == 10 and [p["name"] for p in tp["pieces"]] == ["Mandau", "Gleti's Cuirass"]
        assert ws["role"] == "ws" and ws["listed_pdl"] == 19 and ws["versus"] == {"attack": 633, "percent": ws["versus"]["percent"], "states": 1}
        assert ws["changed"] == [{"slot": "Body", "name": "Nyame Mail", "instead_of": "Gleti's Cuirass"}]
        assert client.get("/api/gearsets", params={"uploader": "kalali", "player": "Nobody"}).json() == {"jobs": []}
