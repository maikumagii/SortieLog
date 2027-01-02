"""The engine: everything slow, away from the web app.

The web app never works anything out while a page waits. It reads what's saved and, when that's
missing or out of date, asks for a job (store.job_request). The engine runs the jobs and saves
what they make, writing how far along each one is as it goes, so a page can show a bar and the
time left.

Two lanes, each one job at a time: "now" for what a page is waiting on (a run's report, a
player's benchmarks), "background" for the rest (refits, preparing recent runs, wiki lookups).
A report never waits behind a fit.

Run it on its own with `python -m sortielog.engine` (each lane in a process of its own), or let
the web app run it on threads in its own process (SORTIELOG_ENGINE=inline, the default outside
Docker), which is simpler for tests and local runs.
"""

import hashlib
import json
import logging
import multiprocessing
import os
import signal
import threading
import time
from collections import defaultdict

from .advice import build_profiles
from .analysis import analyze, collect_digests, parse_tp_bonus
from .benchmark import benchmarks
from .conditions import loadouts
from .families import base_name, family_of, family_page, look_up, look_up_abilities, short_list, weaknesses
from .gearsets import gear_pdl
from .hp import HP_KINDS, estimate_hp
from .model import fill_accuracy
from .party import NEARBY
from .report import REPORT_KINDS, build_target, extend_run, prepare_run, run_measured, run_overview, zone_split
from .store import RUNS_SAVED, Store, fought, removed
from .variants import target_label, with_levels

log = logging.getLogger("sortielog")

LANES = ("now", "background")
ANALYSIS_KINDS = ["ws", "melee", "melee_miss", "party_action"]   # party actions: Dia casts
RESULT_VERSION = 3   # bump when a saved analysis from the previous code can't be served as it is
REPORT_VERSION = 18  # bump when build_report's output changes, so saved reports are rebuilt once
PREBUILD_RUNS = 40   # how many of the latest runs get their report prepared after each fit
FULL = repr((None, None, None, None))   # the all-data analysis
PROGRESS_EVERY = 0.5   # seconds between progress writes


class Settings:
    def __init__(self, db_path=None, tp_bonus=None, level_diff=None, wiki_lookup=None):
        self.db_path = db_path or os.environ.get("SORTIELOG_DB", "/data/sortielog.db")
        self.tp_bonus = parse_tp_bonus(os.environ.get("SORTIELOG_TP_BONUS", "")) if tp_bonus is None else tp_bonus
        self.level_diff = float(os.environ.get("SORTIELOG_LEVEL_DIFF", "0") or 0) if level_diff is None else level_diff
        self.wiki_lookup = os.environ.get("SORTIELOG_WIKI", "0") == "1" if wiki_lookup is None else wiki_lookup


# ---------------------------------------------------------------- what the web app and the engine share
# How a saved piece is named and what it was built from, so the web app can tell whether it's
# current without building it.

def signature(store):
    return store.count(), store.fit_revision()


def fit_signature(store):
    """What the monster estimates are worked out against: only the rows they're made from, so
    status, healing or party damage rows arriving don't make them look out of date."""
    return store.count(ANALYSIS_KINDS), store.fit_revision()


def overview_key(uploader, session):
    return f"{uploader}\n{session}\n"


def overview_sig(store, uploader, session):
    base = session.partition('~')[0]
    return f"{REPORT_VERSION}:{store.session_count(uploader, base)}:{store.revision(uploader, base)}"


def monster_key(uploader, session, name):
    return f"{uploader}\n{session}\n{name}"


def profile_hash(known, labels):
    multi = {name.split(" @ ")[0].split(" [")[0] for name in known if " @ " in name}
    used = []
    for label in sorted(set(labels)):
        base = label.split(" @ ")[0].split(" [")[0]
        used.append([label, known.get(label), known.get(base), base in multi])
    return hashlib.sha1(json.dumps(used, sort_keys=True, default=list).encode()).hexdigest()[:16]


def monster_sig(known, counts, revision, name, value):
    """What a monster's piece depends on: its rows, the stored revision, and the profiles of the
    monsters on its cards (value: the piece, or None when there isn't one yet)."""
    labels = [entry["target"] for entry in (value or {}).get("entries", [])]
    return f"{REPORT_VERSION}:{counts.get(name, 0)}:{revision}:{profile_hash(known, labels)}"


