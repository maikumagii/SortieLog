import json
import time

from fastapi.testclient import TestClient

import sortielog.app as app_module
from sortielog.accounts import check_password, clean_name, digest, hash_password
from tests.test_report import swing


def make(tmp_path, **options):
    return app_module.create_app(db_path=str(tmp_path / "acc.db"), udp_port=0, keys=options.pop("keys", {}), tp_bonus={},
                                 accounts=True, **options)


def test_passwords_are_salted_and_never_kept_in_the_clear():
    first, second = hash_password("correct horse"), hash_password("correct horse")
    assert first != second and "correct horse" not in first and first.startswith("scrypt$")      # a fresh salt each time
    assert check_password("correct horse", first) and check_password("correct horse", second)
    assert not check_password("wrong horse", first) and not check_password("x", "garbage")
    assert clean_name(" Kalali ") == "kalali" and clean_name("a b") is None and clean_name("admin") is None and clean_name("xy") is None
    assert len(digest("slk_abc")) == 64
    import re
    from sortielog.accounts import new_key
    keys = [new_key() for _ in range(300)]
    assert all(re.fullmatch(r"srt-([a-z2-9]{4}-){5}[a-z2-9]{4}", key) for key in keys) and len(set(keys)) == 300
    assert not set("".join(keys)) & set("il1o0")      # nothing that reads as something else when typed by hand, prefix included


def test_an_account_signs_up_gets_a_key_and_sees_only_its_own_characters(tmp_path):
    now = time.time()
    with TestClient(make(tmp_path)) as kalali, TestClient(kalali.app) as friend, TestClient(kalali.app) as stranger:
        assert kalali.get("/api/me").json() == {"accounts": True, "account": None, "characters": [], "sees_all": False, "has_key": False, "signup": "open"}
        assert kalali.post("/api/account/signup", json={"name": "Kalali", "password": "short"}).status_code == 400
        made = kalali.post("/api/account/signup", json={"name": "Kalali", "password": "correct horse"}).json()
        assert made["account"] == "kalali" and made["key"].startswith("srt-")
        assert kalali.post("/api/account/signup", json={"name": "kalali", "password": "another one"}).status_code == 409
        other = friend.post("/api/account/signup", json={"name": "friend", "password": "battery staple"}).json()

        # the addon uploads with the key; a made-up key is refused
        assert kalali.post("/ingest", json=[swing(i, t=now + i) for i in range(8)], headers={"X-Token": "slk_nope"}).status_code == 401
        assert kalali.post("/ingest", json=[swing(i, t=now + i) for i in range(8)], headers={"X-Token": made["key"]}).json() == {"accepted": 8}
        friend.post("/ingest", json=[swing(i, t=now + i, actor="Valsur", session="f") for i in range(5)], headers={"X-Token": other["key"]})

        assert kalali.get("/api/me").json()["characters"] == ["Kalali"]
        assert [p["player"] for p in kalali.get("/api/players").json()] == ["Kalali"]
        assert [p["player"] for p in friend.get("/api/players").json()] == ["Valsur"]
        assert stranger.get("/api/players").json() == []                      # signed out: nobody's characters
        assert stranger.get("/api/runs").status_code == 401
        assert stranger.get("/api/events").status_code == 401
        (run,) = kalali.get("/api/runs").json()
        assert run["uploader"] == "kalali" and len(run["slug"]) >= 12 and run["slug"] != run["session"]
        assert kalali.get("/api/runs").json()[0]["slug"] == run["slug"]       # the link stays the same

        # a run opens for anyone holding its link, and not by guessing who and when
        shared = stranger.get("/api/report/overview", params={"run": run["slug"]}).json()
        assert shared["player"] == "Kalali"
        assert stranger.get("/api/report/monster", params={"run": run["slug"], "target": "Locus Dire Bat"}).json()["entries"][0]["swings"] == 8
        assert stranger.get("/api/report/overview", params={"run": "not-a-real-link"}).status_code == 404
        assert stranger.get("/api/report/overview", params={"uploader": "kalali", "session": run["session"]}).status_code == 401
        assert friend.get("/api/report/overview", params={"uploader": "kalali", "session": run["session"]}).status_code == 403
        assert kalali.get("/api/report/overview", params={"uploader": "kalali", "session": run["session"]}).status_code == 200
        assert friend.get("/api/benchmark", params={"uploader": "kalali"}).status_code == 403
        assert stranger.get("/api/profiles").status_code == 200               # the bestiary stays open to everyone


