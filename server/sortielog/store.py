import json
import re
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import contextmanager

from .foods import parse_food, split_food
from .gearsets import split_gearset, split_item
from .schema import COLUMNS, FLOAT_FIELDS, INT_FIELDS


def _sql_type(column):
    if column in INT_FIELDS:
        return "INTEGER"
    if column in FLOAT_FIELDS:
        return "REAL"
    return "TEXT"


# The addon's running totals: each is one row sent up to 30 s after its last hit (see _PARTS).
TALLY_KINDS = frozenset({"party_melee", "party_damage", "party_taken", "party_heal"})
# Sortie's Outer Ra'Kaznar comes in shards, [U1], [U2], [U3]: the same place and monsters, a
# copy opened when it's busy. Stored as one zone, "Outer Ra'Kaznar [U]", so a monster isn't split
# by the shard it was fought in. (Plain "Outer Ra'Kaznar" is the open field: another zone.)
SHARD = re.compile(r" \[U\d\]$")


def whole_zone(zone):
    """A zone's name with its shard taken off: "Outer Ra'Kaznar [U2]" -> "Outer Ra'Kaznar [U]"."""
    return SHARD.sub(" [U]", zone) if isinstance(zone, str) else zone


# How a session's runs are saved (engine.runs_list): bumped when what store.runs counts changes.
RUNS_SAVED = "fought"
RENUMBERING = "renumbering:"   # a run id's mark while a session's runs are numbered again


def fought(run):
    """Whether a run (as store.runs gives it) had a fight in it: your swings or weapon skills, the
    party's damage on a monster or damage taken from one, or your healing with a monster about
    (one you cast on, say). Healing alone isn't a fight: a Cure in Mhaura after a Sortie would
    list Mhaura as a run."""
    return bool(run.get("swings") or run.get("weapon_skills") or run.get("party") or (run.get("heals") and run.get("monsters")))


# Rows that aren't in a run their uploader deleted (store.remove_runs).
VISIBLE = ("NOT EXISTS (SELECT 1 FROM removed_runs r WHERE r.uploader = events.uploader AND r.session = events.session "
           "AND events.t BETWEEN r.start AND r.last)")


def removed(ranges, run):
    """Whether a run (as store.runs gives it) was deleted. ranges: store.removed_runs(). A run is
    told by when it starts, not its number: numbers move when a session's runs are split."""
    return any(start <= run["start"] < last or run["start"] == start
               for start, last in ranges.get((run["uploader"], run["session"].partition("~")[0]), ()) if run["start"] is not None)


