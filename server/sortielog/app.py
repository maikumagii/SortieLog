"""SortieLog ingest + live analysis server.

HTTP :8080  POST /ingest/csv (forwarder), POST /ingest (JSON), GET /api/*, dashboard at /
UDP  :5140  optional LAN live push: one JSON object per datagram

Auth: each player gets a key (SORTIELOG_KEYS="kalali:KEY1,friend:KEY2"), sent as an
"X-Token" header, "Authorization: Bearer <key>", or a "token" field in JSON/UDP rows.
The key's name is stored as the row's uploader. With no keys configured, ingest is open
and rows are stored as "anonymous".
"""

import asyncio
import collections
import csv
import hashlib
import hmac
import io
import json
import logging
import multiprocessing
import os
import queue as queue_module
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .accounts import (COOKIE, MIN_PASSWORD, SESSION_DAYS, check_password, clean_name, digest, hash_password, new_key,
                       new_session, new_slug)
from .advice import advise, build_profiles, profiles_text
from .analysis import analyze, collect_digests, parse_tp_bonus
from .benchmark import benchmarks
from .conditions import loadouts
from .families import DAMAGE_TYPES, base_name, damage_type, family_of, family_page, look_up, look_up_abilities, short_list, weaknesses
from .gearsets import gear_pdl, gear_sets
from .hp import HP_KINDS, estimate_hp
from .model import fill_accuracy, infer_cast_debuffs
from .report import REPORT_KINDS, build_target, extend_run, prepare_run, run_overview, zone_split
from .variants import target_label
from .rules import RULES_TEXT, decode
from .schema import normalize
from .store import Store

log = logging.getLogger("sortielog")
STATIC = Path(__file__).parent / "static"
ANALYSIS_KINDS = ["ws", "melee", "melee_miss", "party_action"]   # party actions: Dia casts
MAX_BODY = 5_000_000
SLOW_SECONDS = float(os.environ.get("SORTIELOG_SLOW_MS", "500")) / 1000   # requests slower than this are logged
RESULT_VERSION = 3   # bump when a saved analysis from the previous code can't be served as it is
REPORT_VERSION = 10  # bump when build_report's output changes, so saved reports are rebuilt once
PREBUILD_RUNS = 40   # how many of the latest runs get their report prepared after each fit
REPORT_TTL = 20   # seconds a run's report is reused while its inputs keep changing
ADDON_URL = "https://github.com/maikumagii/SortieLog"
ADDON_FILE = "https://raw.githubusercontent.com/maikumagii/SortieLog/main/SortieLog.lua"


def parse_keys(text, legacy_token=""):
    """'kalali:abc,friend:def' -> {'abc': 'kalali', 'def': 'friend'} (key -> uploader name)."""
    keys = {}
    for part in (text or "").split(","):
        if ":" in part:
            name, key = part.split(":", 1)
            if name.strip() and key.strip():
                keys[key.strip()] = name.strip()
    if legacy_token:
        keys.setdefault(legacy_token, "default")
    return keys


class Auth:
    """Who an upload belongs to. A key is either one of the fixed ones in SORTIELOG_KEYS or an
    account's own key (looked up by its hash). With accounts off and no fixed keys, anyone can
    upload and rows are stored as "anonymous"."""

    def __init__(self, keys, accounts=False):
        self.keys = keys
        self.accounts = accounts
        self.store = None   # set once the database is open
        if not keys and not accounts:
            log.warning("No SORTIELOG_KEYS set: ingest is open to anyone who can reach it")

    def uploader(self, key):
        """Uploader name for a key, or None if it's rejected."""
        if not self.keys and not self.accounts:
            return "anonymous"
        if key and key in self.keys:
            return self.keys[key]
        if key and self.accounts and self.store is not None:
            return self.store.account_for_key(digest(key))
        return None

    def from_request(self, request, body_token=None):
        header = request.headers.get("x-token")
        if not header:
            bearer = request.headers.get("authorization", "")
            header = bearer[7:].strip() if bearer.lower().startswith("bearer ") else None
        name = self.uploader(header or body_token)
        if name is None:
            raise HTTPException(status_code=401, detail="bad or missing key")
        return name


class UdpIngest(asyncio.DatagramProtocol):
    def __init__(self, store, auth):
        self.store = store
        self.auth = auth

    def datagram_received(self, data, addr):
        try:
            obj = json.loads(data.decode("utf-8", errors="replace"))
        except ValueError:
            self.store.rejected += 1
            return
        name = self.auth.uploader(obj.get("token")) if isinstance(obj, dict) else None
        if name is None:
            self.store.rejected += 1
            return
        self.store.insert([normalize(obj)], name)


def _fit(store, args, tp_bonus, level_diff, report, on_rows):
    """One analysis over the stored rows: the slow part, minutes on a small server."""
    target, session, uploader, minutes = args
    started = time.time()
    since = time.time() - minutes * 60 if minutes else None
    if args == (None, None, None, None):
        # All data: merge each session's saved tallies; only sessions with new rows are read again.
        digests, redone = collect_digests(store, tp_bonus, report)
        rows = range(sum(d["rows"] for d in digests))
        on_rows(len(rows))
        result = analyze(None, tp_bonus, level_diff, report, cache=store, digests=digests)
        result.update(sessions=len(digests), sessions_read=redone)
    else:
        rows = store.query(ANALYSIS_KINDS, target, session, since, uploader=uploader)
        on_rows(len(rows))
        result = analyze(rows, tp_bonus, level_diff, report, cache=store)
    result.update(rows=len(rows), computed_at=time.time(), fit_seconds=time.time() - started, version=RESULT_VERSION)
    return result


def _hp(store, known):
    multi = {name.split(" @ ")[0].split(" [")[0] for name in known if " @ " in name}
    return estimate_hp(store.query(HP_KINDS), lambda row: target_label(row, multi))