def test_signing_in_out_changing_password_and_replacing_the_key(tmp_path):
    with TestClient(make(tmp_path)) as client, TestClient(client.app) as elsewhere:
        first = client.post("/api/account/signup", json={"name": "kalali", "password": "correct horse"}).json()["key"]
        assert client.post("/api/account/signout").json() == {"account": None} and client.get("/api/me").json()["account"] is None
        assert elsewhere.post("/api/account/signin", json={"name": "kalali", "password": "wrong horse"}).status_code == 401
        assert elsewhere.post("/api/account/signin", json={"name": "nobody", "password": "correct horse"}).status_code == 401
        assert elsewhere.post("/api/account/signin", json={"name": "KALALI", "password": "correct horse"}).json() == {"account": "kalali"}
        assert elsewhere.get("/api/me").json()["has_key"] is True
        second = elsewhere.post("/api/account/key").json()["key"]
        assert second != first and client.get("/api/whoami", headers={"X-Token": first}).status_code == 401
        assert client.get("/api/whoami", headers={"X-Token": second}).json()["uploader"] == "kalali"
        assert client.post("/api/account/key").status_code == 401             # not signed in on this browser
        assert elsewhere.post("/api/account/password", json={"current": "nope", "new": "tr0ubadour and 3"}).status_code == 401
        assert elsewhere.post("/api/account/password", json={"current": "correct horse", "new": "tr0ubadour and 3"}).status_code == 200
        assert elsewhere.get("/api/me").json()["account"] == "kalali"         # still signed in here
        assert client.post("/api/account/signin", json={"name": "kalali", "password": "correct horse"}).status_code == 401
        assert client.post("/api/account/signin", json={"name": "kalali", "password": "tr0ubadour and 3"}).status_code == 200
        stored = client.app.state.store.account("kalali")
        assert "tr0ubadour" not in stored["password"] and second not in stored["key_hash"]


def test_a_name_with_uploads_can_only_be_claimed_with_its_key_and_guessing_is_slowed(tmp_path):
    with TestClient(make(tmp_path, keys={"oldkey": "kalali"})) as client:
        client.post("/ingest", json=[swing(i) for i in range(3)], headers={"X-Token": "oldkey"})
        assert client.post("/api/account/signup", json={"name": "kalali", "password": "correct horse"}).status_code == 409
        assert client.post("/api/account/signup", json={"name": "kalali", "password": "correct horse", "key": "guess"}).status_code == 409
        claimed = client.post("/api/account/signup", json={"name": "kalali", "password": "correct horse", "key": "oldkey"})
        assert claimed.status_code == 200 and client.get("/api/me").json()["characters"] == ["Kalali"]
        assert client.post("/ingest", json=[swing(9)], headers={"X-Token": "oldkey"}).json() == {"accepted": 1}   # the old key still uploads
        codes = [client.post("/api/account/signin", json={"name": "kalali", "password": f"guess {i}"}).status_code for i in range(12)]
        assert codes[:7] == [401] * 7 and codes[-1] == 429


