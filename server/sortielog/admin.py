"""SortieLog maintenance commands. On the Pi run them inside the container, for example:

    docker compose exec sortielog python -m sortielog.admin weapons
    docker compose exec sortielog python -m sortielog.admin set-weapon --player Kalali --main-dmg 130 --sub-dmg 38
    docker compose exec sortielog python -m sortielog.admin locked
    docker compose exec sortielog python -m sortielog.admin unlock --target "Locus Dire Bat"
    docker compose exec sortielog python -m sortielog.admin set-level --run https://.../#/run/xYQtiSegRf2m --level 135
    docker compose exec sortielog python -m sortielog.admin split-run
    docker compose exec sortielog python -m sortielog.admin merge-accounts --from oldname --into newname

--run takes a run's link, or its player and id as the commands below list them
("kalali 20261130-201500~1"): you only see your own runs' links on the dashboard.

split-run splits a run that is really two: Temenos, out to Mhaura with nothing logged there, and
Temenos again, from an addon older than 0.9.4 (which logs each zone change). Without --run it
lists every player's runs with a long pause in them, the way a run that is really two looks
(a long break inside one run looks the same, so look before you split). With --run it lists
that run's pauses, and --at splits it at one of them.

merge-accounts moves everything uploaded under one account name to another, for one player who
ended up with two. It shows what would move and changes nothing unless you add --apply, which
copies the database first.

set-weapon fills in weapon DMG for rows uploaded by addons that didn't log it. By default it
only touches rows with no DMG yet; narrow it with --session or --from/--to (local time,
"2026-11-28 20:15") when you used different weapons at different times. Add --dry-run to
see how many rows would change first.
"""

import argparse
import os
import shutil
import sys
import time
from collections import defaultdict
from datetime import datetime

from .families import base_name
from .store import RUNS_SAVED, Store, fought
from .variants import LEVEL_ZONES

# Rows that name the monster they were about, for finding a run's monsters.
TARGET_KINDS = ["melee", "melee_miss", "ws", "ws_miss", "ws_other", "ranged", "ranged_miss", "party_melee",
                "party_damage", "party_taken", "party_action", "status_on", "status_off", "state"]
SET_BY_ADMIN = "(set by admin)"
RENEW_SECONDS = 1800   # a reading again this long after the last one, well inside the hour one reaches


def set_level(store, run, level, target=None, actor=SET_BY_ADMIN):
    """Says a Temenos or Apollyon run's monsters were at `level`, as if each had been /checked.
    For the whole run it's one 'mob_level' reading naming no monster, at the run's start: it holds
    until the session leaves the zone, so monsters logged after it was said take it too. With
    `target`, only monsters of that name: a reading just before each one's first row, and again
    wherever its id turns up after a while (ids are reused as monsters respawn, and a reading only
    reaches an hour). A /check logged by the addon wins over either. Readings set this way before,
    for the same monsters, are replaced; level None just takes them back. actor: whose word it is
    (an admin's, or the uploader's answer on the run page). run: see find_run.
    Returns (how many monsters it now covers, uploader, run id)."""
    uploader, run_id = find_run(store, run)
    session = run_id.partition("~")[0]
    rows = defaultdict(list)
    for row in store.run_rows(TARGET_KINDS, uploader, run_id):
        if (row.get("target_id") and row.get("t") is not None and LEVEL_ZONES.search(row.get("zone") or "")
                and (target is None or (row.get("target") or "").lower() == target.lower())):
            rows[row["target_id"]].append(row)
    if not rows:
        return 0, uploader, run_id
    every = [r for seen in rows.values() for r in seen]
    start, end = min(r["t"] for r in every), max(r["t"] for r in every)
    readings = []
    if target is None:
        first = min(every, key=lambda r: r["t"])
        readings.append({"kind": "mob_level", "t": start - 0.001, "zone": first["zone"], "session": session,
                         "actor": actor, "is_me": 0, "detail": str(level)})
    else:
        for mob, seen in rows.items():
            last = None
            for row in sorted(seen, key=lambda r: r["t"]):
                if last is None or row["t"] - last > RENEW_SECONDS:
                    readings.append({"kind": "mob_level", "t": row["t"] - 0.001, "zone": row["zone"], "session": session,
                                     "target": row["target"], "target_id": mob, "actor": actor, "is_me": 0,
                                     "detail": str(level)})
                    last = row["t"]
    with store._writing():
        if target is None:   # anything said for this run before, for all of it or for some of its monsters
            store._conn.execute("DELETE FROM events WHERE uploader = ? AND session = ? AND kind = 'mob_level' AND actor = ? "
                                "AND t BETWEEN ? AND ?", [uploader, session, actor, start - 1, end + 1])
        else:
            for mob in rows:
                store._conn.execute("DELETE FROM events WHERE uploader = ? AND session = ? AND kind = 'mob_level' "
                                    "AND target_id = ? AND actor = ?", [uploader, session, mob, actor])
        # Only this run's report pieces and digest are redone (and the fits): not every run's.
        store._session_edited(uploader, session)
        store._conn.commit()
    if level is not None:
        store.insert(readings, uploader)
    return len(rows), uploader, run_id