def bench_sig(store, uploader, player):
    """The benchmark sessions behind a player's benchmarks (found while sessions are digested), and
    what each was read at."""
    found = {key.split("\n", 1)[1]: (sig, items) for key, (sig, items) in store.saved_all("bench").items()
             if key.startswith(uploader + "\n") and any(not player or item[0] == player for item in items)}
    gone = {session: ranges for (name, session), ranges in store.removed_runs().items() if name == uploader and session in found}
    return json.dumps(sorted([session, entry[0]] + ([sorted(gone[session])] if session in gone else [])
                             for session, entry in found.items())), found


def _hp(store, known):
    multi = {name.split(" @ ")[0].split(" [")[0] for name in known if " @ " in name}
    return estimate_hp(with_levels(store.query(HP_KINDS + ["mob_level"])), lambda row: target_label(row, multi))


def with_wiki(store, known):
    """Adds what BG-Wiki lists for each monster: family, type, and what it's weak and strong against."""
    overrides = {name: family for name, (_, family) in store.saved_all("family").items()}
    wiki = {name: found for name, (_, found) in store.saved_all("wiki").items()}
    for name, profile in known.items():
        profile["family"] = family_of(name, overrides, wiki)
        profile["type"] = (wiki.get(base_name(name)) or {}).get("type")
        found = weaknesses(name, overrides, wiki)
        profile["resist"] = found
        if found:   # the short lines the in-game box prints as they are
            profile["weak_text"], profile["strong_text"] = short_list(found["weak"]) or "None Listed", short_list(found["strong"]) or "None Listed"
    return known


def profiles_with_hp(store, result, hp_cache):
    """Monster profiles plus the HP estimate (damage over HP% lost) the last fit worked out."""
    known = build_profiles(result) if result else {}
    found = result.get("hp") if result else None
    if result and found is None:
        # An analysis saved before fits carried HP: work it out once; the next fit takes over.
        if "old" not in hp_cache:
            saved = store.saved_get("hp", "old")
            if not saved:
                saved = ("", _hp(store, known))
                store.saved_put("hp", "old", *saved)
            hp_cache["old"] = saved[1]
        found = hp_cache["old"]
    for name, values in (found or {}).items():
        if name in known:
            known[name].update(values)
    return with_wiki(store, known)


DELETED = "(deleted)"   # stands in for a deleted character's name
REPORT_TTL = 20   # seconds the run list is reused while rows keep arriving


def every_run(store):
    """Every run stored, fought in or not, deleted or not. A session's runs are saved with its row
    count and only worked out again when that session gets new rows."""
    sig, saved, found, rebuilt = signature(store), store.saved_all("runs"), [], 0
    for uploader, session, rows in store.session_sizes():
        if uploader is None or session is None:
            continue
        key, wanted = f"{uploader}\n{session}", f"{RUNS_SAVED}:{rows}:{sig[1]}"
        entry = saved.get(key)
        if entry is None or entry[0] != wanted:
            entry = (wanted, store.runs(uploader, session))
            store.saved_put("runs", key, *entry)
            rebuilt += 1
        found.extend(entry[1])
    if rebuilt:
        log.info("runs: worked out %d session(s) again, %d run(s) in all", rebuilt, len(found))
    return found


def character_runs(store, uploader, player):
    """Every run of one character, listed or not (a walk through town isn't). One that names no
    character goes with the rest of its session when that was all this character's."""
    sessions = defaultdict(list)
    for run in every_run(store):
        if run["uploader"] == uploader:
            sessions[run["session"].partition("~")[0]].append(run)
    return [run for runs in sessions.values() for run in runs
            if run["player"] == player or (not run["player"] and {r["player"] for r in runs if r["player"]} == {player})]


def deleted_characters(store):
    """Names of characters with deleted runs and none left: the estimates count their hits, unnamed."""
    gone = store.removed_runs()
    if not gone:
        return set()
    return {run["player"] for run in every_run(store) if run["player"] and removed(gone, run)} - {run["player"] for run in runs_list(store)}


def unnamed(value, names):
    """A copy of an analysis with these characters' names, and whose uploads they were, taken out."""
    if isinstance(value, list):
        return [unnamed(v, names) for v in value]
    if not isinstance(value, dict):
        return value
    theirs = any(value.get(k) in names for k in ("player", "actor") if isinstance(value.get(k), str))
    return {k: DELETED if theirs and v is not None and k in ("player", "actor", "uploader") else unnamed(v, names) for k, v in value.items()}


