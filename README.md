# SortieLog

Logs weapon skill and melee damage against Sortie bosses (or any monster) and judges
whether each player is at the **pDIF cap** from the spread of that damage. You don't need
the boss's DEF or a model of the debuff stack.

- At the cap, both pDIF bounds clamp to the ceiling and only the 1.00–1.05 randomizer
  remains, so same-condition damage spreads by about 5%.
- Below the cap, the bounds are apart and the spread is wider (10–25%).
- Second check: if damage rises with more attack buffs, you are not capped.

```
Player (Windows PC or Steam Deck)              Cloudflare                     Raspberry Pi
┌──────────────────────────────┐   HTTP + key   ┌─────────────────┐   tunnel   ┌──────────────────────┐
│ SortieLog addon (in Windower)│ ─────────────▶ │ sortie.<domain> │ ◀───────── │ cloudflared (host)   │
│  ├─ live upload every 5 s    │                │                 │  (outbound │  └▶ localhost:8090   │
│  └─ data/logs/*.csv (backup) │                └─────────────────┘   only)    │    sortielog (Docker)│
└──────────────────────────────┘                                              └──────────────────────┘
```

- **Nothing to run besides the game.** The addon uploads by itself. That works the same on a
  Windows PC and on a Steam Deck (Windower under Proton).
- **The game never waits on the network.** Uploads use a non-blocking socket that advances a
  little on every rendered frame, and rows go out in batches every 5 seconds.
- **Nothing is lost.** Every row is also written to a CSV first. Failed uploads are retried
  with backoff, the server ignores rows it already has, and old CSVs can be uploaded later.
- **The Pi only makes outbound connections** to Cloudflare, through the cloudflared service
  that already runs EventMoogle's tunnel: no port forwarding and no exposed home IP.
- **Plain HTTP:** Windower's Lua has no TLS library, so the addon sends plain HTTP to
  Cloudflare. Your key travels unencrypted between your device and Cloudflare. The worst
  case is someone on the same network uploading junk under your key, so ask for a new one if
  you suspect that. The optional forwarders in section 2 use HTTPS.

## 1. Install the addon (every player)

### Get the files
The repository itself is the addon folder: `SortieLog.lua` sits at its top level. (The `server`
folder and this README come along too; Windower ignores them.)

1. Either clone it straight into Windower's `addons` folder, which makes updating a `git pull`:
   ```bash
   git clone https://github.com/maikumagii/SortieLog.git SortieLog
   ```
   or, on the GitHub repository page, click **Code → Download ZIP**, unzip it, and rename the
   `SortieLog-main` folder to **`SortieLog`**.
2. The folder must end up in Windower's `addons` folder with exactly that name:
   - **Windows:** `Windower\addons\SortieLog\SortieLog.lua`
   - **Steam Deck:** in Desktop Mode, find your Windower folder inside the Proton prefix and
     copy it into `addons` there. If you're not sure where Windower is, run this in Konsole:
     ```bash
     find ~ /run/media -type d -name addons -path '*Windower*' 2>/dev/null
     ```

### Turn it on (in game)
```
//lua load sortielog
//slog token <your player key>
//slog http on
//slog status
```
`//slog status` should show `http on -> http://sortie.eventmoogle.com | key set`, and a line
with your main and off-hand weapons and their DMG. After a fight,
it should show `sent` going up and `ok`. Settings are saved, so next time only
`//lua load sortielog` is needed. To load it automatically, add `lua load sortielog` to
`Windower/scripts/init.txt`.

If uploads fail, the addon says so once in chat ("SortieLog upload: …") and keeps retrying.
`//slog flush` sends queued rows immediately.

### Accuracy (for the evasion estimate): automatic
Accuracy isn't in any status packet and it changes with every song, bubble, food or gear
piece, so the addon measures it with `/checkparam` and remembers it per **buff and gear state**:
- **When you're engaged in a combination of buffs and gear it hasn't measured yet,** it waits
  about 3 seconds for things to settle, then runs `/checkparam <me>`. The output is hidden from
  your chat, and it runs at most once every 20 seconds.
- **When you return to a state it has already measured** (March drops, then comes back), the
  remembered value is used immediately.
- **While the current state hasn't been measured,** rows get **no** Accuracy rather than a stale
  one, and the evasion estimate skips them.
- **Memory resets** after 10 minutes and on zone change, because buff potencies can differ
  between runs.

`//slog checkparam` measures right now (output shown), and a `/checkparam` you type yourself
is captured too. `//slog autocheck off` turns the automatic runs off. Attack doesn't need any
of this: it's read from the game's status packet whenever gear or buffs change.

The one gap: the same buff name at a different potency (a different bard's March, Indi-Precision
versus an Entrusted one, a different food) looks identical, so the old value is reused until
the 10-minute expiry.

### Debuffs on the target: automatic
Debuffs your party or alliance lands are logged with whatever affects their strength, so the
server can work out each one's real effect later:

| Tracked as | Example label | How |
|---|---|---|
| Spell tier | `Dia III`, `Distract III` | From the spell that landed |
| Saboteur | `Distract III+Saboteur` | RDM used Saboteur shortly before the spell |
| Steps | `Box Step lv3` | Daze level from the step. Expires 60 s after the last step |
| Geo bubbles | `Geo-Frailty+Bolster`, `+BoG`, `+EA` | GEO's Geo- spell at the target. Lasts while their luopan is alive |
| Indi auras | `Indi-Frailty+Entrust` | Assumed active for 3 minutes |
| Light Shot | `Light Shot` | Cleared when Dia wears off |

Still manual: effects that never show up as a message, such as Aria of Passion and Soul Voice.
Use `//slog flag aria` / `//slog flag sv_aria` for those.

### In-game advice (HUD)
A small box for your target: what it is weak and strong against, and which set to use.
The addon downloads each monster's profile from the server (every 2 minutes, after zoning, or
with `//slog profiles`) and works the rest out itself twice a second from your live Attack
and Accuracy, so there's no round trip:

```
Locus Dire Bat
Weak: Piercing +25%, Wind +50%, Light +50%
Strong: Dark -70%
More Attack (Match)
1,290 Attack Under the Cap
```

- **Weak / Strong** come from the bestiary, which takes them from BG-Wiki (see *Weaknesses
  and strengths* below). The numbers are how much more or less damage it takes than normal.
  The two lines are left out for a monster the wiki has no listing for, and become one line
  ("No Weaknesses or Strengths Listed") for one it lists as normal to everything.