def find_run(store, run):
    """(uploader, run id) for a run's link (or the end of it), or for its uploader and id with a
    space between ("kalali 20261130-201500~1"), which needs no link: a player only sees their own."""
    uploader, _, run_id = run.strip().partition(" ")
    if run_id.strip():
        run_id = run_id.strip()
        session, _, part = run_id.partition("~")
        if part.isdigit() and any(r["session"] == run_id for r in store.runs(uploader, session)):
            return uploader, run_id
        raise SystemExit(f"{uploader} has no run {run_id!r}")
    found = store.run_for_slug(run.rstrip("/").rsplit("/", 1)[-1])
    if not found:
        raise SystemExit(f"no run has the link {run!r}")
    return found


SPLIT_GAP = 60      # pauses shorter than this aren't listed as places a run might split
SUSPECT_GAP = 120   # a run with a pause this long is listed as maybe two (see --min-pause)
GAP_KINDS = TARGET_KINDS + ["food", "gearset", "item", "mob_level", "note", "flag", "points", "party_buff", "party_job"]


def run_gaps(store, uploader, run_id, count=8, least=SPLIT_GAP):
    """([(start, seconds), ...], (first, last) or None): a run's longest pauses between rows,
    longest first, and when it starts and ends."""
    times = sorted(r["t"] for r in store.run_rows(GAP_KINDS, uploader, run_id) if r.get("t") is not None)
    gaps = sorted(((a, b - a) for a, b in zip(times, times[1:]) if b - a >= least), key=lambda g: -g[1])
    return gaps[:count], (times[0], times[-1]) if times else None


def paused_runs(store, least=SUSPECT_GAP, since=None, progress=None):
    """Every player's runs with a pause of `least` seconds or more, newest first: [(run, gaps)],
    run as Store.runs gives it, gaps its three longest. Only runs where something was fought, as
    the dashboard lists them. Each session is read once; only one with a pause is read again for
    its runs, and not even that when the dashboard's saved list of them is still current.
    progress: called with (sessions checked, of how many) as it goes."""
    sessions = [(u, s, rows) for u, s, rows, last in store.session_ends()
                if u is not None and s is not None and (since is None or (last or 0) >= since)]
    saved, revision, found = store.saved_all("runs"), store.fit_revision(), []
    for i, (uploader, session, rows) in enumerate(sessions):
        if progress:
            progress(i, len(sessions))
        pauses = store.run_pauses(uploader, session, GAP_KINDS, least)
        if not pauses:
            continue
        entry = saved.get(f"{uploader}\n{session}")   # as engine.runs_list saves it
        runs = entry[1] if entry and entry[0] == f"{RUNS_SAVED}:{rows}:{revision}" else store.runs(uploader, session)
        for run in runs:
            if run["session"] in pauses and fought(run) and (since is None or (run.get("last") or 0) >= since):
                found.append((run, pauses[run["session"]][:3]))
    found.sort(key=lambda f: -(f[0].get("last") or 0))
    return found


def _time(text):
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    raise SystemExit(f"can't read time {text!r}; use e.g. '2026-11-28 20:15'")