def runs_list(store):
    """Every run with a fight in it (store.fought: your swings or weapon skills, or the party's
    damage or damage taken, so a healer who never swings still logs the group's), newest first.
    A run where nothing was fought (healing in town) isn't listed, though its link still opens it, and nor is
    one its uploader deleted. This is one SQL query per changed session, so the web app does it itself: SQLite does the
    work, not Python."""
    sig, changed = signature(store), store.runs_changed()
    kept = getattr(store, "runs_kept", None)   # kept with the store it was read from
    if kept is not None and kept[3] == changed and (kept[0] == sig or time.time() - kept[2] < REPORT_TTL):
        return kept[1]
    gone = store.removed_runs()
    found = [run for run in every_run(store) if fought(run) and not removed(gone, run)]
    found.sort(key=lambda r: -(r["last"] or 0))
    store.runs_kept = (sig, found, time.time(), changed)
    return found


class Results:
    """The saved analyses, read from the database and kept until a newer one is saved."""

    def __init__(self):
        self._kept = {}
        self._lock = threading.Lock()

    def get(self, store, key=FULL):
        """(sig, saved, result) of the latest analysis for this key, or None."""
        meta = store.result_meta(key)
        if meta is None:
            return None
        with self._lock:
            kept = self._kept.get(key)
            if kept is not None and kept[1] == meta[1]:
                return kept
        found = store.load_result(key)
        if found is None or found[2].get("version") != RESULT_VERSION:
            return None   # an older version's: worked out again
        with self._lock:
            self._kept[key] = found
        return found


class Profiles:
    """The monster profiles (with HP and what BG-Wiki says), built once per saved analysis and
    wiki answer rather than on every request: building them takes over a second on a Pi."""

    def __init__(self, results):
        self.results, self.hp_cache = results, {}
        self._kept = None
        self._lock = threading.Lock()

    def get(self, store):
        """(the all-data analysis or None, its profiles). Read only: don't change what's returned."""
        found = self.results.get(store)
        stamp = (found[1] if found else None, store.saved_stamp("wiki"), store.saved_stamp("family"), store.saved_stamp("hp"))
        with self._lock:
            if self._kept is not None and self._kept[0] == stamp:
                return self._kept[1]
        result = found[2] if found else None
        known = profiles_with_hp(store, result, self.hp_cache)
        with self._lock:
            self._kept = (stamp, (result, known))
        return result, known


# ---------------------------------------------------------------- progress and time left

class Progress:
    """How far along a job is, written to its row at most every half second.

    Time left: early on, from how long this kind of job took per unit (rows) before; once it's
    a tenth of the way, increasingly from how fast this one is going."""

    def __init__(self, store, job):
        self.store, self.job = store, job
        self.started = time.time()
        self.fraction, self.stage, self.units, self.written = 0.0, None, job.get("units"), 0.0
        saved = store.saved_get("rate", job["kind"])
        self.rate = saved[1] if saved else None   # seconds per unit

    def set_units(self, units):
        self.units = units
        self.update(self.fraction, self.stage, force=True)

    def eta(self):
        elapsed = time.time() - self.started
        by_rate = self.rate * self.units if self.rate and self.units else None
        by_pace = elapsed / self.fraction if self.fraction >= 0.02 else None
        if by_rate is None and by_pace is None:
            return None
        if by_rate is None or by_pace is None:
            total = by_rate if by_pace is None else by_pace
        else:
            weight = min(self.fraction / 0.3, 1.0)
            total = (1 - weight) * by_rate + weight * by_pace
        return max(total - elapsed, 0.0)

    def update(self, fraction, stage=None, force=False):
        """fraction: 0..1 of the whole job. It never goes backwards (refits restart a stage)."""
        self.fraction = max(self.fraction, min(max(fraction, 0.0), 1.0))
        if stage is not None:
            self.stage = stage
        now = time.time()
        if force or now - self.written >= PROGRESS_EVERY:
            self.written = now
            self.store.job_progress(self.job["id"], self.stage, self.fraction, self.eta(), self.units)

    def part(self, low, high, stage=None):
        """A callback for one part of the job, from low to high of the whole: on_step(done, total)."""
        if stage is not None:
            self.update(low, stage)
        return lambda done, total: self.update(low + (high - low) * (done / total if total else 1.0))

    def within(self, low, high, stage=None):
        """This job's progress seen from one part of it (low to high of the whole), for work that
        reports its own 0 to 1: one run of several, say."""
        return Within(self, low, high, stage)


    def learn(self):
        """After a job: remember how long this kind took per unit, for the next one's estimate."""
        if not self.units:
            return
        rate = (time.time() - self.started) / self.units
        rate = rate if self.rate is None else 0.7 * self.rate + 0.3 * rate
        self.store.saved_put("rate", self.job["kind"], "", rate)


