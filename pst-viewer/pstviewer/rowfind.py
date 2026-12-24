"""The spreadsheet rows that hold what a search asks for, shown beside the emails it finds.

What a mailbox knows of a person, an order or an invoice is often one row of a sheet that is sent again every month. A
search of emails names the email the file came in, and the AI had to guess which of forty files to open: it answered
from the one email that wrote the name instead. Here the rows themselves are found, with
their columns' names: of each kind of table the newest file's row, however often the file was sent."""
from __future__ import annotations

import difflib
import json
import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from .collect import shown_columns
from .mask import column_token, mask_value

MAX_KINDS = 7           # kinds of table shown, one row of each
MAX_WORDS = 8
MAX_CELL = 90
MAX_ROW = 520
SCAN_ROWS = 60_000      # a mailbox with no more rows is read whole; a larger one by the files its text index names
MAX_HELD = 120          # different rows a search may hold before they are too many to show a few of
NAME_ROWS = 40          # a word that names a record stands in no more different cells
HELD = 0.6              # the least share of the query's weight a row (with its columns' names) holds


NAME_FILES = 200        # in a large mailbox a word is judged by this many of the spreadsheets that hold it
_FILES = ("SELECT t.blob FROM ix.att_text t WHERE t.rowid IN (SELECT rowid FROM ix.fts_att WHERE fts_att MATCH ?) "
          "AND t.blob IN (SELECT blob FROM ix.sheet_tables)")


@dataclass
class Row:
    score: float
    date: str
    att: int
    item: int
    file: str
    tab: str
    row_no: int
    header: list[str]
    cells: list[str]
    older: int = 0          # rows of the same kind of table, in other files or sheets, that hold it as well
    beside: int = 0         # other rows of the same table that hold it as well: a company's people, not one record
    kind: tuple = field(default_factory=tuple)


def _like(word: str) -> str:
    return "%" + re.sub(r"([%_\\])", r"\\\1", word) + "%"


def _held(word: str, text: str) -> bool:
    """A word at the start of one of the text's words; a long one inside one too (a name typed without its space)."""
    return re.search(r"(?<![^\W_])" + re.escape(word), text) is not None or (len(word) >= 6 and word in text)