class Store:
    """The database. Each thread reads through a connection of its own, so a long read never
    holds up anyone else (SQLite in WAL mode lets readers run alongside a writer). Writes in one
    process take turns on a lock; between processes (the web app and the engine) SQLite takes
    turns itself, waiting up to busy_timeout for the other's write to finish."""

    def __init__(self, path):
        self._path = path
        self._write = threading.Lock()
        self._local = threading.local()
        self._closed = False
        with self._writing():
            self._conn.execute("PRAGMA journal_mode=WAL")
            columns = ", ".join(f'"{c}" {_sql_type(c)}' for c in COLUMNS)
            self._conn.execute(
                f"CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, received REAL, uploader TEXT, {columns})")
            existing = {r[1] for r in self._conn.execute("PRAGMA table_info(events)")}
            for column in COLUMNS:   # databases from older versions lack newer columns
                if column not in existing:
                    self._conn.execute(f'ALTER TABLE events ADD COLUMN "{column}" {_sql_type(column)}')
            self._conn.execute("CREATE INDEX IF NOT EXISTS events_session ON events(session)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS events_kind_target ON events(kind, target)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS events_t ON events(t)")   # "the last few minutes" lookups
            # Retried uploads resend rows; (uploader, session, seq) identifies a row. NULL seq is never deduped.
            self._conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS events_dedupe ON events(uploader, session, seq)")
            # Bumped whenever stored rows are edited (not just added), so cached analyses refresh.
            self._conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER)")
            self._conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('revision', 0)")
            # Edits that touch one session's rows only (a run's level said after the fact): counted
            # per session, so only that session's report pieces and digest are redone, plus a total
            # ('edits') that makes the monster fits run again.
            self._conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('edits', 0)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS session_edits (uploader TEXT, session TEXT, value INTEGER, "
                               "PRIMARY KEY (uploader, session))")
            # Saved analyses (so a restart doesn't refit) and per-target fits (reused while their
            # data is unchanged, or while locked).
            self._conn.execute("CREATE TABLE IF NOT EXISTS analysis_cache (key TEXT PRIMARY KEY, count INTEGER, "
                               "revision INTEGER, saved REAL, result TEXT)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS fit_cache (key TEXT PRIMARY KEY, hash TEXT, n INTEGER, "
                               "locked INTEGER, locked_n INTEGER, saved REAL, fit TEXT)")
            # Things worked out from stored rows that stay true until those rows change: each
            # session's runs and each run's report. Kept here so they survive a restart.
            self._conn.execute("CREATE TABLE IF NOT EXISTS saved (kind TEXT, key TEXT, sig TEXT, saved REAL, "
                               "value TEXT, PRIMARY KEY (kind, key))")
            # Foods seen, with their stats parsed once from the item description the addon sends.
            self._conn.execute("CREATE TABLE IF NOT EXISTS foods (name TEXT PRIMARY KEY, text TEXT, stats TEXT, seen REAL)")
            # Gear: the game's text for each item seen in a set, and an index over the rows that say which set they were made in.
            self._conn.execute("CREATE TABLE IF NOT EXISTS items (name TEXT PRIMARY KEY, text TEXT, seen REAL)")
            # What a run's uploader told us that the logs can't show (a Corsair's Phantom Roll+, a
            # Geomancer's handbell): one answer per run, question and subject. Never trusted as
            # fact on its own: answers.py decides each time whether results or gear bear it out.
            self._conn.execute("CREATE TABLE IF NOT EXISTS answers (uploader TEXT, run TEXT, question TEXT, subject TEXT, "
                               "player TEXT, value TEXT, answered REAL, PRIMARY KEY (uploader, run, question, subject))")
            self._conn.execute("CREATE INDEX IF NOT EXISTS events_gear ON events(uploader, gear) WHERE gear IS NOT NULL")
            # Accounts, the browsers signed in to them, and the unguessable link each run is shared by.
            self._conn.execute("CREATE TABLE IF NOT EXISTS accounts (name TEXT PRIMARY KEY, password TEXT, key_hash TEXT, "
                               "created REAL, excluded INTEGER DEFAULT 0)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS accounts_key ON accounts(key_hash)")
            # An account an admin lets see every player's runs, not just its own (admin see-all).
            if "sees_all" not in {r[1] for r in self._conn.execute("PRAGMA table_info(accounts)")}:
                self._conn.execute("ALTER TABLE accounts ADD COLUMN sees_all INTEGER DEFAULT 0")
            self._conn.execute("CREATE TABLE IF NOT EXISTS web_sessions (hash TEXT PRIMARY KEY, account TEXT, expires REAL)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS run_slugs (slug TEXT PRIMARY KEY, uploader TEXT, run TEXT, "
                               "UNIQUE (uploader, run))")
            # Runs their uploader deleted. Their rows stay, for the monster estimates; the run, its
            # link and everything that's about the player leave them out.
            self._conn.execute("CREATE TABLE IF NOT EXISTS removed_runs (uploader TEXT, session TEXT, start REAL, last REAL, "
                               "removed REAL, PRIMARY KEY (uploader, session, start))")
            # The engine's work: what the web app asked for, and how far along it is. One row per
            # piece of work (kind, key), kept after it's done so asking again is an update.
            self._conn.execute("CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY, kind TEXT, key TEXT, args TEXT, "
                               "lane TEXT, state TEXT, again INTEGER DEFAULT 0, stage TEXT, fraction REAL DEFAULT 0, "
                               "units INTEGER, eta REAL, requested REAL, started REAL, updated REAL, finished REAL, "
                               "seconds REAL, error TEXT, UNIQUE (kind, key))")
            self._conn.execute("CREATE INDEX IF NOT EXISTS jobs_waiting ON jobs(state, lane, requested)")
            if "sig" not in {r[1] for r in self._conn.execute("PRAGMA table_info(jobs)")}:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN sig TEXT")
            # A session's rows by time, with what tells its runs apart (_part_ids) and its monsters
            # (target_counts), so neither has to read the rows. Takes the place of events_session_time.
            self._conn.execute("CREATE INDEX IF NOT EXISTS events_run ON events(uploader, session, t, id, zone, kind, target)")
            self._conn.execute("DROP INDEX IF EXISTS events_session_time")
            self._conn.commit()
        # Totals stored before this was fixed: put back in the zone they happened in, once.
        if self._conn.execute("SELECT 1 FROM meta WHERE key = 'tally_zones'").fetchone() is None:
            self.fix_tally_zones()
            with self._writing():
                self._conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('tally_zones', 1)")
        # Totals that fix put back in the zone before you zoned, though the addon said where you were.
        if self._conn.execute("SELECT 1 FROM meta WHERE key = 'logged_zones'").fetchone() is None:
            self.refix_logged_zones()
            with self._writing():
                self._conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('logged_zones', 1)")
        # Rows stored with their shard ("Outer Ra'Kaznar [U2]"): one zone, once.
        if self._conn.execute("SELECT 1 FROM meta WHERE key = 'whole_zones'").fetchone() is None:
            self.join_shards()
            with self._writing():
                self._conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('whole_zones', 1)")
        self.rejected = 0
        self._foods = self._items = None
        self._foods_read = self._items_read = 0.0

    @property
    def _conn(self):
        """This thread's connection, opened the first time it's needed."""
        conn = getattr(self._local, "conn", None)
        if self._closed:   # each thread closes its own: closing one another thread is using crashes SQLite
            if conn is not None:
                conn.close()
                self._local.conn = None
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        if conn is None:
            conn = sqlite3.connect(self._path, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = conn
        return conn

    @contextmanager
    def _writing(self):
        """Every write goes through here: one at a time in this process, committed at the end, and
        rolled back if it fails. Without the rollback, a write that fails (say "database is locked"
        while the other process writes) leaves this thread's connection inside its transaction:
        every later write on the thread then fails ("cannot start a transaction within a
        transaction"), and the open transaction holds up the other process's writes too."""
        with self._write:
            conn = self._conn
            if conn.in_transaction:   # left open by a write from before this guard: start clean
                conn.rollback()
            try:
                yield conn
                conn.commit()   # a no-op when the block already committed
            except BaseException:
                conn.rollback()
                raise

    def insert(self, rows, uploader):
        rows = [dict(r, zone=whole_zone(r["zone"])) if SHARD.search(str(r.get("zone") or "")) else r
                for r in rows if r.get("kind")]
        if not rows:
            return 0
        names = ", ".join(["received", "uploader"] + [f'"{c}"' for c in COLUMNS])
        placeholders = ", ".join("?" for _ in range(len(COLUMNS) + 2))
        now = time.time()
        values = [[now, uploader] + [r.get(c) for c in COLUMNS] for r in rows]
        with self._writing():
            before = self._conn.total_changes
            last = self._conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
            self._conn.executemany(f"INSERT OR IGNORE INTO events ({names}) VALUES ({placeholders})", values)
            self._conn.commit()
            added = self._conn.total_changes - before
        if added and any(r.get("kind") in TALLY_KINDS for r in rows):
            self.fix_tally_zones(after_id=last)
        for row in rows:
            if row.get("kind") == "food" and row.get("detail"):
                self.food_seen(*split_food(row["detail"]))
            elif row.get("kind") == "item" and row.get("detail"):
                self.item_seen(*split_item(row["detail"]))
        return added

    def fix_tally_zones(self, after_id=0):
        """Puts the addon's running totals in the zone they happened in. Before addon 0.9.3 a total
        still open when you zoned was sent with the new zone: damage taken in Temenos's last
        seconds came up as Mhaura, which split the run, made the monster look like it lived in two
        zones and lost the level a Temenos run set. A total's time is its last hit, so its zone is
        that of the session's last other row at or before it. Each session changed counts as
        edited, so only its digest, run and report pieces are worked out again.

        A 'zone' row the addon sent (0.9.4 on) counts as the zone from its time on: a total from
        healing in Mhaura after a Sortie stays in Mhaura, not the Sortie before it. One this puts
        in (no seq) doesn't: it's where a total was sent from, not where you were.

        The zone it was sent with isn't thrown away: it's the only sign you left. Temenos, a minute
        in Mhaura with nothing else logged, and Temenos again would otherwise be one run. So where
        totals sent from another zone are moved, a 'zone' row (as addon 0.9.4 logs) goes in where
        you zoned: after everything sent before them, before anything sent after.
        Returns how many totals moved."""
        tally = ", ".join(f"'{k}'" for k in sorted(TALLY_KINDS))
        moved = self._conn.execute(
            f"SELECT id, uploader, session, seq, zone, fixed FROM (SELECT id, uploader, session, seq, zone, "
            f"(SELECT e2.zone FROM events e2 WHERE e2.uploader IS events.uploader AND e2.session IS events.session "
            f"AND e2.kind NOT IN ({tally}) AND NOT (e2.kind = 'zone' AND e2.seq IS NULL) AND e2.zone IS NOT NULL AND e2.t <= events.t "
            f"ORDER BY e2.t DESC, e2.id DESC LIMIT 1) AS fixed "
            f"FROM events WHERE id > ? AND kind IN ({tally}) AND t IS NOT NULL) WHERE fixed IS NOT NULL AND fixed IS NOT zone",
            [after_id]).fetchall()
        if not moved:
            return 0
        with self._writing():
            self._zoned_markers(moved, tally)
            self._conn.executemany("UPDATE events SET zone = ? WHERE id = ?", [(fixed, row[0]) for *row, fixed in moved])
            for uploader, session in {(row[1], row[2]) for row in moved}:
                self._session_edited(uploader, session)
        return len(moved)

    def refix_logged_zones(self):
        """Undoes what fix_tally_zones got wrong in sessions from addon 0.9.4 on, which log every
        zone change ('zone' rows with a seq). It read the zone from the rows before a total but
        skipped 'zone' rows, so healing done in Mhaura after a Sortie was moved into the Sortie,
        and a 'zone' row put in where it was sent from, starting a run that was nothing but that.
        In those sessions each total is put in the zone the addon said you were in at its time,
        the rows fix_tally_zones put in (no seq) are taken out, and the session's later runs keep
        their links and answers. Returns how many sessions changed."""
        changed = 0
        for uploader, session in self._conn.execute(
                "SELECT DISTINCT uploader, session FROM events WHERE kind = 'zone' AND seq IS NOT NULL").fetchall():
            where, key = "uploader IS ? AND session IS ?", [uploader, session]
            rows = self._conn.execute(f"SELECT id, kind, zone, seq FROM events WHERE {where} ORDER BY t, id", key).fetchall()
            current, moves, markers = None, [], []
            for id_, kind, zone, seq in rows:
                if kind in TALLY_KINDS:
                    if current is not None and zone != current:
                        moves.append((current, id_))
                elif kind == "zone" and seq is None:
                    markers.append(id_)
                elif zone is not None:
                    current = zone
            if not moves and not markers:
                continue
            with self._writing():
                first = self._first_rows(where, key, markers)   # {run part: its first row}, before
                self._conn.executemany("UPDATE events SET zone = ? WHERE id = ?", moves)
                self._conn.executemany("DELETE FROM events WHERE id = ?", [(m,) for m in markers])
                part_of = dict(self._conn.execute(self._numbered_parts(where, "SELECT id, part FROM numbered"), key).fetchall())
                self._renumber_runs(uploader, session, {old: part_of[row] for old, row in first.items()})
                self._session_edited(uploader, session)
            changed += 1
        return changed

    def join_shards(self):
        """Stores every shard's rows under the one zone (see whole_zone). Going from one shard to
        another was a zone change, and so a new run: an addon from 0.9.4 on logged it ('zone'
        rows), and for older ones a 'zone' row is put in where it happened, so those stay two runs.
        Returns how many sessions changed."""
        sessions = self._conn.execute("SELECT DISTINCT uploader, session FROM events WHERE zone LIKE '% [U_]'").fetchall()
        changed = 0
        with self._writing():
            for uploader, session in sessions:
                rows = self._conn.execute("SELECT id, t, kind, zone FROM events WHERE uploader IS ? AND session IS ? "
                                          "ORDER BY t, id", [uploader, session]).fetchall()
                last, marks = None, []
                for _, t, kind, zone in rows:
                    if kind in TALLY_KINDS or zone is None:
                        continue
                    if kind != "zone" and last is not None and t is not None and SHARD.search(zone) \
                            and SHARD.search(last) and zone != last:
                        marks.append((time.time(), uploader, session, t - 0.001, whole_zone(zone)))
                    last = zone
                self._conn.executemany("INSERT INTO events (received, uploader, session, t, zone, kind, is_me) "
                                       "VALUES (?, ?, ?, ?, ?, 'zone', 0)", marks)
                for zone in {z for *_, z in rows if z and SHARD.search(z)}:
                    self._conn.execute("UPDATE events SET zone = ? WHERE uploader IS ? AND session IS ? AND zone = ?",
                                       [whole_zone(zone), uploader, session, zone])
                self._session_edited(uploader, session)
                changed += 1
        return changed

    def _numbered_parts(self, where, select):
        """SQL numbering a session's rows by run (`part`), as runs() does; select reads `numbered`."""
        numbered = self._PARTS[:self._PARTS.index(", parts AS")] + " "
        return numbered.format(where="WHERE " + where, columns="id, t, zone, uploader, session, kind") + select

    def _first_rows(self, where, key, leaving):
        """{part: id of its first row not in `leaving`} for one session's runs."""
        first = {}
        for id_, part in self._conn.execute(self._numbered_parts(where, "SELECT id, part FROM numbered ORDER BY t, id"), key):
            if id_ not in leaving:
                first.setdefault(part, id_)
        return first

    def _renumber_runs(self, uploader, session, moved):
        """Gives a session's run links and answers their runs' new numbers. moved: {old part: new
        part}; a run not in it is gone (nothing but a row taken out), and so are its link and
        answers. Two runs that became one keep the first's. Call inside _writing()."""
        for table in ("run_slugs", "answers"):
            runs = [old for (old,) in self._conn.execute(f"SELECT DISTINCT run FROM {table} WHERE uploader = ?", [uploader])
                    if old.partition("~")[0] == session and old.partition("~")[2].isdigit()]
            for old in runs:
                new = moved.get(int(old.partition("~")[2]))
                if new is None:
                    self._conn.execute(f"DELETE FROM {table} WHERE uploader = ? AND run = ?", [uploader, old])
                else:   # a mark first, so no two runs ever share a number on the way
                    self._conn.execute(f"UPDATE OR IGNORE {table} SET run = ? WHERE uploader = ? AND run = ?",
                                       [f"{RENUMBERING}{session}~{new}", uploader, old])
            self._conn.execute(f"DELETE FROM {table} WHERE uploader = ? AND run LIKE ?", [uploader, f"{session}~%"])
            self._conn.execute(f"UPDATE {table} SET run = substr(run, ?) WHERE uploader = ? AND run LIKE ?",
                               [len(RENUMBERING) + 1, uploader, f"{RENUMBERING}{session}~%"])

    def _zoned_markers(self, moved, tally):
        """The 'zone' rows fix_tally_zones puts in, one where each batch of moved totals was sent.
        A batch is the totals sent after the same row of another kind (by seq: the order the addon
        sent them in), from the same zone. Its 'zone' row goes just after the latest time of
        anything sent up to the batch's end. A batch that came in two uploads keeps one row, at
        the later time. Call inside _writing()."""
        batches = {}
        for _, uploader, session, seq, sent, _ in moved:
            if seq is None or sent is None:
                continue
            before = self._conn.execute(
                f"SELECT MAX(seq) FROM events WHERE uploader IS ? AND session IS ? AND kind NOT IN ({tally}, 'zone') "
                f"AND seq < ?", [uploader, session, seq]).fetchone()[0]
            key = (uploader, session, before, sent)
            batches[key] = max(batches.get(key, seq), seq)
        for (uploader, session, before, sent), last in batches.items():
            where = "uploader IS ? AND session IS ?"
            at = self._conn.execute(f"SELECT MAX(t) FROM events WHERE {where} AND seq <= ?",
                                    [uploader, session, last]).fetchone()[0]
            if at is None:
                continue
            start = self._conn.execute(f"SELECT t FROM events WHERE {where} AND seq = ?", [uploader, session, before]
                                       ).fetchone() if before is not None else None
            end = self._conn.execute(f"SELECT MIN(t) FROM events WHERE {where} AND kind NOT IN ({tally}, 'zone') AND seq > ?",
                                     [uploader, session, last]).fetchone()[0]
            gap = [uploader, session, start[0] if start else -1e18, end if end is not None else 1e18]
            earlier = self._conn.execute(f"SELECT MAX(t) FROM events WHERE {where} AND kind = 'zone' AND seq IS NULL "
                                         "AND t > ? AND t < ?", gap).fetchone()[0]
            self._conn.execute(f"DELETE FROM events WHERE {where} AND kind = 'zone' AND seq IS NULL AND t > ? AND t < ?", gap)
            self._conn.execute("INSERT INTO events (received, uploader, session, t, zone, kind, is_me) "
                               "VALUES (?, ?, ?, ?, ?, 'zone', 0)",
                               [time.time(), uploader, session, max(at + 0.001, earlier or at), sent])

    def food_seen(self, name, text):
        """Keeps a food's stats the first time it's seen (or once its description first arrives)."""
        known = self.foods().get(name)
        if known is not None and (known["text"] or not text):
            return
        with self._writing():
            self._conn.execute("INSERT OR REPLACE INTO foods VALUES (?, ?, ?, ?)",
                               [name, text, json.dumps(parse_food(text)), time.time()])
            self._conn.commit()
        self._foods = None

    def item_seen(self, name, text):
        """Keeps an item's text the first time it's seen (or once its text first arrives)."""
        if not name or (name in self.items() and (self.items()[name] or not text)):
            return
        with self._writing():
            self._conn.execute("INSERT OR REPLACE INTO items VALUES (?, ?, ?)", [name, text, time.time()])
            self._conn.commit()
        self._items = None

    def items(self):
        """{item name: the game's text for it}. Kept, and read again every 10 s."""
        if self._items is None or time.time() - self._items_read > 10:   # another process may have added some
            self._items_read = time.time()
            self._items = dict(self._conn.execute("SELECT name, text FROM items").fetchall())
        return self._items

    def gear_pieces(self, uploader):
        """{signature: {slot: item name}} for every set this uploader's addon has described."""
        rows = self._conn.execute("SELECT detail FROM events WHERE kind = 'gearset' AND uploader = ? ORDER BY id", [uploader]).fetchall()
        return dict(split_gearset(detail) for (detail,) in rows if detail)

    def gear_usage(self, uploader, player=None):
        """How often each set was used for what (deleted runs aside), and the Attack in it under each set of buffs."""
        sql = ("SELECT job, gear, CASE WHEN kind = 'ws' THEN 'ws' ELSE 'melee' END AS kind, CASE WHEN kind = 'ws' THEN ws END AS ws, "
               "buffs, COUNT(*) AS n, AVG(attack) AS attack, MAX(t) AS last FROM events "
               "WHERE uploader = ? AND gear IS NOT NULL AND is_me = 1 AND kind IN ('melee', 'melee_miss', 'ws') AND "
               + VISIBLE + (" AND actor = ?" if player else "") + " GROUP BY job, gear, 3, 4, buffs")
        return [dict(r) for r in self._conn.execute(sql, [uploader] + ([player] if player else [])).fetchall()]

    def foods(self):
        """{name: {"text", "stats"}} for every food seen. Kept, and read again every 10 s."""
        if self._foods is None or time.time() - self._foods_read > 10:
            self._foods_read = time.time()
            rows = self._conn.execute("SELECT name, text, stats FROM foods").fetchall()
            self._foods = {name: {"text": text, "stats": json.loads(stats)} for name, text, stats in rows}
        return self._foods

    def query(self, kinds=None, target=None, session=None, since=None, after_id=None, limit=None,
              newest_first=False, uploader=None, visible=False):
        """Stored rows. visible: leave out the runs their uploader deleted."""
        clauses, params = [VISIBLE] if visible else [], []
        if kinds:
            clauses.append("kind IN (%s)" % ", ".join("?" for _ in kinds))
            params.extend(kinds)
        for column, value in (("target", target), ("session", session), ("uploader", uploader)):
            if value:
                clauses.append(f"{column} = ?")
                params.append(value)
        if since is not None:
            clauses.append("t >= ?")
            params.append(since)
        if after_id is not None:
            clauses.append("id > ?")
            params.append(after_id)
        sql = "SELECT * FROM events"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC" if newest_first else " ORDER BY id"
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def sessions(self, uploader=None):
        sql = ("SELECT session, uploader, COUNT(*) AS events, MIN(t) AS start, MAX(t) AS last, "
               "GROUP_CONCAT(DISTINCT target) AS targets FROM events WHERE " + VISIBLE)
        params = []
        if uploader:
            sql += " AND uploader = ?"
            params.append(uploader)
        sql += " GROUP BY session, uploader ORDER BY MAX(t) DESC"
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # A run is one stretch of a session in one zone: changing zone starts a new run, so a Sortie,
    # the walk back and an Odyssey in the same play session are three runs. Worked out from the
    # stored rows, so it needs nothing from the addon. `part` counts the stretches from 1.
    #
    # A 'zone' row (addon 0.9.4 logs one each time you zone; the server puts one in for older
    # addons, see fix_tally_zones, and `admin split-run` for a run that has neither) always starts
    # a stretch, even back into the same zone: two Temenos runs with nothing logged in Mhaura
    # between them are still two runs.
    #
    # The addon's running totals (TALLY_KINDS) are sent up to 30 s after their last hit, and before
    # addon 0.9.3 with the zone you were in by then: damage taken in Temenos's last seconds came up
    # as Mhaura. So a total never starts a stretch; it joins the one its time falls in (compared
    # among the other rows only), and `part_zone` is that stretch's zone, which run_rows gives it.
    _TALLY_SQL = "kind IN ('party_melee', 'party_damage', 'party_taken', 'party_heal')"
    _PARTS = ("WITH marked AS (SELECT {columns}, CASE WHEN " + _TALLY_SQL + " THEN 0 "
              "WHEN kind = 'zone' THEN CASE WHEN LAG(id) OVER w IS NULL THEN 0 ELSE 1 END "
              "WHEN zone IS NOT NULL AND LAG(zone) OVER w IS NOT NULL "
              "AND zone <> LAG(zone) OVER w THEN 1 ELSE 0 END AS changed FROM events {where} "
              "WINDOW w AS (PARTITION BY uploader, session, " + _TALLY_SQL + " ORDER BY t, id)), "
              "numbered AS (SELECT *, 1 + SUM(changed) OVER (PARTITION BY uploader, session ORDER BY t, id) AS part FROM marked), "
              "parts AS (SELECT *, FIRST_VALUE(zone) OVER (PARTITION BY uploader, session, part "
              "ORDER BY " + _TALLY_SQL + ", zone IS NULL, t, id) AS part_zone FROM numbered) ")

    def players(self, runs=None):
        """Each character seen uploading its own hits, most recent first."""
        sql = ("SELECT uploader, actor AS player, MAX(t) AS last, COUNT(*) AS events "
               "FROM events WHERE is_me = 1 AND actor IS NOT NULL GROUP BY uploader, actor ORDER BY MAX(t) DESC")
        found = [dict(r) for r in self._conn.execute(sql).fetchall()]
        runs = self.runs() if runs is None else runs
        for player in found:
            player["runs"] = sum(1 for r in runs if r["uploader"] == player["uploader"] and r["player"] == player["player"])
        return found

    def runs(self, uploader=None, session=None):
        """Runs (a session, split at zone changes): who, where, when, and what they fought.
        `session` in the result is the run's id, "<session>~<part>"."""
        clauses, params = [], []
        for column, value in (("uploader", uploader), ("session", session)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        sql = (self._PARTS.format(where="WHERE " + " AND ".join(clauses) if clauses else "",
                                  columns="id, t, session, uploader, zone, is_me, kind, actor, job, target, target_id") +
               "SELECT session || '~' || part AS session, uploader, MAX(CASE WHEN is_me = 1 THEN actor END) AS player, "
               "MIN(t) AS start, MAX(t) AS last, SUM(CASE WHEN is_me = 1 AND kind = 'ws' THEN 1 ELSE 0 END) AS weapon_skills, "
               "SUM(CASE WHEN is_me = 1 AND kind IN ('melee', 'melee_miss') THEN 1 ELSE 0 END) AS swings, "
               "SUM(CASE WHEN is_me = 1 AND kind = 'party_heal' THEN 1 ELSE 0 END) AS heals, "
               "SUM(CASE WHEN kind IN ('ws', 'party_melee', 'party_damage', 'party_taken') THEN 1 ELSE 0 END) AS party, "
               "COUNT(DISTINCT target_id) AS monsters, GROUP_CONCAT(DISTINCT part_zone) AS zones, GROUP_CONCAT(DISTINCT CASE WHEN is_me = 1 THEN job END) AS jobs, "
               "GROUP_CONCAT(DISTINCT CASE WHEN (is_me = 1 AND kind IN ('ws', 'melee', 'melee_miss', 'state')) "
               "OR kind IN ('ws', 'party_melee', 'party_damage') THEN target END) AS targets FROM parts GROUP BY parts.session, uploader, part "
               "HAVING MAX(is_me) = 1 ORDER BY MAX(t) DESC")
        rows = [dict(r) for r in self._conn.execute(sql, params).fetchall()]
        for row in rows:
            for column in ("zones", "jobs", "targets"):
                row[column] = [x for x in (row[column] or "").split(",") if x]
        return rows

    def run_rows(self, kinds, uploader, run):
        """The rows of one run. run: "<session>~<part>", or a bare session for all of it."""
        session, _, part = run.partition("~")
        if not part.isdigit():
            return self.query(kinds, session=session, uploader=uploader)
        ids, part_zone = self._part_ids(kinds, uploader, session, int(part))
        rows = self.rows_by_id(ids)
        for row in rows:
            if part_zone and row["kind"] in TALLY_KINDS:   # sent after you zoned, with the new zone
                row["zone"] = part_zone
        return rows

    def run_ids(self, kinds, uploader, run):
        """The ids of run_rows(kinds, uploader, run), in the same order, without reading the rows:
        enough to tell which of a run's rows are new since it was last read."""
        session, _, part = run.partition("~")
        if part.isdigit():
            return self._part_ids(kinds, uploader, session, int(part))[0]
        marks = ", ".join("?" for _ in kinds)
        return [r[0] for r in self._conn.execute(
            f"SELECT id FROM events WHERE session = ? AND uploader = ? AND kind IN ({marks}) ORDER BY id",
            [session, uploader] + list(kinds)).fetchall()]

    def _part_ids(self, kinds, uploader, session, part):
        """(ids of these kinds of rows in one run of a session, in id order; the run's zone), by
        the same rules as _PARTS. That SQL sorts the whole session several times over, which took
        a Pi 12 s on a 37,000-row session however few rows were wanted. This goes through the
        session once, in time order, reading only the events_run index."""
        kinds, ids = frozenset(kinds), []
        number, before, zone_before = 1, False, None   # the run being read; the last row that isn't a total
        zone = tally_zone = None
        plain = False
        for id_, row_zone, kind in self._conn.execute(
                "SELECT id, zone, kind FROM events WHERE uploader = ? AND session = ? ORDER BY t, id", [uploader, session]):
            tally = kind in TALLY_KINDS
            if not tally:
                if before and (kind == "zone" or (row_zone is not None and zone_before is not None and row_zone != zone_before)):
                    number += 1
                    if number > part:
                        break
                before, zone_before = True, row_zone
            if number != part:
                continue
            if tally:
                tally_zone = row_zone if tally_zone is None else tally_zone
            else:
                plain, zone = True, row_zone if zone is None else zone
            if kind in kinds:
                ids.append(id_)
        return sorted(ids), zone if plain else tally_zone

    def rows_by_id(self, ids):
        """The rows with these ids, in id order."""
        out = []
        for start in range(0, len(ids), 500):
            chunk = list(ids[start:start + 500])
            out += [dict(r) for r in self._conn.execute(
                "SELECT * FROM events WHERE id IN (%s)" % ", ".join("?" for _ in chunk), chunk).fetchall()]
        return sorted(out, key=lambda r: r["id"])

    # ---- accounts

    def account(self, name):
        row = self._conn.execute("SELECT name, password, key_hash, created, excluded, sees_all FROM accounts WHERE name = ?",
                                 [name]).fetchone()
        return dict(row) if row else None

    def account_create(self, name, password_hash, key_hash):
        """False if the name is taken."""
        with self._writing():
            before = self._conn.total_changes
            self._conn.execute("INSERT OR IGNORE INTO accounts (name, password, key_hash, created, excluded) VALUES (?, ?, ?, ?, 0)",
                               [name, password_hash, key_hash, time.time()])
            self._conn.commit()
            return self._conn.total_changes > before

    def account_update(self, name, **fields):
        allowed = {k: v for k, v in fields.items() if k in ("password", "key_hash", "excluded", "sees_all")}
        with self._writing():
            self._conn.execute("UPDATE accounts SET " + ", ".join(f"{k} = ?" for k in allowed) + " WHERE name = ?",
                               list(allowed.values()) + [name])
            if "excluded" in allowed:   # the fits have to be worked out again without (or with) this account
                self._conn.execute("UPDATE meta SET value = value + 1 WHERE key = 'revision'")
            self._conn.commit()

    def account_for_key(self, key_hash):
        row = self._conn.execute("SELECT name FROM accounts WHERE key_hash = ?", [key_hash]).fetchone()
        return row[0] if row else None

    def excluded_accounts(self):
        return {r[0] for r in self._conn.execute("SELECT name FROM accounts WHERE excluded = 1").fetchall()}

    # What's saved under an account's name ("<name>\n..."), all worked out again from its rows when missing.
    _SAVED_BY_ACCOUNT = ("runs", "digest", "bench", "piece", "benchmarks", "loadouts")

    def merge_plan(self, source, into):
        """What merge_accounts(source, into) would move, and why it can't ("problems", empty when it can)."""
        sessions = [dict(r) for r in self._conn.execute(
            "SELECT session, COUNT(*) AS rows, MIN(t) AS start, MAX(t) AS last, "
            "GROUP_CONCAT(DISTINCT CASE WHEN is_me = 1 THEN actor END) AS players "
            "FROM events WHERE uploader = ? GROUP BY session ORDER BY MIN(t)", [source]).fetchall()]
        count = lambda table: self._conn.execute(f"SELECT COUNT(*) FROM {table} WHERE uploader = ?", [source]).fetchone()[0]
        runs_of = lambda name: {r[0] for table in ("events", "run_slugs", "answers", "session_edits") for r in self._conn.execute(
            f"SELECT DISTINCT {'session' if table in ('events', 'session_edits') else 'run'} FROM {table} WHERE uploader = ?", [name])}
        base = lambda names: {(name or "").partition("~")[0] for name in names}
        problems = []
        if source == into:
            problems.append("both names are the same")
        if not sessions:
            problems.append(f"nothing has been uploaded as {source}")
        target = self.account(into)
        if target is None and not self.uploader_exists(into):
            problems.append(f"there is no account or uploads named {into}")
        both = base(runs_of(source)) & base(runs_of(into)) if source != into else set()
        if both:
            problems.append(f"both have a session named {', '.join(sorted(both))}")
        if bool((self.account(source) or {}).get("excluded")) != bool((target or {}).get("excluded")):
            problems.append("one of them is left out of the monster estimates and the other isn't (see exclude-account)")
        return {"sessions": sessions, "rows": sum(s["rows"] for s in sessions), "links": count("run_slugs"),
                "answers": count("answers"), "problems": problems}

    def merge_accounts(self, source, into):
        """Moves everything uploaded as `source` to `into`: rows, run links and answers. All of it
        or nothing. The source account itself (its sign-in and key) stays, with nothing in it.
        Returns merge_plan's account of what moved; raises ValueError if it can't be done."""
        with self._writing() as conn:
            conn.execute("BEGIN IMMEDIATE")   # so nothing arrives between the check and the move
            plan = self.merge_plan(source, into)
            if plan["problems"]:
                raise ValueError("; ".join(plan["problems"]))
            for table in ("events", "run_slugs", "answers", "session_edits", "removed_runs"):
                conn.execute(f"UPDATE {table} SET uploader = ? WHERE uploader = ?", [into, source])
            # Stored fits remember the runs they were made from, by account: left as they were, those
            # runs would look like new ones and a fit would be checked against its own hits.
            mine = f"{source}\n"
            for key, text in conn.execute("SELECT key, fit FROM fit_cache").fetchall():
                fit = json.loads(text)
                sources = fit.get("sources") or []
                if any(s.startswith(mine) for s in sources):
                    fit["sources"] = sorted({f"{into}\n{s[len(mine):]}" if s.startswith(mine) else s for s in sources})
                    conn.execute("UPDATE fit_cache SET fit = ? WHERE key = ?", [json.dumps(fit), key])
            conn.execute("DELETE FROM saved WHERE kind IN (%s) AND substr(key, 1, ?) = ?"
                         % ", ".join("?" for _ in self._SAVED_BY_ACCOUNT), [*self._SAVED_BY_ACCOUNT, len(mine), mine])
            conn.execute("DELETE FROM jobs WHERE substr(key, 1, ?) = ?", [len(mine), mine])
            conn.execute("UPDATE meta SET value = value + 1 WHERE key = 'edits'")   # the run list and fits look again
            self._runs_changed()
        return plan

    def _runs_changed(self):
        """Notes that a run list kept from before is wrong, not just old. Call inside _writing()."""
        self._conn.execute("INSERT INTO meta (key, value) VALUES ('runs_changed', 1) ON CONFLICT (key) DO UPDATE SET value = value + 1")

    def runs_changed(self):
        """How many times accounts were merged or runs deleted."""
        row = self._conn.execute("SELECT value FROM meta WHERE key = 'runs_changed'").fetchone()
        return row[0] if row else 0

    def removed_runs(self):
        """{(uploader, session): [(start, last), ...]} of the runs their uploader deleted."""
        found = defaultdict(list)
        for uploader, session, start, last in self._conn.execute("SELECT uploader, session, start, last FROM removed_runs"):
            found[(uploader, session)].append((start, last))
        return found

    def remove_runs(self, uploader, runs):
        """Deletes runs (as runs() gives them) from their uploader's history: the runs, their links
        and answers, and what's saved about them. Their rows stay and the estimates still count
        them, so nothing is fitted again, and uploading the same log again doesn't bring them back."""
        with self._writing() as conn:
            for run in runs:
                session, name = run["session"].partition("~")[0], run["session"]
                conn.execute("INSERT OR REPLACE INTO removed_runs VALUES (?, ?, ?, ?, ?)",
                             [uploader, session, run["start"], run["last"], time.time()])
                for table in ("run_slugs", "answers"):
                    conn.execute(f"DELETE FROM {table} WHERE uploader = ? AND run = ?", [uploader, name])
                pieces = f"{uploader}\n{name}\n"
                conn.execute("DELETE FROM saved WHERE kind = 'piece' AND substr(key, 1, ?) = ?", [len(pieces), pieces])
            mine = f"{uploader}\n"
            conn.execute("DELETE FROM saved WHERE kind IN ('benchmarks', 'loadouts') AND substr(key, 1, ?) = ?", [len(mine), mine])
            self._runs_changed()

    def backup(self, path):
        """A complete copy of the database, as it stands, in a new file."""
        copy = sqlite3.connect(path)
        try:
            self._conn.backup(copy)
        finally:
            copy.close()

    def uploader_exists(self, name):
        return self._conn.execute("SELECT 1 FROM events WHERE uploader = ? LIMIT 1", [name]).fetchone() is not None

    def web_session_put(self, token_hash, account, expires):
        with self._writing():
            self._conn.execute("DELETE FROM web_sessions WHERE expires < ?", [time.time()])
            self._conn.execute("INSERT OR REPLACE INTO web_sessions VALUES (?, ?, ?)", [token_hash, account, expires])
            self._conn.commit()

    def web_session_account(self, token_hash):
        row = self._conn.execute("SELECT account FROM web_sessions WHERE hash = ? AND expires > ?", [token_hash, time.time()]).fetchone()
        return row[0] if row else None

    def web_session_drop(self, token_hash=None, account=None):
        with self._writing():
            if account:
                self._conn.execute("DELETE FROM web_sessions WHERE account = ?", [account])
            else:
                self._conn.execute("DELETE FROM web_sessions WHERE hash = ?", [token_hash])
            self._conn.commit()

    def run_slugs(self, uploader, runs, make):
        """{run id: slug} for these runs of one uploader, making a slug (with make()) for any that lack one."""
        with self._writing():
            known = dict(self._conn.execute("SELECT run, slug FROM run_slugs WHERE uploader = ?", [uploader]).fetchall())
            missing = [run for run in runs if run not in known]
            for run in missing:
                known[run] = make()
                self._conn.execute("INSERT OR IGNORE INTO run_slugs VALUES (?, ?, ?)", [known[run], uploader, run])
            if missing:
                self._conn.commit()
        return known

    def split_run(self, uploader, run, at, dry_run=False):
        """Splits a run in two at time `at` with a 'zone' row, for a run stored without one where
        you zoned out and back (Temenos, Mhaura with nothing logged, Temenos again). Later runs of
        the session move up one, and their links and answers with them. Returns the new run's id;
        with dry_run, (the new run's id, the session's runs as they'd be), and nothing is kept."""
        session, _, part = run.partition("~")
        part = int(part or 1)
        # The row goes just before the first one after `at`, so the new run starts when it did.
        zone = self._conn.execute(
            "SELECT zone, t FROM events WHERE uploader = ? AND session = ? AND t >= ? AND zone IS NOT NULL "
            "AND kind NOT IN ('party_melee', 'party_damage', 'party_taken', 'party_heal', 'zone') ORDER BY t, id LIMIT 1",
            [uploader, session, at]).fetchone()
        at = zone[1] - 0.001 if zone else at
        with self._writing():
            self._conn.execute("INSERT INTO events (received, uploader, session, t, zone, kind, is_me) VALUES (?, ?, ?, ?, ?, 'zone', 0)",
                               [time.time(), uploader, session, at, zone[0] if zone else None])
            if dry_run:   # what the runs would be, read inside this transaction, then undone
                after = sorted(self.runs(uploader, session), key=lambda r: r["start"] or 0)
                self._conn.rollback()
                return f"{session}~{part + 1}", after
            for table in ("run_slugs", "answers"):
                later = []
                for (old,) in self._conn.execute(f"SELECT DISTINCT run FROM {table} WHERE uploader = ?", [uploader]).fetchall():
                    base, _, n = old.partition("~")
                    if base == session and n.isdigit() and int(n) > part:
                        later.append(int(n))
                for n in sorted(later, reverse=True):   # highest first, so no two ever share an id
                    self._conn.execute(f"UPDATE {table} SET run = ? WHERE uploader = ? AND run = ?",
                                       [f"{session}~{n + 1}", uploader, f"{session}~{n}"])
            self._session_edited(uploader, session)
        return f"{session}~{part + 1}"

    def run_for_slug(self, slug):
        row = self._conn.execute("SELECT uploader, run FROM run_slugs WHERE slug = ?", [slug]).fetchone()
        return (row[0], row[1]) if row else None

    def session_rows(self, uploader, session):
        """Every row of one session, oldest first (uploader and session may be None)."""
        clauses, params = [], []
        for column, value in (("uploader", uploader), ("session", session)):
            clauses.append(f"{column} IS NULL" if value is None else f"{column} = ?")
            params += [] if value is None else [value]
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM events WHERE " + " AND ".join(clauses) + " ORDER BY id", params).fetchall()]

    def run_pauses(self, uploader, session, kinds, least):
        """{run id: [(start, seconds), ...]}: each run of one session's pauses of `least` seconds or
        more between rows of these kinds, longest first. One read of the session for all its runs."""
        marks = ", ".join("?" for _ in kinds)
        numbered = self._PARTS[:self._PARTS.index(", parts AS")] + " "   # the runs' numbers; not their zones
        sql = (numbered.format(where="WHERE uploader = ? AND session = ?", columns="id, t, zone, uploader, session, kind") +
               f"SELECT part, t, gap FROM (SELECT part, t, LEAD(t) OVER (PARTITION BY part ORDER BY t, id) - t AS gap "
               f"FROM numbered WHERE kind IN ({marks}) AND t IS NOT NULL) WHERE gap >= ? ORDER BY gap DESC")
        found = {}
        for part, start, gap in self._conn.execute(sql, [uploader, session] + list(kinds) + [least]).fetchall():
            found.setdefault(f"{session}~{part}", []).append((start, gap))
        return found

    def session_ends(self):
        """(uploader, session, rows, last time) for every session; answered from the session-time index alone."""
        return [tuple(r) for r in self._conn.execute(
            "SELECT uploader, session, COUNT(*), MAX(t) FROM events GROUP BY uploader, session").fetchall()]

    def session_sizes(self):
        """(uploader, session, rows) for every session; answered from the upload index alone."""
        return [tuple(r) for r in self._conn.execute(
            "SELECT uploader, session, COUNT(*) FROM events GROUP BY uploader, session").fetchall()]

    def saved_stamp(self, kind):
        """(how many, last saved) of one kind of saved thing: changes whenever one is added or replaced."""
        return tuple(self._conn.execute("SELECT COUNT(*), MAX(saved) FROM saved WHERE kind = ?", [kind]).fetchone())

    def saved_all(self, kind):
        rows = self._conn.execute("SELECT key, sig, value FROM saved WHERE kind = ?", [kind]).fetchall()
        return {key: (sig, json.loads(value)) for key, sig, value in rows}

    def saved_get(self, kind, key):
        row = self._conn.execute("SELECT sig, value FROM saved WHERE kind = ? AND key = ?", [kind, key]).fetchone()
        return (row[0], json.loads(row[1])) if row else None

    def answer_put(self, uploader, run, question, subject, player, value):
        """Keeps (or, with value None, takes back) an answer about a run."""
        with self._writing():
            if value is None:
                self._conn.execute("DELETE FROM answers WHERE uploader = ? AND run = ? AND question = ? AND subject = ?",
                                   [uploader, run, question, subject])
            else:
                self._conn.execute("INSERT OR REPLACE INTO answers VALUES (?, ?, ?, ?, ?, ?, ?)",
                                   [uploader, run, question, subject, player or None, str(value), time.time()])
            self._conn.commit()   # (answers are read as pages are served, so nothing saved needs redoing)

    def answers(self, uploader, run=None):
        """This uploader's answers, for one run or (run None) every run, newest first."""
        sql, params = "SELECT * FROM answers WHERE uploader = ?", [uploader]
        if run is not None:
            sql, params = sql + " AND run = ?", params + [run]
        return [dict(r) for r in self._conn.execute(sql + " ORDER BY answered DESC", params).fetchall()]

    def saved_put(self, kind, key, sig, value):
        with self._writing():
            self._conn.execute("INSERT OR REPLACE INTO saved VALUES (?, ?, ?, ?, ?)",
                               [kind, key, sig, time.time(), json.dumps(value, default=list)])
            self._conn.commit()

    def target_counts(self, uploader, session):
        """{monster name: rows} for one session, so a report can tell which monsters got new rows."""
        return dict(self._conn.execute(
            "SELECT target, COUNT(*) FROM events WHERE session = ? AND uploader = ? AND target IS NOT NULL "
            "GROUP BY target", [session, uploader]).fetchall())

    def session_count(self, uploader, session):
        return self._conn.execute("SELECT COUNT(*) FROM events WHERE session = ? AND uploader = ?",
                                  [session, uploader]).fetchone()[0]

    def uploader_summary(self, uploader):
        sql = ("SELECT COUNT(*) AS events, MAX(t) AS last, MAX(received) AS received, "
               "MAX(CASE WHEN is_me = 1 THEN actor END) AS player FROM events WHERE uploader = ?")
        return dict(self._conn.execute(sql, [uploader]).fetchone())

    def distinct(self, column, session=None):
        if column not in ("target", "uploader"):
            raise ValueError(column)
        sql = f"SELECT DISTINCT {column} FROM events WHERE {column} IS NOT NULL"
        params = []
        if session:
            sql += " AND session = ?"
            params.append(session)
        return [r[0] for r in self._conn.execute(sql + f" ORDER BY {column}", params).fetchall()]

    def revision(self, uploader=None, session=None):
        """Bumped whenever stored rows are edited in a way that can touch any session. With a
        session (its base id, without "~n"), that session's own edits are added on: "3.2". A session
        never edited on its own gives the plain number, so its saved pieces stay current."""
        value = self._conn.execute("SELECT value FROM meta WHERE key = 'revision'").fetchone()[0]
        if session is None:
            return value
        row = self._conn.execute("SELECT value FROM session_edits WHERE uploader = ? AND session = ?",
                                 [uploader, session]).fetchone()
        return f"{value}.{row[0]}" if row and row[0] else value

    def session_edits(self):
        """{(uploader, session): edits} for every session edited on its own."""
        return {(u, s): v for u, s, v in self._conn.execute("SELECT uploader, session, value FROM session_edits")}

    def fit_revision(self):
        """What the monster fits are worked out against: any edit, to any session's rows."""
        return self.revision() + self._conn.execute("SELECT value FROM meta WHERE key = 'edits'").fetchone()[0]

    def _session_edited(self, uploader, session):
        """Notes an edit to one session's rows. Call inside _writing()."""
        self._conn.execute("INSERT INTO session_edits VALUES (?, ?, 1) ON CONFLICT (uploader, session) "
                           "DO UPDATE SET value = value + 1", [uploader, session])
        self._conn.execute("UPDATE meta SET value = value + 1 WHERE key = 'edits'")

    def set_weapon(self, actor=None, uploader=None, session=None, since=None, until=None,
                   main_dmg=None, sub_dmg=None, main_weapon=None, sub_weapon=None, overwrite=False, dry_run=False):
        """Sets weapon DMG (and optionally names) on your own rows matching the filters. Without
        overwrite only rows with no DMG yet for that hand change. Returns {hand: rows changed}."""
        clauses, params = ["is_me = 1"], []
        for column, value in (("actor", actor), ("uploader", uploader), ("session", session)):
            if value:
                clauses.append(f"{column} = ? COLLATE NOCASE")
                params.append(value)
        if since is not None:
            clauses.append("t >= ?")
            params.append(since)
        if until is not None:
            clauses.append("t < ?")
            params.append(until)
        where = " AND ".join(clauses)
        changed = {}
        with self._writing():
            for hand, dmg, name in (("main", main_dmg, main_weapon), ("sub", sub_dmg, sub_weapon)):
                if dmg is None:
                    continue
                condition = where if overwrite else f"{where} AND {hand}_dmg IS NULL"
                if dry_run:
                    changed[hand] = self._conn.execute(f"SELECT COUNT(*) FROM events WHERE {condition}", params).fetchone()[0]
                    continue
                cursor = self._conn.execute(
                    f"UPDATE events SET {hand}_dmg = ?, {hand}_weapon = COALESCE(?, {hand}_weapon) WHERE {condition}",
                    [dmg, name] + params)
                changed[hand] = cursor.rowcount
            if not dry_run and any(changed.values()):
                # The rows under the stored fits changed, so they are fitted again.
                self._conn.execute("DELETE FROM fit_cache WHERE locked = 0")
                self._conn.execute("UPDATE meta SET value = value + 1 WHERE key = 'revision'")
                self._conn.commit()
        return changed

    def latest_states(self, since):
        """Each player's most recent own row against a target (hits, swings, weapon skills, or the
        addon's status heartbeat), newer than `since`."""
        sql = ("SELECT * FROM events WHERE id IN (SELECT MAX(id) FROM events INDEXED BY events_t WHERE is_me = 1 AND target IS NOT NULL "
               "AND kind IN ('melee', 'melee_miss', 'ws', 'state') AND t >= ? GROUP BY uploader, actor)")
        return [dict(r) for r in self._conn.execute(sql, [since]).fetchall()]

    def latest_ws(self, uploader, actor, since):
        """A player's most recent weapon skill with Attack logged (its WS-set Attack)."""
        sql = ("SELECT ws, attack, t FROM events WHERE kind = 'ws' AND is_me = 1 AND attack IS NOT NULL "
               "AND uploader IS ? AND actor IS ? AND t >= ? ORDER BY id DESC LIMIT 1")
        row = self._conn.execute(sql, [uploader, actor, since]).fetchone()
        return {"name": row[0], "attack": row[1], "t": row[2]} if row else None

    def casts_on(self, target_id, since):
        sql = "SELECT * FROM events WHERE kind = 'party_action' AND target_id = ? AND t >= ? ORDER BY t"
        return [dict(r) for r in self._conn.execute(sql, [target_id, since]).fetchall()]

    def save_result(self, key, signature, result):
        with self._writing():
            self._conn.execute("INSERT OR REPLACE INTO analysis_cache VALUES (?, ?, ?, ?, ?)",
                               [key, signature[0], signature[1], time.time(), json.dumps(result, default=list)])
            self._conn.commit()

    def load_results(self):
        rows = self._conn.execute("SELECT key, count, revision, saved, result FROM analysis_cache").fetchall()
        return [(key, (count, revision), saved, json.loads(result)) for key, count, revision, saved, result in rows]

    def fit_get(self, key):
        row = self._conn.execute("SELECT hash, n, locked, locked_n, fit FROM fit_cache WHERE key = ?", [key]).fetchone()
        if not row:
            return None
        return {"hash": row[0], "n": row[1], "locked": bool(row[2]), "locked_n": row[3], "fit": json.loads(row[4])}

    def fit_put(self, key, data_hash, n, locked, locked_n, fit):
        with self._writing():
            self._conn.execute("INSERT OR REPLACE INTO fit_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
                               [key, data_hash, n, int(locked), locked_n, time.time(), json.dumps(fit, default=list)])
            self._conn.commit()

    def fit_delete(self, key):
        with self._writing():
            self._conn.execute("DELETE FROM fit_cache WHERE key = ?", [key])
            self._conn.commit()

    def forget_fits(self, target=None):
        """Drops cached fits (all, or one target's) and bumps the revision so analyses refit."""
        with self._writing():
            if target:
                cursor = self._conn.execute("DELETE FROM fit_cache WHERE key LIKE ?", [f"%|{target}|%"])
            else:
                cursor = self._conn.execute("DELETE FROM fit_cache")
                self._conn.execute("DELETE FROM analysis_cache")
            self._conn.execute("UPDATE meta SET value = value + 1 WHERE key = 'revision'")
            self._conn.commit()
            return cursor.rowcount

    def zone_marks(self):
        """{"uploader\nsession": [time of each 'zone' row, in order]}: where a session's runs start."""
        found = defaultdict(list)
        for uploader, session, t in self._conn.execute(
                "SELECT uploader, session, t FROM events WHERE kind = 'zone' AND t IS NOT NULL ORDER BY t"):
            found[f"{uploader}\n{session}"].append(t)
        return dict(found)

    def locked_fits(self):
        return self._conn.execute("SELECT key, n, locked_n, saved FROM fit_cache WHERE locked = 1 ORDER BY key").fetchall()

    def result_meta(self, key):
        """((rows, revision), saved) of a saved analysis, without reading its result."""
        row = self._conn.execute("SELECT count, revision, saved FROM analysis_cache WHERE key = ?", [key]).fetchone()
        return ((row[0], row[1]), row[2]) if row else None

    def load_result(self, key):
        row = self._conn.execute("SELECT count, revision, saved, result FROM analysis_cache WHERE key = ?", [key]).fetchone()
        return ((row[0], row[1]), row[2], json.loads(row[3])) if row else None

    # ---- jobs: the queue between the web app and the engine
    # A job is asked for by (kind, key), with sig: what the asker wants it built from (row counts
    # and the like). Asking for one that's waiting changes nothing, except that a page waiting on
    # it moves it to the "now" lane. Asking for one that's running with a different sig marks it
    # to run once more when it's done, since the data moved on after it started.

    _JOB_COLUMNS = ("id, kind, key, args, lane, state, again, stage, fraction, units, eta, requested, started, "
                    "updated, finished, seconds, error, sig")

    def _job(self, row):
        if row is None:
            return None
        job = dict(zip([c.strip() for c in self._JOB_COLUMNS.split(",")], row))
        job["args"] = json.loads(job["args"]) if job["args"] else None
        return job

    def job_request(self, kind, key, args=None, lane="background", units=None, sig=None):
        """Asks for a job; returns it as it now stands."""
        now = time.time()
        with self._writing():
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                found = self._job(conn.execute(f"SELECT {self._JOB_COLUMNS} FROM jobs WHERE kind = ? AND key = ?",
                                               [kind, key]).fetchone())
                if found is None:
                    conn.execute("INSERT INTO jobs (kind, key, args, lane, state, units, requested, updated, sig) "
                                 "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)", [kind, key, json.dumps(args), lane, units, now, now, sig])
                elif found["state"] == "queued":
                    conn.execute("UPDATE jobs SET lane = CASE WHEN ? = 'now' THEN 'now' ELSE lane END, args = ?, sig = ? "
                                 "WHERE id = ?", [lane, json.dumps(args), sig, found["id"]])
                elif found["state"] == "running":
                    if sig != found["sig"]:
                        conn.execute("UPDATE jobs SET again = 1, args = ?, sig = ? WHERE id = ?", [json.dumps(args), sig, found["id"]])
                elif found["state"] == "error" and now - (found["finished"] or 0) < 30:
                    pass   # it just failed: don't ask again in a loop
                elif found["state"] == "done" and sig is not None and sig == found["sig"]:
                    pass   # it already ran for this; the asker looked just before its result was saved
                else:   # done (or failed a while ago): run it again
                    conn.execute("UPDATE jobs SET state = 'queued', lane = ?, args = ?, units = COALESCE(?, units), sig = ?, "
                                 "requested = ?, updated = ?, stage = NULL, fraction = 0, eta = NULL, error = NULL "
                                 "WHERE id = ?", [lane, json.dumps(args), units, sig, now, now, found["id"]])
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        return self.job_get(kind, key)

    def job_get(self, kind, key):
        return self._job(self._conn.execute(f"SELECT {self._JOB_COLUMNS} FROM jobs WHERE kind = ? AND key = ?",
                                            [kind, key]).fetchone())

    def job_claim(self, lane):
        """Takes the oldest waiting job in this lane and marks it running, or returns None."""
        now = time.time()
        with self._writing():
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(f"SELECT {self._JOB_COLUMNS} FROM jobs WHERE state = 'queued' AND lane = ? "
                                   "ORDER BY requested LIMIT 1", [lane]).fetchone()
                if row is not None:
                    conn.execute("UPDATE jobs SET state = 'running', again = 0, started = ?, updated = ?, stage = NULL, "
                                 "fraction = 0, eta = NULL WHERE id = ?", [now, now, row[0]])
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        job = self._job(row)
        if job:
            job.update(state="running", started=now)
        return job

    def job_progress(self, job_id, stage, fraction, eta, units=None):
        with self._writing():
            self._conn.execute("UPDATE jobs SET stage = ?, fraction = ?, eta = ?, units = COALESCE(?, units), updated = ? "
                               "WHERE id = ?", [stage, fraction, eta, units, time.time(), job_id])
            self._conn.commit()

    def job_finish(self, job_id, error=None):
        """Done (or failed). One asked for again while it ran goes back in the queue, keeping its lane."""
        now = time.time()
        with self._writing():
            self._conn.execute(
                "UPDATE jobs SET state = CASE WHEN again = 1 THEN 'queued' WHEN ? IS NULL THEN 'done' ELSE 'error' END, "
                "requested = CASE WHEN again = 1 THEN ? ELSE requested END, again = 0, finished = ?, "
                "seconds = ? - started, error = ?, eta = CASE WHEN again = 1 THEN NULL ELSE 0 END, "
                "fraction = CASE WHEN again = 1 THEN 0 WHEN ? IS NULL THEN 1 ELSE fraction END, "
                "stage = CASE WHEN again = 1 THEN NULL ELSE stage END, "
                "updated = ? WHERE id = ?", [error, now, now, now, error, error, now, job_id])
            self._conn.commit()

    def jobs_active(self):
        """Waiting and running jobs, running first, then in the order they'll run."""
        rows = self._conn.execute(f"SELECT {self._JOB_COLUMNS} FROM jobs WHERE state IN ('queued', 'running') "
                                  "ORDER BY state = 'queued', requested").fetchall()
        return [self._job(r) for r in rows]

    def jobs_recent(self, limit=20):
        rows = self._conn.execute(f"SELECT {self._JOB_COLUMNS} FROM jobs WHERE state IN ('done', 'error') "
                                  "ORDER BY finished DESC LIMIT ?", [limit]).fetchall()
        return [self._job(r) for r in rows]

    def jobs_reset(self):
        """At the engine's start: whatever was running when it stopped runs again."""
        with self._writing():
            self._conn.execute("UPDATE jobs SET state = 'queued', again = 0 WHERE state = 'running'")
            self._conn.commit()

    def count(self, kinds=None):
        """How many rows there are, or only those of these kinds (answered from an index either way)."""
        if kinds is None:
            return self._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        marks = ", ".join("?" for _ in kinds)
        return self._conn.execute(f"SELECT COUNT(*) FROM events WHERE kind IN ({marks})", list(kinds)).fetchone()[0]

    def close(self):
        """Closes this thread's connection; other threads close theirs the next time they use the store."""
        conn = getattr(self._local, "conn", None)
        self._closed = True
        if conn is not None:
            conn.close()
            self._local.conn = None
