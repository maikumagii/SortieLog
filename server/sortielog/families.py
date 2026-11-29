"""Monster families for the bestiary.

The game doesn't send a monster's family, so it's looked up on BG-Wiki. A monster's page there
either carries a Family field, or is itself the family's page (looking up "Gabbrath" lands on
"Category:Gabbrath"). Each monster is looked up once and the answer is kept in the database (a
missing page is kept too, and tried again after a week), so the wiki sees one request per
monster. Two groups the wiki has no pages for are fixed here (GROUPS); otherwise nothing is
read from the name, and a monster the wiki doesn't list is "Not Listed" until someone sets it
by hand, which also wins over the wiki:

    docker compose exec sortielog python -m sortielog.admin set-family --target "Volte Monk" --family "Volte"
"""

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UNSORTED = "Not Listed"

# Groups the wiki has no pages for, decided by hand rather than guessed. The Dynamis elemental
# Circles and Halos go together. Volte monsters look like Fomor but don't share their
# weaknesses, so they stay a family of their own.
GROUPS = [(re.compile(r" (Circle|Halo)$", re.I), "Circles and Halos"), (re.compile(r"^Volte ", re.I), "Volte")]


def base_name(label):
    """'Aminon [hard] @ Outer Ra'Kaznar' -> 'Aminon'."""
    return label.split(" @ ")[0].split(" [")[0]


def family_of(label, overrides=None, wiki=None):
    """Set by hand, else what the wiki lists, else one of the agreed groups, else "Not Listed"."""
    name = base_name(label)
    if overrides and name in overrides:
        return overrides[name]
    listed = ((wiki or {}).get(name) or {}).get("family")
    if listed:
        return listed
    return next((family for pattern, family in GROUPS if pattern.search(name)), UNSORTED)


# ---------------------------------------------------------------- the wiki

WIKI_API = "https://www.bg-wiki.com/api.php"
WIKI_AGENT = "SortieLog bestiary (one lookup per monster)"
WIKI_VERSION = 2              # bump when what's read from a page changes, so every monster is asked about again
RETRY_MISSING = 7 * 86400     # a monster with no page is tried again after this long
PER_PASS = 8                  # lookups per pass, a couple of seconds apart
FIELDS = {"family": "Family", "type": "Type", "group": "Class"}


def parse_wiki(wikitext, title=""):
    """Family, type and class from a monster page's description box ('|Family=Bat' and so on).
    A page that is a family's own category ("Category:Gabbrath") is that family."""
    out = {}
    for key, field in FIELDS.items():
        match = re.search(r"^\s*\|\s*%s\s*=([^\n|}]*)" % field, wikitext, re.M | re.I)
        if match:
            value = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", match.group(1)).strip()
            if value:
                out[key] = value
    if "family" not in out and title.startswith("Category:"):
        out["family"] = title[len("Category:"):].strip()
    return out


def fetch_wiki(name, timeout=15):
    """What the wiki says about one monster: a dict (empty if it has no page). Raises on a
    network problem, so the caller can tell "no page" from "couldn't ask"."""
    query = urllib.parse.urlencode({"action": "parse", "page": name, "prop": "wikitext", "format": "json", "redirects": 1})
    request = urllib.request.Request(f"{WIKI_API}?{query}", headers={"User-Agent": WIKI_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8", "replace"))
    if "error" in data:
        return {}
    return parse_wiki(data["parse"]["wikitext"]["*"], data["parse"].get("title") or "")


def look_up(store, labels, fetch=fetch_wiki, pause=2.0, limit=PER_PASS):
    """Looks up monsters the store has no answer for yet and keeps what comes back.
    Returns (asked, still to ask, error): it stops at the first network problem and says what it was."""
    known = store.saved_all("wiki")
    todo = []
    for name in sorted({base_name(label) for label in labels}):
        entry = known.get(name)
        version, _, when = str(entry[0] if entry else "").partition(":")
        current = entry and version == str(WIKI_VERSION)
        if current and (entry[1] or time.time() - float(when or 0) < RETRY_MISSING):
            continue
        todo.append(name)
    asked, error = 0, None
    for name in todo[:limit]:
        if asked:
            time.sleep(pause)
        try:
            found = fetch(name)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as problem:
            error = f"{type(problem).__name__}: {problem}"
            break
        store.saved_put("wiki", name, f"{WIKI_VERSION}:{time.time()}", found)
        asked += 1
    return asked, len(todo) - asked, error


# ---------------------------------------------------------------- what kind of damage an attack does

DAMAGE_TYPES = ("physical", "magic", "breath", "uncategorized")


def parse_ability(wikitext, title=""):
    """What BG-Wiki says an ability does: {'type': 'physical' | 'magic' | 'breath'}, or {} when
    the page doesn't say. Monster abilities that are also blue magic have a page with a type."""
    kind = re.search(r"^\s*\|\s*type\s*=\s*([A-Za-z]+)", wikitext, re.M | re.I)
    group = re.search(r"^\s*\|\s*class\s*=\s*([A-Za-z ]+)", wikitext, re.M | re.I)
    found = (kind.group(1) if kind else "").lower()
    if "breath" in found or "breath" in (group.group(1).lower() if group else ""):
        return {"type": "breath"}
    if found.startswith("phys"):
        return {"type": "physical"}
    if found.startswith("mag"):
        return {"type": "magic"}
    return {}


def fetch_ability(name, timeout=15):
    query = urllib.parse.urlencode({"action": "parse", "page": name, "prop": "wikitext", "format": "json", "redirects": 1})
    request = urllib.request.Request(f"{WIKI_API}?{query}", headers={"User-Agent": WIKI_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8", "replace"))
    return {} if "error" in data else parse_ability(data["parse"]["wikitext"]["*"])


def damage_type(source, name, known=None):
    """Physical, magic, breath or uncategorized for one attack a monster made.
    A plain swing is physical and a spell is magic. A named ability is whatever was set by hand
    or found on the wiki; failing that, one with "Breath" in its name is a breath; anything else
    stays uncategorized rather than being guessed."""
    if source == "melee":
        return "physical"
    if source == "magic":
        return "magic"
    found = ((known or {}).get(name) or {}).get("type")
    if found in DAMAGE_TYPES:
        return found
    return "breath" if re.search(r"\bbreath\b", name or "", re.I) else "uncategorized"


def look_up_abilities(store, names, fetch=fetch_ability, pause=2.0, limit=PER_PASS):
    """As look_up, for the names of monster abilities. Returns (asked, left, error)."""
    known = store.saved_all("ability")
    todo = []
    for name in sorted({n for n in names if n}):
        entry = known.get(name)
        version, _, when = str(entry[0] if entry else "").partition(":")
        if entry and (version == "hand" or (version == str(WIKI_VERSION) and (entry[1] or time.time() - float(when or 0) < RETRY_MISSING))):
            continue
        todo.append(name)
    asked, error = 0, None
    for name in todo[:limit]:
        if asked:
            time.sleep(pause)
        try:
            found = fetch(name)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as problem:
            error = f"{type(problem).__name__}: {problem}"
            break
        store.saved_put("ability", name, f"{WIKI_VERSION}:{time.time()}", found)
        asked += 1
    return asked, len(todo) - asked, error
