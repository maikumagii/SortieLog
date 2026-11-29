"""The ruleset the addon works from, and the compact upload format it describes.

The ruleset (rules.txt, served at /api/rules.txt) is plain data, so the addon can fetch a new
one without being updated itself:

    rules    <version>
    addon    <newest addon version>  <oldest version this server still accepts>
    num      <name>  <number>                  a setting, like the seconds a damage total covers
    set      <name>  <ids>                     game message ids that mean one thing ("damage")
    map      <name>  <key=value;...>           a lookup, like message id -> skillchain name
    names    <name>  <a;b;c>                   a list of names
    context  <columns>                         columns sent only when they change
    record   <code>  <kind>  <columns>         what a row of that kind carries when uploaded

An upload is lines of tab-separated values. It describes itself (the layouts it used are in
it), so the server needs no memory of which ruleset an addon had:

    SLOG2  <schema>  <session>  <base time>
    K      <context columns>
    L      <code>  <kind>  <columns>           a record layout used below
    A      <actor id>  <is me>  <name>         who an actor id is
    T      <target id>  <name>                 what a target id is
    C0 / C1  <values>                          the context from here on, for others' / my rows
    R<code>  <values>                          a row, in its layout's column order
    G      <column=value>...                   a row that fits no layout, every column by name

Times are whole milliseconds after the base time. Decoding gives back exactly the rows the
addon would have sent as CSV, so everything after the intake is unchanged.
"""

from pathlib import Path

from .schema import COLUMNS

RULES_TEXT = (Path(__file__).parent / "rules.txt").read_text(encoding="utf-8")
SPECIAL = ("v", "session", "kind", "actor", "is_me", "target")   # carried by the header, layout or tables


def parse_rules(text):
    """The ruleset as a dict: version, addon versions, nums, sets, maps, names, context, layouts."""
    out = {"version": 0, "addon_latest": None, "addon_minimum": None, "nums": {}, "sets": {}, "maps": {}, "names": {},
           "context": [], "layouts": {}}
    for line in text.splitlines():
        parts = line.split("\t")
        if parts[0] == "rules":
            out["version"] = int(parts[1])
        elif parts[0] == "addon":
            out["addon_latest"], out["addon_minimum"] = parts[1], parts[2]
        elif parts[0] == "num":
            out["nums"][parts[1]] = float(parts[2])
        elif parts[0] == "set":
            out["sets"][parts[1]] = {int(x) for x in parts[2].split(",") if x}
        elif parts[0] == "map":
            out["maps"][parts[1]] = dict(pair.split("=", 1) for pair in parts[2].split(";") if pair)
        elif parts[0] == "names":
            out["names"][parts[1]] = [x for x in parts[2].split(";") if x]
        elif parts[0] == "context":
            out["context"] = parts[1:]
        elif parts[0] == "record":
            out["layouts"][parts[2]] = (parts[1], parts[3:])
    return out


RULES = parse_rules(RULES_TEXT)


def version_tuple(text):
    return tuple(int(part) for part in str(text).split(".") if part.isdigit())


def _escape(value):
    return str(value).replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def _unescape(text):
    if "\\" not in text:
        return text
    out, i = [], 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            out.append({"t": "\t", "n": "\n", "r": "\r"}.get(text[i + 1], text[i + 1]))
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _value(value):
    if value is None:
        return ""
    if isinstance(value, float):
        return "%d" % value if value == int(value) else "%.3f" % value
    return _escape(value)


def encode(rows, rules=RULES):
    """Rows (dicts of COLUMNS) as one upload. The addon has its own copy of this in Lua; this one
    is the reference the tests hold it to."""
    if not rows:
        return ""
    present = lambda row, col: row.get(col) not in (None, "")
    base = int(rows[0].get("t") or 0)
    context, layouts = rules["context"], rules["layouts"]
    out = ["\t".join(["SLOG2", _value(rows[0].get("v")), _value(rows[0].get("session")), str(base)]), "\t".join(["K"] + context)]
    sent_layouts, actors, targets, current = set(), {}, {}, {}
    for row in rows:
        kind = row.get("kind")
        layout = layouts.get(kind)
        fits = bool(layout) and present(row, "actor_id") and (present(row, "target_id") or not present(row, "target")) \
            and all(col in layout[1] or col in context or col in SPECIAL for col in COLUMNS if present(row, col)) \
            and row.get("v") == rows[0].get("v") and row.get("session") == rows[0].get("session")
        if not fits:
            out.append("\t".join(["G"] + [f"{col}={_value(row[col])}" for col in COLUMNS if present(row, col)]))
            continue
        slot = 1 if row.get("is_me") in (1, "1") else 0
        values = "\t".join(_value(row.get(col)) for col in context)
        if current.get(slot) != values:
            current[slot] = values
            out.append(f"C{slot}\t{values}")
        who = f"{slot}\t{_value(row.get('actor'))}"
        if actors.get(row["actor_id"]) != who:
            actors[row["actor_id"]] = who
            out.append(f"A\t{_value(row['actor_id'])}\t{who}")
        if present(row, "target_id") and targets.get(row["target_id"]) != _value(row.get("target")):
            targets[row["target_id"]] = _value(row.get("target"))
            out.append(f"T\t{_value(row['target_id'])}\t{_value(row.get('target'))}")
        code, columns = layout
        if code not in sent_layouts:
            sent_layouts.add(code)
            out.append("\t".join(["L", code, kind] + columns))
        cells = ["" if row.get(col) is None else str(round((row[col] - base) * 1000)) if col == "t" else _value(row.get(col))
                 for col in columns]
        out.append("\t".join([f"R{code}"] + cells))
    return "\n".join(out) + "\n"


def decode(text):
    """An upload back into rows: dicts of column -> text (or a float for t), ready for normalize()."""
    lines = text.split("\n")
    header = lines[0].rstrip("\r").split("\t")
    if header[0] != "SLOG2" or len(header) < 4:
        raise ValueError("not a SLOG2 upload")
    schema, session, base = header[1], _unescape(header[2]), float(header[3] or 0)
    context, layouts, actors, targets, current, rows = [], {}, {}, {}, {0: {}, 1: {}}, []
    for line in lines[1:]:
        line = line.rstrip("\r")
        if not line:
            continue
        parts = line.split("\t")
        tag = parts[0]
        if tag == "K":
            context = parts[1:]
        elif tag == "L":
            layouts[parts[1]] = (parts[2], parts[3:])
        elif tag == "A":
            actors[parts[1]] = (parts[2], _unescape(parts[3]) if len(parts) > 3 else "")
        elif tag == "T":
            targets[parts[1]] = _unescape(parts[2]) if len(parts) > 2 else ""
        elif tag in ("C0", "C1"):
            current[int(tag[1])] = {col: _unescape(val) for col, val in zip(context, parts[1:]) if val != ""}
        elif tag == "G":
            rows.append({key: _unescape(val) for key, _, val in (part.partition("=") for part in parts[1:])})
        elif tag.startswith("R") and tag[1:] in layouts:
            kind, columns = layouts[tag[1:]]
            row = {"v": schema, "session": session, "kind": kind}
            for col, val in zip(columns, parts[1:]):
                if val != "":
                    row[col] = base + int(val) / 1000 if col == "t" else _unescape(val)
            is_me, name = actors.get(row.get("actor_id"), ("0", ""))
            row["is_me"], row["actor"] = is_me, name
            if row.get("target_id") is not None:
                row["target"] = targets.get(row["target_id"], "")
            row.update(current[1 if is_me == "1" else 0])
            rows.append(row)
        else:
            raise ValueError(f"unknown line in upload: {tag}")
    return rows
