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
import hmac
import io
import json
import logging
import os
import re
import threading
import time
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .accounts import (COOKIE, MIN_PASSWORD, SESSION_DAYS, check_password, clean_name, digest, hash_password, new_key,
                       new_session, new_slug)
from .advice import advise, profiles_text
from .engine import (FULL, REPORT_TTL, Inline, Results, Settings, bench_sig, character_runs, deleted_characters, every_run,
                     monster_key, monster_sig, overview_key, overview_sig, unnamed, Profiles, runs_list, signature)
from .families import DAMAGE_TYPES, damage_type
from .gearsets import gear_sets
from .model import infer_cast_debuffs
from .points import summarize as summarize_points
from .admin import set_level
from .potency import UNNAMED
from .answers import SAID_BY_UPLOADER, known_jobs, level_readings, run_answers, stated_roll
from .variants import target_label
from .rules import RULES_TEXT, decode
from .schema import normalize
from .store import Store, fought, removed

log = logging.getLogger("sortielog")
STATIC = Path(__file__).parent / "static"
MAX_BODY = 5_000_000
SLOW_SECONDS = float(os.environ.get("SORTIELOG_SLOW_MS", "500")) / 1000   # requests slower than this are logged
RUN_SETTLES = 600   # seconds after its last row before a run can be deleted
ADDON_URL = "https://github.com/maikumagii/SortieLog"
ADDON_FILE = "https://raw.githubusercontent.com/maikumagii/SortieLog/main/SortieLog.lua"
ADDON_SECONDS = 300   # a fetched copy of the addon is passed on this long before GitHub is asked again
ADDON_VERSION = re.compile(rb"_addon\.version\s*=\s*'([\d.]+)'")