def find(conn: sqlite3.Connection, words: list[str], limit: int = MAX_KINDS, asked: list[str] = ()) -> list[Row]:
    """The rows that hold these words, one of each kind of table. asked: the question's own words: of rows that hold the words
    alike, the one with the most of the asked columns filled comes first ("vendor, rate and start date")."""
    words = [w for w in dict.fromkeys(w.casefold() for w in words) if len(w) > 1][:MAX_WORDS]
    if not words:
        return []
    total = conn.execute("SELECT COUNT(*) FROM ix.sheet_rows").fetchone()[0]
    if not total:
        return []
    within, args = "", []
    if total > SCAN_ROWS:
        found = {w: [r[0] for r in conn.execute(_FILES, (f'"{w}"*',))] for w in words if '"' not in w}
        near = sorted((b for b in found.values() if b), key=len)[:2]
        blobs = list(dict.fromkeys(b for bs in near for b in bs))[:400]
        if not blobs:
            return []
        within, args = " AND r.blob IN (SELECT value FROM json_each(?))", [json.dumps(blobs)]
    count = {w: conn.execute("SELECT COUNT(*) FROM ix.sheet_rows r WHERE r.role = 'data' AND r.cells LIKE ? ESCAPE "
                             f"'\\'{within}", (_like(w), *args)).fetchone()[0] for w in words}
    known = [w for w in words if count[w]]
    if not known:
        return []
    weight = {w: math.log(1 + total / (count[w] + 0.5)) for w in known}
    rare = sorted(known, key=lambda w: count[w])[:2]
    rows = conn.execute(
        "SELECT r.blob, r.tab, r.seg, r.row_no, r.cells, t.header, b.name AS tab_name FROM ix.sheet_rows r "
        "JOIN ix.sheet_tables t ON t.blob = r.blob AND t.tab = r.tab AND t.seg = r.seg "
        "LEFT JOIN ix.sheet_tabs b ON b.blob = r.blob AND b.tab = r.tab WHERE r.role = 'data' AND ("
        + " OR ".join(["r.cells LIKE ? ESCAPE '\\'"] * len(rare)) + f"){within} LIMIT 20000",
        [*map(_like, rare), *args]).fetchall()
    whole = sum(weight.values())
    kept = []
    for r in rows:
        try:
            header, cells = json.loads(r["header"] or "[]"), [str(c or "") for c in json.loads(r["cells"] or "[]")]
        except ValueError:
            continue
        said, names = " ".join(cells).casefold(), " ".join(str(h or "") for h in header).casefold()
        own = [w for w in known if _held(w, said)]
        score = sum(weight[w] for w in known if w in own or _held(w, names)) / whole
        if score >= HELD and any(w in own for w in rare):
            kept.append((score, r, header, cells))
    if not kept or len({r["cells"] for _s, r, _h, _c in kept}) > MAX_HELD:
        return []                       # words that hundreds of rows hold name no record ("outstanding payments")
    sent = {}
    for a in conn.execute(
            "SELECT a.blob, a.id, a.item_id, a.filename, i.date FROM attachments a JOIN items i ON i.id = a.item_id "
            "WHERE a.inline = 0 AND a.blob IN (SELECT value FROM json_each(?)) ORDER BY i.date, a.id",
            (json.dumps(list({r["blob"] for _s, r, _h, _c in kept})),)):
        sent[a["blob"]] = a             # the newest email that brought the file
    kinds: dict[tuple, Row] = {}
    table = Counter((r["blob"], r["tab"], r["seg"]) for r in {(r["blob"], r["tab"], r["seg"], r["row_no"]): r
                                                               for _s, r, _h, _c in kept}.values())
    seen: dict[tuple, int] = Counter()
    for score, r, header, cells in kept:
        a = sent.get(r["blob"])
        if a is None:
            continue
        kind = tuple(re.sub(r"[\W_]+", "", str(h or "").casefold()) for h in header if h)
        row = Row(round(score, 2), str(a["date"] or ""), a["id"], a["item_id"], str(a["filename"] or ""),
                  str(r["tab_name"] or ""), int(r["row_no"]), header, cells, kind=kind,
                  beside=table[(r["blob"], r["tab"], r["seg"])] - 1)
        seen[kind] += 1
        old = kinds.get(kind)
        if old is None:
            kinds[kind] = row
        else:
            kinds[kind] = max(old, row, key=lambda x: (x.score, x.date, x.row_no))
    for kind, row in kinds.items():
        row.older = seen[kind] - 1 - row.beside
    ends = {w.casefold()[:4] for w in asked if len(w) >= 3} - {w[:4] for w in words}

    def fits(x: Row) -> int:
        names = " ".join(str(h or "") for h, v in zip(x.header, x.cells) if v.strip()).casefold()
        return sum(re.search(r"(?<![^\W_])" + re.escape(w), names) is not None for w in ends)
    return sorted(kinds.values(), key=lambda x: (-x.score, -fits(x), [-ord(c) for c in x.date[:10]]))[:limit]


def lines(found: list[Row], mask: Callable[[str], str], day: Callable[[str], str]) -> list[str]:
    out = []
    for r in found:
        said = []
        for k, (name, v) in enumerate(zip(shown_columns([str(h or "") for h in r.header]) + [""] * len(r.cells), r.cells)):
            v = " ".join(v.split())
            if v:
                v = str(mask_value(column_token(name), v))
                said.append(f"{name or f'Column {k + 1}'}: {v[:MAX_CELL]}")
        more = f" ({r.beside} more row{'s' if r.beside > 1 else ''} of this table hold it too: sql over sheet_records " \
               "lists them all)" if r.beside else ""
        more += f" ({r.older} more in other sheets or files of this kind)" if r.older > 0 else ""
        out.append(f"@{r.att} {mask(r.file)[:80]} | in #{r.item} ({day(r.date)[:10]}) | sheet {mask(r.tab)[:40]}, row "
                   f"{r.row_no} | {mask('; '.join(said))[:MAX_ROW]}{more}")
    return out


def names(conn: sqlite3.Connection, words: list[str]) -> list[str]:
    """Of a question's words, those that name a record: they stand in a few rows, in cells of their own, in no column's name and in
    few emails ("Haddad", an invoice's number), unlike the words a list is asked for with ("vendor", "need", "everyone")."""
    words = [w for w in dict.fromkeys(w.casefold() for w in words) if len(w) >= 4][:16]
    if not words:
        return []
    # the columns' names; "Worker: Ravi Kumar" in the heading row of a form is no column's name but its first line
    heads = _headings(conn)
    forms = [h for h in heads if ":" in h]
    heads = " ".join(h for h in heads if ":" not in h)
    large = conn.execute("SELECT COUNT(*) FROM ix.sheet_rows").fetchone()[0] > SCAN_ROWS
    many = max(20, conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] // 20)
    out = []
    for w in words:
        if _held(w, heads):
            continue
        within, args = "", []
        if large:                           # only files whose text holds the word, and of very many only some
            if '"' in w:
                continue
            blobs = [r[0] for r in conn.execute(_FILES + " LIMIT ?", (f'"{w}"*', NAME_FILES))]
            if not blobs:
                continue
            within, args = " AND blob IN (SELECT value FROM json_each(?))", [json.dumps(blobs)]
        cells = {c for r in conn.execute("SELECT cells FROM ix.sheet_rows WHERE role = 'data' AND cells LIKE ? ESCAPE '\\'"
                                         f"{within} GROUP BY row_hash LIMIT ?", (_like(w), *args, NAME_ROWS + 1))
                 for c in map(str, json.loads(r[0] or "[]")) if _held(w, c.casefold())}
        # a name fills a cell of its own; "started" stands in a remark
        short = sum(len(c.split()) <= 4 for c in cells)
        if not cells and not any(_held(w, h) for h in forms) or len(cells) > NAME_ROWS or short * 2 < len(cells):
            continue
        # and few emails say it: "need" stands in every third
        if '"' not in w and conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM fts WHERE fts MATCH ? LIMIT ?)",
                                         (f'"{w}"', many + 1)).fetchone()[0] <= many:
            if not ordinary(conn, w):
                out.append(w)
    return out