- **The answer** (in gold) is one of three, with the reason under it:
  - *More Accuracy*: your main-hand Accuracy is short of the hit cap (99% for one-handed and
    hand-to-hand, 95% for two-handed). "Up to" means the monster's Evasion is only known as an
    upper limit.
  - *More Attack*: your last weapon skill's Attack was under the pDIF cap, so damage limit
    (PDL) can't help yet and Attack, WSD and Cornelia's are better.
  - *HighBuff*: Attack is capped. The reason compares the damage limit your weapon skill set
    lists on its gear with how much your Attack can use against this monster: "Only 10% of
    Gear's 19% PDL Counts" means more Attack would still pay, and "Gear's 19% PDL All Counts,
    Room for 30%" means more PDL would. Below the cap it says the set's PDL is idle. The
    listed figure is read from item text, so augments, traits and songs aren't in it.
  The name in brackets is your GearSwap `WeaponskillMode` for that answer. The four names live
  in `data/settings.xml` (`<modes>`) for jobs that name them differently. There's a 3% dead
  band around the cap ("No Change"), and before your first weapon skill it asks for one,
  because WS Attack is read when a weapon skill lands. WS-set Accuracy isn't measured, so
  main-hand Accuracy stands in for it.
- The debuffs on the monster still count in the arithmetic. They just aren't printed.
- "(Rough)" after the reason means the monster's DEF isn't pinned down yet.
- `//slog automode on` applies the answer with `gs c set WeaponskillMode …`, but only after
  it has held for 8 s, never mid weapon skill, and once per change.
- `//slog hud off` hides the box. Drag it to move it; the position is saved.
- **Unknown targets** show "Still Learning This One".
- Nothing in the box is lined up in columns, so it reads the same in whatever font the game
  ends up drawing (a Steam Deck has no Consolas and falls back to a proportional one).

`//slog lean on` stops uploading per-hit rows for targets whose profile is confident. They stay
in your CSV, and a status row every 10 s keeps the dashboard's live panel current. It's off by
default, because continued data still catches boss phase changes and debuffs that aren't
tracked.

### During a run
| When | Command |
|---|---|
| Before a run | `//slog new` (starts a fresh log) |
| Aria of Passion or Soul Voice is up | `//slog flag aria`, `//slog flag sv_aria` |
| It drops | `//slog flag aria off` (or `//slog flag clear`) |
| Mark something | `//slog note Aminon pull 2` |

### All commands
| Command | What it does |
|---|---|
| `//slog status` | Settings, upload state, Attack/Accuracy/weapon, flags |
| `//slog http on\|off` | Live upload to the server |
| `//slog url <http://host[:port]>` | Server address (default `http://sortie.eventmoogle.com`) |
| `//slog token <key>\|clear` | Your player key |
| `//slog flush` | Send queued rows now |
| `//slog hud on\|off` | In-game advice box for your target |
| `//slog automode on\|off` | Apply the suggested WeaponskillMode automatically |
| `//slog lean on\|off` | Don't upload per-hit rows for well-known targets |
| `//slog profiles` | Refresh target profiles now |
| `//slog checkparam` | Measure Accuracy now (output shown) |
| `//slog autocheck on\|off` | Automatic hidden `/checkparam` for new buff/gear states, and a `/check` of each monster you engage in Temenos or Apollyon for its level (default on) |
| `//slog update [force]` | Install the newest addon from the server and reload (0.9.6). `force` installs it even if it isn't newer. The old file is kept as `SortieLog.lua.bak` |
| `//slog acc <main> [sub]` | Set Accuracy by hand for the current buff/gear state |
| `//slog targets <name,name>` | Only log these monsters (empty = all) |
| `//slog flag <name> [on\|off]`, `flag clear`, `flags` | Context the game doesn't report |
| `//slog note <text>` | Free-text marker row |
| `//slog new` | Start a new session/CSV |
| `//slog udp on\|off`, `//slog host <ip> [port]` | Optional LAN-only UDP push |

Each row records: time, session and row number, zone, kind (`ws`, `melee`, `ranged`, misses,
`party_action`, `party_melee`, `status_on`/`status_off`, `flag`, `note`), actor and target, WS, damage, crit,
hand, your TP when you sent the WS, job, buffs, statuses seen on the target, flags, WS Wall
features, main-hand Attack, Accuracy, weapon type, and main/off-hand weapon names and DMG
(base item DMG; augments like DMG+10 show up in the fitted fSTR instead).

Party members' melee and ranged swings are not logged one by one. The addon adds them up per
player and monster and writes one `party_melee` row every 30 seconds: `damage` is the total,
`crit` the number of crits, and `detail` holds `swings=..;hits=..;best=..;seconds=..`. That is
enough for the site's group damage chart at a small fraction of the rows.

From 0.9.0 every row of your own carries `gear`: a short signature of the sixteen items you
had on. What you have on is followed from the equip packets going out, not read when the
damage shows: GearSwap sends the weapon skill set, then the weapon skill, then the next set,
one after another, so by the time the result comes back you're out of the set that made it.
A weapon skill is stamped with the set worn at its own packet, in the order the packets
left (other addons' injected packets are seen like the game's own); a swing is stamped with
the set at that moment. After three seconds with no equip packet the addon takes the
client's own view again, which covers anything that never was a packet from here. The first swing or weapon skill in a set also writes
one `gearset` row naming its pieces, and one `item` row for each piece not described yet
that session, with the game's own text for it. The server reads damage limit from that text.

From 0.8.0 two more totals are written the same way. `party_heal` is the HP a character
restored: one row per healer, spell or ability, and character healed (`name=Cure IV;to=Valsur`).
The game reports the HP that actually came back, so a Cure on someone nearly full counts for
what it restored, not its potency. Drains count for the caster. Regen and other heals over
time don't appear in the packets and aren't counted. `party_taken` is what a monster did to
a character: one row per character, monster and attack, with the attacks that didn't land
counted by how (`evaded=..;parried=..;shadows=..;blocked=..`). The damage is what got through
after Phalanx, Stoneskin, damage taken and the rest, which is the number the game sends.