def test_an_excluded_accounts_uploads_are_left_out_of_the_estimates(tmp_path):
    from sortielog.admin import main
    from sortielog.analysis import collect_digests
    from sortielog.store import Store
    path = str(tmp_path / "acc.db")
    with TestClient(make(tmp_path)) as client:
        key = client.post("/api/account/signup", json={"name": "kalali", "password": "correct horse"}).json()["key"]
        client.post("/ingest", json=[swing(i) for i in range(6)], headers={"X-Token": key})
    store = Store(path)
    assert len(collect_digests(store)[0]) == 1
    assert main(["--db", path, "exclude-account", "--name", "kalali"]) == 0
    assert collect_digests(Store(path))[0] == []
    assert main(["--db", path, "include-account", "--name", "kalali"]) == 0 and len(collect_digests(Store(path))[0]) == 1


def test_a_forgotten_password_is_reset_with_the_upload_key(tmp_path):
    with TestClient(make(tmp_path, keys={"oldkey": "veteran"})) as client, TestClient(client.app) as elsewhere:
        key = client.post("/api/account/signup", json={"name": "kalali", "password": "correct horse"}).json()["key"]
        client.post("/api/account/signout")
        assert elsewhere.post("/api/account/reset", json={"name": "kalali", "key": "slk_wrong", "password": "a new password"}).status_code == 401
        assert elsewhere.post("/api/account/reset", json={"name": "nobody", "key": key, "password": "a new password"}).status_code == 401
        assert elsewhere.post("/api/account/reset", json={"name": "kalali", "key": key, "password": "short"}).status_code == 400
        assert elsewhere.post("/api/account/reset", json={"name": "kalali", "key": key, "password": "a new password"}).json() == {"account": "kalali"}
        assert elsewhere.get("/api/me").json()["account"] == "kalali"                       # signed in with it straight away
        assert client.post("/api/account/signin", json={"name": "kalali", "password": "correct horse"}).status_code == 401
        assert client.post("/api/account/signin", json={"name": "kalali", "password": "a new password"}).status_code == 200
        # an account claimed from an old fixed key can use that key too
        client.post("/ingest", json=[swing(1)], headers={"X-Token": "oldkey"})
        assert elsewhere.post("/api/account/signup", json={"name": "veteran", "password": "correct horse", "key": "oldkey"}).status_code == 200
        assert client.post("/api/account/reset", json={"name": "veteran", "key": "oldkey", "password": "another new one"}).status_code == 200


def test_an_account_an_admin_lets_see_all_runs_sees_everyones_but_answers_for_none(tmp_path):
    """An account with no characters of its own (it never uploads) that an admin lets see every
    player's runs: everyone's characters, runs and rows, but answering a run's questions stays
    its uploader's."""
    from sortielog import admin
    now = time.time()
    with TestClient(make(tmp_path)) as kalali, TestClient(kalali.app) as friend, TestClient(kalali.app) as karari:
        mine = kalali.post("/api/account/signup", json={"name": "Kalali", "password": "correct horse"}).json()
        theirs = friend.post("/api/account/signup", json={"name": "friend", "password": "battery staple"}).json()
        karari.post("/api/account/signup", json={"name": "Karari", "password": "staple horse"})
        kalali.post("/ingest", json=[swing(i, t=now + i) for i in range(8)], headers={"X-Token": mine["key"]})
        friend.post("/ingest", json=[swing(i, t=now + i, actor="Valsur", session="f") for i in range(5)], headers={"X-Token": theirs["key"]})
        assert karari.get("/api/players").json() == [] and karari.get("/api/runs").json() == []   # not yet

        db = str(tmp_path / "acc.db")
        assert admin.main(["--db", db, "see-all", "--name", "Nobody"]) == 1
        assert admin.main(["--db", db, "see-all", "--name", "Karari"]) == 0
        me = karari.get("/api/me").json()
        assert me["sees_all"] is True and me["characters"] == []
        assert sorted(p["player"] for p in karari.get("/api/players").json()) == ["Kalali", "Valsur"]
        assert sorted(r["uploader"] for r in karari.get("/api/runs").json()) == ["friend", "kalali"]
        (valsur,) = karari.get("/api/runs", params={"uploader": "friend"}).json()
        assert valsur["player"] == "Valsur" and valsur["slug"]
        assert {r["uploader"] for r in karari.get("/api/events").json()} == {"friend", "kalali"}
        assert sorted(karari.get("/api/uploaders").json()) == ["friend", "kalali"]
        assert karari.get("/api/report/overview", params={"uploader": "friend", "session": valsur["session"]}).status_code == 200

        # Seeing isn't saying: the run's questions are its uploader's to answer.
        assert karari.get("/api/report/answers", params={"run": valsur["slug"]}).json()["can_answer"] is False
        answer = {"run": valsur["slug"], "question": "run_level", "subject": "", "value": "135"}
        assert karari.post("/api/report/answer", json=answer).status_code == 403
        assert friend.get("/api/report/answers", params={"run": valsur["slug"]}).json()["can_answer"] is True

        # Everyone else still sees only their own, and it can be taken back.
        assert [p["player"] for p in kalali.get("/api/players").json()] == ["Kalali"]
        assert admin.main(["--db", db, "see-own", "--name", "karari"]) == 0
        assert karari.get("/api/players").json() == [] and karari.get("/api/me").json()["sees_all"] is False