def _headings(conn: sqlite3.Connection) -> set[str]:
    return {str(h).casefold() for r in conn.execute("SELECT DISTINCT header FROM ix.sheet_tables")
            for h in json.loads(r[0] or "[]")}


def column_word(conn: sqlite3.Connection, w: str) -> bool:
    """A word of the sheets' column names ("vendor")."""
    try:
        return any(_held(w, h) for h in _headings(conn) if ":" not in h)
    except (sqlite3.Error, ValueError):
        return False


def ordinary(conn: sqlite3.Connection, w: str) -> bool:
    """A word the emails write in small letters more often than not ("people", "recent"); a name has its capital."""
    small = big = 0
    for r in conn.execute("SELECT substr(i.body_text, 1, 20000) FROM items i WHERE i.id IN (SELECT rowid FROM fts WHERE fts "
                          "MATCH ? ORDER BY rowid DESC LIMIT 25)", (f'"{w}"',)):
        for m in re.finditer(r"(?<![\w@./\-])" + re.escape(w) + r"(?![\w@/\-]|\.\w)", r[0] or "", re.I):
            if m.group(0).islower():
                small += 1
            else:
                big += 1
    return small > big and any(c.isalpha() for c in w)


def differences(found: list[Row], mask: Callable[[str], str]) -> list[str]:
    """What the rows of one record do not agree on: each column name that several of them have with different values, and
    where each value stands. The newest sheet's "rate" was somebody's share of it; the rate itself stood in four others."""
    got: dict[str, dict[str, list]] = {}
    names: dict[str, str] = {}
    for r in found:
        twice = Counter(re.sub(r"[\W_]+", "", str(h).casefold()) for h in r.header)
        for name, v in zip(map(str, r.header), r.cells):
            key, v = re.sub(r"[\W_]+", "", name.casefold()), " ".join(v.split())
            if len(key) < 3 or not v or key in _COUNTER or twice[key] > 1 or mask_value(column_token(name), v) != v:
                continue
            names.setdefault(key, " ".join(name.split())[:40])
            same = next((k for k in got.setdefault(key, {}) if _same(k, v)), v)
            got[key].setdefault(same, []).append(r)
    out = []
    for key, by in got.items():
        if len(by) > 1:
            out.append(f"- {mask(names[key])}: " + "; ".join(
                f"{mask(v)[:60]} (" + ", ".join(dict.fromkeys(f"@{r.att} sheet {mask(r.tab)[:30]}" for r in rs[:3])) + ")"
                for v, rs in sorted(by.items(), key=lambda x: -len(x[1]))[:4]))
    return ["What is not the same in every row:", *out[:8]] if out else []


_COUNTER = {"sno", "slno", "srno", "serialno", "serialnumber", "row", "rowno"}      # a row's own number in its list


def _same(a: str, b: str) -> bool:
    """One value written two ways: "61.5" and "$61.50/hr", "Ravi Kumar" and "Kumar, Ravi", "Java" and "Java Developer"."""
    x, y = (re.findall(r"\d+(?:\.\d+)?", t.replace(",", "")) for t in (a, b))
    if x and y and len(x) == len(y) and not re.search(r"[^\W\d_]{4}", a + b):
        return [float(n) for n in x] == [float(n) for n in y]
    p, q = (set(re.findall(r"[^\W_]+", t.casefold())) for t in (a, b))
    if len(a) > 4 and difflib.SequenceMatcher(None, a.casefold(), b.casefold()).ratio() > 0.85 and not (x or y):
        return True                         # "Acive", "Active"
    return p <= q or q <= p or "".join(sorted(p)) == "".join(sorted(q))
