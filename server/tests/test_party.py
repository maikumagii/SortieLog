"""Who cast the party's buffs, how strong they were, and what's still worth asking."""

from sortielog.answers import questions_for
from sortielog.party import fury_piece, job_present, measure, people
from sortielog.potency import fit_attack, unnamed_tier
from sortielog.report import build_report

from tests.test_report import PROFILE, swing

GEO_FRAILTY = {"kind": "party_action", "actor": "Khaleesi", "detail": "Geo-Frailty <- luopan", "t": 1.0}


def readings(start, seconds, attack, buffs, **extra):
    return [swing(start + i, attack=attack, buffs=buffs, **extra) for i in range(seconds)]


def asked(rows):
    report = build_report(rows, {"Locus Dire Bat": PROFILE})
    found = {q["question"]: q for q in questions_for(dict(report, monsters=[], zones=[]), report["targets"])}
    return report, found


def test_a_fury_is_measured_from_settled_attack_only():
    # As logged on a real run: the buff shows at once, the new Attack seconds later.
    rows = readings(0, 20, 1833, "Haste") + readings(20, 6, 1833, "Attack Boost;Haste") + readings(26, 20, 2442, "Attack Boost;Haste")
    (fury,) = measure(rows)["furies"]
    assert fury["value"] == 33.2 and fury["fury"]["base"]
    assert fury_piece([fury])[::2] == (None, False)   # no gear or Entrusted: says nothing about the Geomancer's


def test_a_furys_recast_is_measured_from_the_dip_it_leaves():
    rows = (readings(0, 30, 2442, "Attack Boost") + readings(30, 5, 2442, "") + readings(35, 6, 1833, "Attack Boost")
            + readings(41, 30, 2442, "Attack Boost"))
    assert [f["value"] for f in measure(rows)["furies"]] == [33.2]
    # Another gear set's Attack still showing after a swap isn't a dip.
    swap = (readings(0, 30, 2442, "Attack Boost", gear="a") + readings(30, 20, 2300, "Attack Boost", gear="b")
            + readings(50, 5, 2300, "", gear="a") + readings(55, 6, 2300, "Attack Boost", gear="a") + readings(61, 30, 2442, "Attack Boost", gear="a"))
    assert measure(swap)["furies"] == []


def test_percent_buffs_add_up_instead_of_multiplying():
    base, roll, fury = 2000, 17.1875 + 3.125 * 5, 34.7 + 13.5
    up = lambda *pcts: int(base * (1 + sum(pcts) / 100))
    rows = (readings(0, 20, base, "") + readings(20, 20, up(roll), "Chaos Roll 9")
            + readings(40, 30, up(roll, fury), "Chaos Roll 9;Indi-Fury"))
    fitted = fit_attack(rows)
    assert abs(fitted["Chaos Roll 9"][1] - roll) < 0.1 and abs(fitted["Indi-Fury"][1] - fury) < 0.1
    assert fury_piece(measure(rows)["furies"])[0] == "Dunna or Nepote Bell"


def test_impetus_and_berserk_never_pass_for_a_fury():
    rows = readings(0, 20, 1833, "") + readings(20, 20, 2600, "Attack Boost;Impetus") + readings(40, 20, 2900, "Attack Boost;Berserk")
    assert measure(rows)["furies"] == []


def test_a_buff_up_all_run_is_measured_from_a_run_nearby():
    rows, before = readings(100, 30, 2442, "Attack Boost"), readings(0, 20, 1833, "Haste")
    assert measure(rows)["furies"] == []
    assert [f["value"] for f in measure(rows, lambda: [before])["furies"]] == [33.2]
    assert measure(rows, [readings(0, 20, 1833, "", gear="other")])["furies"] == []