def test_merging_accounts_moves_everything_after_showing_it_and_backing_up(tmp_path, capsys):
    from sortielog import admin
    from sortielog.store import Store
    now, db = time.time(), str(tmp_path / "acc.db")
    with TestClient(make(tmp_path)) as old, TestClient(old.app) as new, TestClient(old.app) as friend:
        keys = {name: client.post("/api/account/signup", json={"name": name, "password": "correct horse"}).json()["key"]
                for name, client in (("kalali", old), ("karari", new), ("friend", friend))}
        def send(name, session, n=8, **row):
            old.post("/ingest", json=[swing(i, t=now + i, session=session, **row) for i in range(n)], headers={"X-Token": keys[name]})
        send("kalali", "one")
        send("karari", "two")
        send("friend", "one", actor="Valsur")           # the same session name as kalali's, someone else's
        (run,) = old.get("/api/runs").json()
        store = old.app.state.store
        store.fit_put("DEF|Kalali|Bat|Dagger|1|0", "h", 200, True, 200,
                      {"status": "estimate", "sources": ["friend\none\n0", "kalali\none\n0"]})
        store.saved_put("piece", "kalali\none~1\n", "x", {})
        merge = ["--db", db, "merge-accounts", "--from", "Kalali", "--into", "karari"]

        assert admin.main(merge) == 0                   # only shows it
        shown = capsys.readouterr().out
        assert "1 session(s), 8 rows, 1 run link(s)" in shown and "Nothing has changed" in shown
        assert len(old.get("/api/runs").json()) == 1 and not list(tmp_path.glob("*before-merge*"))

        assert admin.main(merge + ["--apply"]) == 0
        (copy,) = tmp_path.glob("*before-merge*")
        before = Store(str(copy))
        assert before.session_count("kalali", "one") == 8    # the copy is as it was
        before.close()
        assert old.get("/api/runs").json() == [] and old.get("/api/me").json()["account"] == "kalali"
        mine = new.get("/api/runs").json()
        assert sorted(r["session"] for r in mine) == ["one~1", "two~1"] and {r["uploader"] for r in mine} == {"karari"}
        assert next(r["slug"] for r in mine if r["session"] == "one~1") == run["slug"]       # links still work
        assert store.fit_get("DEF|Kalali|Bat|Dagger|1|0")["fit"]["sources"] == ["friend\none\n0", "karari\none\n0"]
        assert store.saved_get("piece", "kalali\none~1\n") is None
        assert [p["player"] for p in friend.get("/api/players").json()] == ["Valsur"]          # untouched


