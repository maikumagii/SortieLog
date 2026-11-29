"""Monster families for the bestiary.

The game doesn't send a monster's family, so it's looked up on BG-Wiki, whose monster pages
carry a Family field. Each monster is looked up once and the answer is kept in the database
(a missing page is kept too, and tried again after a week), so the wiki sees one request per
monster, ever. Where the wiki has no page, the family is read from the name ("Volte Monk"),
and anything still unsettled is "Unsorted". A family set by hand wins over both:

    docker compose exec sortielog python -m sortielog.admin set-family --target "Degei" --family "Sortie bosses"
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

import re

UNSORTED = "Unsorted"

# First match wins. Name groups that share a prefix come first, then the family noun in the name.
RULES = [(re.compile(pattern, re.I), family) for pattern, family in [
    (r"^Volte ", "Volte"), (r"^Demisang ", "Demisang"), (r" Circle$", "Circle"),
    (r"\bBats?$", "Bat"), (r"\b(Bhoot|Ghost|Ghast|Specter|Spectre|Haunt|Shade)$", "Ghost"),
    (r"\bFlan\b", "Flan"), (r"\bSlime$", "Slime"), (r"^Cehuetzi$", "Cehuetzi"), (r"^Waktza$", "Waktza"),
    (r"Yggdreant$", "Yggdreant"), (r"\bTreant$", "Treant"),
    (r"\bCrabs?$", "Crab"), (r"\bLeech$", "Leech"), (r"\bWorm$", "Worm"), (r"\b(Bee|Wasp|Hornet)$", "Bee"),
    (r"\bCrawler$", "Crawler"), (r"\b(Rabbit|Hare)$", "Rabbit"), (r"\bSheep$|\bRam$", "Sheep"),
    (r"\bTiger$", "Tiger"), (r"\bCoeurl$", "Coeurl"), (r"\bLizard$", "Lizard"), (r"\bRaptor$", "Raptor"),
    (r"\bScorpion$", "Scorpion"), (r"\bSpider$", "Spider"), (r"\bBeetle$", "Beetle"), (r"\bFly$", "Fly"),
    (r"\bPugil$", "Pugil"), (r"\bMandragora$", "Mandragora"), (r"\bFunguar$", "Funguar"),
    (r"\bSkeleton$", "Skeleton"), (r"\bHound$", "Hound"), (r"\bBomb$", "Bomb"), (r"\bGolem$", "Golem"),
    (r"\bDoll$", "Doll"), (r"\bElemental$", "Elemental"), (r"\bDemon$", "Demon"), (r"\bWyvern$", "Wyvern"),
    (r"\bDragon$", "Dragon"), (r"\bCockatrice$", "Cockatrice"), (r"\bGoblin\b", "Goblin"), (r"\bOrc(ish)?\b", "Orc"),
    (r"\bYagudo\b", "Yagudo"), (r"\bQuadav\b", "Quadav"), (r"\bTonberry\b", "Tonberry"), (r"\bSahagin\b", "Sahagin"),
]]


def base_name(label):
    """'Aminon [hard] @ Outer Ra'Kaznar' -> 'Aminon'."""
    return label.split(" @ ")[0].split(" [")[0]


def family_of(label, overrides=None, wiki=None):
    """Set by hand, else the wiki's, else from the name."""
    name = base_name(label)
    if overrides and name in overrides:
        return overrides[name]
    found = ((wiki or {}).get(name) or {}).get("family")
    if found:
        return found
    # No page of its own: a monster named like others that do have one is the same family
    # ("Demisang Monk" has no page, "Demisang Deleterious" is a Fomor).
    first = name.split(" ")[0]
    if " " in name:
        siblings = {entry["family"] for other, entry in (wiki or {}).items()
                    if other != name and other.split(" ")[0] == first and (entry or {}).get("family")}
        if len(siblings) == 1:
            return siblings.pop()
    for pattern, family in RULES:
        if pattern.search(name):
            return family
    return UNSORTED


# ---------------------------------------------------------------- the wiki

WIKI_API = "https://www.bg-wiki.com/api.php"
WIKI_AGENT = "SortieLog bestiary (one lookup per monster)"
RETRY_MISSING = 7 * 86400     # a monster with no page is tried again after this long
PER_PASS = 8                  # lookups per pass, a couple of seconds apart
FIELDS = {"family": "Family", "type": "Type", "group": "Class"}


def parse_wiki(wikitext):
    """Family, type and class from a monster page's description box: '|Family=Bat' and so on."""
    out = {}
    for key, field in FIELDS.items():
        match = re.search(r"^\s*\|\s*%s\s*=([^\n|}]*)" % field, wikitext, re.M | re.I)
        if match:
            value = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", match.group(1)).strip()
            if value:
                out[key] = value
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
    return parse_wiki(data["parse"]["wikitext"]["*"])


def look_up(store, labels, fetch=fetch_wiki, pause=2.0, limit=PER_PASS):
    """Looks up monsters the store has no answer for yet and keeps what comes back. Returns how
    many were asked about. Stops at the first network problem; the next pass picks it up."""
    known = store.saved_all("wiki")
    asked = 0
    for name in sorted({base_name(label) for label in labels}):
        entry = known.get(name)
        if entry and (entry[1] or time.time() - float(entry[0] or 0) < RETRY_MISSING):
            continue
        if asked >= limit:
            break
        if asked:
            time.sleep(pause)
        try:
            found = fetch(name)
        except (urllib.error.URLError, OSError, ValueError, KeyError):
            break
        store.saved_put("wiki", name, str(time.time()), found)
        asked += 1
    return asked