def test_an_unnamed_fury_names_the_gear_only_when_one_piece_fits():
    assert unnamed_tier(53.9, indi=True)["likely"] == "Bagua Charm +2"
    found = unnamed_tier(53.9)   # as a Geo-Fury, Blaze of Glory or Ecliptic Attrition would explain it too
    assert found["likely"] is None and found["fits"] == ["no Geomancy+ gear", "Eminent Bell", "Bagua Charm +2"]
    assert unnamed_tier(61.7, indi=True)["likely"] == "Idris"
    assert unnamed_tier((34.7 + 27) * 2, indi=True)["likely"] == "Idris"


def test_an_entrusted_fury_says_nothing_about_the_geomancers_gear():
    rows = (readings(0, 20, 2000, "") + readings(20, 30, 2694, "Indi-Fury+Entrust") + readings(50, 20, 2000, "")
            + readings(70, 30, 3234, "Indi-Fury"))
    furies = measure(rows)["furies"]
    assert {f["name"]: f["value"] for f in furies} == {"Indi-Fury+Entrust": 34.7, "Indi-Fury": 61.7}
    assert fury_piece(furies)[0] == "Idris"
    assert fury_piece([f for f in furies if "Entrust" in f["name"]]) is None


def test_a_measured_fury_isnt_asked_about_and_an_unmeasured_one_names_its_geomancer():
    up, down = readings(20, 60, 2442, "Attack Boost"), readings(0, 20, 1833, "")
    assert "geo_piece" not in asked(down + up)[1] or asked(down + up)[1]["geo_piece"]["settled"]
    _, found = asked(up + [GEO_FRAILTY])
    assert found["geo_piece"]["measured"] is None and not found["geo_piece"]["settled"] and found["geo_piece"]["who"] == ["Khaleesi"]


def test_the_party_is_known_from_what_it_cast():
    me = swing(1, buffs="Indi-Fury;Chaos Roll 9;Valor Minuet V+SV")
    landed = lambda who, what, kind="party_buff": {"kind": kind, "actor": who, "detail": what, "t": 1.0}
    rows = [me, GEO_FRAILTY, landed("Sylvie", "Indi-Fury"), landed("Chilltown", "Chaos Roll"), landed("Ulmia", "Valor Minuet V+SV"),
            landed("Someone", "Blade Madrigal"), landed("Valseria", "Konzen-ittai", "party_action")]
    party = people(rows)
    assert party["roles"]["GEO"] == ["Khaleesi", "Sylvie"] or party["roles"]["GEO"] == ["Sylvie", "Khaleesi"]   # one of the two
    assert party["roles"]["COR"] == ["Chilltown"] and party["roles"]["BRD"] == ["Ulmia"]   # (the Madrigal never was on you)
    assert job_present(party, "Samurai") is True and job_present(party, "Dark Knight") is None   # no telling yet
    jobs = [landed(n, j, "party_job") for n, j in (("Sylvie", "GEO"), ("Khaleesi", "GEO"), ("Chilltown", "COR"), ("Ulmia", "BRD"), ("Valseria", "SAM"))]
    assert job_present(people(rows + jobs), "Dark Knight", ["Valseria"]) is False


def test_hand_to_hand_has_no_off_hand():
    rows = [swing(i, hit=i % 50 != 0, hand=i % 2, weapon="Hand-to-Hand", acc_sub=None) for i in range(200)]
    other = dict(swing(1), kind="party_melee", is_me=0, actor="Valsur", damage=9000, detail="swings=20;hits=16;best=600")
    report = build_report(rows + [other], {"Locus Dire Bat": PROFILE})
    (section,) = report["targets"][0]["accuracy"]
    assert section["hand"] == "main" and section["both"] and section["swings"] == 200
    assert not any("hand:" in s["title"].lower() for s in report["targets"][0]["suggestions"] if s["area"] == "acc" and not s["title"].startswith("Hand-to-Hand"))
    (player,) = [p for p in report["group"]["players"] if p["player"] == "Kalali"]
    assert player["hands"] == {}   # one weapon: nothing to split
    dagger = build_report([dict(r, weapon="Dagger", acc_sub=1200) for r in rows], {"Locus Dire Bat": PROFILE})
    assert [s["hand"] for s in dagger["targets"][0]["accuracy"]] == ["main", "off"]