class Within:
    """A part of a job's progress that looks like a whole one to the work inside it."""

    def __init__(self, parent, low, high, stage):
        self.parent, self.low, self.high, self.prefix = parent, low, high, stage
        parent.update(low, stage)

    def _at(self, fraction):
        return self.low + (self.high - self.low) * fraction

    def _stage(self, stage):
        return stage if self.prefix is None or stage is None else f"{self.prefix}: {stage}"

    def update(self, fraction, stage=None, force=False):
        self.parent.update(self._at(fraction), self._stage(stage), force)

    def part(self, low, high, stage=None):
        return self.parent.part(self._at(low), self._at(high), self._stage(stage))

    def within(self, low, high, stage=None):
        return Within(self.parent, self._at(low), self._at(high), self._stage(stage))


# ---------------------------------------------------------------- the work

class ReadingOnly:
    """The store as a filtered analysis (one run, one monster, the last few minutes) sees it: it
    reads the stored fits but never changes them, so a slice of the data can't refit, verify or
    replace what the all-data analysis keeps."""
    read_only = True

    def __init__(self, store):
        self._store = store

    def __getattr__(self, name):
        return getattr(self._store, name)

    def fit_put(self, *args):
        pass

    def fit_delete(self, *args):
        pass

    def saved_put(self, *args):
        pass


def run_fit(store, args, tp_bonus, level_diff, report, on_rows):
    """One analysis over the stored rows: the slow part, minutes on a small server."""
    target, session, uploader, minutes = args
    started = time.time()
    since = time.time() - minutes * 60 if minutes else None
    if tuple(args) == (None, None, None, None):
        # All data: merge each session's saved tallies; only sessions with new rows are read again.
        digests, redone = collect_digests(store, tp_bonus, report)
        rows = range(sum(d["rows"] for d in digests))
        on_rows(len(rows))
        result = analyze(None, tp_bonus, level_diff, report, cache=store, digests=digests)
        result.update(sessions=len(digests), sessions_read=redone)
    else:
        rows = store.query(ANALYSIS_KINDS, target, session, since, uploader=uploader)
        on_rows(len(rows))
        result = analyze(rows, tp_bonus, level_diff, report, cache=ReadingOnly(store))
    result.update(rows=len(rows), computed_at=time.time(), fit_seconds=time.time() - started, version=RESULT_VERSION)
    return result


