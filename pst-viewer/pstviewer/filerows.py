"""SQL that names spreadsheet files reads those files, whole.

sheet_records holds each row once over the whole mailbox, under the newest file that has it: right for "how many
records are there", wrong for one file. A roster sent every month repeats most of its rows, so March's file showed
only the people who had left, and everyone in April's looked new (on one real mailbox 80 of 152 spreadsheets lost rows
this way, 57 of them more than half). So a SELECT over sheet_records that names its files is run over file_records
(the same columns, every row of each file): as they are when it keeps the files apart, else each row once among the
files it names."""
from __future__ import annotations

import re
import sqlite3

NOTE = ("The files the query names were read whole, also the rows a newer file repeats (sheet_records alone keeps such a row "
        "under the newest file only).")
MOST_FILES = 200        # named by one pattern: more than that is the whole mailbox

_NOT_ALIAS = ("where|join|left|right|inner|cross|full|natural|on|using|group|order|limit|having|window|union|except|"
              "intersect|as|indexed|not")
_REF, _ROWS = (re.compile(rf"(?:\bfrom|\bjoin|,)\s+({view})\b(\s+(?:as\s+)?(?!(?:{_NOT_ALIAS})\b)([a-z_]\w*))?", re.I)
               for view in ("sheet_records", "sheet_rows"))
_SET = re.compile(r"\b(?:union(?:\s+all)?|except|intersect)\b", re.I)
_FILTER = re.compile(r"(\bnot\s*\(?\s*)?(?:\blower\s*\(\s*)?(?:\b([a-z_]\w*)\s*\.\s*)?\b(file_id|file_name|name)\b\s*\)?\s*"
                     r"(==?|like\b|in\b|glob\b)\s*", re.I)
# another table of files joined by file_id, whose name picks them: FROM sheet_records s JOIN files f ON … WHERE f.name LIKE …
_FILES = re.compile(rf"(?:\bfrom|\bjoin|,)\s+(?:files|attachments|sheets|sheet_tables)\b(?:\s+(?:as\s+)?(?!(?:{_NOT_ALIAS})\b)([a-z_]\w*))?",
                    re.I)
_WORD = re.compile(r"'((?:[^']|'')*)'")
_FILE_COLUMN = re.compile(r"\bfile_(?:id|name|date)\b", re.I)


def read_whole(conn: sqlite3.Connection, query: str, each_period: bool = False) -> tuple[str, str]:
    """The query with each sheet_records that stands for named files read from those files, and what to tell the AI of it
    ("" when nothing was changed). What cannot be made out is left as it is written. each_period: a row that stands in
    files or sheets named for different periods (April's payroll and May's) is there once for each."""
    if not re.search(r"\bsheet_records\b", query, re.I):
        return query, ""
    bare = _bare(query)
    puts = []
    for m in _REF.finditer(bare):
        lo, hi = _select(bare, m.start(1))
        flat = _flat(bare, lo, hi)
        alone = len(_REF.findall(flat)) == 1
        alias = (m.group(3) or "sheet_records").lower()
        files, each = _named(conn, query, flat, lo, alias, alone)
        grouped = re.search(r"\bgroup\s+by\b(.*)", flat, re.I | re.S)
        if grouped and _FILE_COLUMN.search(grouped.group(1)) or files is ANY_ONE:
            new = "file_records"
        elif not files:
            if not each_period:
                continue
            new = _once_among(files, True)
        elif len(files) == 1 or (each and _FILE_COLUMN.search(re.split(r"(?i)\bfrom\b", flat, maxsplit=1)[0])):
            new = "file_records"
        else:
            new = _once_among(files, each_period)
        if not m.group(3):
            new += " AS sheet_records"      # its columns may be written sheet_records.cells
        puts.append((m.start(1), new))
    for at, new in reversed(puts):
        query = query[:at] + new + query[at + len("sheet_records"):]
    return query, NOTE if puts else ""


def rows_of_one_file(conn: sqlite3.Connection, query: str) -> bool:
    """Every sheet_rows of the query is kept to one file: no row of it can be a copy from another file."""
    bare = _bare(query)
    refs = [(m, *_select(bare, m.start(1))) for m in _ROWS.finditer(bare)]
    kept = [_named(conn, query, _flat(bare, lo, hi), lo, (m.group(3) or "sheet_rows").lower(),
                   len(_ROWS.findall(_flat(bare, lo, hi))) == 1)[0] for m, lo, hi in refs]
    return bool(kept) and all(len(files) == 1 for files in kept)


ANY_ONE = frozenset({"?"})          # file_id = (SELECT …): one file, whichever it is


def _once_among(files: frozenset[str], each_period: bool = False) -> str:
    ids = ", ".join("'" + f.replace("'", "''") + "'" for f in sorted(files))
    return (f"(SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY header, row_hash, nth{', ws_period(file_name, sheet, title)' if each_period else ''} "
            f"ORDER BY file_date DESC, file_id, tab, table_id) AS pick FROM file_records{f' WHERE file_id IN ({ids})' if files else ''}) WHERE pick = 1)")


def _bare(query: str) -> str:
    """The query, the same length, its quoted text and comments blanked: only its own words and brackets are left."""
    def blank(m: re.Match) -> str:
        t = m.group(0)
        return t[0] + "\x01" * (len(t) - 2) + t[-1] if t[0] in "'\"" else " " * len(t)
    return re.sub(r"'(?:[^']|'')*'|\"[^\"]*\"|--[^\n]*|/\*.*?\*/", blank, query, flags=re.S)


