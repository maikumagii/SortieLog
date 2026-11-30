import time

from fastapi.testclient import TestClient

import sortielog.engine as engine_module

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


def test_torpor_on_a_monster_with_no_profile_still_reports():
    report = build_report([swing(i, mob_status="Geo-Torpor+Bolster") for i in range(10)], {})
    (torpor,) = report["targets"][0]["conditions"]["debuffs"]
    assert torpor["group"] == "torpor" and torpor["eva_possible"] == [-200.0, -100.0]
    assert "eva_range" not in torpor and "def_range" not in torpor


def test_light_shot_upgrades_the_strongest_dia_whatever_the_order():
    from sortielog.conditions import _merge_light_shot
    tags = ["Dia II", "Light Shot", "Dia III", "Light Shot+X"]
    expected = {"Dia II": ("Dia II",), "Light Shot+X": ("Light Shot+X",), "Dia III+": ("Dia III", "Light Shot")}
    for order in (tags, tags[::-1], tags[1:] + tags[:1]):
        assert _merge_light_shot(order) == expected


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


def test_report_lists_buffs_and_debuffs_with_how_long_they_were_up():
    rows = [swing(i, buffs="Attack Boost;Haste;Protect" if i < 30 else "Haste;Protect",
                  mob_status="Dia II" if i < 20 else "") for i in range(40)]
    (target,) = build_report(rows, {"Locus Dire Bat": PROFILE})["targets"]
    buffs = {b["name"]: b for b in target["conditions"]["buffs"]}
    assert buffs["Attack Boost"]["kind"] == "attack" and buffs["Attack Boost"]["share"] == 0.75
    assert buffs["Haste"]["kind"] == "speed" and buffs["Protect"]["kind"] == "other"
    (dia,) = target["conditions"]["debuffs"]
    assert dia["name"] == "Dia II" and dia["share"] == 0.5 and dia["def"] == -15.8 and dia["kind"] == "def"


def test_group_damage_counts_everyones_weapon_skills_once():
    other = lambda i, damage: weapon_skill(i, None, is_me=0, actor="Valsur", damage=damage, accuracy=None)
    rows = ([weapon_skill(i, 2275) for i in range(4)] + [other(10 + i, 50000) for i in range(2)]
            + [dict(other(20, None), kind="ws_miss")])
    group = build_report(rows, {"Locus Dire Bat": PROFILE})["group"]
    first, second = group["players"]
    assert first["player"] == "Kalali" and first["me"] and first["damage"] == 104000 and first["weapon_skills"] == 4
    assert second["damage"] == 100000 and second["missed"] == 1 and second["best"] == 50000
    assert group["total"] == 204000 and round(first["share"] + second["share"], 6) == 1
    assert group["targets"]["Locus Dire Bat"]["total"] == 204000


def test_loadouts_are_the_buff_states_a_player_was_logged_in():
    from sortielog.conditions import loadouts
    rows = ([swing(i, buffs="Attack Boost;Haste") for i in range(40)]
            + [weapon_skill(100 + i, 2275, buffs="Attack Boost;Haste;Finishing Move 3") for i in range(6)]
            + [weapon_skill(200 + i, 1430, buffs="Haste") for i in range(6)])
    found = {tuple(b["name"] for b in l["buffs"]): l for l in loadouts(rows)}
    boosted = found[("Attack Boost",)]
    assert boosted["ws_attack"] == 2275 and boosted["melee_attack"] == 1667 and boosted["accuracy"] == 1300
    assert boosted["acc_sub"] == 1200 and boosted["weapon_class"] == "1h"
    assert found[()]["ws_attack"] == 1430 and found[()]["accuracy"] is None


def test_group_damage_adds_party_melee_totals_once_the_addon_sends_them():
    total = dict(swing(50), kind="party_melee", is_me=0, actor="Valsur", damage=9000, crit=3,
                 detail="swings=40;hits=36;best=410;seconds=30", accuracy=None, attack=None)
    rows = [swing(i) for i in range(10)] + [weapon_skill(100, 2275)] + [total, dict(total, seq=51, t=1080.0)]
    report = build_report(rows, {"Locus Dire Bat": PROFILE})
    group = report["group"]
    assert group["melee_logged"]
    me = next(p for p in group["players"] if p["me"])
    other = next(p for p in group["players"] if not p["me"])
    assert me["ws_damage"] == 26000 and me["melee_damage"] == 2400 and me["damage"] == 28400
    assert other["melee_damage"] == 18000 and other["swings"] == 80 and other["hits"] == 72 and other["weapon_skills"] == 0
    assert group["total"] == 46400
    (target,) = report["targets"]
    assert target["swings"] == 10                       # the totals never count as your own swings


def _fight(schema, hp=1_000_000, extra_unlogged=0.0):
    """A monster taken from 100% to 20%: my weapon skills, plus the party's melee and magic totals."""
    rows, dealt, t, i = [], 0, 5000.0, 0
    while dealt < 0.8 * hp:
        i += 1
        t += 30
        hpp = round(100 * (1 - dealt / hp))
        base = {"session": "s", "uploader": "u", "target": "Locus Dire Bat", "target_id": 7, "v": schema, "seq": i * 10}
        rows.append(dict(base, kind="ws", is_me=1, actor="Kalali", t=t - 15, target_hpp=hpp, damage=20000))
        rows.append(dict(base, kind="party_melee", is_me=0, actor="Valsur", t=t, target_hpp=None, damage=12000,
                         detail="source=melee;swings=40;hits=38;best=500;seconds=28", seq=i * 10 + 1))
        rows.append(dict(base, kind="party_damage", is_me=0, actor="Erin", t=t, damage=8000,
                         detail="source=magic;swings=2;hits=2;best=5000;seconds=20", seq=i * 10 + 2))
        dealt += 40000 * (1 + extra_unlogged)
    return sorted(rows, key=lambda r: r["t"])


def test_hp_is_logged_damage_over_the_share_of_hp_lost():
    from sortielog.hp import estimate_hp
    found = estimate_hp(_fight(schema=5))["Locus Dire Bat"]
    assert found["hp_basis"] == "estimate" and found["hp_fights"] == 1
    assert abs(found["hp"] - 1_000_000) < 40_000