def test_accounts_that_cannot_be_merged_are_left_alone(tmp_path, capsys):
    from sortielog import admin
    from sortielog.store import Store
    db = str(tmp_path / "m.db")
    store = Store(db)
    for name in ("a_one", "b_two"):
        store.account_create(name, "x", name)
        store.insert([swing(i, session="same") for i in range(3)], name)
    run = lambda source, into: admin.main(["--db", db, "merge-accounts", "--from", source, "--into", into, "--apply"])
    for source, into, why in (("a_one", "b_two", "both have a session"), ("a_one", "a_one", "the same"),
                              ("nobody", "b_two", "nothing has been uploaded"), ("a_one", "typo", "no account")):
        assert run(source, into) == 1 and why in capsys.readouterr().err
    store.insert([swing(1, session="other")], "c_three")
    store.account_create("c_three", "x", "c_three")
    store.account_update("c_three", excluded=1)
    assert run("c_three", "b_two") == 1 and "left out" in capsys.readouterr().err
    assert store.session_count("a_one", "same") == 3 and not list(tmp_path.glob("*before-merge*"))
    store.close()


def test_players_delete_their_own_runs_and_characters_and_the_estimates_keep_the_hits(tmp_path):
    from sortielog.engine import deleted_characters, unnamed
    long_ago = time.time() - 86400
    with TestClient(make(tmp_path)) as mine, TestClient(mine.app) as friend, TestClient(mine.app) as watcher:
        keys = {name: client.post("/api/account/signup", json={"name": name, "password": "correct horse"}).json()["key"]
                for name, client in (("kalali", mine), ("friend", friend), ("watcher", watcher))}
        store = mine.app.state.store
        store.account_update("watcher", sees_all=1)
        def send(name, session, start, zones=("Tomb",), **row):
            rows = [swing(n * 10 + i, t=start + n * 100 + i, session=session, zone=zone, gear="g1", **row)
                    for n, zone in enumerate(zones) for i in range(8)]
            assert mine.post("/ingest", json=rows, headers={"X-Token": keys[name]}).status_code == 200
            return rows
        first = send("kalali", "one", long_ago, zones=("Tomb", "Sky", "Sea"))
        send("kalali", "two", long_ago + 2000)
        send("kalali", "alt", long_ago + 4000, actor="Mule")
        send("friend", "one", long_ago, actor="Valsur")
        runs = {r["session"]: r["slug"] for r in mine.get("/api/runs").json()}
        assert sorted(runs) == ["alt~1", "one~1", "one~2", "one~3", "two~1"]
        rows, edits, links = store._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], store.fit_revision(), dict(runs)
        delete = lambda client, *slugs: client.post("/api/runs/delete", json={"runs": list(slugs)})

        # Only their uploader's to delete, whoever else may see them.
        assert delete(watcher, runs["one~2"]).status_code == 403 and delete(friend, runs["one~2"]).status_code == 403
        assert TestClient(mine.app).post("/api/runs/delete", json={"runs": [runs["one~2"]]}).status_code == 401
        theirs = friend.get("/api/runs").json()[0]["slug"]
        assert delete(mine, runs["one~2"], theirs).status_code == 403      # and then none of them go
        assert delete(mine, "nope").status_code == 404 and delete(mine).status_code == 400
        assert len(mine.get("/api/runs").json()) == 5

        # The middle run of a session goes; the ones either side keep their links.
        store.answer_put("kalali", "one~2", "roll_plus", "x", None, "3")
        assert delete(mine, runs["one~2"]).json() == {"deleted": 1}
        left = {r["session"]: r["slug"] for r in mine.get("/api/runs").json()}
        assert left == {k: v for k, v in links.items() if k != "one~2"}
        assert len(watcher.get("/api/runs").json()) == 5                   # four of these and the friend's
        for client in (mine, watcher):
            assert client.get("/api/report/overview", params={"run": links["one~2"]}).status_code == 404
            assert client.get("/api/report/overview", params={"uploader": "kalali", "session": "one~2"}).status_code == 404
        assert mine.get("/api/report/overview", params={"run": links["one~3"]}).status_code == 200
        assert {r["zone"] for r in mine.get("/api/events", params={"session": "one"}).json()} == {"Tomb", "Sea"}
        assert {s["session"]: s["events"] for s in mine.get("/api/sessions").json()}["one"] == 16
        assert store.answers("kalali") == [] and sum(u["n"] for u in store.gear_usage("kalali", "Kalali")) == 24

        # Every row is still there for the estimates, nothing is refitted, and the same log sent again changes nothing.
        mine.post("/ingest", json=first, headers={"X-Token": keys["kalali"]})
        assert store._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == rows and store.fit_revision() == edits
        assert sum(n for _, _, n in store.session_sizes()) == rows and len(store.query(["melee"])) == rows
        assert len(mine.get("/api/runs").json()) == 4

        # A whole character: the other one stays, and so does someone else's.
        character = lambda client, player: client.post("/api/characters/delete", json={"player": player})
        assert character(mine, "Valsur").status_code == 404 and character(watcher, "Kalali").status_code == 404
        assert character(mine, "Kalali").json() == {"deleted": 3}
        assert mine.get("/api/me").json()["characters"] == ["Mule"]
        assert [s["session"] for s in mine.get("/api/sessions").json()] == ["alt"]
        assert [p["player"] for p in friend.get("/api/players").json()] == ["Valsur"]
        assert character(mine, "Kalali").json() == {"deleted": 0}

        # The public estimates still count its hits, without its name.
        assert deleted_characters(store) == {"Kalali"}
        found = {"def_fits": [{"player": "Kalali", "n": 9}, {"player": "Mule", "n": 2}],
                 "anomalies": [{"actions": [{"actor": "Kalali", "uploader": "kalali", "detail": "x"}]}]}
        assert unnamed(found, {"Kalali"}) == {
            "def_fits": [{"player": "(deleted)", "n": 9}, {"player": "Mule", "n": 2}],
            "anomalies": [{"actions": [{"actor": "(deleted)", "uploader": "(deleted)", "detail": "x"}]}]}
        text = mine.get("/api/analysis").text
        assert "Kalali" not in text and "kalali" not in text

        # Playing it again brings it back with the new run only; a run still going isn't deleted.
        send("kalali", "new", time.time() - 300)
        store.runs_kept = None                                             # (the list is reused for a few seconds)
        assert sorted(r["session"] for r in mine.get("/api/runs").json()) == ["alt~1", "new~1"]
        assert character(mine, "Kalali").status_code == 409
        assert "new~1" in {r["session"] for r in mine.get("/api/runs").json()}


def test_deleting_runs_leaves_them_out_of_benchmarks_but_not_of_the_fit(tmp_path):
    from sortielog.analysis import collect_digests
    from sortielog.engine import bench_sig
    from sortielog.store import Store
    store = Store(str(tmp_path / "b.db"))
    store.insert([swing(i, t=5.0 + i) for i in range(9)], "kalali")
    store.saved_put("bench", "kalali\ns", "9", [["Kalali", "Locus Dire Bat"]])
    store.saved_put("benchmarks", "kalali\nKalali", "old", [1])
    before, fitted = bench_sig(store, "kalali", "Kalali")[0], json.dumps(collect_digests(store)[0])
    store.saved_put("bench", "kalali\ns", "9", [["Kalali", "Locus Dire Bat"]])
    store.remove_runs("kalali", store.runs("kalali"))
    assert store.saved_get("benchmarks", "kalali\nKalali") is None and bench_sig(store, "kalali", "Kalali")[0] != before
    assert store.query(session="s", uploader="kalali", visible=True) == []
    assert json.dumps(collect_digests(store)[0]) == fitted
    store.close()