def fetch_addon(timeout=15):
    """The addon's file from the repository's main branch (SORTIELOG_ADDON_FILE overrides where)."""
    url = os.environ.get("SORTIELOG_ADDON_FILE", ADDON_FILE)
    request = urllib.request.Request(url, headers={"User-Agent": "SortieLog-server"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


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


def create_app(db_path=None, udp_port=None, keys=None, tp_bonus=None, level_diff=None, engine=None,
               wiki_lookup=None, accounts=None, job_wait=None, fit_gap=None, addon_fetch=None):
    settings = Settings(db_path, tp_bonus, level_diff, wiki_lookup)
    db_path = settings.db_path
    # The engine does the slow work. "inline" runs it on threads in this process (tests, local
    # runs); "external" means `python -m sortielog.engine` runs it on its own (the Docker setup).
    engine = engine or os.environ.get("SORTIELOG_ENGINE", "inline")
    # How long a request waits for a job it asked for before answering with its progress, so a
    # quick one comes straight back without a bar.
    job_wait = float(os.environ.get("SORTIELOG_JOB_WAIT", "1") or 0) if job_wait is None else job_wait
    udp_port = int(os.environ.get("SORTIELOG_UDP_PORT", "0")) if udp_port is None else udp_port
    # While rows are only arriving (someone playing), the all-data fit starts at most this often:
    # each one reads the session being played again, a minute of a Pi's time, and a fit straight
    # after the last would find nothing new. An edit (set-level, an answer, a split) waits 15 s.
    fit_gap = float(os.environ.get("SORTIELOG_FIT_GAP", "600") or 0) if fit_gap is None else fit_gap
    if keys is None:
        keys = parse_keys(os.environ.get("SORTIELOG_KEYS", ""), os.environ.get("SORTIELOG_TOKEN", ""))
    if accounts is None:   # sign-in, own-characters-only and private run links (set in the Docker image)
        accounts = os.environ.get("SORTIELOG_ACCOUNTS", "0") == "1"
    signup_mode = os.environ.get("SORTIELOG_SIGNUP", "open")        # "open", or "closed"
    invite_code = os.environ.get("SORTIELOG_INVITE", "")            # if set, signing up needs it
    auth = Auth(keys, accounts)
    inline = {}   # the engine, when it runs here

    @asynccontextmanager
    async def lifespan(app):
        app.state.store = Store(db_path)
        auth.store = app.state.store
        if engine == "inline":
            inline["engine"] = Inline(app.state.store, settings)
            inline["engine"].start()
        transport = None
        if udp_port:
            loop = asyncio.get_running_loop()
            transport, _ = await loop.create_datagram_endpoint(
                lambda: UdpIngest(app.state.store, auth), local_addr=("0.0.0.0", udp_port))
            log.info("UDP ingest listening on %d", udp_port)
        try:
            yield
        finally:
            if transport:
                transport.close()
            if "engine" in inline:
                inline.pop("engine").close()   # before the store closes under its threads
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

    @app.middleware("http")
    async def time_requests(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        seconds = time.perf_counter() - started
        if seconds >= SLOW_SECONDS:
            path = request.url.path + ("?" + request.url.query if request.url.query else "")
            slow_requests.append({"t": time.time(), "path": path, "seconds": round(seconds, 2)})
            log.info("slow request: %.2fs %s %s", seconds, request.method, path)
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

    addon_copy, addon_lock = {"t": 0.0, "body": None}, threading.Lock()

    @app.get("/api/addon.lua")
    def addon_lua():
        """The newest addon, for `//slog update`: Windower's Lua has no TLS, so it can't fetch from
        GitHub itself. Fetched from the main branch at most every ADDON_SECONDS; if GitHub can't be
        reached the last good copy is passed on. Only a file that is SortieLog with a version is."""
        with addon_lock:
            if addon_copy["body"] is None or time.time() - addon_copy["t"] > ADDON_SECONDS:
                try:
                    body = (addon_fetch or fetch_addon)()
                    if b"_addon.name = 'SortieLog'" not in body or not ADDON_VERSION.search(body):
                        raise ValueError("what came back isn't SortieLog.lua")
                    addon_copy.update(t=time.time(), body=body)
                except Exception as problem:
                    if addon_copy["body"] is None:
                        raise HTTPException(status_code=502, detail=f"couldn't fetch the addon: {problem}")
            body = addon_copy["body"]
        return Response(body, media_type="text/plain; charset=utf-8",
                        headers={"X-Addon-Version": ADDON_VERSION.search(body).group(1).decode()})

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

    def sees_all(request):
        """Whether the account signed in here may see every player's runs (admin see-all), though
        it uploads nothing itself. Only seeing: what a run's uploader says stays theirs to say."""
        name = viewer(request)
        return bool(name) and bool((request.app.state.store.account(name) or {}).get("sees_all"))

    def is_uploader(request, uploader):
        """Whether this request comes from that uploader's own account. With accounts off, anyone does."""
        return not accounts or (bool(uploader) and viewer(request) == uploader)

    def may_see(request, uploader):
        """Whether this request may list that uploader's own things. With accounts off, anyone may."""
        return is_uploader(request, uploader) or (bool(uploader) and sees_all(request))

    def own(request, uploader, say=False):
        """Refuses a request that may not see that uploader's things; with say, one that isn't the
        uploader's own (an answer about a run is its uploader's word, whoever else may see it)."""
        if not (is_uploader if say else may_see)(request, uploader):
            raise HTTPException(status_code=403 if viewer(request) else 401,
                                detail="Only the run's uploader can answer that." if say and viewer(request) else "Sign in to see that.")

    def own_data(request, uploader):
        """Refuses a request to delete what isn't the signed-in account's own, whoever may see it."""
        if not is_uploader(request, uploader):
            raise HTTPException(status_code=403 if viewer(request) else 401,
                                detail="You can only delete your own runs." if viewer(request) else "Sign in first.")

    def whose(request, uploader):
        """The uploader a listing is about: with accounts on, your own, or for an account that sees
        every run the one asked for (None: everyone's)."""
        if not accounts:
            return uploader
        if sees_all(request):
            return uploader or None
        uploader = viewer(request)
        own(request, uploader)
        return uploader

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
        return {"accounts": accounts, "account": name, "characters": characters, "sees_all": bool(name) and sees_all(request),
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
        uploader = whose(request, uploader)   # only your own
        return request.app.state.store.sessions(uploader)

    @app.get("/api/targets")
    def targets(request: Request, session: str | None = None):
        return request.app.state.store.distinct("target", session)

    @app.get("/api/uploaders")
    def uploaders(request: Request):
        if accounts and not sees_all(request):
            return [name for name in [viewer(request)] if name]
        return request.app.state.store.distinct("uploader")

    @app.get("/api/events")
    def events(request: Request, kind: str | None = None, target: str | None = None,
               session: str | None = None, uploader: str | None = None,
               after_id: int | None = None, limit: int = 200):
        kinds = kind.split(",") if kind else None
        uploader = whose(request, uploader)   # raw rows are only handed to the account that uploaded them
        return request.app.state.store.query(kinds, target, session, after_id=after_id, limit=min(limit, 5000),
                                             newest_first=after_id is None, uploader=uploader, visible=True)

    # Requests never compute. They read what the engine saved and, when it's missing or out of
    # date, ask the engine for it (a job). A request waits up to job_wait for a job it asked for,
    # so quick ones come straight back; otherwise it answers with what's saved (if anything) and
    # how far along the job is, and the page asks again.
    results = Results()
    profiles_kept = Profiles(results)   # rebuilt only when a new analysis or wiki answer is saved
    starting = {"stage": None, "fraction": 0.0, "eta": None, "state": "queued"}

    def ask(store, kind, key, args, lane="now", units=None, sig=None):
        job = store.job_request(kind, key, args, lane, units, sig)
        if "engine" in inline:
            inline["engine"].poke()
        return job

    def wait_for(store, job, seconds=None):
        """Waits (up to job_wait) for a job to finish; returns it as it then stands."""
        deadline = time.time() + (job_wait if seconds is None else seconds)
        while job and job["state"] in ("queued", "running") and time.time() < deadline:
            time.sleep(0.05)
            job = store.job_get(job["kind"], job["key"])
        return job

    def building(store, job):
        """What a page shows while a job is on its way: the stage, how far along, and the time
        left, counting what's ahead of it in its lane. None once it's done."""
        if not job or job["state"] not in ("queued", "running"):
            return {"error": job["error"]} if job and job["state"] == "error" else None
        out = {"stage": job["stage"], "fraction": job["fraction"] or 0.0, "eta": job["eta"], "state": job["state"]}
        if job["state"] == "queued":
            ahead = [j for j in store.jobs_active() if j["lane"] == job["lane"] and j["id"] != job["id"]
                     and (j["state"] == "running" or j["requested"] < job["requested"])]
            rate = store.saved_get("rate", job["kind"])
            own = rate[1] * job["units"] if rate and job["units"] else None
            etas = [j["eta"] for j in ahead]
            out["ahead"] = len(ahead)
            out["eta"] = None if own is None or None in etas else own + sum(etas)
        return out

    def analysis_entry(store, key, args, minutes=None):
        """The saved analysis for these filters, asking for a refit when the data has moved on."""
        found = results.get(store, key)
        now = time.time()
        current = signature(store)
        stale = found is None or tuple(found[0]) != tuple(current) or bool(minutes and now - found[1] > 30)
        last, wait = (found[1] if found else None), 15
        if stale and key == FULL and found is not None and tuple(found[0])[1:] == tuple(current)[1:]:
            # Only new rows since: not until fit_gap after the last fit started (or was saved), so
            # rows arriving mid-fit don't queue another straight after it.
            job = store.job_get("fit", key)
            last, wait = max(last, (job or {}).get("started") or 0), fit_gap
        if stale and (last is None or now - last > wait):
            ask(store, "fit", key, list(args), lane="background", sig="%d:%d" % current)
        return found, stale

    def full_result(store):
        """The all-data analysis, or None before the first one."""
        found, _ = analysis_entry(store, FULL, (None, None, None, None))
        return found[2] if found else None

    def fit_status(store):
        """The fit that's running, for the bar over a page: None when there isn't one."""
        fits = [j for j in store.jobs_active() if j["kind"] == "fit"]
        running = next((j for j in fits if j["state"] == "running"), None)
        if running is None:
            return None
        return {"text": running["stage"], "fraction": running["fraction"] or 0.0, "eta": running["eta"],
                "elapsed": time.time() - (running["started"] or time.time()), "pending": len(fits)}

    @app.get("/api/analysis")
    def analysis(request: Request, target: str | None = None, session: str | None = None,
                 uploader: str | None = None, minutes: float | None = None):
        store = request.app.state.store
        args = (target, session, uploader, minutes)
        key = repr(args)
        found, stale = analysis_entry(store, key, args, minutes)
        now, gone = time.time(), deleted_characters(store)
        shown = lambda result: unnamed(result, gone) if gone else result
        fits = [j for j in store.jobs_active() if j["kind"] == "fit"]
        job = next((j for j in fits if j["key"] == key), None)
        fitting = None
        if job and job["state"] == "running":
            fitting = {"text": job["stage"], "fraction": job["fraction"] or 0.0, "eta": job["eta"],
                       "elapsed": now - (job["started"] or now), "rows": job["units"]}
        elif job:
            busy = any(j["state"] == "running" for j in fits)
            fitting = {"text": "waiting for another fit to finish" if busy else "starting…", "fraction": 0.0, "elapsed": 0.0}
        if found is None and key != FULL:
            # Never fitted for this filter: show the all-data result (marked) until its own fit lands.
            full = results.get(store, FULL)
            if full is not None:
                return dict(shown(full[2]), stale=True, fallback="all data", pending=len(fits), progress=fitting)
        if found is None:
            return {"status": "fitting", "pending": len(fits), "progress": fitting, "targets": [], "def_fits": [],
                    "eva_fits": [], "ws": [], "melee": [], "rows": None}
        return dict(shown(found[2]), stale=stale, pending=len(fits), progress=fitting)

    @app.get("/api/profiles")
    def profiles(request: Request):
        result = full_result(request.app.state.store)
        return {"status": "fitting" if result is None else "ok", "fitting": fit_status(request.app.state.store),
                "profiles": profiles_kept.get(request.app.state.store)[1],
                "debuff_rates": result.get("debuff_rates", []) if result else [],
                "computed_at": result.get("computed_at") if result else None}

    @app.get("/api/profiles.txt", response_class=PlainTextResponse)
    def profiles_txt(request: Request):
        """Compact profiles for the addon's in-game display."""
        result = full_result(request.app.state.store)
        return profiles_text(profiles_kept.get(request.app.state.store)[1]) if result else ""

    @app.get("/api/live")
    def live(request: Request, minutes: float = 15):
        """Each player's latest state with advice against the target's profile."""
        store = request.app.state.store
        result = full_result(store)
        known = profiles_kept.get(store)[1] if result else {}
        out = []
        mine, everyone = viewer(request), accounts and sees_all(request)
        for state in store.latest_states(time.time() - minutes * 60):
            if accounts and not everyone and state.get("uploader") != mine:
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

    job_labels = {"fit": "Updating monster estimates", "overview": "Building a run's report",
                  "monster": "Building a run's report", "prebuild": "Preparing recent runs",
                  "benchmark": "Working out benchmarks", "loadouts": "Reading buff states"}

    @app.get("/api/jobs")
    def jobs(request: Request):
        """What the engine is working on and has waiting, with how far along each is and the time
        left, for the bar under the top bar. Someone else's run or player isn't named."""
        store = request.app.state.store
        mine = viewer(request) if accounts else None
        out = []
        for job in store.jobs_active():
            args = job["args"] or []
            owner = args[0] if job["kind"] in ("overview", "monster", "benchmark", "loadouts") and args else None
            yours = owner is not None and (not accounts or owner == mine)
            entry = {"kind": job["kind"], "label": job_labels.get(job["kind"], job["kind"]), "state": job["state"],
                     "lane": job["lane"], "fraction": job["fraction"] or 0.0, "eta": job["eta"], "mine": yours,
                     "stage": job["stage"] if owner is None or yours else None}
            if yours and job["kind"] == "monster":
                entry["target"] = args[2]
            out.append(entry)
        return {"jobs": out}

    @app.get("/api/timings")
    def timings(request: Request):
        """Recent slow requests, what the last fits spent their time on, and the engine's jobs."""
        store = request.app.state.store
        active = store.jobs_active()
        return {"slow_after_seconds": SLOW_SECONDS, "slow_requests": list(slow_requests)[::-1],
                "fits": (store.saved_get("history", "fits") or ("", []))[1],
                "fit_running": next((j for j in active if j["kind"] == "fit" and j["state"] == "running"), None),
                "jobs": active, "recent_jobs": store.jobs_recent(),
                "wiki": (store.saved_get("status", "wiki") or ("", {"enabled": False}))[1]}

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

    all_runs = runs_list

    @app.get("/api/players")
    def players(request: Request):
        # From the saved run list, so this never reads the hit rows.
        found, mine = {}, viewer(request)
        everyone = accounts and sees_all(request)
        for run in all_runs(request.app.state.store):
            if not run.get("player") or (accounts and not everyone and run["uploader"] != mine):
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
        uploader = whose(request, uploader)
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
        store = request.app.state.store
        gone = store.removed_runs()
        if (uploader, session.partition("~")[0]) in gone and any(
                r["session"] == session and r["uploader"] == uploader and removed(gone, r) for r in every_run(store)):
            raise HTTPException(status_code=404, detail="That run was deleted.")
        return uploader, session

    def delete_runs(store, uploader, runs):
        """Deletes runs for their uploader (store.remove_runs); says how many of them were listed."""
        latest = max((r["last"] or 0 for r in runs), default=0)
        if latest > time.time() - RUN_SETTLES:   # its later rows would come back as a run of their own
            raise HTTPException(status_code=409, detail="A run is still going, or only just ended. Nothing was deleted: "
                                                        f"try again {RUN_SETTLES // 60} minutes after your last hit.")
        gone = store.removed_runs()
        runs = [r for r in runs if r["start"] is not None and not removed(gone, r)]
        if runs:
            store.remove_runs(uploader, runs)
        return {"deleted": sum(1 for r in runs if fought(r))}

    @app.post("/api/runs/delete")
    async def runs_delete(request: Request):
        """Deletes runs, given by their links, from the signed-in account's own history. Their hits
        still count in the monster estimates."""
        data = await body_json(request)
        slugs = data.get("runs")
        if not isinstance(slugs, list) or not slugs or not all(isinstance(s, str) for s in slugs):
            raise HTTPException(status_code=400, detail="Say which runs.")

        def work():
            store, wanted = request.app.state.store, collections.defaultdict(set)
            for slug in slugs:
                found = store.run_for_slug(slug)
                if not found:
                    raise HTTPException(status_code=404, detail="No run has that link.")
                own_data(request, found[0])
                wanted[found[0]].add(found[1])
            if len(wanted) > 1:   # only with accounts off
                raise HTTPException(status_code=400, detail="Delete one player's runs at a time.")
            ((uploader, names),) = wanted.items()
            return delete_runs(store, uploader, [r for r in every_run(store) if r["uploader"] == uploader and r["session"] in names])
        return await asyncio.to_thread(work)

    @app.post("/api/characters/delete")
    async def character_delete(request: Request):
        """Deletes one of the signed-in account's characters: every run of theirs so far, as above.
        The character is back if it uploads again."""
        data = await body_json(request)

        def work():
            store = request.app.state.store
            uploader, player = viewer(request) if accounts else data.get("uploader"), str(data.get("player") or "")
            own_data(request, uploader)
            found = character_runs(store, uploader, player) if player else []
            if not found:
                raise HTTPException(status_code=404, detail="You have no character of that name.")
            return delete_runs(store, uploader, found)
        return await asyncio.to_thread(work)

    # A run's report is kept in pieces: an overview (who, when, food, the group's damage) and one
    # piece per monster, each saved with what it was built from. The page asks for them one at a
    # time. One that's missing or out of date is asked of the engine; meanwhile the answer carries
    # the last version (if there is one) and how far along the new one is.

    def known_profiles(store):
        full_result(store)   # asks for a refit when the data has moved on
        return profiles_kept.get(store)[1]

    def overview_answer(store, uploader, session):
        """(overview or None, building or None)."""
        key, sig = overview_key(uploader, session), overview_sig(store, uploader, session)
        saved = store.saved_get("piece", key)
        if saved and saved[0] == sig:
            return saved[1], None
        units = store.session_count(uploader, session.partition("~")[0])
        job = wait_for(store, ask(store, "overview", key, [uploader, session], units=units, sig=sig))
        again = store.saved_get("piece", key)
        if again and again[0] == overview_sig(store, uploader, session):
            return again[1], None
        value = (again or saved or (None, None))[1]
        return value, building(store, job) or starting

    def monster_answer(store, known, uploader, session, name, counts=None):
        """(entries, building or None) for one monster name in a run."""
        counts = store.target_counts(uploader, session.partition("~")[0]) if counts is None else counts
        revision, key = store.revision(uploader, session.partition("~")[0]), monster_key(uploader, session, name)
        fresh = lambda found: found is not None and found[0] == monster_sig(known, counts, revision, name, found[1])
        saved = store.saved_get("piece", key)
        if fresh(saved):
            return saved[1]["entries"], None
        # Asked for with what a current piece's signature would be: the old piece's monsters with
        # today's profiles (or "new" when there's none), so a finished job isn't run again for nothing.
        wanted = monster_sig(known, counts, revision, name, saved[1]) if saved else f"new:{counts.get(name, 0)}:{revision}"
        job = wait_for(store, ask(store, "monster", key, [uploader, session, name], units=counts.get(name), sig=wanted))
        again = store.saved_get("piece", key)
        if fresh(again):
            return again[1]["entries"], None
        value = again or saved
        return (value[1]["entries"] if value else []), building(store, job) or starting

    @app.get("/api/report")
    def report(request: Request, run: str | None = None, uploader: str | None = None, session: str | None = None):
        """One player's run against the monster profiles: where they sat against the pDIF and hit
        caps, and what to change. The whole of it, put together from its pieces."""
        uploader, session = which_run(request, run, uploader, session)
        store = request.app.state.store
        result = full_result(store)
        overview, wait = overview_answer(store, uploader, session)
        if overview is None:
            return {"status": "building", "building": wait, "targets": [], "uploader": uploader, "session": session}
        known, counts = known_profiles(store), store.target_counts(uploader, session.partition("~")[0])
        built = {k: v for k, v in overview.items() if k != "monsters"}
        built["targets"] = []
        for name in dict.fromkeys(m["name"] for m in overview["monsters"]):
            entries, waiting = monster_answer(store, known, uploader, session, name, counts)
            built["targets"] += entries
            wait = wait or waiting
        built["targets"].sort(key=lambda e: -(e["weapon_skills"] * 5 + e["swings"]))
        if built["targets"]:
            built["headline"] = [dict(s, target=e["target"]) for e in built["targets"] for s in e["suggestions"]
                                 if s["level"] == "warn"][:3]
        built.update(uploader=uploader, session=session, building=wait)
        return dict(built, status="fitting" if result is None else "ok", fitting=fit_status(store))

    def with_damage_types(store, overview):
        """Sorts each character's damage taken into physical, magic, breath and uncategorized, for
        the run and for each fight. Done as the overview is served, not saved with it, so a type
        learned later shows at once."""
        support = overview.get("support")
        if not support:
            return overview
        known = {name: found for name, (_, found) in store.saved_all("ability").items()}

        def typed(taken):
            players = []
            for p in taken["players"]:
                by_type = dict.fromkeys(DAMAGE_TYPES, 0)
                attacks = []
                for attack in p["attacks"]:
                    kind = damage_type(attack["source"], attack["name"], known)
                    by_type[kind] += attack["damage"]
                    attacks.append(dict(attack, type=kind))
                players.append(dict(p, attacks=attacks, by_type=by_type))
            return dict(taken, players=players)

        fights = {label: dict(fight, taken=typed(fight["taken"])) for label, fight in (overview.get("fights") or {}).items()}
        sets = {key: dict(found, support=found["support"] and dict(found["support"], taken=typed(found["support"]["taken"])))
                for key, found in (overview.get("sets") or {}).items()}
        return dict(overview, support=dict(support, taken=typed(support["taken"])), fights=fights, sets=sets)

    @app.get("/api/report/overview")
    def report_overview(request: Request, run: str | None = None, uploader: str | None = None, session: str | None = None):
        """The run without its monster cards: who, when, food, group damage, and which monsters to ask for."""
        uploader, session = which_run(request, run, uploader, session)
        store = request.app.state.store
        result = full_result(store)
        overview, wait = overview_answer(store, uploader, session)
        overview = with_damage_types(store, overview) if overview else {"monsters": [], "rows": None}
        points = summarize_points(store.run_rows(["points"], uploader, session))   # read fresh: quick (store._part_ids), and live runs move
        return dict(overview, points=points, building=wait, status="fitting" if result is None else "ok", fitting=fit_status(store))

    def run_entries(store, uploader, session):
        """(overview, every monster card, still building) for a run, from its saved pieces."""
        overview, wait = overview_answer(store, uploader, session)
        if overview is None:
            return None, [], wait
        known, counts = known_profiles(store), store.target_counts(uploader, session.partition("~")[0])
        entries = []
        for name in dict.fromkeys(m["name"] for m in overview["monsters"]):
            found, waiting = monster_answer(store, known, uploader, session, name, counts)
            entries += found
            wait = wait or waiting
        return overview, entries, wait

    def answers_by_key(store, uploader, session, entries, overview):
        found = run_answers(store, uploader, session, overview or {"monsters": []}, entries,
                            level_readings(store.run_rows(["mob_level"], uploader, session)))
        return found, {**{(q["question"], q["subject"]): q["answer"] for q in found if q.get("answer")},
                       **known_jobs(overview or {}, entries)}

    def with_answers(entries, answers, overview=None):
        """Each roll's average with what the uploader told us, where nothing measured it. Done as
        pages are served, so an answer shows at once and nothing saved is redone. A Fury measured
        after a monster's card was made (up when it died, gone on the next) is put on it here too."""
        furies = {f["name"] or "": f for f in sorted(((overview or {}).get("party") or {}).get("furies") or [], key=lambda f: f["readings"] or 0)}
        out = []
        for entry in entries:
            conditions = entry.get("conditions") or {}
            buffs = []
            for b in conditions.get("buffs") or []:
                stated = stated_roll(b, answers) if b.get("rolls") else None
                fury = furies.get("" if b["name"] in UNNAMED else b["name"])
                if fury and not b.get("potency"):
                    b = dict(b, potency={"stat": "Attack", "value": fury["value"], "unit": "%", "roll": None, "fury": fury["fury"]})
                buffs.append(dict(b, effect=dict(b["effect"], stated=stated)) if stated else b)
            out.append(dict(entry, conditions=dict(conditions, buffs=buffs)) if conditions else entry)
        return out

    @app.get("/api/report/answers")
    def report_answers(request: Request, run: str | None = None, uploader: str | None = None, session: str | None = None):
        """What this run can't tell from its logs, for its uploader to fill in, with each answer
        and how far the logs bear it out. Anyone with the link sees them; only the uploader answers."""
        uploader, session = which_run(request, run, uploader, session)
        store = request.app.state.store
        overview, entries, wait = run_entries(store, uploader, session)
        found, _ = answers_by_key(store, uploader, session, entries, overview)
        players = sorted({p["player"] for p in ((overview or {}).get("group") or {}).get("players", [])}
                         | {p["player"] for kind in ("healing", "taken") for p in (((overview or {}).get("support") or {}).get(kind) or {}).get("players", [])})
        return {"questions": found, "players": players, "can_answer": is_uploader(request, uploader), "building": wait}

    @app.post("/api/report/answer")
    async def report_answer(request: Request):
        """Keeps (or, with "value" null, takes back) the uploader's answer to one of a run's questions."""
        data = await body_json(request)
        uploader, session = which_run(request, data.get("run"), data.get("uploader"), data.get("session"))
        own(request, uploader, say=True)
        question, subject, value = data.get("question"), str(data.get("subject") or ""), data.get("value")
        if question not in ("roll_plus", "roll_job", "song_plus", "geo_piece", "run_level"):
            raise HTTPException(status_code=400, detail="No such question.")
        value = None if value in (None, "") else str(value).strip()
        if value is not None and question in ("roll_plus", "song_plus", "run_level") and not (value.isdigit() and 0 < len(value) <= 3):
            raise HTTPException(status_code=400, detail="That needs a number.")
        player = str(data.get("player") or "").strip()[:40] or None
        store = request.app.state.store

        def save():
            store.answer_put(uploader, session, question, subject, player, value)
            if question == "run_level":   # the run's monsters take it, as if /checked (a real /check still wins)
                slug = data.get("run") or store.run_slugs(uploader, [session], new_slug)[session]
                set_level(store, slug, None if value is None else int(value), actor=SAID_BY_UPLOADER)
        await asyncio.to_thread(save)
        return {"ok": True}

    @app.get("/api/report/monster")
    def report_monster(request: Request, target: str, run: str | None = None, uploader: str | None = None,
                       session: str | None = None):
        """One monster's cards in a run. Asked for separately so the page can fill each in as it's ready."""
        uploader, session = which_run(request, run, uploader, session)
        store = request.app.state.store
        entries, wait = monster_answer(store, known_profiles(store), uploader, session, target)
        if store.answers(uploader, session):   # rolls averaged with what the uploader told us
            overview, all_entries, _ = run_entries(store, uploader, session)
            _, answers = answers_by_key(store, uploader, session, all_entries, overview)
            entries = with_answers(entries, answers, overview)
        else:
            saved = store.saved_get("piece", overview_key(uploader, session))
            if saved:
                entries = with_answers(entries, known_jobs(saved[1], entries), saved[1])
        return {"target": target, "entries": entries, "building": wait}

    def benchmarks_answer(store, uploader, player):
        """(a player's benchmarks, building or None). The sessions to read are found when sessions
        are digested for a fit, so the answer waits for the first one."""
        key = f"{uploader}\n{player or ''}"
        sig, _ = bench_sig(store, uploader, player)
        saved = store.saved_get("benchmarks", key)
        if saved and saved[0] == sig:
            return saved[1], None
        if full_result(store) is None:   # the benchmark fights are found by the first fit: wait for it as for any job
            fit = wait_for(store, store.job_get("fit", FULL))
            if full_result(store) is None:
                waiting = building(store, fit) or starting
                return (saved[1] if saved else []), dict(waiting, stage="waiting for the first monster estimates")
            sig = bench_sig(store, uploader, player)[0]
            if saved and saved[0] == sig:
                return saved[1], None
        job = wait_for(store, ask(store, "benchmark", key, [uploader, player], sig=sig))
        again = store.saved_get("benchmarks", key)
        if again and again[0] == bench_sig(store, uploader, player)[0]:
            return again[1], None
        value = again or saved
        return (value[1] if value else []), building(store, job) or starting

    @app.get("/api/benchmark")
    def player_benchmarks(request: Request, uploader: str, player: str | None = None):
        """A player's benchmarks: fights where their hits were capped (or that they flagged), and
        what those say about them."""
        own(request, uploader)
        found, wait = benchmarks_answer(request.app.state.store, uploader, player)
        return dict({"benchmarks": found, "flag": "bench"}, **({"building": wait} if wait else {}))

    @app.get("/api/gearsets")
    def player_gear_sets(request: Request, uploader: str, player: str | None = None):
        """A player's gear sets per job: what each is used for, its pieces, the Attack it gives
        against the TP set under the same buffs, and its damage limit, listed and measured."""
        own(request, uploader)
        store = request.app.state.store
        found, wait = benchmarks_answer(store, uploader, player)
        measured = {}
        for bench in reversed(found):   # oldest first, so the latest wins
            if bench.get("gear") and bench.get("damage_limit") is not None:
                measured[(bench.get("job"), bench["gear"])] = bench["damage_limit"]
        jobs = gear_sets(store.gear_usage(uploader, player), store.gear_pieces(uploader), store.items(), measured)
        return dict({"jobs": jobs}, **({"building": wait} if wait else {}))

    @app.get("/api/loadouts")
    def player_loadouts(request: Request, uploader: str, player: str | None = None):
        """The buff states this player has been logged in, with their Attack and Accuracy in each:
        what the fight planner offers instead of asking for numbers. Reused for REPORT_TTL seconds
        while rows keep arriving."""
        own(request, uploader)
        store = request.app.state.store
        key, current = f"{uploader}\n{player or ''}", "%d:%d:" % signature(store)
        fresh = lambda found: found is not None and (found[0].startswith(current)
                                                     or time.time() - float(found[0].rsplit(":", 1)[1]) < REPORT_TTL)
        saved = store.saved_get("loadouts", key)
        if fresh(saved):
            return saved[1]
        job = wait_for(store, ask(store, "loadouts", key, [uploader, player], sig=current))
        again = store.saved_get("loadouts", key) or saved
        if again is not None:
            return again[1] if fresh(again) else dict(again[1], building=building(store, job) or starting)
        return {"building": building(store, job) or starting}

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