class Engine:
    """Runs jobs against one store. One per process (or, inline, one for the web app's threads)."""

    def __init__(self, store, settings):
        self.store, self.settings = store, settings
        self.results = Results()
        self.profiles = Profiles(self.results)
        self.prepared, self.prepare_lock = {}, threading.Lock()
        self.pieces = {}
        self.abilities_seen = set()
        self.handlers = {"fit": self.fit, "overview": self.overview, "monster": self.monster,
                         "prebuild": self.prebuild, "benchmark": self.benchmark, "loadouts": self.loadouts}

    # -- running jobs

    def run_one(self, lane):
        """Claims and runs one job from this lane. False when there was nothing to do."""
        job = self.store.job_claim(lane)
        if job is None:
            return False
        progress = Progress(self.store, job)
        started, error = time.time(), None
        try:
            self.handlers[job["kind"]](job, progress)
            progress.learn()
        except Exception as err:   # keep going; the job shows the error and isn't retried in a loop
            log.exception("job %s %s failed", job["kind"], job["key"].replace("\n", " "))
            error = str(err) or type(err).__name__
        self.store.job_finish(job["id"], error)
        seconds = time.time() - started
        if seconds >= 1:
            log.info("job %s %s: %.1fs%s", job["kind"], job["key"].replace("\n", " ").strip() or "-", seconds,
                     f" (failed: {error})" if error else "")
        return True

    def known(self):
        return self.profiles.get(self.store)[1]

    # -- fits

    def fit(self, job, progress):
        store = self.store
        args = tuple(job["args"])
        sig = fit_signature(store)
        stages, current = [], ["loading rows", time.time()]
        progress.update(0.0, "loading rows", force=True)

        def report(text, fraction):
            stage = text.split(": ")[0]   # "DEF fit 1/2: Bat (Kalali, 9900 hits)", without the step
            if stage != current[0]:
                stages.append((current[0], time.time() - current[1]))
                current[:] = [stage, time.time()]
            progress.update(fraction, text)

        result = run_fit(store, args, self.settings.tp_bonus, self.settings.level_diff, report, progress.set_units)
        stages.append((current[0], time.time() - current[1]))
        total = time.time() - progress.started
        # Only fits made in this pass say why; one still collecting hits isn't cached either, but wasn't fitted.
        fitted = [f"{f.get('target')} ({f.get('player')})" for kind in ("def_fits", "eva_fits")
                  for f in result.get(kind, []) if (f.get("cache") or {}).get("why")]
        history = (store.saved_get("history", "fits") or ("", []))[1]
        history = [{"t": time.time(), "key": job["key"], "seconds": round(total, 1), "rows": result.get("rows"),
                    "refitted": fitted, "error": result.get("error"),
                    "stages": [{"stage": name, "seconds": round(spent, 1)} for name, spent in stages]}] + history[:9]
        store.saved_put("history", "fits", "", history)
        log.info("fit %s: %.1fs over %s rows; refitted: %s; stages: %s", "all data" if job["key"] == FULL else job["key"],
                 total, result.get("rows"), ", ".join(fitted) or "nothing",
                 "; ".join(f"{name} {spent:.1f}s" for name, spent in stages if spent >= 1) or "all under 1s")
        if result.get("status") == "error":
            raise RuntimeError(result.get("error") or "the fit failed")
        store.save_result(job["key"], sig, result)
        if job["key"] == FULL:
            store.job_request("prebuild", "latest", lane="background")
            if result.get("refits_waiting"):
                # Fits the current formulas show wrong are fitted again one per pass: ask for the next.
                store.job_request("fit", FULL, list(args), lane="background", sig=f"refits:{time.time()}")

    # -- run reports

    def prepared_run(self, known, uploader, session, progress=None, low=0.0, high=1.0):
        """The run's rows, read and prepared once and shared by every piece asked for around the
        same time. When rows arrive during a run, only the new ones are read and prepared; the
        whole run is read again only when stored rows were changed (the revision moved) or the
        profiles now split a monster by zone differently."""
        store = self.store
        step = (lambda a, b, stage=None: progress.part(low + (high - low) * a, low + (high - low) * b, stage)) \
            if progress else (lambda a, b, stage=None: None)
        base = session.partition("~")[0]
        count, revision, multi = store.session_count(uploader, base), store.revision(uploader, base), zone_split(known)
        with self.prepare_lock:
            entry = self.prepared.get((uploader, session))
            if entry and (entry["count"], entry["revision"], entry["prep"]["multi"]) == (count, revision, multi):
                return entry["prep"]
            started, prep = time.perf_counter(), None
            foods, pdl = store.foods(), gear_pdl(store.gear_pieces(uploader), store.items())
            if entry and entry["revision"] == revision and entry["prep"]["multi"] == multi:
                ids = store.run_ids(REPORT_KINDS, uploader, session)
                if ids[:len(entry["ids"])] == entry["ids"]:   # the rows read before are all still there
                    step(0.0, 0.0, "reading the new rows")
                    new = store.rows_by_id(ids[len(entry["ids"]):])
                    prep = extend_run(entry["prep"], new, known, foods, pdl)
                    log.info("run %s %s: added %d new row(s) in %.2fs", uploader, session, len(new), time.perf_counter() - started)
            if prep is None:
                why = ("" if entry is None else " (rows were changed)" if entry["revision"] != revision
                       else " (monsters are split by zone differently)" if entry["prep"]["multi"] != multi else " (rows moved)")
                log.info("run %s %s: reading all its rows%s", uploader, session, why)
                step(0.0, 0.0, "reading the run's rows")
                found = store.run_rows(REPORT_KINDS, uploader, session)
                read = time.perf_counter()
                log.info("run %s %s: read %d rows in %.2fs, preparing them", uploader, session, len(found), read - started)
                step(0.6, 0.6, "preparing the run's rows")
                prep, ids = prepare_run(found, known, foods, pdl), [r["id"] for r in found]
                log.info("run %s %s: prepared %d rows in %.2fs (%d monster(s))", uploader, session, len(found),
                         time.perf_counter() - read, len(prep["by_target"]))
            self.prepared.pop((uploader, session), None)
            while len(self.prepared) >= 6:
                self.prepared.pop(next(iter(self.prepared)))
            self.prepared[(uploader, session)] = {"count": count, "revision": revision, "ids": ids, "prep": prep}
        return prep

    def piece(self, key, sig_of, build):
        """A saved piece if it's still current, else built and saved. sig_of(value or None) -> sig."""
        cached = self.pieces.get(key)
        if cached is None:
            cached = self.pieces[key] = self.store.saved_get("piece", key)
        if cached is not None and cached[0] == sig_of(cached[1]):
            return cached[1]
        value = build()
        if len(self.pieces) > 2000:
            self.pieces.clear()
        self.pieces[key] = (sig_of(value), value)
        self.store.saved_put("piece", key, *self.pieces[key])
        return value

    def overview_piece(self, known, uploader, session, progress=None):
        sig = overview_sig(self.store, uploader, session)

        def build():
            prep = self.prepared_run(known, uploader, session, progress, 0.0, 0.9)
            start = prep["head"].get("start")
            before = [] if start is None else [r for r in self.store.query(["party_buff"], session=session.partition("~")[0], uploader=uploader)
                                               if r["t"] is not None and start - 1800 <= r["t"] < start]
            overview = run_overview(prep, before, self.nearby(uploader, session, prep))
            self.note_abilities(overview)
            return overview

        return self.piece(overview_key(uploader, session), lambda value: sig, build)

    def nearby(self, uploader, session, prep):
        """A function that reads this character's own rows in the runs closest to this one in time:
        the same gear without a buff there shows how strong it was when it never dropped here."""
        def read():
            head = prep["head"]
            runs = [r for r in every_run(self.store) if r["uploader"] == uploader and r["session"] != session and r.get("start")
                    and r.get("last") and r.get("player") in (None, head["player"])]
            away = lambda r: max(r["start"] - head["end"], head["start"] - r["last"], 0)
            runs = sorted((r for r in runs if away(r) <= NEARBY), key=away)[:4]
            return [[row for row in self.store.run_rows(["state", "melee", "melee_miss", "ws"], uploader, r["session"]) if row.get("is_me")]
                    for r in runs]
        return read

    def monster_piece(self, known, uploader, session, name, counts=None, progress=None):
        """The cards for one monster name in a run (more than one only when the name has variants)."""
        store = self.store
        counts = store.target_counts(uploader, session.partition("~")[0]) if counts is None else counts
        revision = store.revision(uploader, session.partition("~")[0])

        def build():
            asked = time.perf_counter()
            log.info("report %s %s: building %s", uploader, session, name)
            prep = self.prepared_run(known, uploader, session, progress, 0.0, 0.25)
            started = time.perf_counter()
            groups = [(label, group) for label, group in prep["by_target"].items() if group[0].get("target") == name]
            total, done, entries = sum(len(g) for _, g in groups) or 1, 0, []
            for label, group in groups:
                on_step = progress.part(0.25 + 0.75 * done / total, 0.25 + 0.75 * (done + len(group)) / total,
                                        f"working out {label}") if progress else None
                entries.append(build_target(label, group, known, self.settings.level_diff, None, prep["head"].get("player"),
                                            on_step=on_step, measured=run_measured(prep, self.nearby(uploader, session, prep))))
                done += len(group)
            log.info("report %s %s: built %s in %.2fs from %d rows (%.2fs waiting for the run's rows)", uploader, session,
                     name, time.perf_counter() - started, sum(len(g) for _, g in groups), started - asked)
            return {"entries": entries}

        return self.piece(monster_key(uploader, session, name),
                          lambda value: monster_sig(known, counts, revision, name, value), build)["entries"]

    def note_abilities(self, overview):
        """Monster abilities used on the party, for the wiki lookup to find out what kind they are."""
        support = overview.get("support")
        if not support:
            return
        names = {attack["name"] for p in support["taken"]["players"] for attack in p["attacks"]
                 if attack["source"] == "ability" and attack["name"]} - self.abilities_seen
        for name in names:
            self.store.saved_put("ability_seen", name, "", True)
        self.abilities_seen |= names

    def overview(self, job, progress):
        uploader, session = job["args"]
        progress.set_units(self.store.session_count(uploader, session.partition("~")[0]))
        self.overview_piece(self.known(), uploader, session, progress)

    def monster(self, job, progress):
        uploader, session, name = job["args"]
        progress.set_units(self.store.target_counts(uploader, session.partition("~")[0]).get(name, 0))
        self.monster_piece(self.known(), uploader, session, name, progress=progress)

    def run_report(self, uploader, session, progress=None):
        """Every piece of one run's report."""
        known = self.known()
        overview = self.overview_piece(known, uploader, session,
                                       progress.within(0.0, 0.2) if progress else None)
        counts = self.store.target_counts(uploader, session.partition("~")[0])
        names = list(dict.fromkeys(m["name"] for m in overview["monsters"]))
        for i, name in enumerate(names):
            part = progress.within(0.2 + 0.8 * i / len(names), 0.2 + 0.8 * (i + 1) / len(names)) if progress else None
            self.monster_piece(known, uploader, session, name, counts, progress=part)

    def prebuild(self, job, progress):
        """After a fit, gets the latest runs' reports ready, so opening a run reads a saved report
        instead of waiting for one."""
        runs = runs_list(self.store)[:PREBUILD_RUNS]
        progress.set_units(len(runs))
        for i, run in enumerate(runs):
            # A fit waiting behind this goes first: the estimates matter more than getting ahead on
            # old runs. This picks up again after it (each run that's already current is quick).
            if any(j["state"] == "queued" and j["lane"] == "background" and j["kind"] != "prebuild"
                   for j in self.store.jobs_active()):
                self.store.job_request("prebuild", "latest", lane="background", sig=f"after {time.time()}")
                log.info("prebuild: stepping aside for a waiting job after %d of %d runs", i, len(runs))
                return
            try:
                self.run_report(run["uploader"], run["session"],
                                progress.within(i / len(runs), (i + 1) / len(runs), f"run {i + 1} of {len(runs)}"))
            except Exception:
                log.exception("couldn't prepare the report for %s %s", run.get("uploader"), run.get("session"))

    # -- a player's benchmarks and buff states

    def benchmark(self, job, progress):
        uploader, player = job["args"]
        store = self.store
        if self.results.get(store) is None:
            raise RuntimeError("waiting for the first monster estimates")
        sig, found = bench_sig(store, uploader, player)
        rows, names = [], set()
        sessions = list(found.items())
        progress.set_units(sum(store.session_count(uploader, session) for session, _ in sessions))
        for i, (session, (_, items)) in enumerate(sessions):
            progress.update(0.8 * i / max(len(sessions), 1), "reading benchmark fights")
            wanted = {item[1] for item in items if not player or item[0] == player}
            names |= wanted
            rows += [r for r in store.query(session=session, uploader=uploader, visible=True)
                     if r.get("target") in wanted and (not player or r.get("actor") == player)]
        progress.update(0.8, "working out benchmarks")
        store.saved_put("benchmarks", f"{uploader}\n{player or ''}", sig, benchmarks(rows, names))

    def loadouts(self, job, progress):
        uploader, player = job["args"]
        store = self.store
        sig = "%d:%d:%f" % (*signature(store), time.time())   # what it was read at, and when (reused for REPORT_TTL)
        progress.update(0.0, "reading your hits", force=True)
        rows = store.query(["ws", "melee", "melee_miss", "state"], uploader=uploader, visible=True)
        progress.set_units(len(rows))
        progress.update(0.5, "filling in Accuracy")
        rows, _ = fill_accuracy(rows)
        progress.update(0.8, "grouping buff states")
        store.saved_put("loadouts", f"{uploader}\n{player or ''}", sig, loadouts(rows, player))