### Updating
From 0.9.6, type `//slog update` in game. The addon asks the server for the newest
`SortieLog.lua` (the server fetches it from this repository's main branch, as Windower's Lua
can't use https), checks that it is SortieLog, newer, and compiles, keeps the old file as
`SortieLog.lua.bak`, and reloads itself. When a newer one is out it says so in chat.

By hand: replace `SortieLog.lua` with the new one and type `//lua reload sortielog`. Your
settings (in `SortieLog/data/settings.xml`) and logs stay either way.

**With git (handy on a Steam Deck):** if you cloned the repository into `addons/SortieLog`,
run `git pull` in that folder and then `//lua reload sortielog`.

To switch a copied folder over to git, keep its `data` folder (your settings, key and logs; git
ignores it). In Konsole, from your Windower `addons` folder:

```bash
mv SortieLog SortieLog-old
git clone https://github.com/maikumagii/SortieLog.git SortieLog
mv SortieLog-old/data SortieLog/data
```

Load the addon, check with `//slog status` that it is still uploading, then delete `SortieLog-old`.

## 2. Optional: HTTPS forwarders

You don't need these if `//slog http on` works. They're for HTTPS uploads, or for uploading
old logs. Both read `SortieLog/data/logs`, use `forwarder.json` (`{"url": "https://…", "key": "…"}`)
and keep their progress in `forwarder-state.json`. The server skips duplicates, so they can
run alongside the live upload.

- **Windows:** double-click `forwarder/SortieLogForwarder.bat` once to create
  `forwarder.json`, fill it in, then run it again and leave the window open.
- **Steam Deck / Linux** (native, no Proton): in Konsole, from the `forwarder` folder, run
  `python3 sortielog_forwarder.py --once` to create and then test `forwarder.json`.
  `bash install-steamdeck.sh` makes it a background service that keeps running in Game Mode.
  Check it with `journalctl --user -u sortielog-forwarder -f`.

## 3. Server on the Raspberry Pi

Needs Docker with the compose plugin on 64-bit Pi OS.

```bash
cd server
cp .env.example .env      # then fill it in, see section 4
docker compose up -d --build
docker compose logs -f
```

That starts two containers from one image: `sortielog`, the web app (pages, uploads, sign-in),
and `engine`, which does the slow work (fits, run reports, benchmarks, wiki lookups). The web app
never works anything out while a page waits: it reads what the engine saved and asks it for what's
missing, and the page shows a bar with the time left until it's ready. `docker compose logs -f
engine` shows each job and how long it took.

`.env` settings:

| Variable | Meaning |
|---|---|
| `SORTIELOG_HTTP_PORT` | Host port the tunnel forwards to (default 8090; 8080–8082 are EventMoogle's) |
| `SORTIELOG_BIND` | `127.0.0.1` (default) = tunnel only; `0.0.0.0` also opens it on the LAN |
| `SORTIELOG_KEYS` | `name:key` pairs, one per player. Generate a key with `openssl rand -hex 24` (keep keys to letters and digits) |
| `SORTIELOG_TP_BONUS` | Optional TP bonus per WS for fTP normalization, e.g. `Black Halo=250` |
| `SORTIELOG_LEVEL_DIFF` | Level correction for DEF/EVA: monster level minus yours (0 = off) |
| `SORTIELOG_ENGINE` | `external` (set for the web app in `docker-compose.yml`): the `engine` service does the work. `inline` (the default elsewhere) runs it on threads in the web app, for local runs |
| `SORTIELOG_JOB_WAIT` | Seconds a request waits for a job it asked for before answering with its progress (default 1), so a quick one never shows a bar |
| `SORTIELOG_SLOW_MS` | Requests slower than this many milliseconds are logged (default 500) |
| `SORTIELOG_FIT_GAP` | Seconds between all-data fits while rows are only arriving, counted from when the last one started (default 604800, a week), so a new monster's first estimate and new benchmark fights can take that long. Only hits, misses, weapon skills and party actions count; other rows never start one. An edit (`set-level`, an answer, a split) still gets one within 15 s |
| `SORTIELOG_ENGINE_CPUS` | The most CPU the engine's container may use, in cores (default 0.5) |

### Maintenance commands

Run these inside the container from the `server` folder:

```bash
docker compose exec sortielog python -m sortielog.admin weapons
```
Shows each session's rows and whether they have weapon DMG.

```bash
docker compose exec sortielog python -m sortielog.admin set-weapon --player Kalali --main-dmg 130 --sub-dmg 38 --dry-run
```

```bash
docker compose exec sortielog python -m sortielog.admin locked
```
Lists targets whose fits are locked. Use `unlock --target "Locus Dire Bat"` to refit one now,
or `clear-cache` to refit everything.

```bash
docker compose exec sortielog python -m sortielog.admin set-ability-type --name "Dread Dive" --type physical
```
Says what kind of damage a monster's ability does (`physical`, `magic` or `breath`) for the
Damage Taken table, when BG-Wiki doesn't list it.

```bash
docker compose exec sortielog python -m sortielog.admin split-run
```
Lists every player's runs with a pause of 2 minutes or more (`--min-pause`, `--since` to narrow
it): a run that is really two, zoned out and back in with nothing logged between, looks like
this. So does a long break inside one run, so look before splitting. Each is listed as
`--run "<player> <run id>"`, which works where a run's link would; you only see your own links.
`--run` alone lists that run's pauses; add `--at "<time>"` to split it there, with `--dry-run`
first to see the runs it would make. Later runs in the session keep their links and answers.
Addon 0.9.4 logs each zone change, so its runs never need this.
Fills in weapon DMG for rows uploaded without it. Drop `--dry-run` to apply it. By default
it only changes rows with no DMG yet. Narrow it with `--session <id>` or
`--from "2026-11-28 20:15" --to "2026-11-28 21:00"` (Pi local time) if you used other weapons
at other times, and add `--main-name Mandau` to record the name too. `--overwrite` replaces
DMG already present. The dashboard refits on its next refresh.

```bash
docker compose exec sortielog python -m sortielog.admin merge-accounts --from oldname --into newname
```
Moves everything uploaded under one account name to another, for a player who ended up with two.
This only shows what would move; add `--apply` to do it. It copies the database first, next to the
original, and the copy stays until you delete it. Run links keep working. Do it while nobody is
uploading: uploads wait while it works. The emptied account can still sign in, and uploads sent
with its key still go to it, so check which key the addon uses.

After changing keys, run `docker compose up -d`. The data lives in the
`sortielog-data` volume. To back it up: `docker compose cp sortielog:/data ./backup`.

Before the first start, check that the port is free (no output means free):

```bash
sudo ss -ltnp | grep ':8090 '
```

## 4. Cloudflare setup (one time)

Requirement: `eventmoogle.com` must use Cloudflare's nameservers, with the domain shown as
*Active* in the Cloudflare dashboard. The examples use the subdomain `sortie`, so anything
on the root domain is untouched.

### 4a. Tunnel: add a hostname to the existing EventMoogle tunnel

cloudflared already runs on the Pi as a system service (not in Docker) and is managed from
the dashboard. That tunnel serves `dev.eventmoogle.com`, so `eventmoogle.com` is already in
the right account. You don't need a new tunnel or a second cloudflared.

1. Start SortieLog (section 3) and check it answers locally on the Pi:
   ```bash
   curl -s http://localhost:8090/health
   ```
2. Go to **Cloudflare dashboard → Zero Trust → Networks → Tunnels**, open the tunnel that
   serves `dev.eventmoogle.com`, then **Public hostname** (called *Published application
   routes* in the newer UI) → **Add**:
   - Subdomain `sortie`, Domain `eventmoogle.com`, Path empty
   - Service type **HTTP**, URL **`localhost:8090`**
3. Save. Cloudflare creates the DNS record, and the running cloudflared picks up the new
   route without a restart. The existing EventMoogle hostnames are untouched.

### 4b. Access: login for the dashboard, open path for uploads

In **Zero Trust → Access → Applications**, create two **Self-hosted** applications.

| Application | Hostname / path | Policy |
|---|---|---|
| `SortieLog ingest` | `sortie.eventmoogle.com`, path `ingest*` | Action **Bypass**, Include **Everyone** |
| `SortieLog dashboard` | `sortie.eventmoogle.com`, path empty | Action **Allow**, Include **Emails**: yours, plus anyone you share it with |

The more specific `ingest*` path wins, so the forwarder can upload, and the server's
per-player keys protect that path. Everything else (dashboard, `/api/*`, `/health`) needs
the Access login, which uses a one-time PIN by email by default.

### 4c. Bot protection

If **Security → Bots → Bot Fight Mode** is on, it can challenge the forwarder, which isn't a
browser. If uploads fail with 403 or "challenge" errors, turn Bot Fight Mode off for this
zone. On the free plan it can't be skipped per path.

### 4d. Check it

```bash
curl -s https://sortie.eventmoogle.com/ingest -H 'X-Token: <your key>' \
  -H 'Content-Type: application/json' -d '{"kind":"note","session":"setup-test","detail":"hello"}'
```

That should print `{"accepted":1}`. Then open `https://sortie.eventmoogle.com/`, log in
through Access, and the dashboard should load.

### Adding a player

1. Generate a key: `openssl rand -hex 24`.
2. Append `,name:key` to `SORTIELOG_KEYS` in `.env`, then run `docker compose up -d`.
3. Send them the addon folder and their key. They follow section 1: `//slog token <key>`,
   then `//slog http on`.
4. If you've put the dashboard behind Access, add their email to its policy.

Each player's rows are tagged with their key's name, and the analysis never mixes players.

## API

| Method | Path | Notes |
|---|---|---|
| POST | `/ingest/csv` | Raw addon CSV (header + rows). Key in `X-Token` or `Authorization: Bearer` |
| POST | `/ingest` | JSON object or list (addon schema) |
| GET | `/api/analysis?uploader=&session=&target=&minutes=` | Spread and attack-check summaries |
| GET | `/api/events?kind=ws,melee&uploader=&target=&session=&after_id=&limit=` | Raw rows |
| GET | `/api/sessions`, `/api/targets`, `/api/uploaders` | Filters |
| GET | `/api/profiles`, `/api/profiles.txt` | Target profiles (the `.txt` form is what the addon reads) |
| GET | `/api/live?minutes=15` | Each player's latest state with advice and a suggested WeaponskillMode |
| GET | `/api/report/overview?uploader=&session=` | A run without its monster cards: who, when, food, group damage, and the monsters in it |
| GET | `/api/report/monster?uploader=&session=&target=` | One monster's cards in a run |
| POST | `/ingest/v2` | The addon's compact upload (see `rules.py`) |
| GET | `/api/rules.txt` | The ruleset, with the addon version the server wants |
| GET | `/api/addon.lua` | The newest addon from GitHub's main branch, for `//slog update` (`SORTIELOG_ADDON_FILE` changes where from) |
| GET | `/api/gearsets?uploader=&player=` | A player's gear sets per job: use, pieces, Attack against the TP set, damage limit listed and measured |
| GET | `/api/me` | Who is signed in and which characters are theirs |
| POST | `/api/account/signup`, `/signin`, `/signout` | Make an account, sign in (sets the cookie), sign out |
| POST | `/api/account/key`, `/password` | Make a new upload key; change the password (signed in) |
| POST | `/api/account/reset` | Set a new password with the account name and its upload key |
| GET | `/api/timings` | Recent slow requests and what the last fits spent their time on |
| GET | `/api/players` | Characters seen uploading their own hits |
| GET | `/api/runs?uploader=` | A player's runs. A run is one stretch of a session in one zone (zoning starts a new run, even back into the same zone); its id is `<session>~<part>` |
| GET | `/api/report?uploader=&session=` | A run benchmarked against the monster profiles, with suggestions, the buffs and debuffs that were up, and group weapon skill damage |
| GET | `/api/loadouts?uploader=&player=` | The buff states a player has been logged in, with their Attack and Accuracy in each (the fight planner's tiles) |
| GET | `/api/whoami` | Checks a key (`X-Token`) and says what has arrived under it (used by Set up) |
| GET | `/api/config` | Addon download links and whether keys are required |
| GET | `/health` | Row and rejected-packet counts |

## Optional: LAN-only UDP push

If the game PC is on the Pi's network, the addon can also push rows over UDP:
`//slog host <pi-lan-ip> 5140`, `//slog token <key>`, `//slog udp on`. You also need to
publish `5140:5140/udp` in compose. It doesn't work through Cloudflare, so use the
forwarder for anything remote.

## Offline analysis (no server)

```bash
cd server
pip install -r requirements.txt
python -m sortielog.cli /path/to/Windower/addons/SortieLog/data/logs/*.csv --target Aminon
```

## The site

The site is built around one question: **what should I change?**

- **My runs** (`/`): pick your character once (the browser remembers), then every session is a
  run. If you're fighting right now, a live card on top shows the same advice as the in-game box.
- **A run's report**: one card per monster you fought, with four meters: weapon skills and
  melee against the pDIF cap, main and off hand against the hit cap. Under them, what to
  change, in words: "Weapon skills: about 400 Attack under the cap", "Off hand: 74 more
  Accuracy reaches the cap", "at the cap, up to 12% PDL useful", with the matching
  `gs c set WeaponskillMode …` to copy. *Show the numbers* breaks it down by which debuffs
  were up.
- **Bestiary**: every monster measured so far, with tabs to browse **by zone**, **by family**
  or **A to Z**, a search box, and columns you can sort (DEF, Evasion, HP, status, last
  logged). Zones and families start collapsed: pick one to open it (a search opens whatever
  it finds). A to Z has a letter index to jump with; names starting with a number are under #
  at the end. Families come from BG-Wiki only; nothing is guessed from a name.
  A background thread looks each monster up once and keeps the answer in the database
  (`SORTIELOG_WIKI=0` turns it off; `/api/timings` shows how the lookups are going). Two
  groups the wiki has no pages for are built in: the Dynamis elemental Circles and Halos go
  together, and Volte monsters are their own family (they look like Fomor but don't share
  their weaknesses). Any other monster without a wiki page is "Not listed" until you set it:
  `python -m sortielog.admin set-family --target "Demisang Monk" --family "Fomor"`.
  Each monster has its own page
  (`#/monster/<name>`): its numbers and how settled they are, each debuff's measured effect,
  how often debuffs land, and your own runs against it. Run pages link to it. Level isn't
  logged yet, so it can't be sorted on. (The fight planner is switched off for now.)
- **Set up**: the install, one step at a time. It checks your key against the server and
  watches for your first hits, so you know it works before a real run.
- **Model details** (`/data`, linked from Monsters): every fit, segment check, anomaly and
  spread table.

### Why the report doesn't count your misses

Missing 2 of 20 swings doesn't mean you're 5% under the hit cap; 20 swings can't tell 90%
from 99%. So nothing in a report is inferred from one run's results. The server knows the
monster's DEF and Evasion from everyone's hits over time, and the addon logs your Attack and
Accuracy on every hit. The report is arithmetic on those two, hit by hit, with the debuffs
that were up at that moment. Your actual hit count is shown next to it with the range it can
prove ("hit 18 of 20: somewhere between 62% and 98%"), and only flagged when a large sample
disagrees with the estimate.

Melee below the pDIF cap is reported as a note, not a problem: that's normal for a TP set.

## Reading the results

- Groups are **player × target × WS × wall position**. Damage is divided by fTP at the WS
  TP, so WS at different TP can be compared. This works for Black Halo, Savage Blade,
  Rudra's Storm, Judgment and Origin; other WS are grouped into 250-TP bands instead.
- **Spread** = p90 / p10. About 1.06 or less means likely capped, above 1.10 means likely
  below cap, and anything between is borderline. You need at least 8 WS in a group.
- **99,999 hits are excluded** and only counted.
- **Attack check**: median damage by attack-buff count (Minuet, Attack Boost/Fury,
  Chaos Roll, Berserk, …). A gain of 3% or more means below the cap.
- The **melee table** reflects each player's TP set, not their WS set.

### Effective DEF and evasion (per-target model)

Both are fitted **per target** from every usable hit and swing. There are no small groups
to fill up.

- **DEF:** each non-crit main-hand hit is modeled as *base damage × pDIF(Attack ÷ DEF) ×
  randomizer*, using BG-Wiki's pDIF bounds, each hit's own Attack, and DEF = base DEF × the
  effect of each DEF-relevant debuff up at that hit. The fit also learns how often hits did
  ×2 or ×3 damage (relic-style "occasionally deals double damage"), up to half of them. It reports:
  - **Base DEF** with a 90% range and the chance it's within ±5%.
  - **Each debuff's measured effect**, for example "Box Step lv6: −14%". Dia and Light Shot
    aren't measured: they're held at their fixed DEF Down from bg-wiki (Dia and Diaga 104/1024,
    Dia II 156/1024, Dia III 208/1024; Light Shot adds 28/1024 to a Dia that's up), so base DEF
    is always the DEF without Dia. These are the `def_down` map in the ruleset, so the HUD uses
    the same numbers.
  - **Whether the fit can be trusted.** One that doesn't match its own hits, takes about half of
    them as multiplied, or needs a base damage at the edge of what the weapon allows is never
    marked verified, and isn't used while another weapon's fit is sound. It's tried again once
    there are twice the hits.
  - **Right now:** DEF under the debuffs at your latest hit, your Attack, the Attack ÷ DEF
    ratio, its pDIF range, and the Attack you'd need for the pDIF cap.
- **Weapon DMG:** some damage spreads fit two different ratios equally well, and knowing the
  weapon's DMG decides between them. The addon (0.4.0 and later) logs the main- and off-hand
  weapon and DMG on every row, so this is automatic, even if you swap weapons mid-fight:
  base damage = that hit's DMG + one fitted fSTR. For rows from older addons, record it with
  the `set-weapon` command below. Without DMG, base damage is only held to a generous range
  for the weapon type, and the dashboard says "ambiguous" when two DEF values still fit.
- **Evasion:** every main- and off-hand swing, each with that hand's Accuracy and hit cap
  (99% main 1H/H2H, 95% off hand and 2H). If you're hit-capped everywhere, only an upper
  bound can be given. Off-hand misses usually pin it down.
- **Accuracy fill-in:** rows without Accuracy borrow it from the nearest row in the same
  session with the same Accuracy-relevant buffs (Finishing Moves, shadows, sambas and
  similar are ignored), within 10 minutes. The dashboard shows how many were filled.
- **Only relevant debuffs count:** for DEF, Dia, Box Step, Frailty, Defense Down, Angon,
  Armor Break, Swooping Frenzy, Light Shot and similar; for EVA, Distract, Quick Step, Torpor,
  Evasion Down and Feint. Sleep, Malaise and the like are ignored. A debuff other than Dia
  up for 95% or more of hits is folded into the base (shown under Notes). One seen on fewer than 10 hits is
  left out, along with its hits, until there's more data.
- **Fight segments:** each combination of debuffs is checked against the fit. *Fits* means
  the data agrees. *Doesn't fit* points to something the addon didn't see: an unlogged
  debuff, Accuracy from a different buff state, a phase change, or level correction. Up to
  3 segments that don't fit are excluded and the fit is redone, so one bad segment can't
  drag the rest.
- **Dia from older addons:** Dia lands as a damage message ("takes N points of damage"), so
  addons before 0.5 never tagged it. The server rebuilds it from the logged casts: a hit counts as
  Dia'd if Dia landed on that monster within the spell's duration (Dia 60 s, Dia II 120 s,
  Dia III 180 s). The addon tags it directly from 0.5 on. On Locus Dire Bats, this is what
  separated the clean DEF (about 1,323, matching `/check` brackets of 1,312–1,330) from the
  Dia'd DEF the fit used to report (about 1,160).
- **Anomalies:** hits are grouped by things that were observed (seconds since each party action
  on that monster, the monster's HP, seconds into the fight), never by which hits look odd. Each
  group is tested for an extra DEF/EVA change, with the bar corrected for the number of groups.
  Groups that differ beyond chance are listed with a likely cause, for example "Dia II likely
  lowers DEF and isn't tracked: DEF reads 22% higher once it's 120–180 s old". This is how a
  missing debuff shows itself.
- **Checking with `/check`:** BG-Wiki's PDIF page says `/check` reports "high defense" below
  Attack ÷ DEF = 1 and "low defense" above 1.25. On a monster with no debuffs, stepping your
  Attack up and down brackets DEF independently of this model.
- **Variants:** monsters that share a name but not their stats are kept apart. Before the fight,
  set a variant flag: `//slog flag hard`, `//slog flag normal` or `//slog flag v25`. Those hits
  become "Aminon [hard]", "<NM> [v25]" and so on. A name seen in more than one zone also gets the
  zone appended ("Locus Dire Bat @ Qufim Island"). The HUD uses the same label, and with a variant
  flag set it never falls back to another variant's numbers. Clear the flag after the fight
  (`//slog flag hard off`).
- **Levels in Temenos and Apollyon:** the run picks the monsters' level there, and their stats
  change with it, so each level is kept apart ("Temenos Euvhi [lv135]"). The addon (0.9.2) reads
  the level from `/check` and, with autocheck on, checks each monster once you've engaged it:
  before that every monster there checks as 150. A `/check` of your own counts too. Hits on a
  monster before its check take the level it checked as afterwards. Every `/check` there says in
  chat what came of it (0.9.6): the level read, the reply it couldn't read one from, that it went
  to you rather than a monster (the game then answers with your item level), or that no reply
  reached the addon.
- **Help Fill This In:** a run asks its uploader, on its page, for what its logs couldn't settle
  and that changes a number on it: the Corsair's Phantom Roll+ (and whether the roll's job was in
  the party), the bard's Song+, the Geomancer's Geomancy+ piece, and a Temenos or Apollyon run's
  level. Only what the logs didn't measure is asked. Answers are the uploader's word: each shows as
  unverified until a measurement bears it out (a Chaos Roll fitting that Roll+, a song's strength,
  a Fury, a /check) or that player's own logged gear does (their addon with an account). One the
  logs rule out is marked contradicted. A song or Fury measuring weaker than an answer allows isn't
  called wrong: lower Singing, instrument or Geomancy skill would explain it.
- **Damage Taken in Temenos and Apollyon:** every monster there takes 50% less damage, so hits
  there are doubled before DEF is measured.
- **A monster's own buffs:** the addon (0.9.6) logs buffs a monster gives itself, like the
  Defense Boost from an Apollyon Crawler's Cocoon. Hits made while its DEF was raised (Defense
  Boost, Protect) are left out of its DEF fit, and swings under Evasion Boost out of its Evasion
  fit; otherwise the base reads as the boosted value.
- **Sortie's shards are one zone:** Outer Ra'Kaznar [U1], [U2] and [U3] are copies of the same
  place, so their rows are stored as "Outer Ra'Kaznar [U]" (the addon names it so from 0.9.7) and
  a monster isn't split by the shard you fought it in. Going from one shard to another still
  starts a new run. Plain "Outer Ra'Kaznar", the open field, stays a zone of its own.
- **Points per hour:** with addon 0.9.9, each experience, capacity, exemplar or limit point gain
  is logged, and a run shows the best kind it earned (EP, then CP, then XP): the run's total, the
  rate over the last hour (or the whole run, if shorter) and the rate of the newest kill. Rates
  count the time between kills, downtime included: a 20 s fight 30 s after the last kill counts
  as 30 s. Which game messages count is in the ruleset (`map points`), so a missed one is a rules
  fix, not a new addon.
- **Debuff land rates:** for each target and party action, how often it landed, was resisted,
  had no effect or missed, from the game's result message for each cast.
- **When a fit runs.** A fit is made once there's enough for a good estimate, then checked
  rather than refined:
  - **No fit before 150 hits (DEF) or 400 swings (Evasion).** In simulated fights about 90% of
    DEF fits from 150 hits land within 5% of the true DEF, and more hits barely improve that.
    Until then the monster shows "need more hits: 87 of 150".
  - **Then it's checked against other runs.** Once as many hits again (as the fit used) come
    from runs that weren't in it, the fit is held as it is and tested against them: does the
    new data agree with a DEF within 5% of the estimate (Evasion: within 20)? It's tested in
    pieces of 150 hits (400 swings) and passes when most pieces do. A pass **locks** it (it's
    verified). A fail refits it on everything, and that fit is checked the same way. A run is a
    session split at each zone change, so more hits from the run that made the fit never count.
  - **A fit that gave no estimate** (a hit-capped bound, say) is tried again at twice the data.
  - **New formulas don't refit everything.** A fit stored under older formulas is tested the
    same way against its own data as the current formulas read it, and refitted only if that
    shows it wrong. Those refits run one per pass, the fit with the most data first; the
    engine queues the next pass itself until none are left.
  - A filtered analysis (one run, one monster) only reads stored fits; it never refits,
    verifies or replaces them.
  - Finished analyses are saved, so a restart serves them immediately. `admin locked` lists
    locked targets, `admin unlock --target "<name>"` refits one now, and `admin clear-cache`
    refits everything.
- **When a monster is finished.** The point is a database that's measured once.
  - A **locked** fit is final for that player: more of their hits on that monster change
    nothing (they're still stored, because their run pages use them).
  - **DEF is settled by one locked fit.** Attack is read from the game's status packet, so
    there's little to get wrong. The monster's DEF is
    then closed: nobody's hits are fitted for it again.
  - **Evasion is verified when two players' locked fits agree** (within 20). Accuracy isn't in
    any packet; it comes from `/checkparam` or is typed in, so one player's can be stale. Until
    a second player agrees it shows as "from <player> only" and other players' swings still
    count.
  - A verified value reopens only with `admin unlock`.
- **Running tallies.** Each session's rows are boiled down once into a digest saved in the
  database: the hits and swings the fits use, weapon skill and melee spreads, debuff casts and
  an HP estimate per fight. An analysis merges the digests and never reads the hit rows again;
  only a session that got new rows is digested again. A restart reads the digests back. On 52,000
  rows a pass with nothing new went from 2.6 s to 0.1 s. The Evasion fit runs on counts (swings
  and hits at each Accuracy value), so its cost doesn't grow with swings. A DEF fit uses at most
  the first 1,500 hits of a group; it locks from 300.
- **Where the time goes:** everything slow runs in the `engine` service, never in a page
  request, so a fit or a big run's report doesn't slow the site down. It has two lanes: one for
  what a page is waiting on (a run's report, your benchmarks) and one for the rest (refits,
  preparing recent runs), so a report never waits behind a fit. Each job writes how far along it
  is; the time left comes from how long that kind of job took per row before, then from how fast
  this one is going. `/api/jobs` lists them. Every request slower than half a second is in the
  web app's log (`docker compose logs sortielog | grep "slow request"`), every job and fit in the
  engine's (`docker compose logs engine`). The same is at `/api/timings`.
- **Finished runs are read back, not rebuilt.** The run list and each run's report are saved in
  the database with what they were built from. A run's report is built again only when that run
  gets new rows or the estimates for a monster in it change; a restart, another player's upload
  or your next run leave it alone. HP estimates are worked out with the fit, never by a page.
  The engine's log says when one is built (`report <player> <run>: built <monster> in Ns from N rows`).
- **Several people uploading the same run** don't count anything twice. Monster DEF and EVA
  use only each player's own hits, which nobody else logs. A fight seen by six uploaders is one
  fight for the HP estimate (the fullest account is kept), and a debuff cast seen by six is one
  cast for the land rates (the caster's own account, else the fullest). Each player's run page
  is built from their own upload only.
- **One player's bad numbers.** A fit can be tight and wrong: thousands of swings logged with
  the wrong Accuracy give a confident, wrong Evasion. Players are compared before their fits
  are combined. With three or more on a monster, one far from the rest is left out and the
  monster's card says so. Two who disagree can't be told apart, so the range widens to cover
  both. A monster measured by one player has nothing to check against.
- **Frailty has no single value.** Its strength depends on the geomancer, so hits under it
  never go into a monster's base DEF, and it's never averaged. Each application (one stretch
  of Frailty on one monster) is measured on its own against the base DEF from the hits without
  it. The monster shows the range seen (for example −35% to −15%); a run uses the value measured
  for its own application. A player who only ever hit a monster
  under Frailty can't give it a base DEF.
- **Distract III works the same way for Evasion.** Its strength depends on the red mage, so
  swings under it never set a monster's base Evasion; each application is measured against the
  base and the monster shows the range. Swings at the hit cap can only say "at least this much".
- **Food.** The game only shows a "Food" status, so the addon (0.6.5+) notes the item you use
  and, when the Food status follows, logs one `food` row with the item's name and the game's
  own description of it. The server reads the stats from that description the first time it
  sees a food and keeps them (`/api/foods`), so nothing is looked up again. A run page shows
  what you'd eaten and what it came to with your numbers, for example "Grape Daifuku: about
  +50 Attack, +80 Accuracy for you". Food eaten before the addon was loaded shows as
  "not identified".
- **Data checks.** Fits that fail one aren't used, the monster's card says whose and why, and
  that player's run page tells them what to fix.
  - *Hit rate follows Accuracy.* Accuracy comes from `/checkparam` or is typed in, so it can be
    stale. When a player's logged Accuracy changes, their hit rate has to move 0.5% per point.
    If it doesn't, their Evasion fit is set aside and can't lock. It can only be checked when
    Accuracy varied and the swings weren't all at the hit cap.
  - *Known answer.* A monster two other players' locked fits agree on is a reference. A player
    whose own fit of it is off by more than 10% DEF or 40 Evasion isn't used on any monster.
  - *Agreement.* See "One player's bad numbers" above.
- **Upload size:** about 280 bytes a row, around 1 MB an hour of fighting (2–4 kbit/s).
- **Run pages load in pieces.** A run's report is kept as an overview (who, when, food, group
  damage) plus one piece per monster, each saved with what it was built from. The page asks
  for them separately (`/api/report/overview`, `/api/report/monster?target=`) and fills each
  section in as it arrives, so nothing waits on anything else. During a run it asks again
  every 20 seconds: a monster with no new hits comes straight back and its card is left alone
  (open or closed), and only the one being fought is rebuilt and redrawn. After each fit the
  server also prepares the latest 40 runs in the background. Each monster is a collapsed card
  with a one-line verdict; its details are drawn when you open it. Monsters are listed by when
  you last hit them, the latest at the top; the ⇅ button reverses that and is remembered.
- **Group damage.** One table on each run page. The tabs (All Damage, Weapon Skills, Melee,
  Magic/Pets/Skillchains) are also the colour key: picking one, or clicking its colour in a
  bar, turns the bars into that source and swaps the columns. Opening a player drills into
  the tab's subject: each weapon skill they used (uses, average, best, missed, hits at 99,999,
  average TP), their melee (average and best hit, critical hits, swings per round, how often a
  round had a multi-attack, main and off hand), or each spell, skillchain and added effect by
  name. Rows never wrap; on a phone the table scrolls sideways.
- **Healing and Damage Taken.** The card's title is a switch: Damage Dealt, Healing, Damage
  Taken (the last two from addon 0.8.0; greyed out on older runs). *Healing* lists what each
  character restored, with casts and their biggest heal; opening one shows each spell or
  ability and who they healed. *Damage Taken* lists what each character took, split into
  Physical, Magic, Breath, and Uncategorized when there is any; opening one shows hits taken,
  the share of attacks avoided, what happened to the attacks (evaded, parried, blocked,
  absorbed by shadows, critical hits), each attack by name with its type, and which monsters
  did it.
- **Damage types.** A monster's auto-attacks are Physical and its spells are Magic. A named
  ability is looked up once on BG-Wiki, which lists a type only for abilities that are also
  blue magic; a name with "Breath" in it is Breath; anything else stays Uncategorized until
  someone says: `admin set-ability-type --name "Dread Dive" --type physical`. Types are
  applied when a run is shown, so setting one fixes every run at once with nothing rebuilt.
- **Weaknesses and strengths.** BG-Wiki lists, for each monster, how much damage it takes
  from each weapon type (slashing, piercing, blunt, hand-to-hand, ranged), each kind of damage
  (physical, magical, breath) and each element: 100 is normal, more is a weakness, less a
  resistance, and A means it absorbs. The server reads that table when it looks the monster
  up, shows it on the monster's bestiary page, and sends the addon two short lines for the
  HUD. A monster with no listing of its own takes its family's page. A family page often lists
  several variations (four kinds of Fomor, say) and nothing says which one a monster is, so
  only what every variation agrees on is kept, as a range. Volte and the Circles and Halos have
  no page, so they have none.
- **Gear Sets.** A tab listing, per job, the sets your hits were made in (addon 0.9.0). The
  one most swings were made in is the TP set; a set weapon skills landed in is a weapon
  skill set, shown with the weapon skills used in it and the pieces that differ from the TP
  set. For each:
  - *Usual Attack* is your Attack in it under the buffs it was most used in.
  - *Attack vs TP Set* compares the two only under buffs both were seen in, weighted by how
    often, so what's left is the gear.
  - *PDL Listed* adds up "Physical damage limit +N%" from each piece's text. A line under a
    condition (an aftermath, Domain Invasion) or after "Pet:" isn't counted, and neither are
    augments, job traits or songs, which the text doesn't hold.
  - *PDL Measured* is the cap really in effect, from a benchmark fight made in that set, with
    everything in it. Benchmarks are now kept per set, so swinging in two sets gives two to
    compare. A weapon skill's own damage depends on too much else to show the cap, so a
    weapon skill set is measured by swinging in it: put it on, `//gs disable all`, run a
    benchmark with plain swings, `//gs enable all`.
- **Runs say how much of that damage limit counted.** Where a run's weapon skills were at
  the pDIF cap, the card already said how much PDL your Attack could use. It now sets that
  against what the set you made them in lists: "lists 30% on its gear alone, so about 12% of
  it went unused" with the Attack that would make all of it count, or "all of it counted,
  with room for about 8% more". Below the cap it says none of it counted.
- **Per Second uses time spent fighting.** Each monster's fights (hits no more than 20 s apart)
  are timed, and fights that overlap count once. Four monsters pulled together for a minute
  are one minute, and the walk between pulls isn't counted. Party totals cover a stretch of
  time, so a fight's edges are known to within about 30 seconds.
- **What the addon adds from 0.6.6:** spell and ability names, skillchain names and added
  effects (your own enspell by name, anyone else's as "Unclassified") on the damage totals;
  attack rounds on the party's melee totals, for swings per round; and each party member's
  TP when they weapon skill, read from the party list as the highest value since their last
  one. Multi-attack on your own swings needs no addon change: swings logged in the same
  instant are one round, and a second swing from the same hand is a multi-attack.
- **Benchmark.** A fight on something weak enough that every hit is at the pDIF cap says
  nothing about the monster and everything about you. Mark one with `//slog flag bench`
  (and `//slog flag bench off` after); a fight whose hits turn out to be capped is picked up
  without the flag too. "Capped" is checked, not assumed: normal hits must fall in a band 5%
  wide. The **Benchmark** tab then shows, per weapon and job: the normal hit at the cap, the
  pDIF in effect against the one the site assumes, critical hit rate and damage, how often
  hits deal double or triple damage, hit rate, how many swings each hand makes in a round,
  TP per hit (addon 0.6.6 logs your TP on each swing), and for each weapon skill whether its
  damage shows the steps an extra hit adds. Flagged fights stay out of the bestiary.
  `/api/benchmark?uploader=&player=` returns the same.
- **Rules come from the server.** What the addon treats as what (which message numbers are
  damage, a skillchain or an added effect, which weapon skills are magical, how long a debuff
  lasts) and what each uploaded row carries live in a ruleset, `server/sortielog/rules.txt`.
  The addon fetches it from `/api/rules.txt` on load and every 30 minutes, keeps a copy in
  `data/rules.txt`, and has one built in for when the server can't be reached. Changing a
  rule is a server change: edit the file, raise its `rules` number, deploy. `//slog status`
  shows the ruleset in use.
- **It says when the addon itself is out of date.** The ruleset carries the newest addon
  version and the oldest the server accepts. The addon tells you in chat, once, when a newer
  one is out, and in red when the server needs it. When releasing a new addon, raise the
  `addon` line in `rules.txt`.
- **Compact uploads.** The addon (0.7.0) uploads to `/ingest/v2`: one short line per row,
  laid out by the ruleset, with zone, job, buffs, Attack and weapon sent only when they
  change. Each upload carries the layouts it used, so the server needs no memory of which
  ruleset the addon had, and a row that fits no layout is written out in full. Decoding gives
  back exactly the rows the CSV upload did; `tests/test_replay.py` replays a simulated fight
  through the real addon and checks that row for row. A few hundred swings come to about a
  third of the CSV. The local log file is still the readable CSV.
- **Trash and waves.** In a Dynamis - Divergence or Sortie run the page is split up: Dynamis
  into Wave 1, 2 and 3, Sortie into its sectors. Bosses and named monsters keep a card each;
  everything else in a wave or sector is folded into one "Trash" block showing how many there
  were and their combined damage, and its cards are only fetched when you open it. Which
  monster is which comes from name lists in `server/sortielog/events.py`, checked against
  BG-Wiki; a monster whose name doesn't say (a statue, Aurix, a mini-Naakual) goes with what
  was being fought around it. Zones not listed there aren't grouped.
- **Accounts.** With `SORTIELOG_ACCOUNTS=1` (set in the Docker image) players make their own
  account on the site: a name and a password. None of this guards anything secret, it's game
  data; it's so every upload belongs to someone and can be left out later if it turns out to
  be bad.
  - *Passwords* are kept only as a salted scrypt hash (a fresh 16-byte salt per account).
  - *Upload keys* are made on the account page or in Set Up and shown once; the server keeps
    only a SHA-256 of them. A lost key is replaced, and the old one stops working.
    A key looks like `srt-k7mw-3hqd-x9pa-…`: lower-case letters and digits in groups of four,
    with no i, l, 1, o or 0, so it can be typed into the game without guessing which is which.
    Keys made before that change keep working; make a new one if yours is hard to read.
  - *Signing in* sets an HttpOnly cookie; only its hash is stored. Sign-in and sign-up are
    limited to 10 tries per 10 minutes from one address.
  - *A forgotten password* is reset on the sign-in page with the account name and the upload
    key from the addon's `data/settings.xml`. Whoever has the key already uploads as that
    account, so it proves the same thing the password does.
  - *What you see:* your own characters and runs. The Bestiary stays open to everyone.
    `admin see-all --name X` lets an account see every player's characters and runs too
    (`see-own` takes it back). Such an account needn't upload anything itself; it can't answer
    another player's run questions, since those answers are the uploader's word.
  - *Sharing a run:* each run has a random link (`#/run/<12 characters>`). Anyone with the
    link can open it; it can't be found by guessing a name and a time.
  - *Group damage* marks the characters of whoever is signed in as "You", including on a run
    someone else logged, and still shows everyone.
  - *Claiming old uploads:* a name that already has uploads can only be registered by giving
    its existing key from `SORTIELOG_KEYS`. Those keys keep working.
  - *Leaving bad data out:* `admin exclude-account --name X` drops an account's uploads from
    the monster estimates (`include-account` brings them back); `admin accounts` lists them.
  - Players delete their own runs (Delete Runs on the run list, or Delete Run on a run) and
    characters (on the account page). The runs, their links and answers go from the site for
    everyone; the rows stay in the database under the account's name and still count in the
    monster estimates, so nothing is fitted again.
  - `SORTIELOG_SIGNUP=closed` stops new accounts; `SORTIELOG_INVITE=<code>` requires a code.
- **Ranges** assume the model is right, so check the segment table.
- **Level correction:** off by default (`SORTIELOG_LEVEL_DIFF`).

## Future additions

Not built yet:

- **Weapon-type resistance (slashing / piercing / blunt / H2H).** A damage-type modifier
  multiplies base damage. With weapon DMG on each row and fSTR limited, a strong one shows even
  with one weapon, and two weapon types on the same target measure it directly. Profiles would
  carry tags like `PiercingWeak (x1.15)`.
- **Per-job weapon-set suggestions.** Map those tags to your own GearSwap commands per job in
  `settings.xml` (DNC: `PiercingWeak = gs c set Weapons DualPrimeTP`; RDM: `BluntWeak = gs c set
  Weapons Maxentius`). The HUD would show "PiercingWeak: switch to DualPrimeTP" (opt-in auto
  switching, since a swap costs TP).
- **Elemental resistance.** Resist-tier distribution (full / ½ / ¼ / ⅛) per element from party
  spell, magic WS and skillchain damage. Needs the addon to log those elements.
- **Debuff resistance as suggestions** (for example "Distract III lands 40%: Saboteur first").
- **Automatic variant detection.** Test each session against the target's profile, to flag
  "this session's Aminon reads 20% tougher: different mode?" when no variant flag was set.

## Caveats

- Thresholds are heuristics. Multi-attack procs on the first WS hit add some spread on their
  own, so a capped group may read about 1.06–1.08.
- WS Wall rules are community-tested, not official. Party WS on the target are counted in `wall_same`.
- Aria and Soul Voice don't appear as messages, so use `//slog flag`. Geo bubbles, steps,
  Saboteur and spell tiers are tracked automatically.
- TP bonus gear isn't visible to the addon. Set `SORTIELOG_TP_BONUS` if your WS sets use
  Moonshade or TP-bonus weapons.
- Attack comes from the status packet and Accuracy from `/checkparam` (read from its message
  packets, or its chat text as a fallback). None of this has been checked in game yet: confirm
  `//slog status` shows numbers, that automatic checks don't show up in chat, and that
  `debuffs on target` lists what your party put on the boss.
- Not tested in game yet. Check the first real CSV before trusting the dashboard.
- Everyone with dashboard access sees every player's character names and damage.