def merge_accounts(store, db, source, into, apply=False):
    """The merge-accounts command: says what would move and, with apply, backs up and moves it."""
    day = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else "?"
    plan = store.merge_plan(source, into)
    if plan["problems"]:
        for problem in plan["problems"]:
            print(f"can't merge: {problem}", file=sys.stderr)
        return 1
    print(f"{source} -> {into}: {len(plan['sessions'])} session(s), {plan['rows']:,} rows, "
          f"{plan['links']} run link(s), {plan['answers']} answer(s)")
    for s in plan["sessions"]:
        print(f"  {s['session'] or '?':16} {day(s['start'])} to {day(s['last'])}  {s['rows']:>7,} rows  {s['players'] or '-'}")
    if not apply:
        print("Nothing has changed. Add --apply to move them (the database is copied first).")
        return 0
    size = sum(os.path.getsize(db + end) for end in ("", "-wal") if os.path.exists(db + end))
    free = shutil.disk_usage(os.path.dirname(os.path.abspath(db))).free
    if free < size * 2:   # the copy, and room for the move itself
        print(f"can't merge: the copy needs about {size * 2 / 1e6:,.0f} MB free and there's {free / 1e6:,.0f} MB", file=sys.stderr)
        return 1
    copy = f"{db}.before-merge-{datetime.now():%Y%m%d-%H%M%S}"
    print(f"copying the database to {copy}...", flush=True)
    store.backup(copy)
    print("moving...", flush=True)
    try:
        moved = store.merge_accounts(source, into)
    except ValueError as err:
        print(f"can't merge: {err}", file=sys.stderr)
        return 1
    print(f"Moved {moved['rows']:,} rows to {into}. Run links still work. The reports are prepared again in the background, "
          "so a run can be slow to open at first.")
    print(f"Uploads sent with {source}'s key still go to {source}: check which key the addon uses.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="SortieLog maintenance commands")
    parser.add_argument("--db", default=os.environ.get("SORTIELOG_DB", "/data/sortielog.db"))
    commands = parser.add_subparsers(dest="command", required=True)

    weapons = commands.add_parser("weapons", help="show weapon DMG coverage per player and session")
    weapons.add_argument("--player")

    setw = commands.add_parser("set-weapon", help="fill in weapon DMG on existing rows")
    setw.add_argument("--player", help="character name (actor)")
    setw.add_argument("--uploader", help="key name the rows were uploaded with")
    setw.add_argument("--session", help="only this session (see the weapons command)")
    setw.add_argument("--from", dest="since", help="only rows at or after this local time")
    setw.add_argument("--to", dest="until", help="only rows before this local time")
    setw.add_argument("--main-dmg", type=int)
    setw.add_argument("--sub-dmg", type=int)
    setw.add_argument("--main-name", help="optional main weapon name, e.g. Mandau")
    setw.add_argument("--sub-name", help="optional off-hand weapon name")
    setw.add_argument("--overwrite", action="store_true", help="also replace DMG already on rows")
    setw.add_argument("--dry-run", action="store_true", help="only count the rows that would change")
    commands.add_parser("locked", help="list targets whose fits are locked")
    unlock = commands.add_parser("unlock", help="drop a target's cached fits so it's refit now")
    unlock.add_argument("--target", required=True, help='target as shown on the dashboard, e.g. "Aminon [hard]"')
    commands.add_parser("clear-cache", help="drop every cached fit and saved analysis (everything refits)")
    setf = commands.add_parser("set-family", help="say which family a monster belongs to (for the bestiary)")
    setf.add_argument("--target", required=True, help='monster name, e.g. "Degei"')
    setf.add_argument("--family", required=True, help='family to list it under, e.g. "Sortie bosses"')
    seta = commands.add_parser("set-ability-type", help="say what kind of damage a monster's ability does")
    seta.add_argument("--name", required=True, help='the ability, e.g. "Dread Dive"')
    seta.add_argument("--type", required=True, choices=["physical", "magic", "breath"])
    commands.add_parser("accounts", help="list accounts, and which have their data left out")
    setl = commands.add_parser("set-level", help="say what level a Temenos or Apollyon run's monsters were (as /check would)")
    setl.add_argument("--run", required=True, help="the run's link (or just the end of it, e.g. xYQtiSegRf2m)")
    setl.add_argument("--level", required=True, type=int, help="the level the run was set to, e.g. 135")
    setl.add_argument("--target", help="only monsters with this name (default: every monster in the run)")
    split = commands.add_parser("split-run", help="split a run that is really two (zoned out and back in, nothing logged between)")
    split.add_argument("--run", help='the run\'s link, or its player and id as listed ("kalali 20261130-201500~1"); '
                                     "without it, every player's runs with a long pause are listed")
    split.add_argument("--at", help='where to split, local time with seconds as listed, e.g. "2026-11-30 21:05:12" '
                                    "(without it, the run's longest pauses are listed)")
    split.add_argument("--dry-run", action="store_true",
                       help="with --at: show the runs the split would make, and change nothing")
    split.add_argument("--min-pause", type=float, default=SUSPECT_GAP / 60,
                       help="without --run: list runs with a pause of at least this many minutes (default 2)")
    split.add_argument("--since", help='without --run: only runs that ended at or after this local time, e.g. "2026-11-01"')
    merge = commands.add_parser("merge-accounts", help="move everything uploaded under one account name to another")
    merge.add_argument("--from", dest="source", required=True, help="the account name to empty")
    merge.add_argument("--into", required=True, help="the account name to keep")
    merge.add_argument("--apply", action="store_true", help="do it (without this, only show what would move)")
    for name, text in (("exclude-account", "leave an account's uploads out of the monster estimates"),
                       ("include-account", "use an account's uploads again"),
                       ("see-all", "let an account see every player's runs on the site, not just its own"),
                       ("see-own", "take that back: the account sees its own runs only")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--name", required=True, help="the account name")
    args = parser.parse_args(argv)

    store = Store(args.db)
    try:
        if args.command == "weapons":
            sql = ("SELECT actor, session, COUNT(*), SUM(main_dmg IS NOT NULL), "
                   "GROUP_CONCAT(DISTINCT main_dmg), GROUP_CONCAT(DISTINCT sub_dmg), MIN(t), MAX(t) "
                   "FROM events WHERE is_me = 1 AND kind IN ('melee', 'melee_miss', 'ws')")
            params = []
            if args.player:
                sql += " AND actor = ? COLLATE NOCASE"
                params.append(args.player)
            sql += " GROUP BY actor, session ORDER BY MIN(t)"
            print(f"{'player':12} {'session':16} {'from':16} {'to':6} {'rows':>6} {'with DMG':>8}  main / sub DMG")
            for actor, session, rows, with_dmg, mains, subs, start, end in store._conn.execute(sql, params):
                fmt = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else "-"
                print(f"{actor or '?':12} {session or '?':16} {fmt(start):16} {fmt(end)[-5:]:6} {rows:>6} {with_dmg or 0:>8}"
                      f"  {mains or '-'} / {subs or '-'}")
            return 0

        if args.command == "locked":
            rows = store.locked_fits()
            for key, n, locked_n, saved in rows:
                kind, player, target = key.split("|")[:3]
                when = datetime.fromtimestamp(saved).strftime("%Y-%m-%d %H:%M")
                print(f"{kind} {target} ({player}): locked at {locked_n} samples, {when}")
            if not rows:
                print("no locked targets")
            return 0
        if args.command == "merge-accounts":
            return merge_accounts(store, args.db, args.source.strip().lower(), args.into.strip().lower(), args.apply)
        if args.command == "set-level":
            count, uploader, run_id = set_level(store, args.run, args.level, args.target)
            if not count:
                print("no Temenos or Apollyon monsters in that run (or none with that name)")
            elif args.target:
                print(f"{count} {args.target} in {uploader}'s run {run_id} set to level {args.level}")
            else:
                print(f"{uploader}'s run {run_id} set to level {args.level}: the {count} monster{'s' if count != 1 else ''} "
                      "logged so far, and any logged later in the run")
            return 0
        if args.command == "split-run":
            fmt = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")
            if not args.run:
                if args.at:
                    parser.error("--at needs --run")
                if args.dry_run:
                    print("(listing only: nothing is split without --run and --at)", file=sys.stderr)
                started = [time.monotonic()]

                def progress(done, total):   # a word now and then on a big database, to stderr
                    if time.monotonic() - started[0] >= 5:
                        started[0] = time.monotonic()
                        print(f"checked {done} of {total} sessions...", file=sys.stderr, flush=True)

                found = paused_runs(store, args.min_pause * 60, _time(args.since), progress)
                for run, gaps in found:
                    pauses = ", ".join(f"{fmt(start)} for {seconds / 60:.1f} min" for start, seconds in gaps)
                    print(f'--run "{run["uploader"]} {run["session"]}"  {run.get("player") or "?"} in '
                          f'{"/".join(run["zones"]) or "?"}, {fmt(run["start"])} to {fmt(run["last"])[-8:]}: {pauses}')
                if found:
                    print("look at each before splitting: a long break inside one run looks the same. "
                          'Split one with --run "<player> <run id>" --at "<time>".')
                else:
                    print(f"no run has a pause of {args.min_pause:g} min or more")
                return 0
            uploader, run_id = find_run(store, args.run)
            gaps, span = run_gaps(store, uploader, run_id)
            if not args.at:
                if not gaps:
                    print(f"{uploader}'s run {run_id} has no pause of a minute or more")
                for start, seconds in gaps:
                    print(f"{fmt(start)}  nothing for {seconds / 60:.1f} min")
                if gaps:
                    print('split at one with --at "<time>" (it splits just after that time)')
                return 0
            at = _time(args.at)
            if not span or not span[0] < at < span[1]:
                print(f"{args.at} isn't inside {uploader}'s run {run_id}"
                      + (f" ({fmt(span[0])} to {fmt(span[1])})" if span else ""))
                return 1
            if args.dry_run:
                new, after = store.split_run(uploader, run_id, at + 1, dry_run=True)
                print(f"would split {uploader}'s run {run_id} after {args.at}; the session's runs would be:")
                for run in after:
                    if run["session"] in (run_id, new) or fought(run):
                        print(f'  {run["session"]:24} {"/".join(run["zones"]) or "?":24} {fmt(run["start"])} to '
                              f'{fmt(run["last"])[-8:]}  {run.get("swings") or 0} swings, {run.get("weapon_skills") or 0} '
                              f'weapon skills, {len(run["targets"])} monster{"" if len(run["targets"]) == 1 else "s"}{"  (new)" if run["session"] == new else ""}')
                print("nothing changed (--dry-run)")
                return 0
            new = store.split_run(uploader, run_id, at + 1)   # listed times drop the fraction of a second
            print(f"{uploader}'s run {run_id} now ends at {args.at}; what follows is run {new}. "
                  "Its report is worked out again when it's next opened.")
            return 0
        if args.command == "set-ability-type":
            store.saved_put("ability", args.name, "hand:0", {"type": args.type})
            print(f"{args.name} now counts as {args.type} damage")
            return 0
        if args.command == "accounts":
            rows = store._conn.execute("SELECT name, created, excluded, key_hash IS NOT NULL, sees_all FROM accounts ORDER BY name").fetchall()
            for name, created, excluded, has_key, everyone in rows:
                when = datetime.fromtimestamp(created).strftime("%Y-%m-%d") if created else "?"
                print(f"{name:20} since {when}{'' if has_key else '  (no upload key)'}{'  DATA LEFT OUT' if excluded else ''}"
                      f"{'  SEES EVERY RUN' if everyone else ''}")
            if not rows:
                print("no accounts")
            return 0
        if args.command in ("exclude-account", "include-account"):
            if not store.account(args.name.lower()):
                print(f"no account called {args.name}")
                return 1
            store.account_update(args.name.lower(), excluded=int(args.command == "exclude-account"))
            print(f"{args.name}'s uploads are now {'left out of' if args.command == 'exclude-account' else 'used in'} the monster estimates; "
                  "they're worked out again on the next refresh")
            return 0
        if args.command in ("see-all", "see-own"):
            if not store.account(args.name.lower()):
                print(f"no account called {args.name}: sign up as {args.name} on the site first")
                return 1
            store.account_update(args.name.lower(), sees_all=int(args.command == "see-all"))
            print(f"{args.name} now sees {'every player' + chr(39) + 's' if args.command == 'see-all' else 'only its own'} runs "
                  "(on its next page load; answering a run's questions stays its uploader's)")
            return 0
        if args.command == "set-family":
            store.saved_put("family", base_name(args.target), "", args.family)
            print(f"{base_name(args.target)} is now listed under {args.family}")
            return 0
        if args.command == "unlock":
            print(f"dropped {store.forget_fits(args.target)} cached fits for {args.target}; it refits on the next refresh")
            return 0
        if args.command == "clear-cache":
            store.forget_fits()
            print("cache cleared; everything refits on the next refresh")
            return 0

        if args.main_dmg is None and args.sub_dmg is None:
            parser.error("give --main-dmg and/or --sub-dmg")
        if not (args.player or args.uploader or args.session):
            parser.error("give --player, --uploader or --session so other players' rows aren't touched")
        changed = store.set_weapon(actor=args.player, uploader=args.uploader, session=args.session,
                                   since=_time(args.since), until=_time(args.until),
                                   main_dmg=args.main_dmg, sub_dmg=args.sub_dmg,
                                   main_weapon=args.main_name, sub_weapon=args.sub_name,
                                   overwrite=args.overwrite, dry_run=args.dry_run)
        verb = "would change" if args.dry_run else "changed"
        print(", ".join(f"{hand} hand: {count} rows {verb}" for hand, count in changed.items()) or "nothing to do")
        if not args.dry_run and any(changed.values()):
            print("The dashboard refits on its next refresh.")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