# ---------------------------------------------------------------- monster families from BG-Wiki

def wiki_worker(store, results, stop):
    """Asks BG-Wiki about the monsters (and the monster abilities) that have no answer yet, a few at
    a time. Its state is saved for /api/timings."""
    state = {"enabled": True, "asked": 0, "left": None, "error": None, "checked": None}
    store.saved_put("status", "wiki", "", state)
    if stop.wait(5):
        return
    while not stop.is_set():
        wait = 600
        try:
            entry = results.get(store)
            names = [row["target"] for row in (entry[2].get("targets", []) if entry else [])]
            # A monster whose own page lists no resistances takes its family's, from the family's page.
            overrides = {name: family for name, (_, family) in store.saved_all("family").items()}
            wiki = {name: found for name, (_, found) in store.saved_all("wiki").items()}
            pages = {family_page(family_of(name, overrides, wiki)) for name in names if base_name(name) in wiki and not wiki[base_name(name)].get("resist")}
            asked, left, error = look_up(store, names + sorted(pages - {None}))
            abilities = list(store.saved_all("ability_seen"))
            if not error and not left and abilities:   # then the abilities monsters used on the party
                asked, left, error = look_up_abilities(store, abilities)
            state.update(asked=state["asked"] + asked, left=left, error=error, checked=time.time())
            store.saved_put("status", "wiki", "", state)
            if asked:
                log.info("wiki: looked up %d monster famil%s, %d to go", asked, "y" if asked == 1 else "ies", left)
            if error:
                log.warning("wiki: couldn't look up monster families (%s); trying again in 10 minutes", error)
            elif left or asked or not names:   # after asking, look again soon: the answers may name family pages to ask for
                wait = 20
        except Exception:
            log.exception("wiki: lookup failed")
        stop.wait(wait)