def test_hp_from_older_addons_is_only_a_lower_bound():
    from sortielog.hp import estimate_hp
    found = estimate_hp(_fight(schema=4, extra_unlogged=0.5))["Locus Dire Bat"]
    assert found["hp_basis"] == "at least" and found["hp"] < 800_000 and found["hp_high"] is None


def test_hp_starts_a_new_fight_when_the_monster_is_back_at_full():
    from sortielog.hp import estimate_hp
    first = _fight(schema=5)
    second = [dict(r, t=r["t"] + 2000, seq=r["seq"] + 5000) for r in _fight(schema=5, hp=1_100_000)]
    found = estimate_hp(first + second)["Locus Dire Bat"]
    assert found["hp_fights"] == 2 and found["hp_low"] < found["hp_high"]


def test_a_zone_change_starts_a_new_run(tmp_path):
    import sortielog.app as app_module
    now = time.time()
    zones = ["Outer Ra'Kaznar [U2]"] * 6 + ["Kamihr Drifts"] * 4 + ["Outer Ra'Kaznar [U2]"] * 5
    rows = [swing(i, t=now + i, zone=zone, target="Aminon" if zone.startswith("Outer") else "Snowpelt Rabbit")
            for i, zone in enumerate(zones)]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "z.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        runs = client.get("/api/runs", params={"uploader": "kalali"}).json()
        assert [(r["session"], r["swings"], r["zones"]) for r in runs] == [
            ("s~3", 5, ["Outer Ra'Kaznar [U2]"]), ("s~2", 4, ["Kamihr Drifts"]), ("s~1", 6, ["Outer Ra'Kaznar [U2]"])]
        assert client.get("/api/players").json()[0]["runs"] == 3
        middle = client.get("/api/report", params={"uploader": "kalali", "session": "s~2"}).json()
        assert middle["zones"] == ["Kamihr Drifts"] and [t["target"] for t in middle["targets"]] == ["Snowpelt Rabbit"]
        assert middle["targets"][0]["swings"] == 4
        whole = client.get("/api/report", params={"uploader": "kalali", "session": "s"}).json()   # old links still work
        assert sum(t["swings"] for t in whole["targets"]) == 15


def test_a_finished_run_is_read_back_not_rebuilt(tmp_path, monkeypatch):
    import sortielog.app as app_module
    from sortielog.store import Store
    built, listed = [], []
    real_report, real_runs = engine_module.build_target, Store.runs
    monkeypatch.setattr(engine_module, "build_target", lambda *a, **k: built.append(1) or real_report(*a, **k))
    monkeypatch.setattr(Store, "runs", lambda self, *a, **k: listed.append(a) or real_runs(self, *a, **k))
    now = time.time()
    make = lambda: app_module.create_app(db_path=str(tmp_path / "f.db"), udp_port=0, keys={"k1": "kalali", "k2": "friend"}, tp_bonus={})
    ask = {"uploader": "kalali", "session": "s~1"}
    with TestClient(make()) as client:
        client.post("/ingest", json=[swing(i, t=now + i) for i in range(8)], headers={"X-Token": "k1"})
        for _ in range(200):   # let the first fit finish, so the report is built against settled profiles
            if client.get("/api/profiles").json()["status"] == "ok":
                break
            time.sleep(0.05)
        first = client.get("/api/report", params=ask).json()
        assert len(client.get("/api/runs").json()) == 1 and (len(built), len(listed)) == (1, 1)
    with TestClient(make()) as client:   # a restart, then someone else's upload
        client.post("/ingest", json=[swing(i, t=now + 50 + i, session="other", actor="Friend", target="Snowpelt Rabbit")
                                 for i in range(5)],
                    headers={"X-Token": "k2"})
        again = client.get("/api/report", params=ask).json()
        assert again["targets"] == first["targets"] and len(built) == 1
        assert len(client.get("/api/runs").json()) == 2 and listed[1:] == [("friend", "other")]
    with TestClient(make()) as client:   # more of the same run does rebuild it
        client.post("/ingest", json=[swing(i, t=now + i) for i in range(8, 12)], headers={"X-Token": "k1"})
        assert client.get("/api/report", params=ask).json()["targets"][0]["swings"] == 12 and len(built) == 2