def _select(bare: str, at: int) -> tuple[int, int]:
    """Where the SELECT that holds this place begins and ends: inside its brackets, between UNION, EXCEPT, INTERSECT."""
    lo, depth = at, 0
    while lo > 0 and not (bare[lo - 1] == "(" and depth == 0):
        depth += {")": 1, "(": -1}.get(bare[lo - 1], 0)
        lo -= 1
    hi, depth = at, 0
    while hi < len(bare) and not (bare[hi] == ")" and depth == 0):
        depth += {"(": 1, ")": -1}.get(bare[hi], 0)
        hi += 1
    first = lo
    for m in _SET.finditer(_flat(bare, lo, hi)):
        if first + m.end() > at:
            return lo, first + m.start()
        lo = first + m.end()
    return lo, hi


def _flat(bare: str, lo: int, hi: int) -> str:
    """One SELECT, the same length, without the SELECTs inside its brackets (its conditions' own brackets stay)."""
    out, open_ = list(bare[lo:hi]), []
    for i, c in enumerate(bare[lo:hi]):
        if c == "(":
            open_.append(i)
        elif c == ")" and open_:
            start = open_.pop()
            if re.match(r"\(\s*(?:select|with)\b", bare[lo + start:lo + start + 200], re.I):
                out[start + 1:i] = "\x02" * (i - start - 1)
    return "".join(out)


def top_level(query: str) -> str:
    """A query, the same length, without its words in quotes, its comments and the SELECTs inside its brackets."""
    bare = _bare(query)
    return _flat(bare, 0, len(bare))


def _named(conn: sqlite3.Connection, query: str, flat: str, lo: int, alias: str, alone: bool) -> tuple[frozenset, bool]:
    """The files this SELECT keeps the table to (none when it names none, or in a way that cannot be told), and whether
    each was named by itself, never several by one pattern."""
    got: frozenset | None = None
    each, end = True, 0
    joined = {(m.group(1) or re.split(r"\s+", m.group(0).strip())[-1]).lower() for m in _FILES.finditer(flat)}
    if not (alone and re.search(r"\bfile_id\s*=\s*(?:[a-z_]\w*\s*\.\s*)?file_id\b|\busing\s*\(\s*file_id\s*\)", flat, re.I)):
        joined = set()
    for m in _FILTER.finditer(flat):
        of, column = (m.group(2) or "").lower(), m.group(3).lower()
        if of not in joined and (column == "name" or (of != alias and not (alone and not of))):
            continue
        if m.group(1) or re.search(r"\bnot\s*\(?\s*$", flat[:m.start()], re.I):
            continue
        how, rest = m.group(4).lower(), flat[m.end():]
        if rest.startswith("("):
            inside = rest[1:rest.find(")")] if ")" in rest else ""
            if "\x02" in inside:
                picked = _picked(conn, query[lo + m.end() + 1:lo + m.end() + 1 + len(inside)]) if column == "file_id" else None
                if picked:
                    got = picked if got in (None, ANY_ONE) else got & picked
                    each &= len(picked) == 1
                elif how.startswith("=") and got is None:
                    got = ANY_ONE
                end = m.end()
                continue
            words = _WORD.findall(query[lo + m.end():lo + m.end() + len(inside) + 1])
        elif rest.startswith("'"):
            w = _WORD.match(query, lo + m.end())
            words = [w.group(1)] if w else []
        else:
            continue                        # = another table's file_id
        found = frozenset()
        for word in words:
            word = word.replace("''", "'")
            files = frozenset([word]) if column == "file_id" else _by_name(conn, how, word)
            each &= len(files) <= 1
            found |= files
        between = flat[end:m.start()]
        end = m.end()
        if got is None or got is ANY_ONE:
            got = found
        else:
            got = got | found if re.search(r"\bor\b", between, re.I) else got & found
    return got or frozenset(), each


def _picked(conn: sqlite3.Connection, select: str) -> frozenset | None:
    """The files another SELECT picks (file_id IN (SELECT file_id FROM files WHERE …)): asked of the same data, as the query
    itself will. None when it cannot be asked alone (it reads the query's own tables), or picks no file, or very many."""
    try:
        rows = conn.execute(select).fetchmany(MOST_FILES + 1)
    except (sqlite3.Error, sqlite3.Warning):
        return None
    files = frozenset(str(r[0]) for r in rows if len(r) == 1 and re.fullmatch(r"[0-9a-f]{40,64}", str(r[0] or "")))
    return files if files and len(rows) <= MOST_FILES else None


def _by_name(conn: sqlite3.Connection, how: str, name: str) -> frozenset:
    """The spreadsheets a name or pattern means, letter case aside (lower(file_name) = '…' is the same)."""
    if how in ("like", "glob"):
        cond, arg = f"x.filename {how.upper()} ?", name
    else:
        cond, arg = "lower(x.filename) = lower(?)", name
    rows = conn.execute(f"SELECT DISTINCT t.blob FROM ix.sheet_tabs t JOIN ix.att_text x ON x.blob = t.blob WHERE {cond} "
                        "LIMIT ?", (arg, MOST_FILES + 1)).fetchall()
    return frozenset() if len(rows) > MOST_FILES else frozenset(b for (b,) in rows)