# ---------------------------------------------------------------- running it

def lane_loop(engine, lane, stop, wake=None):
    """Runs this lane's jobs until stop is set; waits for wake (or half a second) when there are none."""
    while not stop.is_set():
        try:
            worked = engine.run_one(lane)
        except Exception:   # the database was busy or closing: wait and try again
            if stop.is_set():
                return
            log.exception("engine (%s): couldn't take a job", lane)
            worked = False
        if not worked:
            if wake is not None:
                wake.wait(0.5)
                wake.clear()
            else:
                stop.wait(0.5)


class Inline:
    """The engine on threads in the web app's own process."""

    def __init__(self, store, settings):
        self.store, self.settings = store, settings
        self.stop, self.wake = threading.Event(), threading.Event()
        self.threads = []

    def start(self):
        self.store.jobs_reset()
        if not self.settings.wiki_lookup:
            self.store.saved_put("status", "wiki", "", {"enabled": False})
        engines = {lane: Engine(self.store, self.settings) for lane in LANES}
        for lane in LANES:
            self.threads.append(threading.Thread(target=lane_loop, args=(engines[lane], lane, self.stop, self.wake),
                                                 name=f"engine-{lane}", daemon=True))
        if self.settings.wiki_lookup:
            self.threads.append(threading.Thread(target=wiki_worker, args=(self.store, Results(), self.stop),
                                                 name="engine-wiki", daemon=True))
        for thread in self.threads:
            thread.start()

    def poke(self):
        self.wake.set()

    def close(self):
        self.stop.set()
        self.wake.set()
        for thread in self.threads:
            thread.join(timeout=30)


