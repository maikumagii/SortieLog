"""Monster families for the bestiary.

The game doesn't send a monster's family, so it's looked up on BG-Wiki. A monster's page there
either carries a Family field, or is itself the family's page (looking up "Gabbrath" lands on
"Category:Gabbrath"). Each monster is looked up once and the answer is kept in the database (a
missing page is kept too, and tried again after a week), so the wiki sees one request per
monster. Two groups the wiki has no pages for are fixed here (GROUPS), and Sortie's ordinary
monsters are placed by their sector and name (SORTIE_SECTORS); otherwise nothing is read from
the name, and a monster the wiki doesn't list is "Not Listed" until someone sets it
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


# Sortie: every ordinary monster's name starts with its sector's word (Abject is A, Biune B...), and
# each sector holds only a few families (BG-Wiki's Sortie aggro table). So the family is whichever
# of its sector's families the name carries ("Abject Acuex"), or, in D and H where every monster is a
# Fomor, Fomor ("Demisang White Mage"). The sectors' NMs are left to the wiki.
SORTIE_SECTORS = {"Abject": ("Acuex", "Leech", "Hecteyes"), "Biune": ("Elemental", "Umbril"),
                  "Cachaemic": ("Ghost", "Skeleton", "Corse"), "Demisang": ("Fomor",), "Esurient": ("Slime", "Slug", "Flan"),
                  "Fetid": ("Elemental", "Pixie"), "Gyvewrapped": ("Hound", "Dullahan", "Vampyr"), "Haughty": ("Fomor",)}
SORTIE_NMS = re.compile(r"^(Abject Obdella|Biune Porxie|Cachaemic Bhoot|Demisang Deleterious|Esurient Botulus|Fetid Ixion|"
                        r"Gyvewrapped Naraka|Haughty Tulittia)$")


def sortie_family(name):
    """A Sortie monster's family from its sector and name, or None (an NM, or not a Sortie name)."""
    sector, _, rest = name.partition(" ")
    families = SORTIE_SECTORS.get(sector)
    if not families or not rest or SORTIE_NMS.match(name):
        return None
    if len(families) == 1:
        return families[0]
    return next((f for f in families if re.search(rf"\b{f}s?\b", rest, re.I)), None)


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
    return sortie_family(name) or next((family for pattern, family in GROUPS if pattern.search(name)), UNSORTED)


# ---------------------------------------------------------------- the wiki

WIKI_API = "https://www.bg-wiki.com/api.php"
WIKI_AGENT = "SortieLog bestiary (one lookup per monster)"
WIKI_VERSION = 3              # bump when what's read from a page changes, so every monster is asked about again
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
    rows = parse_resist(wikitext)
    if rows:
        out["resist"] = rows
    return out


# ---------------------------------------------------------------- weaknesses and strengths

# A monster's page (and a family's) carries one "Adversary Description 2 Row" per variation: the
# share of damage it takes from each weapon type, kind of damage and element. 100 is normal,
# more is a weakness, less is a resistance; A is absorbs, S weak and R resistant with no number.
WEAPON_TYPES = ("Slashing", "Piercing", "Blunt", "H2H", "Ranged")
DAMAGE_KINDS = ("Physical", "Magical", "Breath")
ELEMENTS = ("Fire", "Ice", "Wind", "Earth", "Thunder", "Water", "Light", "Dark")
RESIST_KEYS = WEAPON_TYPES + DAMAGE_KINDS + ELEMENTS
RESIST_ROW = re.compile(r"\{\{\s*Adversary Description 2 Row\s*\|(.*?)\}\}", re.S | re.I)


def parse_resist(wikitext):
    """The resistance rows on a page, as written: [{"variation": "Shadows", "values": {"Fire": "150", ...}}]."""
    rows = []
    for block in RESIST_ROW.findall(wikitext):
        fields = dict((key.strip(), value.strip()) for key, value in re.findall(r"(?:^|\|)\s*([A-Za-z0-9 ]+?)\s*=([^|\n]*)", block))
        values = {key: fields[key] for key in RESIST_KEYS if fields.get(key)}
        if values:
            rows.append({"variation": fields.get("Variation", ""), "values": values})
    return rows