def _fit_job(db_path, args, tp_bonus, level_diff, conn):
    """Runs a fit in a process of its own. In the web process a fit holds Python's interpreter
    lock for minutes and every page request crawls behind it; here it only costs a CPU core."""
    try:
        os.nice(10)   # page requests come first
    except (AttributeError, OSError):
        pass
    store = Store(db_path)
    try:
        result = _fit(store, args, tp_bonus, level_diff, lambda text, fraction: conn.send(("progress", text, fraction)),
                      lambda n: conn.send(("rows", n)))
        conn.send(("done", result))
    except Exception as err:
        log.exception("analysis failed")
        conn.send(("error", str(err)))
    finally:
        store.close()
        conn.close()


def create_app(db_path=None, udp_port=None, keys=None, tp_bonus=None, level_diff=None, fit_process=None,
               wiki_lookup=None, accounts=None):
    db_path = db_path or os.environ.get("SORTIELOG_DB", "/data/sortielog.db")
    if wiki_lookup is None:   # look monster families up on BG-Wiki (set in the Docker image)
        wiki_lookup = os.environ.get("SORTIELOG_WIKI", "0") == "1"
    if fit_process is None:
        fit_process = os.environ.get("SORTIELOG_FIT_PROCESS", "0") == "1"
    udp_port = int(os.environ.get("SORTIELOG_UDP_PORT", "0")) if udp_port is None else udp_port
    if keys is None:
        keys = parse_keys(os.environ.get("SORTIELOG_KEYS", ""), os.environ.get("SORTIELOG_TOKEN", ""))
    tp_bonus = parse_tp_bonus(os.environ.get("SORTIELOG_TP_BONUS", "")) if tp_bonus is None else tp_bonus
    level_diff = float(os.environ.get("SORTIELOG_LEVEL_DIFF", "0") or 0) if level_diff is None else level_diff
    if accounts is None:   # sign-in, own-characters-only and private run links (set in the Docker image)
        accounts = os.environ.get("SORTIELOG_ACCOUNTS", "0") == "1"
    signup_mode = os.environ.get("SORTIELOG_SIGNUP", "open")        # "open", or "closed"
    invite_code = os.environ.get("SORTIELOG_INVITE", "")            # if set, signing up needs it
    auth = Auth(keys, accounts)

    @asynccontextmanager
    async def lifespan(app):
        app.state.store = Store(db_path)
        auth.store = app.state.store
        # Saved analyses are served straight away; they refit only if the data has changed since.
        # One from an older version lacks newer fields (monster states, HP), so it's worked out again;
        # the per-monster fits it's made from are stored separately, so that takes seconds.
        for key, sig, saved, result in app.state.store.load_results():
            if result.get("version") == RESULT_VERSION:
                cache[key] = (sig, saved, result)
        transport = None
        if udp_port:
            loop = asyncio.get_running_loop()
            transport, _ = await loop.create_datagram_endpoint(
                lambda: UdpIngest(app.state.store, auth), local_addr=("0.0.0.0", udp_port))
            log.info("UDP ingest listening on %d", udp_port)
        if wiki_lookup:
            threading.Thread(target=wiki_worker, args=(lambda: app.state.store,), daemon=True).start()
        try:
            yield
        finally:
            if transport:
                transport.close()
            app.state.store.close()

    app = FastAPI(title="SortieLog", lifespan=lifespan)
    if not log.handlers and not logging.getLogger().handlers:   # uvicorn only sets up its own loggers
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s sortielog: %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)

    # Where the time goes: slow requests and the stages of each fit are logged (docker compose
    # logs sortielog) and kept for /api/timings.
    slow_requests = collections.deque(maxlen=50)
    fit_history = collections.deque(maxlen=10)

    @app.middleware("http")
    async def time_requests(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        seconds = time.perf_counter() - started
        if seconds >= SLOW_SECONDS:
            path = request.url.path + ("?" + request.url.query if request.url.query else "")
            fitting = bool(progress.get("key"))
            slow_requests.append({"t": time.time(), "path": path, "seconds": round(seconds, 2), "fit_running": fitting})
            log.info("slow request: %.2fs %s %s%s", seconds, request.method, path, " (a fit was running)" if fitting else "")
        return response

    async def read_body(request):
        body = await request.body()
        if len(body) > MAX_BODY:
            raise HTTPException(status_code=413, detail="batch too large")
        return body

    @app.get("/health")
    def health(request: Request):
        store = request.app.state.store
        return {"ok": True, "events": store.count(), "rejected": store.rejected}

    @app.post("/ingest")
    async def ingest(request: Request):
        try:
            payload = json.loads(await read_body(request))
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid JSON")
        items = payload if isinstance(payload, list) else [payload]
        if not all(isinstance(item, dict) for item in items):
            raise HTTPException(status_code=400, detail="expected an object or a list of objects")
        name = await asyncio.to_thread(auth.from_request, request, items[0].get("token") if items else None)
        accepted = await asyncio.to_thread(lambda: request.app.state.store.insert([normalize(item) for item in items], name))
        return {"accepted": accepted}

    @app.post("/ingest/csv")
    async def ingest_csv(request: Request):
        # Read the whole body before checking the key: answering 401 mid-upload makes the
        # server close the connection, which Cloudflare reports as a 502 instead of the 401.
        body = await read_body(request)
        name = await asyncio.to_thread(auth.from_request, request)

        def work():
            rows = [normalize(row) for row in csv.DictReader(io.StringIO(body.decode("utf-8", errors="replace")))]
            return {"received": len(rows), "accepted": request.app.state.store.insert(rows, name)}
        return await asyncio.to_thread(work)

    @app.post("/ingest/v2")
    async def ingest_v2(request: Request):
        """The addon's compact upload (see rules.py). It decodes to the same rows as the CSV."""
        body = await read_body(request)   # read fully before checking the key, as for CSV
        name = await asyncio.to_thread(auth.from_request, request)

        def work():
            try:
                rows = [normalize(row) for row in decode(body.decode("utf-8", errors="replace"))]
            except (ValueError, IndexError) as problem:
                raise HTTPException(status_code=400, detail=f"couldn't read the upload: {problem}")
            return {"received": len(rows), "accepted": request.app.state.store.insert(rows, name)}
        return await asyncio.to_thread(work)

    @app.get("/api/rules.txt", response_class=PlainTextResponse)
    def rules_txt():
        """The ruleset the addon captures and uploads by, and the addon version this server wants."""
        return RULES_TEXT

    # ---- accounts
    attempts = collections.defaultdict(collections.deque)   # address -> times of recent sign-in / sign-up tries

    def throttle(request):
        """At most 10 tries per 10 minutes from one address, so passwords can't be guessed at speed."""
        address = request.headers.get("cf-connecting-ip") or (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() \
            or (request.client.host if request.client else "?")
        recent, now = attempts[address], time.time()
        while recent and now - recent[0] > 600:
            recent.popleft()
        if len(recent) >= 10:
            raise HTTPException(status_code=429, detail="Too many tries. Wait a few minutes.")
        recent.append(now)
        if len(attempts) > 5000:
            attempts.clear()

    def viewer(request):
        """The account signed in on this browser, or None."""
        token = request.cookies.get(COOKIE)
        return request.app.state.store.web_session_account(digest(token)) if accounts and token else None

    def may_see(request, uploader):
        """Whether this request may list that uploader's own things. With accounts off, anyone may."""
        return not accounts or (bool(uploader) and viewer(request) == uploader)

    def own(request, uploader):
        if not may_see(request, uploader):
            raise HTTPException(status_code=403 if viewer(request) else 401, detail="Sign in to see that.")

    def start_session(request, response, name):
        token = new_session()
        request.app.state.store.web_session_put(digest(token), name, time.time() + SESSION_DAYS * 86400)
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=secure, path="/")

    async def body_json(request):
        try:
            data = json.loads(await read_body(request))
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="Expected a JSON object.")
        return data

    @app.get("/api/me")
    def me(request: Request):
        """Who is signed in and which characters are theirs. With accounts off, everyone is nobody."""
        name = viewer(request)
        store = request.app.state.store
        characters = sorted({run["player"] for run in all_runs(store) if run["uploader"] == name and run.get("player")}) if name else []
        return {"accounts": accounts, "account": name, "characters": characters,
                "has_key": bool(name and (store.account(name) or {}).get("key_hash")),
                "signup": "closed" if signup_mode != "open" else "invite" if invite_code else "open"}

    @app.post("/api/account/signup")
    async def signup(request: Request, response: Response):
        if not accounts or signup_mode != "open":
            raise HTTPException(status_code=403, detail="New accounts are closed.")
        throttle(request)
        data = await body_json(request)

        def work():
            store = request.app.state.store
            name, password = clean_name(data.get("name")), str(data.get("password") or "")
            if not name:
                raise HTTPException(status_code=400, detail="Pick a name of 3 to 20 letters, numbers or underscores.")
            if len(password) < MIN_PASSWORD:
                raise HTTPException(status_code=400, detail=f"Use a password of at least {MIN_PASSWORD} characters.")
            if invite_code and not hmac.compare_digest(str(data.get("invite") or ""), invite_code):
                raise HTTPException(status_code=403, detail="That invite code isn't right.")
            # A name that already has uploads belongs to whoever holds its upload key.
            fixed = {uploader: key for key, uploader in auth.keys.items()}
            if (name in fixed or store.uploader_exists(name)) and not (
                    name in fixed and hmac.compare_digest(str(data.get("key") or ""), fixed[name])):
                raise HTTPException(status_code=409, detail="That name already has uploads. Enter its upload key to claim it.")
            key = new_key()
            if not store.account_create(name, hash_password(password), digest(key)):
                raise HTTPException(status_code=409, detail="That name is taken.")
            start_session(request, response, name)
            return {"account": name, "key": key}
        return await asyncio.to_thread(work)

    @app.post("/api/account/signin")
    async def signin(request: Request, response: Response):
        if not accounts:
            raise HTTPException(status_code=404, detail="Accounts aren't in use on this server.")
        throttle(request)
        data = await body_json(request)

        def work():
            found = request.app.state.store.account(clean_name(data.get("name")) or "")
            # Checking a password even when there's no such account keeps the two cases the same speed.
            good = check_password(str(data.get("password") or ""), found["password"] if found else hash_password("x"))
            if not found or not good:
                raise HTTPException(status_code=401, detail="That name and password don't match.")
            start_session(request, response, found["name"])
            return {"account": found["name"]}
        return await asyncio.to_thread(work)

    @app.post("/api/account/reset")
    async def reset_password(request: Request, response: Response):
        """A forgotten password is replaced by proving you hold the account's upload key (it's in
        the addon's settings file on your own machine). Signs this browser in with the new one."""
        if not accounts:
            raise HTTPException(status_code=404, detail="Accounts aren't in use on this server.")
        throttle(request)
        data = await body_json(request)

        def work():
            store = request.app.state.store
            found = store.account(clean_name(data.get("name")) or "")
            key, fresh = str(data.get("key") or ""), str(data.get("password") or "")
            fixed = {uploader: secret for secret, uploader in auth.keys.items()}
            holds = bool(found and key) and (hmac.compare_digest(digest(key), found["key_hash"] or "")
                                             or hmac.compare_digest(key, fixed.get(found["name"], "")))
            if not holds:
                raise HTTPException(status_code=401, detail="That name and upload key don't match.")
            if len(fresh) < MIN_PASSWORD:
                raise HTTPException(status_code=400, detail=f"Use a password of at least {MIN_PASSWORD} characters.")
            store.account_update(found["name"], password=hash_password(fresh))
            store.web_session_drop(account=found["name"])
            start_session(request, response, found["name"])
            return {"account": found["name"]}
        return await asyncio.to_thread(work)

    @app.post("/api/account/signout")
    def signout(request: Request, response: Response):
        token = request.cookies.get(COOKIE)
        if token:
            request.app.state.store.web_session_drop(digest(token))
        response.delete_cookie(COOKIE, path="/")
        return {"account": None}

    @app.post("/api/account/key")
    def make_key(request: Request):
        """A new upload key for the signed-in account. It replaces the old one and is shown once."""
        name = viewer(request)
        if not name:
            raise HTTPException(status_code=401, detail="Sign in first.")
        key = new_key()
        request.app.state.store.account_update(name, key_hash=digest(key))
        return {"key": key}

    @app.post("/api/account/password")
    async def change_password(request: Request, response: Response):
        name = await asyncio.to_thread(viewer, request)
        if not name:
            raise HTTPException(status_code=401, detail="Sign in first.")
        throttle(request)
        data = await body_json(request)

        def work():
            store = request.app.state.store
            if not check_password(str(data.get("current") or ""), store.account(name)["password"]):
                raise HTTPException(status_code=401, detail="That isn't your current password.")
            if len(str(data.get("new") or "")) < MIN_PASSWORD:
                raise HTTPException(status_code=400, detail=f"Use a password of at least {MIN_PASSWORD} characters.")
            store.account_update(name, password=hash_password(str(data["new"])))
            store.web_session_drop(account=name)   # every browser signs in again, this one straight away
            start_session(request, response, name)
            return {"account": name}
        return await asyncio.to_thread(work)

    @app.get("/api/sessions")
    def sessions(request: Request, uploader: str | None = None):
        if accounts:   # only your own
            uploader = viewer(request)
            own(request, uploader)
        return request.app.state.store.sessions(uploader)

    @app.get("/api/targets")
    def targets(request: Request, session: str | None = None):
        return request.app.state.store.distinct("target", session)

    @app.get("/api/uploaders")
    def uploaders(request: Request):
        if accounts:
            return [name for name in [viewer(request)] if name]
        return request.app.state.store.distinct("uploader")

    @app.get("/api/events")
    def events(request: Request, kind: str | None = None, target: str | None = None,
               session: str | None = None, uploader: str | None = None,
               after_id: int | None = None, limit: int = 200):
        kinds = kind.split(",") if kind else None
        if accounts:   # raw rows are only handed to the account that uploaded them
            uploader = viewer(request)
            own(request, uploader)
        return request.app.state.store.query(kinds, target, session, after_id=after_id, limit=min(limit, 5000),
                                             newest_first=after_id is None, uploader=uploader)

    # Model fits take tens of seconds on a Pi, so requests never compute. They return the cached
    # result (or a "fitting" placeholder) and queue a refit; one worker thread runs fits one at a
    # time, each filter queued at most once. Without this, every dashboard poll during the first
    # fit started another fit and the server stopped answering anything.
    cache, cache_lock = {}, threading.Lock()
    queued, work = set(), queue_module.Queue()
    progress = {}   # the fit in progress: key, text, fraction, started

    def signature(store):
        return store.count(), store.revision()

    def fit_elsewhere(args, report, on_rows):
        """Runs the fit in a child process and relays its progress; this thread only waits."""
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_fit_job, args=(db_path, args, tp_bonus, level_diff, sender), daemon=True)
        process.start()
        sender.close()
        try:
            while True:
                if not receiver.poll(1.0):
                    if not process.is_alive() and not receiver.poll(0):
                        raise RuntimeError("the fit process stopped without a result")
                    continue
                try:
                    message = receiver.recv()
                except EOFError:
                    raise RuntimeError("the fit process stopped without a result")
                if message[0] == "progress":
                    report(message[1], message[2])
                elif message[0] == "rows":
                    on_rows(message[1])
                elif message[0] == "done":
                    return message[1]
                else:
                    raise RuntimeError(message[1])
        finally:
            receiver.close()
            process.join(timeout=5)

    def worker(store_getter):
        while True:
            key, args = work.get()
            store = store_getter()
            started = time.time()
            with cache_lock:
                progress.clear()
                progress.update(key=key, text="loading rows", fraction=0.0, started=started)

            stages, current = [], ["loading rows", started]

            def report(text, fraction):
                stage = text.split(": ")[0]   # "DEF fit 1/2: Bat (Kalali, 9900 hits)", without the step
                if stage != current[0]:
                    stages.append((current[0], time.time() - current[1]))
                    current[:] = [stage, time.time()]
                with cache_lock:   # never let the bar move backwards (refits restart a stage)
                    progress.update(text=text, fraction=max(progress.get("fraction", 0.0), min(fraction, 1.0)))

            def on_rows(count):
                with cache_lock:
                    progress.update(rows=count)

            try:
                if fit_process:
                    result = fit_elsewhere(args, report, on_rows)
                else:
                    result = _fit(store, args, tp_bonus, level_diff, report, on_rows)
            except Exception as err:   # keep serving; don't retry in a loop
                log.exception("analysis failed")
                result = {"status": "error", "error": str(err), "computed_at": time.time()}
            stages.append((current[0], time.time() - current[1]))
            total = time.time() - started
            fitted = [f"{f.get('target')} ({f.get('player')})" for kind in ("def_fits", "eva_fits")
                      for f in result.get(kind, []) if not (f.get("cache") or {}).get("cached")]
            fit_history.append({"t": time.time(), "key": key, "seconds": round(total, 1), "rows": result.get("rows"),
                                "refitted": fitted, "error": result.get("error"),
                                "stages": [{"stage": name, "seconds": round(spent, 1)} for name, spent in stages]})
            log.info("fit %s: %.1fs over %s rows; refitted: %s; stages: %s", "all data" if key == FULL else key, total,
                     result.get("rows"), ", ".join(fitted) or "nothing (all reused)",
                     "; ".join(f"{name} {spent:.1f}s" for name, spent in stages if spent >= 1) or "all under 1s")
            sig = signature(store)
            with cache_lock:
                cache[key] = (sig, time.time(), result)
                queued.discard(key)
                progress.clear()
            if result.get("status") != "error":
                try:
                    store.save_result(key, sig, result)   # so a restart can serve it without refitting
                except Exception:
                    log.exception("couldn't save analysis result")
                if key == FULL and work.empty():
                    try:
                        prebuild_reports(store, result)
                    except Exception:
                        log.exception("couldn't prepare run reports")

    FULL = repr((None, None, None, None))

    # Monster families come from BG-Wiki. A thread of its own asks about the monsters that have
    # no answer yet, a few at a time, whether or not a fit ever runs; /api/timings says how it went.
    ability_names = set()   # monster abilities seen in runs, to be looked up
    wiki_state = {"enabled": wiki_lookup, "asked": 0, "left": None, "error": None, "checked": None}

    def wiki_worker(store_getter):
        time.sleep(5)
        while True:
            wait = 600
            try:
                entry = cache.get(FULL)
                names = [row["target"] for row in (entry[2].get("targets", []) if entry else [])]
                # A monster whose own page lists no resistances takes its family's, from the family's page.
                overrides = {name: family for name, (_, family) in store_getter().saved_all("family").items()}
                wiki = {name: found for name, (_, found) in store_getter().saved_all("wiki").items()}
                pages = {family_page(family_of(name, overrides, wiki)) for name in names if base_name(name) in wiki and not wiki[base_name(name)].get("resist")}
                asked, left, error = look_up(store_getter(), names + sorted(pages - {None}))
                if not error and not left and ability_names:   # then the abilities monsters used on the party
                    asked, left, error = look_up_abilities(store_getter(), list(ability_names))
                wiki_state.update(asked=wiki_state["asked"] + asked, left=left, error=error, checked=time.time())
                if asked:
                    log.info("wiki: looked up %d monster famil%s, %d to go", asked, "y" if asked == 1 else "ies", left)
                if error:
                    log.warning("wiki: couldn't look up monster families (%s); trying again in 10 minutes", error)
                elif left or asked or not names:   # after asking, look again soon: the answers may name family pages to ask for
                    wait = 20
            except Exception:
                log.exception("wiki: lookup failed")
            time.sleep(wait)

    @app.get("/api/analysis")
    def analysis(request: Request, target: str | None = None, session: str | None = None,
                 uploader: str | None = None, minutes: float | None = None):
        store = request.app.state.store
        ensure_worker(request)
        args = (target, session, uploader, minutes)
        key = repr(args)
        now = time.time()
        with cache_lock:
            entry = cache.get(key)
            stale = (entry is None or entry[0] != signature(store)
                     or bool(minutes and now - entry[1] > 30))
            if stale and key not in queued and (entry is None or now - entry[1] > 15):
                queued.add(key)
                work.put((key, args))
            pending = len(queued)
            fitting = None
            if progress.get("key") == key:
                fitting = {"text": progress.get("text"), "fraction": progress.get("fraction", 0.0),
                           "elapsed": now - progress["started"], "rows": progress.get("rows")}
            elif key in queued:
                busy = bool(progress.get("key"))
                fitting = {"text": "waiting for another fit to finish" if busy else "starting…",
                           "fraction": 0.0, "elapsed": 0.0}
            if entry is None and key != FULL:
                # Never fitted for this filter: show the all-data result (marked) until its own fit lands.
                full = cache.get(FULL)
                if full is not None:
                    return dict(full[2], stale=True, fallback="all data", pending=pending, progress=fitting)
        if entry is None:
            return {"status": "fitting", "pending": pending, "progress": fitting, "targets": [], "def_fits": [],
                    "eva_fits": [], "ws": [], "melee": [], "rows": None}
        return dict(entry[2], stale=stale, pending=pending, progress=fitting)

    def full_result(store):
        """The all-data analysis (queued for a refit like the dashboard's), or None while fitting."""
        now = time.time()
        with cache_lock:
            entry = cache.get(FULL)
            stale = entry is None or entry[0] != signature(store)
            if stale and FULL not in queued and (entry is None or now - entry[1] > 15):
                queued.add(FULL)
                work.put((FULL, (None, None, None, None)))
        return entry[2] if entry else None

    def ensure_worker(request):
        with cache_lock:
            if not getattr(request.app.state, "worker", None):
                request.app.state.worker = threading.Thread(target=worker, args=(lambda: request.app.state.store,),
                                                            daemon=True)
                request.app.state.worker.start()

    hp_cache = {}

    def profiles_with_hp(store, result):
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

    @app.get("/api/profiles")
    def profiles(request: Request):
        ensure_worker(request)
        result = full_result(request.app.state.store)
        return {"status": "fitting" if result is None else "ok", "fitting": fit_status(),
                "profiles": profiles_with_hp(request.app.state.store, result),
                "debuff_rates": result.get("debuff_rates", []) if result else [],
                "computed_at": result.get("computed_at") if result else None}

    @app.get("/api/profiles.txt", response_class=PlainTextResponse)
    def profiles_txt(request: Request):
        """Compact profiles for the addon's in-game display."""
        ensure_worker(request)
        result = full_result(request.app.state.store)
        return profiles_text(with_wiki(request.app.state.store, build_profiles(result))) if result else ""

    @app.get("/api/live")
    def live(request: Request, minutes: float = 15):
        """Each player's latest state with advice against the target's profile."""
        ensure_worker(request)
        store = request.app.state.store
        result = full_result(store)
        known = build_profiles(result) if result else {}
        out = []
        mine = viewer(request)
        for state in store.latest_states(time.time() - minutes * 60):
            if accounts and state.get("uploader") != mine:
                continue   # "right now" is for your own characters
            casts = store.casts_on(state["target_id"], state["t"] - 200) if state.get("target_id") is not None else []
            rebuilt, _ = infer_cast_debuffs(casts + [state])   # rebuild Dia from recent casts
            state = rebuilt[-1]
            entry = {"player": state.get("actor"), "uploader": state.get("uploader"), "target": state.get("target"),
                     "t": state.get("t"), "age": time.time() - state["t"], "context": state.get("mob_status") or "none",
                     "attack": state.get("attack"), "accuracy": state.get("accuracy"), "acc_sub": state.get("acc_sub"),
                     "weapon": state.get("weapon")}
            # Same variant label the analysis uses: flags like hard / v25, and the zone when a name has
            # profiles in more than one zone.
            multi = {name.split(" @ ")[0].split(" [")[0] for name in known if " @ " in name}
            entry["target"] = target_label(state, multi)
            profile = known.get(entry["target"]) or known.get(state.get("target"))
            if profile:
                entry["profile"] = {k: profile[k] for k in ("def", "eva", "eva_max", "confident", "def_confidence")}
                ws = store.latest_ws(state.get("uploader"), state.get("actor"), time.time() - minutes * 60)
                entry["advice"] = advise(profile, state, ws)
            else:
                entry["advice"] = None
            out.append(entry)
        return {"status": "fitting" if result is None else "ok", "players": out}

    def fit_status():
        with cache_lock:
            if not progress.get("key"):
                return None
            return {"text": progress.get("text"), "fraction": progress.get("fraction", 0.0),
                    "elapsed": time.time() - progress["started"], "pending": len(queued)}

    @app.get("/api/timings")
    def timings():
        """Recent slow requests and what the last fits spent their time on."""
        return {"slow_after_seconds": SLOW_SECONDS, "slow_requests": list(slow_requests)[::-1],
                "fits": list(fit_history)[::-1], "fit_running": dict(progress) or None, "wiki": wiki_state}

    @app.get("/api/foods")
    def foods(request: Request):
        """Every food seen, with the stats read from its description."""
        return request.app.state.store.foods()

    @app.get("/api/config")
    def config():
        """What the setup page needs: where the addon lives and whether uploads need a key."""
        return {"addon_url": os.environ.get("SORTIELOG_ADDON_URL", ADDON_URL),
                "addon_file": os.environ.get("SORTIELOG_ADDON_FILE", ADDON_FILE),
                "keys_required": bool(auth.keys) or accounts, "accounts": accounts}

    @app.get("/api/whoami")
    def whoami(request: Request):
        """Checks a player key (X-Token) and says what has arrived under it."""
        name = auth.from_request(request)
        return dict(request.app.state.store.uploader_summary(name), uploader=name, now=time.time())

    runs_cache = {}

    def all_runs(store):
        """Every run. A session's runs are saved with its row count and only worked out again when
        that session gets new rows, so finished runs are read back, never rebuilt."""
        sig = (store.count(), store.revision())
        cached = runs_cache.get("all")
        if cached is not None and (cached[0] == sig or time.time() - cached[2] < REPORT_TTL):
            return cached[1]
        saved, found, rebuilt = store.saved_all("runs"), [], 0
        for uploader, session, rows in store.session_sizes():
            if uploader is None or session is None:
                continue
            key, wanted = f"{uploader}\n{session}", f"{rows}:{sig[1]}"
            entry = saved.get(key)
            if entry is None or entry[0] != wanted:
                entry = (wanted, store.runs(uploader, session))
                store.saved_put("runs", key, *entry)
                rebuilt += 1
            found.extend(entry[1])
        found.sort(key=lambda r: -(r["last"] or 0))
        if rebuilt:
            log.info("runs: worked out %d session(s) again, %d run(s) in all", rebuilt, len(found))
        runs_cache["all"] = (sig, found, time.time())
        return found

    @app.get("/api/players")
    def players(request: Request):
        # From the saved run list, so this never reads the hit rows.
        found, mine = {}, viewer(request)
        for run in all_runs(request.app.state.store):
            if not run.get("player") or (accounts and run["uploader"] != mine):
                continue   # signed in, you see your own characters; signed out, none
            entry = found.setdefault((run["uploader"], run["player"]),
                                     {"uploader": run["uploader"], "player": run["player"], "last": 0, "runs": 0})
            entry["runs"] += 1
            entry["last"] = max(entry["last"], run["last"] or 0)
        return sorted(found.values(), key=lambda p: -p["last"])

    @app.get("/api/runs")
    def runs(request: Request, uploader: str | None = None):
        """Runs, each with the unguessable link ("slug") it's opened and shared by."""
        store = request.app.state.store
        if accounts:
            uploader = viewer(request)
            own(request, uploader)
        found = [dict(r) for r in all_runs(store) if not uploader or r["uploader"] == uploader]
        by_uploader = collections.defaultdict(list)
        for run in found:
            by_uploader[run["uploader"]].append(run["session"])
        slugs = {name: store.run_slugs(name, ids, new_slug) for name, ids in by_uploader.items()}
        for run in found:
            run["slug"] = slugs[run["uploader"]][run["session"]]
        return found

    def which_run(request, run, uploader, session):
        """The (uploader, run id) a report request is about. A run's link works for anyone who has
        it; asking by uploader and session is only for the account that owns them."""
        if run:
            found = request.app.state.store.run_for_slug(run)
            if not found:
                raise HTTPException(status_code=404, detail="No run has that link.")
            return found
        if not uploader or not session:
            raise HTTPException(status_code=400, detail="Say which run.")
        own(request, uploader)
        return uploader, session

    # A run's report is kept in pieces: an overview (who, when, food, the group's damage) and one
    # piece per monster. Each piece is saved with what it was built from, so it's read back until
    # that changes: a monster's piece when that monster gets new rows or its estimates move, the
    # overview when the run gets new rows. The page asks for the pieces one at a time and fills
    # each section in as it arrives.
    pieces, prepared, prepare_lock = {}, {}, threading.Lock()

    def profile_hash(known, labels):
        multi = {name.split(" @ ")[0].split(" [")[0] for name in known if " @ " in name}
        used = []
        for label in sorted(set(labels)):
            base = label.split(" @ ")[0].split(" [")[0]
            used.append([label, known.get(label), known.get(base), base in multi])
        return hashlib.sha1(json.dumps(used, sort_keys=True, default=list).encode()).hexdigest()[:16]

    def prepared_run(store, known, uploader, session):
        """The run's rows, read and prepared once and shared by every piece asked for around the
        same time (requests for several monsters arrive together and wait here for one read).
        When rows arrive during a run, only the new ones are read and prepared; the whole run is
        read again only when stored rows were changed (the revision moved) or the profiles now
        split a monster by zone differently."""
        count, revision, multi = store.session_count(uploader, session.partition("~")[0]), store.revision(), zone_split(known)
        with prepare_lock:
            entry = prepared.get((uploader, session))
            if entry and (entry["count"], entry["revision"], entry["prep"]["multi"]) == (count, revision, multi):
                return entry["prep"]
            started, prep = time.perf_counter(), None
            foods, pdl = store.foods(), gear_pdl(store.gear_pieces(uploader), store.items())
            if entry and entry["revision"] == revision and entry["prep"]["multi"] == multi:
                ids = store.run_ids(REPORT_KINDS, uploader, session)
                if ids[:len(entry["ids"])] == entry["ids"]:   # the rows read before are all still there
                    new = store.rows_by_id(ids[len(entry["ids"]):])
                    prep = extend_run(entry["prep"], new, known, foods, pdl)
                    log.info("run %s %s: added %d new row(s) in %.2fs", uploader, session, len(new), time.perf_counter() - started)
            if prep is None:
                why = ("" if entry is None else " (rows were changed)" if entry["revision"] != revision
                       else " (monsters are split by zone differently)" if entry["prep"]["multi"] != multi else " (rows moved)")
                log.info("run %s %s: reading all its rows%s", uploader, session, why)
                found = store.run_rows(REPORT_KINDS, uploader, session)
                read = time.perf_counter()
                log.info("run %s %s: read %d rows in %.2fs, preparing them", uploader, session, len(found), read - started)
                prep, ids = prepare_run(found, known, foods, pdl), [r["id"] for r in found]
                log.info("run %s %s: prepared %d rows in %.2fs (%d monster(s))", uploader, session, len(found),
                         time.perf_counter() - read, len(prep["by_target"]))
            prepared.pop((uploader, session), None)
            while len(prepared) >= 6:
                prepared.pop(next(iter(prepared)))
            prepared[(uploader, session)] = {"count": count, "revision": revision, "ids": ids, "prep": prep}
        return prep

    def piece(store, key, sig_of, build):
        """A saved piece if it's still current, else built and saved. sig_of(value or None) -> sig."""
        cached = pieces.get(key)
        if cached is None:
            cached = pieces[key] = store.saved_get("piece", key)
        if cached is not None and cached[0] == sig_of(cached[1]):
            return cached[1]
        value = build()
        if len(pieces) > 2000:
            pieces.clear()
        pieces[key] = (sig_of(value), value)
        store.saved_put("piece", key, *pieces[key])
        return value

    def overview_piece(store, known, uploader, session):
        rows = store.session_count(uploader, session.partition("~")[0])
        sig = f"{REPORT_VERSION}:{rows}:{store.revision()}"
        return piece(store, f"{uploader}\n{session}\n", lambda value: sig,
                     lambda: run_overview(prepared_run(store, known, uploader, session)))

    def monster_piece(store, known, uploader, session, name, counts=None):
        """The cards for one monster name in a run (more than one only when the name has variants)."""
        counts = store.target_counts(uploader, session.partition("~")[0]) if counts is None else counts
        revision = store.revision()

        def sig_of(value):
            labels = [entry["target"] for entry in (value or {}).get("entries", [])]
            return f"{REPORT_VERSION}:{counts.get(name, 0)}:{revision}:{profile_hash(known, labels)}"

        def build():
            asked = time.perf_counter()
            log.info("report %s %s: building %s", uploader, session, name)
            prep = prepared_run(store, known, uploader, session)
            started = time.perf_counter()
            groups = [(label, group) for label, group in prep["by_target"].items() if group[0].get("target") == name]
            entries = [build_target(label, group, known, level_diff, None, prep["head"].get("player"))
                       for label, group in groups]
            log.info("report %s %s: built %s in %.2fs from %d rows (%.2fs waiting for the run's rows)", uploader, session,
                     name, time.perf_counter() - started, sum(len(g) for _, g in groups), started - asked)
            return {"entries": entries}

        return piece(store, f"{uploader}\n{session}\n{name}", sig_of, build)["entries"]

    def run_report(store, result, uploader, session):
        """The whole report, put together from its pieces."""
        known = profiles_with_hp(store, result)
        overview = overview_piece(store, known, uploader, session)
        counts = store.target_counts(uploader, session.partition("~")[0])
        built = {k: v for k, v in overview.items() if k != "monsters"}
        built["targets"] = []
        for name in dict.fromkeys(m["name"] for m in overview["monsters"]):
            built["targets"] += monster_piece(store, known, uploader, session, name, counts)
        built["targets"].sort(key=lambda e: -(e["weapon_skills"] * 5 + e["swings"]))
        if built["targets"]:
            built["headline"] = [dict(s, target=e["target"]) for e in built["targets"] for s in e["suggestions"]
                                 if s["level"] == "warn"][:3]
        built.update(uploader=uploader, session=session)
        return built

    def prebuild_reports(store, result):
        """After a fit, gets the latest runs' reports ready in the background, so opening a run
        reads a saved report instead of building one while you wait."""
        for run in all_runs(store)[:PREBUILD_RUNS]:
            try:
                run_report(store, result, run["uploader"], run["session"])
            except Exception:
                log.exception("couldn't prepare the report for %s %s", run.get("uploader"), run.get("session"))
            time.sleep(0.05)   # let page requests through between builds

    @app.get("/api/report")
    def report(request: Request, run: str | None = None, uploader: str | None = None, session: str | None = None):
        """One player's run against the monster profiles: where they sat against the pDIF and hit
        caps, and what to change."""
        uploader, session = which_run(request, run, uploader, session)
        ensure_worker(request)
        store = request.app.state.store
        result = full_result(store)
        built = run_report(store, result, uploader, session)
        return dict(built, status="fitting" if result is None else "ok", fitting=fit_status())

    def with_damage_types(store, overview):
        """Sorts each character's damage taken into physical, magic, breath and uncategorized.
        Done as the overview is served, not saved with it, so a type learned later shows at once."""
        support = overview.get("support")
        if not support:
            return overview
        known = {name: found for name, (_, found) in store.saved_all("ability").items()}
        players = []
        for p in support["taken"]["players"]:
            by_type = dict.fromkeys(DAMAGE_TYPES, 0)
            attacks = []
            for attack in p["attacks"]:
                kind = damage_type(attack["source"], attack["name"], known)
                by_type[kind] += attack["damage"]
                attacks.append(dict(attack, type=kind))
                if attack["source"] == "ability" and attack["name"]:
                    ability_names.add(attack["name"])
            players.append(dict(p, attacks=attacks, by_type=by_type))
        return dict(overview, support=dict(support, taken=dict(support["taken"], players=players)))

    @app.get("/api/report/overview")
    def report_overview(request: Request, run: str | None = None, uploader: str | None = None, session: str | None = None):
        """The run without its monster cards: who, when, food, group damage, and which monsters to ask for."""
        uploader, session = which_run(request, run, uploader, session)
        ensure_worker(request)
        store = request.app.state.store
        result = full_result(store)
        overview = with_damage_types(store, overview_piece(store, profiles_with_hp(store, result), uploader, session))
        return dict(overview, status="fitting" if result is None else "ok", fitting=fit_status())

    @app.get("/api/report/monster")
    def report_monster(request: Request, target: str, run: str | None = None, uploader: str | None = None,
                       session: str | None = None):
        """One monster's cards in a run. Asked for separately so the page can fill each in as it's ready."""
        uploader, session = which_run(request, run, uploader, session)
        ensure_worker(request)
        store = request.app.state.store
        return {"target": target,
                "entries": monster_piece(store, profiles_with_hp(store, full_result(store)), uploader, session, target)}

    benchmark_cache = {}

    def benchmarks_for(store, uploader, player):
        """A player's benchmarks. The sessions to read are found when sessions are digested, so
        only those are read, and the answer is kept until one of them changes."""
        full_result(store)   # keeps the digests (and with them the benchmark sessions) up to date
        found = {key.split("\n", 1)[1]: (sig, items) for key, (sig, items) in store.saved_all("bench").items()
                 if key.startswith(uploader + "\n") and any(not player or item[0] == player for item in items)}
        sig = tuple(sorted((session, entry[0]) for session, entry in found.items()))
        cached = benchmark_cache.get((uploader, player))
        if cached is None or cached[0] != sig:
            rows, names = [], set()
            for session, (_, items) in found.items():
                wanted = {item[1] for item in items if not player or item[0] == player}
                names |= wanted
                rows += [r for r in store.session_rows(uploader, session)
                         if r.get("target") in wanted and (not player or r.get("actor") == player)]
            if len(benchmark_cache) > 100:
                benchmark_cache.clear()
            cached = benchmark_cache[(uploader, player)] = (sig, benchmarks(rows, names))
        return cached[1]

    @app.get("/api/benchmark")
    def player_benchmarks(request: Request, uploader: str, player: str | None = None):
        """A player's benchmarks: fights where their hits were capped (or that they flagged), and
        what those say about them."""
        own(request, uploader)
        ensure_worker(request)
        return {"benchmarks": benchmarks_for(request.app.state.store, uploader, player), "flag": "bench"}

    @app.get("/api/gearsets")
    def player_gear_sets(request: Request, uploader: str, player: str | None = None):
        """A player's gear sets per job: what each is used for, its pieces, the Attack it gives
        against the TP set under the same buffs, and its damage limit, listed and measured."""
        own(request, uploader)
        ensure_worker(request)
        store = request.app.state.store
        measured = {}
        for found in reversed(benchmarks_for(store, uploader, player)):   # oldest first, so the latest wins
            if found.get("gear") and found.get("damage_limit") is not None:
                measured[(found.get("job"), found["gear"])] = found["damage_limit"]
        return {"jobs": gear_sets(store.gear_usage(uploader, player), store.gear_pieces(uploader), store.items(), measured)}

    loadout_cache = {}

    @app.get("/api/loadouts")
    def player_loadouts(request: Request, uploader: str, player: str | None = None):
        """The buff states this player has been logged in, with their Attack and Accuracy in each:
        what the fight planner offers instead of asking for numbers."""
        own(request, uploader)
        store = request.app.state.store
        sig = (store.count(), store.revision())
        cached = loadout_cache.get((uploader, player))
        if cached is None or (cached[0] != sig and time.time() - cached[2] >= REPORT_TTL):
            rows, _ = fill_accuracy(store.query(["ws", "melee", "melee_miss", "state"], uploader=uploader))
            if len(loadout_cache) > 200:
                loadout_cache.clear()
            cached = loadout_cache[(uploader, player)] = (sig, loadouts(rows, player), time.time())
        return cached[1]

    @app.get("/", response_class=HTMLResponse)
    def home():
        # Stamp the script and stylesheet with their modification time, so an updated server
        # never runs against a browser's cached copy of the old ones.
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        for name in ("app.js", "app.css"):
            page = page.replace(f"static/{name}", f"static/{name}?v={int((STATIC / name).stat().st_mtime)}")
        return page

    @app.get("/data", response_class=HTMLResponse)
    def data_page():
        """The model's working: fits, segments, anomalies, spreads."""
        return (STATIC / "data.html").read_text(encoding="utf-8")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    return app


app = create_app()