def test_six_people_logging_one_fight_is_still_one_fight():
    from sortielog.hp import estimate_hp
    alone = estimate_hp(_fight(schema=5))["Locus Dire Bat"]
    party = [dict(r, uploader=f"p{n}", t=r["t"] + 7 * n) for n in range(6) for r in _fight(schema=5)]   # clocks differ
    party += [dict(r, uploader="far", t=r["t"] + 3, damage=(r["damage"] or 0) // 2 or None)
              for r in _fight(schema=5)]   # someone out of range saw half of it
    found = estimate_hp(sorted(party, key=lambda r: r["t"]))["Locus Dire Bat"]
    assert found["hp_fights"] == 1 and found["hp"] == alone["hp"]


def test_a_cast_seen_by_six_uploaders_counts_once():
    from sortielog.rates import debuff_rates
    casts = [{"kind": "party_action", "actor": "Erin", "target": "Bat", "target_id": 9, "detail": "Sleep",
              "msg": msg, "t": 5000 + 30 * i} for i, msg in enumerate((236, 236, 653, 236))]
    rows = [dict(c, uploader=f"p{n}", is_me=int(n == 0), t=c["t"] + 4 * n) for n in range(6) for c in casts]
    rows.remove(next(r for r in rows if r["uploader"] == "p3"))   # one observer missed a cast
    (rate,) = debuff_rates(rows)
    assert (rate["casts"], rate["landed"], rate["resisted"]) == (4, 3, 1)
    watched = [r for r in rows if r["uploader"] != "p0"]   # the caster doesn't upload: use the fullest account
    assert debuff_rates(watched)[0]["casts"] == 4


DAIFUKU = "Grape Daifuku|A soft grape rice cake. / HP+20 STR+2 VIT+3 / Acc.+10% (Max. 80) / Atk.+10% (Max. 50) / Pet: HP+20 / Acc.+10% (Max. 105)"


def test_food_stats_are_read_from_the_description_once():
    from sortielog.foods import bonus, parse_food
    stats = parse_food(DAIFUKU.split("|")[1])
    assert stats["attack"] == {"pct": 10, "max": 50} and stats["accuracy"] == {"pct": 10, "max": 80}
    assert stats["str"] == {"flat": 2} and stats["vit"] == {"flat": 3}       # and the pet's lines are left out
    assert bonus(stats["attack"], 2283) == 50 and round(bonus(stats["attack"], 330)) == 30   # capped, then 10% of 300
    assert parse_food("Bun. / STR+7 INT-2 / Attack+23% (Max. 150) / Ranged Attack+23% (Max. 150)")["attack"] == {"pct": 23, "max": 150}
    assert parse_food("Sushi. / Accuracy+10% (Max. 100) / Ranged Accuracy+10% (Max. 100)").keys() == {"accuracy", "ranged_accuracy"}


def test_a_run_says_which_food_was_eaten_and_what_it_was_worth(tmp_path):
    import sortielog.app as app_module
    now = time.time()
    rows = [swing(i, t=now + i, buffs="Haste") for i in range(4)]
    rows.append(dict(swing(4, t=now + 4, buffs="Food;Haste"), kind="food", detail=DAIFUKU, target=None, damage=None))
    rows += [swing(i, t=now + i, buffs="Food;Haste") for i in range(5, 17)]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "food.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        assert client.get("/api/foods").json()["Grape Daifuku"]["stats"]["accuracy"] == {"pct": 10, "max": 80}
        (food,) = client.get("/api/report", params={"uploader": "kalali", "session": "s"}).json()["food"]
        assert food["name"] == "Grape Daifuku" and food["hits"] == 12 and food["share"] == 0.75
        assert food["attack"] == 50 and food["accuracy"] == 80 and food["attack_text"] == "+10% (max 50)"
    # Food up with no food row (eaten before the addon loaded): shown, but not named.
    (unknown,) = build_report([swing(i, buffs="Food") for i in range(6)], {})["food"]
    assert unknown["name"] is None and unknown["attack"] is None


def test_a_family_can_be_set_by_hand_and_nothing_is_guessed_from_the_name(tmp_path):
    import sortielog.app as app_module
    from sortielog.admin import main
    from sortielog.families import family_of
    assert family_of("Demisang Monk") == "Fomor" and family_of("Locus Dire Bat") == "Not Listed"   # Sortie's D sector is all Fomor
    assert family_of("Volte Monk @ Dynamis - Jeuno [D]") == "Volte"            # the two groups agreed by hand
    assert family_of("Air Circle") == family_of("Light Halo") == "Circles and Halos"
    assert family_of("Volte Monk", None, {"Volte Monk": {"family": "Fomor"}}) == "Fomor"   # the wiki would still win
    assert family_of("Aminon [hard]", {"Aminon": "Sortie bosses"}) == "Sortie bosses"
    path = str(tmp_path / "fam.db")
    with TestClient(app_module.create_app(db_path=path, udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=[swing(i, t=time.time() + i) for i in range(8)], headers={"X-Token": "k1"})
        for _ in range(200):
            profiles = client.get("/api/profiles").json()
            if profiles["status"] == "ok":
                break
            time.sleep(0.05)
        bat = profiles["profiles"]["Locus Dire Bat"]
        assert bat["family"] == "Not Listed" and bat["zones"] == ["King Ranperre's Tomb"]
        assert main(["--db", path, "set-family", "--target", "Locus Dire Bat", "--family", "Bat"]) == 0
        assert client.get("/api/profiles").json()["profiles"]["Locus Dire Bat"]["family"] == "Bat"
        assert client.get("/api/timings").json()["wiki"]["enabled"] is False


def test_families_are_looked_up_once_and_kept(tmp_path):
    from sortielog.families import family_of, look_up, parse_wiki
    from sortielog.store import Store
    page = "{{Adversary Description 2\n|Image=Defiant 2.png\n|Class=Sortie\n|Type=Undead\n|Family= [[Defiant]] \n|Main Job=DRK\n}}"
    assert parse_wiki(page) == {"family": "Defiant", "type": "Undead", "group": "Sortie"}
    # A monster whose page is its family's own category is that family.
    assert parse_wiki("{{Bestiary Description 2\n|Type=Lizards\n}}", "Category:Gabbrath") == {"type": "Lizards", "family": "Gabbrath"}
    store, asked = Store(str(tmp_path / "wiki.db")), []
    def fetch(name):
        asked.append(name)
        return parse_wiki(page) if name == "Triboulex" else {}
    labels = ["Triboulex", "Volte Monk @ Sheol C", "Triboulex [hard]"]
    assert look_up(store, labels, fetch, pause=0) == (2, 0, None) and asked == ["Triboulex", "Volte Monk"]
    assert look_up(store, labels, fetch, pause=0) == (0, 0, None) and len(asked) == 2      # kept, including the miss
    wiki = {name: found for name, (_, found) in store.saved_all("wiki").items()}
    assert family_of("Triboulex [hard]", None, wiki) == "Defiant"
    assert family_of("Volte Monk", None, wiki) == "Volte"                        # no page: one of the agreed groups
    assert family_of("Demisang Monk", None, wiki) == "Fomor"                     # no page: placed by its Sortie sector
    assert family_of("Locus Dire Bat", None, wiki) == "Not Listed"               # no page, and no guessing from the name
    assert family_of("Triboulex", {"Triboulex": "Sortie bosses"}, wiki) == "Sortie bosses"
    def offline(name):
        raise OSError("no network")
    asked_now, left, error = look_up(store, ["Degei"], offline, pause=0)
    assert (asked_now, left) == (0, 1) and "no network" in error and "Degei" not in store.saved_all("wiki")   # asked again later
    store.saved_put("wiki", "Gabbrath", "1:0", {"type": "Lizards"})             # kept by an older version: asked again
    assert look_up(store, ["Gabbrath"], lambda name: {"family": "Gabbrath"}, pause=0)[0] == 1
    store.close()


def test_a_run_is_served_in_pieces_and_only_the_changed_monster_is_rebuilt(tmp_path, monkeypatch):
    import sortielog.app as app_module
    built = []
    real = engine_module.build_target
    monkeypatch.setattr(engine_module, "build_target", lambda label, *a, **k: built.append(label) or real(label, *a, **k))
    now = time.time()
    rows = [swing(i, t=now + i) for i in range(6)] + [swing(i, t=now + i, target="Leech", target_id=2) for i in range(6, 10)]
    ask = {"uploader": "kalali", "session": "s~1"}
    with TestClient(app_module.create_app(db_path=str(tmp_path / "pc.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        for _ in range(200):
            if client.get("/api/profiles").json()["status"] == "ok":
                break
            time.sleep(0.05)
        overview = client.get("/api/report/overview", params=ask).json()
        assert overview["player"] == "Kalali" and sorted(m["name"] for m in overview["monsters"]) == ["Leech", "Locus Dire Bat"]
        assert "targets" not in overview and "group" in overview
        (bat,) = client.get("/api/report/monster", params=dict(ask, target="Locus Dire Bat")).json()["entries"]
        assert bat["swings"] == 6
        whole = client.get("/api/report", params=ask).json()
        assert [t["target"] for t in whole["targets"]] == ["Locus Dire Bat", "Leech"]
        assert sorted(set(built)) == ["Leech", "Locus Dire Bat"]   # built here or already, in the background after the fit
        # More hits on the leech: the bat's card is read back, only the leech's is built again.
        built.clear()
        client.post("/ingest", json=[swing(i, t=now + i, target="Leech", target_id=2) for i in range(10, 13)], headers={"X-Token": "k1"})
        again = client.get("/api/report", params=ask).json()
        assert set(built) == {"Leech"} and {t["target"]: t["swings"] for t in again["targets"]} == {"Locus Dire Bat": 6, "Leech": 7}


def test_group_damage_breaks_down_weapon_skills_melee_and_other_sources():
    rows = [weapon_skill(1, 2275), weapon_skill(2, 2275, damage=99999), weapon_skill(3, 2275, ws="Evisceration", damage=18000, tp=1500),
            dict(weapon_skill(4, 2275, ws="Evisceration"), kind="ws_miss", damage=None)]
    rows += [swing(i, crit=int(i == 10)) for i in range(10, 16)] + [swing(16, hit=False, hand=1), swing(17, hand=1, damage=120)]
    rows.append(dict(swing(20), kind="party_melee", is_me=0, actor="Valsur", damage=9000, crit=3,
                     detail="source=melee;swings=40;hits=36;best=410;seconds=30"))
    rows.append(dict(swing(21), kind="party_damage", is_me=0, actor="Valsur", damage=30000,
                     detail="source=skillchain;swings=2;hits=2;best=17000;seconds=12"))
    group = build_report(rows, {"Locus Dire Bat": PROFILE})["group"]
    me = next(p for p in group["players"] if p["me"])
    stroke, evis = me["skills"]
    assert (stroke["name"], stroke["uses"], stroke["damage"], stroke["best"], stroke["capped"]) == ("Ruthless Stroke", 2, 125999, 99999, 1)
    assert (evis["uses"], evis["missed"], evis["average"], evis["tp"]) == (2, 1, 18000, 1500)
    assert me["best_hit"] == 240 and me["crits"] == 1
    assert me["hands"]["off"] == {"damage": 120, "swings": 2, "hits": 1} and me["hands"]["main"]["swings"] == 6
    other = next(p for p in group["players"] if not p["me"])
    assert other["best_hit"] == 410 and other["crits"] == 3 and other["hands"] == {}
    assert other["source_detail"]["skillchain"] == {"times": 2, "best": 17000, "damage": 30000}


def test_time_fighting_counts_overlapping_monsters_once_and_skips_the_walk_between():
    from sortielog.conditions import fight_seconds
    hit = lambda t, mob: {"kind": "melee", "t": float(t), "target": f"Mob {mob}", "target_id": mob}
    pull = [hit(t, mob) for mob in (1, 2, 3, 4) for t in range(1000, 1061, 5)]       # four monsters, one minute
    assert fight_seconds(pull) == 60
    later = [hit(t, 5) for t in range(1400, 1431, 5)]                                 # a 30 s fight after a 6 min walk
    assert fight_seconds(pull + later) == 90
    again = [hit(t, 1) for t in range(2000, 2021, 5)]                                 # the first monster's name again, much later
    assert fight_seconds(pull + again) == 80
    total = {"kind": "party_melee", "t": 3030.0, "target": "Mob 9", "target_id": 9, "detail": "source=melee;swings=30;hits=28;best=300;seconds=28"}
    assert fight_seconds([total]) == 28                                               # a party total covers the stretch it sums
    assert fight_seconds([hit(5000, 1)]) == 10                                        # never less than ten seconds


def test_other_damage_is_named_and_melee_knows_its_rounds():
    from sortielog.conditions import _attack_rounds
    # Three rounds: main + off, main twice (a double attack) + off, and one swing alone.
    assert _attack_rounds([(10.00, 0), (10.01, 1), (12.00, 0), (12.00, 0), (12.01, 1), (14.0, 0)]) == (3, 1)
    rows = [weapon_skill(1, 2275, tp=1200), weapon_skill(2, 2275, tp=1800, t=1030.0)]
    rows += [swing(10, t=1005.00), swing(11, t=1005.00), swing(12, t=1005.01, hand=1), swing(13, t=1008.0)]
    party = lambda seq, detail, **extra: dict(swing(seq), is_me=0, actor="Valsur", accuracy=None, attack=None, detail=detail, **extra)
    rows.append(party(20, "source=melee;swings=60;hits=55;best=410;seconds=30;rounds=40", kind="party_melee", damage=20000, crit=4))
    rows.append(party(21, "source=skillchain;swings=2;hits=2;best=17000;seconds=12;name=Light", kind="party_damage", damage=30000))
    rows.append(party(22, "source=magic;swings=3;hits=3;best=9000;seconds=20;name=Thunder VI", kind="party_damage", damage=21000))
    rows.append(party(23, "source=added;swings=9;hits=9;best=80;seconds=25;name=Unclassified", kind="party_damage", damage=600))
    rows.append(dict(weapon_skill(24, 2275, tp=2100, damage=40000), is_me=0, actor="Valsur"))
    group = build_report(rows, {"Locus Dire Bat": PROFILE})["group"]
    me = next(p for p in group["players"] if p["me"])
    other = next(p for p in group["players"] if not p["me"])
    assert (me["rounds"], me["multi_rounds"]) == (2, 1) and me["average_tp"] == 1500
    assert round(me["tp_per_second"] * group["fight_seconds"]) == 3000        # two weapon skills, 1,200 + 1,800 TP
    assert (other["rounds"], other["round_swings"], other["multi_rounds"]) == (40, 60, None) and other["average_tp"] == 2100
    assert [(n["source"], n["name"], n["damage"], n["times"]) for n in other["named"]] == [
        ("skillchain", "Light", 30000, 2), ("magic", "Thunder VI", 21000, 3), ("added", "Unclassified", 600, 9)]


def test_dynamis_runs_are_split_into_waves_with_trash_apart_from_bosses():
    from sortielog.events import classify
    names = ["Squadron Vandal", "Berserker Leader", "Impish Statue", "Impish Golem", "Regiment Flautist", "Aurix", "Obstatrix",
             "Volte Monk", "Air Circle", "Disjoined's Odin", "Disjoined Mithra"]
    monsters = [{"name": name, "start": 100.0 * i} for i, name in enumerate(names)]
    assert classify("Dynamis - Jeuno [D]", monsters) == "Dynamis - Divergence"
    found = {m["name"]: (m["section"], m["role"]) for m in monsters}
    assert found["Squadron Vandal"] == ("Wave 1", "trash") and found["Impish Golem"] == ("Wave 1", "boss")
    assert found["Impish Statue"] == ("Wave 1", "trash")              # the name doesn't say: it goes with its neighbours
    assert found["Regiment Flautist"] == ("Wave 2", "trash") and found["Obstatrix"] == ("Wave 2", "boss")
    assert found["Aurix"] == ("Wave 2", "boss")                      # one per wave, placed by when it was fought
    assert found["Volte Monk"] == found["Air Circle"] == found["Disjoined's Odin"] == ("Wave 3", "trash")
    assert found["Disjoined Mithra"] == ("Wave 3", "boss")
    sortie = [{"name": name, "start": 100.0 * i} for i, name in enumerate(
        ("Demisang Thief", "Demisang Deleterious", "Degei", "Cachaemic Bhoot", "Triboulex", "Gabbrath"))]
    assert classify("Outer Ra'Kaznar [U2]", sortie) == "Sortie"
    assert [(m["section"], m["role"]) for m in sortie] == [("Sector D", "trash"), ("Sector D", "nm"), ("Sector D", "boss"),
                                                          ("Sector C", "nm"), ("Sector G", "boss"), ("Sector G", "trash")]
    plain = [{"name": "Locus Dire Bat", "start": 0}]
    assert classify("King Ranperre's Tomb", plain) is None and "role" not in plain[0]
    rows = [swing(i, zone="Dynamis - Jeuno [D]", target="Volte Monk") for i in range(4)] + \
           [swing(i, zone="Dynamis - Jeuno [D]", target="Disjoined Mithra", target_id=2) for i in range(4, 9)]
    from sortielog.report import prepare_run, run_overview
    overview = run_overview(prepare_run(rows, {}))
    assert overview["event"] == "Dynamis - Divergence"
    assert {m["name"]: m["role"] for m in overview["monsters"]} == {"Volte Monk": "trash", "Disjoined Mithra": "boss"}


def test_healing_done_and_damage_taken_are_summed_per_character():
    from sortielog.conditions import group_support
    row = lambda kind, actor, damage, detail, **extra: dict({"kind": kind, "actor": actor, "damage": damage, "detail": detail, "is_me": 0}, **extra)
    rows = [row("party_heal", "Rdm", 750, "source=magic;swings=2;hits=2;best=450;seconds=4;name=Cure IV;to=Dnc"),
            row("party_heal", "Rdm", 300, "source=magic;swings=1;hits=1;best=300;seconds=0;name=Cure III;to=Kalali"),
            row("party_heal", "Kalali", 120, "source=ability;swings=1;hits=1;best=120;seconds=0;name=Curing Waltz III;to=Kalali", is_me=1),
            row("party_taken", "Dnc", 1100, "source=melee;swings=5;hits=2;best=800;seconds=9;blocked=1;evaded=1;parried=1;shadows=1", target="Aminon", crit=1),
            row("party_taken", "Dnc", 1400, "source=magic;swings=1;hits=1;best=1400;seconds=0;name=Thunder VI", target="Aminon"),
            row("party_taken", "Dnc", 900, "source=ability;swings=1;hits=1;best=900;seconds=0;name=Flame Breath", target="Aminon"),
            row("party_taken", "Dnc", 600, "source=ability;swings=1;hits=1;best=600;seconds=0;name=Dread Dive", target="Aminon"),
            row("party_taken", "Dnc", 700, "source=ability;swings=1;hits=1;best=700;seconds=0;name=Sickle Slash", target="Skomora")]
    found = group_support(rows)
    healers = {p["player"]: p for p in found["healing"]["players"]}
    assert found["healing"]["total"] == 1170 and healers["Rdm"]["healed"] == 1050 and healers["Rdm"]["casts"] == 3
    assert [(s["name"], s["healed"]) for s in healers["Rdm"]["spells"]] == [("Cure IV", 750), ("Cure III", 300)]
    assert healers["Rdm"]["to"] == [{"name": "Dnc", "healed": 750}, {"name": "Kalali", "healed": 300}] and healers["Kalali"]["me"]
    (dnc,) = found["taken"]["players"]
    assert dnc["damage"] == 4700 and (dnc["swings"], dnc["hits"], dnc["crits"], dnc["best"]) == (9, 6, 1, 1400)
    assert dnc["outcomes"] == {"blocked": 1, "evaded": 1, "parried": 1, "shadows": 1}
    assert dnc["monsters"] == [{"name": "Aminon", "damage": 4000}, {"name": "Skomora", "damage": 700}]
    assert group_support([swing(1)]) is None

    # sorted into physical, magic, breath, and uncategorized for what nobody has classified
    from sortielog.families import damage_type, parse_ability
    known = {"Sickle Slash": {"type": "physical"}}
    kinds = {a["name"] or a["source"]: damage_type(a["source"], a["name"], known) for a in dnc["attacks"]}
    assert kinds == {"melee": "physical", "Thunder VI": "magic", "Flame Breath": "breath", "Dread Dive": "uncategorized", "Sickle Slash": "physical"}
    assert parse_ability("{{Blue Magic\n|class=damage\n|type=Physical\n|damage=H2H\n}}") == {"type": "physical"}
    assert parse_ability("{{Blue Magic\n|class=nuke\n|type=Magical\n}}") == {"type": "magic"}
    assert parse_ability("{{Blue Magic\n|class=breath\n|type=Magical\n}}") == {"type": "breath"} and parse_ability("nothing here") == {}


def test_the_run_overview_serves_damage_taken_by_type(tmp_path):
    import sortielog.app as app_module
    from sortielog.admin import main
    now = time.time()
    rows = [swing(i, t=now + i) for i in range(6)]
    rows.append(dict(swing(10, t=now + 10), kind="party_taken", damage=900, crit=0, detail="source=ability;swings=1;hits=1;best=900;seconds=0;name=Dread Dive"))
    rows.append(dict(swing(11, t=now + 11), kind="party_taken", damage=400, crit=0, detail="source=melee;swings=3;hits=2;best=250;seconds=5;evaded=1"))
    rows.append(dict(swing(12, t=now + 12), kind="party_heal", damage=500, crit=0, target=None, target_id=None,
                     detail="source=magic;swings=1;hits=1;best=500;seconds=0;name=Cure IV;to=Kalali"))
    path = str(tmp_path / "sup.db")
    with TestClient(app_module.create_app(db_path=path, udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        ask = {"uploader": "kalali", "session": "s~1"}
        (me,) = client.get("/api/report/overview", params=ask).json()["support"]["taken"]["players"]
        assert me["by_type"] == {"physical": 400, "magic": 0, "breath": 0, "uncategorized": 900}
        assert main(["--db", path, "set-ability-type", "--name", "Dread Dive", "--type", "physical"]) == 0
        again = client.get("/api/report/overview", params=ask).json()["support"]
        assert again["taken"]["players"][0]["by_type"]["physical"] == 1300 and again["healing"]["total"] == 500   # no rebuild needed
        assert again["taken"]["players"][0]["swings"] == 4       # the monster card's own counts are untouched by these rows
        (target,) = client.get("/api/report", params=ask).json()["targets"]
        assert target["swings"] == 6


def test_weaknesses_and_strengths_come_from_the_wiki(tmp_path):
    from sortielog.families import parse_wiki, short_list, standing, weaknesses
    row = lambda variation="", **values: "{{Adversary Description 2 Row\n|Variation=%s\n%s\n}}" % (
        variation, "\n".join(f"|{key}={value}" for key, value in values.items()))
    bat = parse_wiki("{{Bestiary Description 2\n|Type=Bird\n|Adversary Description 2 Row=\n" + row(Slashing=100, Piercing=125, Wind=150, Fire=130, Dark=30, Light="") + "\n|Notes=\n}}", "Category:Bat")
    assert bat["family"] == "Bat" and bat["resist"] == [{"variation": "", "values": {"Slashing": "100", "Piercing": "125", "Fire": "130", "Wind": "150", "Dark": "30"}}]
    found = standing(bat["resist"])
    assert [(i["name"], i["amount"]) for i in found["weak"]] == [("Piercing", "+25%"), ("Wind", "+50%"), ("Fire", "+30%")]   # weapon types first, then the biggest
    assert [(i["name"], i["amount"]) for i in found["strong"]] == [("Dark", "-70%")]
    assert short_list(found["weak"]) == "Piercing +25%, Wind +50%, Fire +30%" and short_list(found["weak"], limit=2) == "Piercing +25%, Wind +50%, +1 More"

    # Two states in one cell, a letter with no number, and every element at once.
    elements = dict(Fire="5/70", Ice="5/70", Wind="5/70", Earth="5/70", Thunder="5/70", Water="5/70", Light=5, Dark="A")
    boss = standing(parse_wiki("{{Adversary Description 2\n|Family=Humanoid\n" + row(Ranged=5, Blunt="S", **elements) + "}}")["resist"])
    assert [(i["name"], i["amount"]) for i in boss["weak"]] == [("Blunt", "")]
    assert short_list(boss["strong"]) == "Ranged -95%, Dark Absorbs, Other Elements -30 to -95%"

    # A family page with several variations: only what they all agree on, as a range.
    fomor = standing(parse_wiki(row("CoP", Fire=130, Wind=100, Ice=50) + row("ToAU", Fire=130, Wind=85, Ice=50) + row("Shadows", Fire=150, Wind=115, Ice=70), "Category:Fomor")["resist"])
    assert fomor["variations"] == 3 and short_list(fomor["weak"]) == "Fire +30 to +50%" and short_list(fomor["strong"]) == "Ice -30 to -50%"

    # A monster's own listing wins; without one it takes its family's; a group the wiki has no page for has none.
    wiki = {"Locus Dire Bat": {"family": "Bat", "resist": [{"variation": "", "values": {"Piercing": "100", "Dark": "100"}}]},
            "Dire Bat": {"family": "Bat"}, "Category:Bat": bat}
    own = weaknesses("Locus Dire Bat @ Qufim Island", None, wiki)
    assert own["from"] == "monster" and own["weak"] == [] and own["strong"] == []
    assert weaknesses("Dire Bat", None, wiki)["from"] == "family" and weaknesses("Dire Bat", None, wiki)["weak"][0]["name"] == "Piercing"
    assert weaknesses("Volte Monk", None, wiki) is None and weaknesses("Unknown Thing", None, wiki) is None


def test_profiles_carry_weaknesses_to_the_site_and_the_addon(tmp_path):
    import sortielog.app as app_module
    from sortielog.store import Store
    path = str(tmp_path / "weak.db")
    now = time.time()
    with TestClient(app_module.create_app(db_path=path, udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=[swing(i, t=now + i) for i in range(6)], headers={"X-Token": "k1"})
        for _ in range(100):
            profiles = client.get("/api/profiles").json()
            if profiles["status"] == "ok" and profiles["profiles"]:
                break
            time.sleep(0.2)
        (name,) = profiles["profiles"]
        assert profiles["profiles"][name]["resist"] is None and client.get("/api/profiles.txt").text.rstrip("\n").endswith("\t\t") is True
        Store(path).saved_put("wiki", name, "3:0", {"family": "Bat", "resist": [{"variation": "", "values": {"Piercing": "125", "Dark": "30"}}]})
        profile = client.get("/api/profiles").json()["profiles"][name]
        assert profile["resist"]["weak"][0]["amount"] == "+25%" and profile["weak_text"] == "Piercing +25%" and profile["strong_text"] == "Dark -70%"
        assert client.get("/api/profiles.txt").text.rstrip("\n").endswith("\tPiercing +25%\tDark -70%")


def test_light_shot_shows_as_an_upgraded_dia_and_def_debuffs_are_grouped():
    from sortielog.conditions import conditions
    rows = [swing(i, mob_status="Dia III;Light Shot;Box Step lv6" if i < 30 else "Dia III;Indi-Frailty+Entrust;Distract II")
            for i in range(40)]
    found = {d["name"]: d for d in conditions(rows, dict(PROFILE, def_effects={}))["debuffs"]}
    assert set(found) == {"Dia III+", "Box Step", "Indi-Frailty+Entrust", "Distract II"}   # one Dia, upgraded or not
    dia = found["Dia III+"]
    assert dia["group"] == "dia" and dia["share"] == 1.0
    plain, shot = dia["parts"]
    assert (plain["label"], plain["share"], shot["label"], shot["share"]) == ("Without Light Shot", 0.25, "With Light Shot", 0.75)
    assert shot["def"] == round((1 - 236 / 1024) * 100 - 100, 2)   # 208/1024 + 28/1024
    assert dia["def"] == round(0.25 * plain["def"] + 0.75 * shot["def"], 2)
    step = found["Box Step"]
    assert step["group"] == "step" and step["kind"] == "def" and step["share"] == 0.75 and [p["label"] for p in step["parts"]] == ["Level 6"]
    assert found["Indi-Frailty+Entrust"]["group"] == "frailty" and found["Distract II"]["kind"] == "eva"


def test_a_song_is_described_and_its_potency_read_from_your_attack():
    from sortielog.conditions import conditions
    rows = [swing(i, buffs="Haste;Valor Minuet V" if i < 20 else "Haste", attack=1900 if i < 20 else 1700) for i in range(40)]
    (minuet,) = [b for b in conditions(rows)["buffs"] if b["name"] == "Valor Minuet V"]
    (part,) = minuet["song"]
    assert minuet["kind"] == "attack" and (part["stat"], part["base"], part["top"], part["measured"]) == ("Attack", 124, 223, 200)
    assert (part["tier"]["likely"], part["tier"]["low"], part["tier"]["high"]) == (4, 4, 6)   # +25 from merits and job points
    rows = [swing(i, buffs="Honor March") for i in range(10)]
    (honor,) = conditions(rows)["buffs"]
    assert honor["kind"] == "multi" and [s["stat"] for s in honor["song"]] == ["Attack", "Accuracy", "Haste %"]


def test_evasion_debuffs_are_grouped_and_torpor_shows_what_it_could_be():
    from sortielog.conditions import conditions, torpor_range
    rows = [swing(i, mob_status="Distract III;Quick Step lv5;Geo-Torpor+Bolster;Feint") for i in range(10)]
    found = {d["name"]: d for d in conditions(rows, PROFILE)["debuffs"]}
    assert [found[n]["group"] for n in ("Distract III", "Quick Step", "Geo-Torpor+Bolster", "Feint")] == \
        ["distract", "qstep", "torpor", "evaother"]
    assert found["Geo-Torpor+Bolster"]["eva_possible"] == [-200.0, -100.0]
    assert torpor_range("Indi-Torpor+Entrust") == (-50.0, -50.0)
    assert torpor_range("Geo-Torpor+BoG+EA") == (-175.0, -87.5)


def _live_run(seed, n=1500):
    """A run as it arrives: Dia casts, Accuracy readings and hits on a few monsters, a little out of time order."""
    import random
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        t = 1000.0 + i * 1.5 + rng.choice([0, 0, -40, 3])
        kind = rng.choices(["melee", "melee_miss", "ws", "state", "party_action", "food"], [60, 8, 6, 4, 6, 1])[0]
        row = swing(i, t=t, kind=kind, id=i + 1, target_id=i // 200, target=rng.choice(["Locus Dire Bat", "Locus Hati"]),
                    accuracy=rng.choice([None] * 6 + [1300, 1350]), buffs=rng.choice(["Haste;Food", "Haste;Minuet V", "Food"]),
                    mob_status=rng.choice(["", "Frailty", "Dia II"]), gear=rng.choice(["a", "b"]),
                    zone=rng.choice(["Outer Ra'Kaznar [U2]"] * 9 + ["Outer Ra'Kaznar"]))
        if kind == "party_action":
            row.update(is_me=0, actor="Whm", detail=rng.choice(["Dia II", "Dia III", "Cure"]))
        if kind == "food":
            row.update(detail="Grape Daifuku|STR+2")
        rows.append(row)
    return rows


def test_a_run_extended_as_rows_arrive_matches_one_prepared_from_scratch():
    from sortielog.report import extend_run, prepare_run
    import random
    profiles = {"Locus Hati @ Outer Ra'Kaznar [U2]": PROFILE}
    foods, pdl = {}, {"a": 10, "b": 25}
    fields = ("rows", "mine", "multi", "food", "by_target", "head")
    for seed in range(4):
        rows, rng = _live_run(seed), random.Random(seed)
        cuts = sorted(rng.sample(range(1, len(rows)), 12)) + [len(rows)]
        prep, done = prepare_run(rows[:cuts[0]], profiles, foods, pdl), cuts[0]
        for cut in cuts[1:]:
            prep = extend_run(prep, [dict(r) for r in rows[done:cut]], profiles, foods, pdl)
            done = cut
        whole = prepare_run([dict(r) for r in rows], profiles, foods, pdl)
        for field in fields:
            assert prep[field] == whole[field], (seed, field)
    assert extend_run(prep, [], {}, foods, pdl) is None   # the zone split changed: start over


def test_report_reads_only_new_rows_once_a_run_is_prepared(tmp_path, caplog, monkeypatch):
    import logging
    import sortielog.app as app_module
    from sortielog.report import REPORT_KINDS, extend_run, prepare_run
    rows = [dict(r, session="s", is_me=1) for r in _live_run(7, 600)]
    for r in rows:
        r.pop("id")
    extended = []
    monkeypatch.setattr(engine_module, "extend_run", lambda *a, **k: extended.append(extend_run(*a, **k)) or extended[-1])
    params = {"uploader": "kalali", "session": "s"}
    with TestClient(app_module.create_app(db_path=str(tmp_path / "p.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows[:300], headers={"X-Token": "k1"})
        for _ in range(200):   # the first fit decides the zone split; a report built before it would be read again after
            if client.get("/api/analysis").json().get("status") != "fitting":
                break
            time.sleep(0.05)
        client.get("/api/report", params=params)
        client.post("/ingest", json=rows[300:], headers={"X-Token": "k1"})
        with caplog.at_level(logging.INFO, logger="sortielog"):
            client.get("/api/report", params=params)
        stored = client.app.state.store.run_rows(REPORT_KINDS, "kalali", "s")
    about = [m for m in caplog.messages if m.startswith("run kalali s:")]   # not the other runs a prebuild may read
    assert any("new row(s)" in m for m in about) and not any("reading all" in m for m in about)
    prep = extended[-1]
    whole = prepare_run(stored, {f"{name} @ zone": {} for name in prep["multi"]})   # the same zone split
    assert len(prep["rows"]) == len(rows)
    plain = lambda found: [dict(r, gear_pdl=None) for r in found]   # gear isn't what's being checked here
    assert plain(prep["rows"]) == plain(whole["rows"]) and plain(prep["mine"]) == plain(whole["mine"])
    assert prep["by_target"].keys() == whole["by_target"].keys() and prep["head"] == whole["head"]


def test_flat_and_percent_attack_buffs_are_fitted_together_and_matched_to_gear():
    from sortielog.potency import fit_attack, fury_tier, roll_tier, song_tier
    minuet, roll, fury = 124 * 1.6 + 25, 31.25 + 3.125 * 7, (34.7 + 27) * 2   # Song+6, Phantom Roll+7, Idris
    rows = []
    for on in range(8):
        buffs = ["Haste"] + [b for i, b in enumerate(["Valor Minuet V", "Chaos Roll 11", "Geo-Fury+Bolster"]) if on >> i & 1]
        attack = (1100 + minuet * (on & 1)) * (1 + (roll * (on >> 1 & 1) + fury * (on >> 2 & 1)) / 100)
        rows += [{"buffs": ";".join(buffs), "attack": int(attack), "weapon": "Dagger"}] * 10
    fitted = fit_attack(rows)
    assert abs(fitted["Valor Minuet V"][1] - minuet) < 2 and abs(fitted["Chaos Roll 11"][1] - roll) < 0.3
    assert song_tier("Valor Minuet V", "Attack", fitted["Valor Minuet V"][1])["likely"] == 6
    found = roll_tier("Chaos Roll 11", fitted["Chaos Roll 11"][1])
    assert found["likely"] == 7 and found["low"] == 4   # a Dark Knight's bonus is worth about three Roll+
    assert fury_tier("Geo-Fury+Bolster", fitted["Geo-Fury+Bolster"][1])["likely"] == "Idris"
    assert fury_tier("Indi-Fury+Entrust", 34.7)["likely"] == "no Geomancy+ gear"


def test_marcato_soul_voice_and_crooked_cards_are_divided_out_before_matching_gear():
    from sortielog.potency import roll_tier, song_tier
    plain = 124 * 1.6 + 25   # Song+6, merits and job points maxed
    assert song_tier("Valor Minuet V+Marcato", "Attack", plain * 1.5)["likely"] == 6
    assert song_tier("Valor Minuet V+SV", "Attack", plain * 2)["likely"] == 6
    assert roll_tier("Chaos Roll 11+CC", (31.25 + 3.125 * 7) * 1.2)["likely"] == 7


def test_aria_of_passions_pdl_is_narrowed_by_the_other_songs():
    from sortielog.potency import aria_range
    assert aria_range() == (19.5, 22.1, "Moonbow Whistle +1 assumed")         # Loughnashade +2 to +4, whistle +3
    assert aria_range(honor=4)[:2] == (19.5, 22.1)
    assert aria_range(honor=3)[:2] == (18.2, 22.1)                             # whistle +2 or +3
    assert aria_range(honor=4, minuet=8)[:2] == (22.1, 22.1)                   # a +4 instrument: Loughnashade's last stage


def test_aria_of_passion_counts_toward_the_damage_limit_in_the_advice():
    rows = [weapon_skill(i, 5000, buffs="Aria of Passion;Haste", gear_pdl=10.0) for i in range(30)]
    (target,) = build_report(rows, {"Locus Dire Bat": PROFILE})["targets"]
    assert target["conditions"]["aria"][:2] == [19.5, 22.1]
    ws = target["ws"]
    assert ws["aria"] == [19.5, 22.1] and ws["full_aria"][0] < ws["full_aria"][1]
    (tip,) = [t for t in target["suggestions"] if t["area"] == "ws"]
    assert "Aria of Passion was up, likely giving 19.5–22.1%" in tip["text"]