def _reading(raw):
    """One cell as (direction, low, high): direction is "weak", "strong", "normal" or None when it
    can't be read or swings both ways. low and high are the change from normal in percent (a cell
    like "5/70" is a monster with two states); None for a letter with no number."""
    text = (raw or "").strip().lower()
    numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    if not numbers:
        return {"a": ("strong", "absorbs", "absorbs"), "s": ("weak", None, None), "r": ("strong", None, None)}.get(text, (None, None, None))
    low, high = min(numbers) - 100, max(numbers) - 100
    if low > 0:
        return "weak", low, high
    if high < 0:
        return "strong", low, high
    return ("normal", 0, 0) if low == high == 0 else (None, None, None)


def _amount(direction, low, high):
    if low == "absorbs":
        return "Absorbs"
    if low is None:
        return ""
    near, far = (low, high) if direction == "weak" else (high, low)     # the smaller change first
    sign = "+" if direction == "weak" else "-"
    if near == far:
        return f"{sign}{abs(near):g}%"
    return f"{sign}{abs(near):g} to {sign}{abs(far):g}%"


def standing(rows):
    """What a monster is weak and strong against, from its resistance rows:
    {"weak": [{"name", "amount", "group"}], "strong": [...], "variations": n}.
    With several variations (a family page lists each kind of Fomor, say) nobody knows which one
    this monster is, so only what every variation agrees on is kept, as a range."""
    out = {"weak": [], "strong": [], "variations": len(rows)}
    for key in RESIST_KEYS:
        seen = [_reading(row["values"].get(key)) for row in rows]
        directions = {direction for direction, _, _ in seen}
        if len(directions) != 1 or not directions & {"weak", "strong"}:
            continue
        direction = directions.pop()
        absorbs = [1 for _, low, _ in seen if low == "absorbs"]
        numbers = [(low, high) for _, low, high in seen if low not in (None, "absorbs")]
        if absorbs and len(absorbs) == len(seen):
            low = high = "absorbs"
        elif numbers and len(numbers) == len(seen):
            low, high = min(n[0] for n in numbers), max(n[1] for n in numbers)
        else:
            low = high = None
        size = 1000 if low == "absorbs" else 0 if low is None else max(abs(low), abs(high))
        out[direction].append({"name": key, "amount": _amount(direction, low, high), "size": size,
                               "span": None if low in (None, "absorbs") else sorted((abs(low), abs(high))),
                               "group": "weapon" if key in WEAPON_TYPES else "kind" if key in DAMAGE_KINDS else "element"})
    for items in (out["weak"], out["strong"]):   # weapon types first, then kinds, then elements; the biggest first in each
        items.sort(key=lambda item: (("weapon", "kind", "element").index(item["group"]), -item["size"], RESIST_KEYS.index(item["name"])))
    return out


def short_list(items, limit=4):
    """A line short enough for the in-game box: "Piercing +25%, Wind +50%, +3 More". When every
    element is in the list they are said once, as "All Elements"."""
    elements = [item for item in items if item["group"] == "element"]
    parts = [item for item in items if item["group"] != "element"]
    if len(elements) == len(ELEMENTS):
        spans = [item["span"] for item in elements if item["span"]]
        apart = [item for item in elements if not item["span"]]          # one it absorbs is said by name
        near, far = (min(s[0] for s in spans), max(s[1] for s in spans)) if spans else (None, None)
        sign = next((item["amount"][:1] for item in elements if item["span"]), "")
        amount = "" if near is None else f"{sign}{near:g}%" if near == far else f"{sign}{near:g} to {sign}{far:g}%"
        parts += apart + [{"name": "Other Elements" if apart else "All Elements", "amount": amount}]
    else:
        parts += elements
    words = [f"{item['name']} {item['amount']}".strip() for item in parts]
    return ", ".join(words[:limit] + ([f"+{len(words) - limit} More"] if len(words) > limit else []))


def family_page(family):
    """Where BG-Wiki keeps a family's own resistances, or None for a group it has no page for."""
    if not family or family == UNSORTED or family in {name for _, name in GROUPS}:
        return None
    return f"Category:{family}"


def weaknesses(label, overrides=None, wiki=None):
    """A monster's weaknesses and strengths: from its own page, else from its family's page.
    None when the wiki lists neither."""
    wiki = wiki or {}
    own = (wiki.get(base_name(label)) or {}).get("resist")
    page = family_page(family_of(label, overrides, wiki))
    rows, source = (own, "monster") if own else ((wiki.get(page) or {}).get("resist"), "family") if page else (None, None)
    if not rows:
        return None
    found = standing(rows)
    found["from"] = source
    return found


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