def _lane_process(settings, lane):
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s sortielog: %(message)s")
    store = Store(settings.db_path)
    stop = threading.Event()
    if lane == "background" and settings.wiki_lookup:
        threading.Thread(target=wiki_worker, args=(store, Results(), stop), daemon=True).start()
    log.info("engine: %s lane ready", lane)
    lane_loop(Engine(store, settings), lane, stop)


def main():
    """The engine on its own: one process per lane, started again if one stops."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s sortielog: %(message)s")
    settings = Settings()
    store = Store(settings.db_path)
    store.jobs_reset()
    if not settings.wiki_lookup:
        store.saved_put("status", "wiki", "", {"enabled": False})
    store.close()
    context = multiprocessing.get_context("spawn")
    processes = {}
    stopping = threading.Event()

    def stop(*_):
        stopping.set()
        for process in processes.values():
            process.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    while not stopping.is_set():
        for lane in LANES:
            process = processes.get(lane)
            if process is None or not process.is_alive():
                if process is not None:
                    log.warning("engine: the %s lane stopped (exit %s); starting it again", lane, process.exitcode)
                processes[lane] = context.Process(target=_lane_process, args=(settings, lane), name=f"engine-{lane}")
                processes[lane].start()
        stopping.wait(2)
    for process in processes.values():
        process.join(timeout=10)


if __name__ == "__main__":
    main()
