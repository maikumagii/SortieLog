"""Replays a simulated fight through the real addon and checks that what it uploads decodes to
exactly what it wrote to its own CSV log. The CSV is the old upload format, row for row, so this
is the proof that the compact format changed nothing that gets stored."""

import csv
import glob
import math
import shutil
import subprocess
from pathlib import Path

import pytest

from sortielog.rules import RULES_TEXT, decode
from sortielog.schema import COLUMNS, normalize

ROOT = Path(__file__).resolve().parents[2]
LUA = shutil.which("lua")


@pytest.mark.skipif(LUA is None, reason="needs a lua interpreter to run the addon")
def test_the_addons_uploads_decode_to_the_rows_in_its_own_log(tmp_path):
    out = tmp_path / "addon"
    out.mkdir()
    run = subprocess.run([LUA, str(ROOT / "server/tests/replay/fight.lua"), str(ROOT / "SortieLog.lua"), str(out),
                          str(ROOT / "server/sortielog/rules.txt")], capture_output=True, text=True, timeout=120)
    assert "ALL CHECKS PASSED" in run.stdout, run.stdout[-2000:] + run.stderr[-2000:]

    (log,) = glob.glob(str(out / "data/logs/*.csv"))
    with open(log, newline="", encoding="utf-8") as handle:
        logged = [normalize(row) for row in csv.DictReader(handle)]
    uploaded = []
    for name in sorted(glob.glob(str(out / "post_*.txt"))):
        uploaded += [normalize(row) for row in decode(Path(name).read_bytes().decode("utf-8"))]

    assert len(logged) > 40 and len(uploaded) == len(logged)
    kinds = {row["kind"] for row in logged}
    assert {"melee", "ws", "party_melee", "party_damage", "status_on", "food"} <= kinds
    for wrote, sent in zip(logged, uploaded):
        for column in COLUMNS:
            if column == "t":
                assert math.isclose(wrote["t"], sent["t"], abs_tol=0.0011), (wrote["kind"], wrote["seq"], wrote["t"], sent["t"])
            else:
                assert wrote[column] == sent[column], (wrote["kind"], wrote["seq"], column, wrote[column], sent[column])


def test_the_addon_carries_a_usable_ruleset_no_newer_than_the_servers():
    """The addon's built-in ruleset is its fallback. The server's may move ahead of it (that's the
    point), but never behind, and the built-in one must still be complete enough to upload with."""
    from sortielog.rules import RULES, parse_rules, version_tuple
    lua = (ROOT / "SortieLog.lua").read_text(encoding="utf-8")
    start = lua.index("local DEFAULT_RULES = [==[\n") + len("local DEFAULT_RULES = [==[\n")
    built_in = parse_rules(lua[start:lua.index("]==]", start)])
    assert 1 <= built_in["version"] <= RULES["version"]
    assert built_in["context"] and {"melee", "ws", "party_melee", "party_damage"} <= set(built_in["layouts"])
    assert all(column in COLUMNS for _, columns in built_in["layouts"].values() for column in columns)
    assert all(column in COLUMNS for _, columns in RULES["layouts"].values() for column in columns)
    version = lua.split("_addon.version = '")[1].split("'")[0]
    assert version_tuple(RULES["addon_minimum"]) <= version_tuple(version) <= version_tuple(RULES["addon_latest"])
