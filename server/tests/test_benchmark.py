import random
import time

from fastapi.testclient import TestClient

from sortielog.benchmark import band_of, benchmark, benchmarks, candidates, is_capped


def capped_fight(n_rounds=260, base=456, seed=3, flags=None, tp=True, target="Training Rabbit", ws=True):
    """A dual-wielder on something far too weak: every normal hit is base x 1.00-1.05.
    Main hand double-attacks 25% of rounds, 10% of hits crit (x1.3), 8% deal double damage."""
    rng, rows, t, tp_now, seq = random.Random(seed), [], 1000.0, 0, 0
    def swing(hand, t, tp_now):
        nonlocal seq
        seq += 1
        hit = rng.random() < 0.97
        crit = hit and rng.random() < 0.10
        damage = None
        if hit:
            damage = int(base * (0.6 if hand else 1) * rng.uniform(1.0, 1.05) * (1.3 if crit else 1) * (2 if rng.random() < 0.08 else 1))
        return {"kind": "melee" if hit else "melee_miss", "is_me": 1, "actor": "Kalali", "target": target, "target_id": 7 + len(rows) // 400,
                "session": "b", "seq": seq, "t": t, "hand": hand, "damage": damage, "crit": int(crit), "weapon": "Dagger",
                "main_weapon": "Mandau", "main_dmg": 130, "job": "DNC/SAM", "buffs": "Haste;Haste Samba", "zone": "West Ronfaure",
                "flags": flags, "tp": tp_now if tp else None}
    for i in range(n_rounds):
        made = [swing(0, t, tp_now)] + ([swing(0, t, tp_now)] if rng.random() < 0.25 else []) + [swing(1, t + 0.01, tp_now)]
        rows += made
        tp_now += 60 * sum(1 for r in made if r["kind"] == "melee")
        if ws and tp_now >= 1000:
            seq += 1
            extra = rng.random() < 0.3                         # a multi-attack proc adds one more hit
            rows.append(dict(swing(0, t + 1, tp_now), kind="ws", ws="Evisceration", hand=None, crit=0, seq=seq,
                             damage=int(base * (5 + extra) * rng.uniform(1.0, 1.02)), tp=1000 + rng.randrange(40)))
            tp_now = 0
        t += 2.0
    return rows


def test_capped_hits_are_recognised_by_their_narrow_band():
    capped = [r["damage"] for r in capped_fight() if r["kind"] == "melee" and not r["crit"] and not r["hand"]]
    low, share, multiples, explained = band_of(capped)
    assert abs(low - 456) <= 3 and share > 0.85 and abs(multiples[2.0] - 0.08) < 0.04 and explained > 0.98
    assert is_capped(capped)
    rng = random.Random(1)
    uncapped = [int(300 * rng.uniform(1.0, 1.6)) for _ in range(300)]     # below the cap the spread is wide
    assert not is_capped(uncapped) and not is_capped(capped[:40])          # and a handful of hits proves nothing


def test_a_benchmark_reads_the_players_own_numbers():
    found = benchmark(capped_fight())
    assert found["capped"] and abs(found["base_low"] - 456) <= 3 and found["base_high"] == round(found["base_low"] * 1.05)
    assert abs(found["double_rate"] - 8) < 4 and found["triple_rate"] == 0
    assert abs(found["crit_rate"] - 10) < 4 and abs(found["crit_multiplier"] - 1.3) < 0.03
    assert abs(found["hit_rate"] - 97) < 3
    # weapon DMG 130, fSTR at its cap of 130 // 9 + 8 = 22: base 152, so the cap in effect is 456 / 152 = 3.0
    assert abs(found["pdif"] - 3.0) < 0.03 and found["pdif_cap"] == 3.25
    main = found["multi"]["main"]
    assert abs(main["2"] - 25) < 7 and abs(main["1"] + main["2"] - 100) < 0.01 and found["multi"]["off"] == {"1": 100.0}
    assert abs(found["tp_per_hit"] - 60) < 6
    (skill,) = found["weapon_skills"]
    first, second = skill["steps"]
    assert skill["name"] == "Evisceration" and (first["extra"], second["extra"]) == (0, 1) and abs(second["share"] - 0.3) < 0.15
    assert found["buffs"] == ["Haste", "Haste Samba"] and found["weapon"] == "Mandau"


def test_a_flagged_fight_that_is_not_capped_keeps_only_what_does_not_need_the_band():
    rng = random.Random(2)
    rows = capped_fight(120, flags="bench", ws=False)
    for r in rows:
        if r["damage"]:
            r["damage"] = int(r["damage"] * rng.uniform(1.0, 1.5))
    (found,) = benchmarks(rows)
    assert found["flagged"] and not found["capped"] and "base_low" not in found and found["multi"]["main"]
    assert benchmarks([dict(r, flags=None) for r in rows]) == []            # unflagged and uncapped: not a benchmark


def test_benchmark_sessions_are_found_served_and_kept_out_of_the_bestiary(tmp_path):
    import sortielog.app as app_module
    now = time.time()
    rows = [dict(r, t=now - 2000 + r["t"] - 1000, flags="bench") for r in capped_fight(150)]
    assert candidates(rows) == [["Kalali", "Training Rabbit", sum(1 for r in rows if r["kind"] == "melee" and not r["crit"] and not r["hand"]), True, True]]
    with TestClient(app_module.create_app(db_path=str(tmp_path / "bm.db"), udp_port=0, keys={"k1": "kalali"}, tp_bonus={})) as client:
        client.post("/ingest", json=rows, headers={"X-Token": "k1"})
        for _ in range(400):
            profiles = client.get("/api/profiles").json()
            if profiles["status"] == "ok":
                break
            time.sleep(0.05)
        assert "Training Rabbit" not in profiles["profiles"]                # a benchmark isn't a monster measurement
        (found,) = client.get("/api/benchmark", params={"uploader": "kalali", "player": "Kalali"}).json()["benchmarks"]
        assert found["target"] == "Training Rabbit" and found["capped"] and found["rounds"] > 100
        assert client.get("/api/benchmark", params={"uploader": "kalali", "player": "Nobody"}).json()["benchmarks"] == []


def test_swinging_in_two_sets_gives_a_benchmark_for_each():
    # The same monster and weapon in a TP set, then in the weapon skill set with 10% more damage
    # limit. Swings carry the set they were made in; a weapon skill carries its own set.
    def worn(rows, swings, skills, seq=0):
        return [dict(r, gear=skills if r["kind"] == "ws" else swings, seq=seq + i) for i, r in enumerate(rows)]
    first = worn(capped_fight(base=456), "tp", "ws")
    second = worn([dict(r, t=r["t"] + 5000) for r in capped_fight(base=502, seed=5)], "ws", "ws", seq=10000)
    found = {b["gear"]: b for b in benchmarks(first + second)}
    assert set(found) == {"tp", "ws"} and all(b["capped"] for b in found.values())
    assert abs(found["ws"]["damage_limit"] - found["tp"]["damage_limit"] - 10) < 1.5      # the set's extra damage limit shows
    assert found["tp"]["weapon_skills"][0]["name"] == "Evisceration"                       # weapon skills stay with the swings around them
    (old,) = benchmarks(capped_fight())                                                    # rows from before gear was logged: one benchmark, as before
    assert old["gear"] is None and old["capped"]
