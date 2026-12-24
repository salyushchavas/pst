"""The spreadsheet rows that hold what a search asks for, shown beside the emails it finds.

What a mailbox knows of a person, an order or an invoice is often one row of a sheet that is sent again every month. A
search of emails names the email the file came in, and the AI had to guess which of forty files to open: it answered
from the one email that wrote the name instead. Here the rows themselves are found, with
their columns' names: of each kind of table the newest file's row, however often the file was sent."""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from .collect import shown_columns
from .mask import column_token, mask_value
from .values import compare, to_date

MAX_KINDS = 7           # kinds of table shown, one row of each
MAX_WORDS = 8
MAX_CELL = 90
MAX_ROW = 520
SCAN_ROWS = 60_000      # a mailbox with no more rows is read whole; a larger one by the files its text index names
MAX_HELD = 120          # different rows a search may hold before they are too many to show a few of
NAME_ROWS = 40          # a word that names a record stands in no more different cells
MAX_STATES = 4          # other states of one record told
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
    # the same record in other files or sheets of this kind where they say something else, the newest first: (row, its "version" (an
    # older state of the list) or "entry" (a date of its own differs: another month, another order))
    before: list[tuple["Row", str]] = field(default_factory=list)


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
    each: dict[tuple, list[tuple[tuple, Row]]] = {}
    for score, r, header, cells in kept:
        a = sent.get(r["blob"])
        if a is None:
            continue
        kind = tuple(re.sub(r"[\W_]+", "", str(h or "").casefold()) for h in header if h)
        row = Row(round(score, 2), str(a["date"] or ""), a["id"], a["item_id"], str(a["filename"] or ""),
                  str(r["tab_name"] or ""), int(r["row_no"]), header, cells, kind=kind,
                  beside=table[(r["blob"], r["tab"], r["seg"])] - 1)
        seen[kind] += 1
        each.setdefault(kind, []).append(((r["blob"], r["tab"], r["seg"]), row))
        old = kinds.get(kind)
        if old is None:
            kinds[kind] = row
        else:
            kinds[kind] = max(old, row, key=lambda x: (x.score, x.date, x.row_no))
    for kind, row in kinds.items():
        row.older = seen[kind] - 1 - row.beside
        row.before = _other_states(row, each[kind], table)
    ends = {w for w in map(str.casefold, asked) if len(w) >= 3} - set(known)

    def fits(x: Row) -> int:
        return len(set().union(*(words for _n, _v, words in _asked_columns(x, ends))))
    return sorted(kinds.values(), key=lambda x: (-x.score, -fits(x), [-ord(c) for c in x.date[:10]]))[:limit]


def _other_states(row: Row, each: list[tuple[tuple, Row]], table: Counter) -> list[tuple[Row, str]]:
    """What other files and sheets with the same headings say of this record, where it is something else: one of each, the newest first.
    Two lists with the same headings were taken for one list sent again, and an older rate, a corrected date or another month's hours
    went with it unsaid. Only where each of them holds one row for these words: more rows are other records."""
    if row.beside:
        return []
    out: list[tuple[Row, str]] = []
    said = [row]
    for at, r in sorted(each, key=lambda x: (x[1].date, x[1].att, x[1].tab), reverse=True):
        if r is row or r.score < row.score or table[at] > 1:
            continue
        if any(all(_same(a, b) for _h, a, b in _pairs(r, s)) for s in said):
            continue
        said.append(r)
        own = any(a and b and (d := to_date(a)) and (e := to_date(b)) and d != e for _h, a, b in _pairs(row, r))
        out.append((r, "entry" if own else "version"))
    return out[:MAX_STATES]


def _pairs(a: Row, b: Row) -> list[tuple[str, str, str]]:
    """The cells of two rows with the same headings side by side, without a row's own number in its list."""
    names = [str(h or "") for h in a.header]
    n = len(names)
    x, y = ([" ".join(v.split()) for v in [*r.cells, *[""] * n][:n]] for r in (a, b))
    return [(h, v, w) for h, v, w in zip(names, x, y) if _column(h) not in _COUNTER]


def _asked_columns(x: Row, ends: set[str]) -> list[tuple[str, str, frozenset]]:
    """The filled columns of a row that these words of a question name: (the column, its value, the words)."""
    out = []
    for h, v in zip(x.header, x.cells):
        names = re.findall(r"[^\W_]+", str(h or "").casefold())
        said = frozenset(w for w in ends if any(n.startswith(w[:4]) or typed_for(w, n) for n in names)) if v.strip() else None
        if said:
            out.append((" ".join(str(h).split()), " ".join(v.split()), said))
    return out


@dataclass
class ReadOut:
    """What was asked, read off the rows by code. taken: the first row's columns (name, value); others: a column's other values in
    the other rows [(name, value, row)]; settled: one value each can be given, since the first row holds more of what was asked
    than any row that says otherwise. Asked for a rate alone, a sheet of shares and one of rates hold it alike: not settled.
    lacking: asked columns the first row has not, as the other rows give them, the row that holds most of what was asked first."""
    row: Row
    taken: list[tuple[str, str]]
    others: list[tuple[str, str, Row]]
    settled: bool
    lacking: list[tuple[str, str, Row]] = field(default_factory=list)
    older: list[tuple[str, str, Row]] = field(default_factory=list)     # a column's value in an older version of the same list


def read_out(found: list[Row], words: list[str], asked: list[str]) -> ReadOut | None:
    """The asked columns of the first row, and what other rows of the same record say in them; None when the question names no
    column of it, or the rows are many records. None too when it asks for a part of what a row totals (its December, two of its
    months) or mostly for something no column names: a row's "Total Hours" is no answer to those."""
    asks = {w.casefold() for w in asked} - {w.casefold() for w in words}
    ends = {w for w in asks if len(w) >= 3}
    if not found or found[0].beside:
        return None
    row = " ".join(found[0].cells).casefold()
    if any((re.search(r"\d", w) or _PERIOD.fullmatch(w)) and w not in row for w in asks):
        return None
    got = _asked_columns(found[0], ends)
    # "start date": the column that holds both words, not also "Till Date"
    got = [g for g in got if not any(g[2] < o[2] for o in got) and mask_value(column_token(g[0]), g[1]) == g[1]]
    if not got or len(got) > 6:
        return None
    n = len(set().union(*(g[2] for g in got)))
    if len(got) < 2 and 2 * n <= len(ends) and len(ends) > 1:
        return None
    others, settled, older = [], True, []
    for name, value, _said in got:
        key = _column(name)
        for r, how in found[0].before:
            for h, _now, v in _pairs(found[0], r):
                if v and _column(h) == key and not _same(value, v) and not any(o[0] == name and _same(o[1], v) for o in [*others, *older]):
                    (older if how == "version" else others).append((name, v, r))
                    settled = settled and how == "version"
        for r in found[1:]:
            for h, v in zip(r.header, r.cells):
                v = " ".join(v.split())
                if v and _column(h) == key and not _same(value, v) and not any(
                        o[0] == name and _same(o[1], v) for o in others):
                    others.append((name, v, r))
                    if len(set().union(*(g[2] for g in _asked_columns(r, ends)))) >= n and not longer(value, v):
                        settled = False
    held, lacking = set().union(*(g[2] for g in got)), []
    for r in sorted(found[1:], key=lambda r: -len(set().union(*(g[2] for g in _asked_columns(r, ends))))):
        for name, v, said in _asked_columns(r, ends):
            if said - held and mask_value(column_token(name), v) == v and not any(
                    _column(o[0]) == _column(name) and _same(o[1], v) for o in lacking):
                lacking.append((name, v, r))
    return ReadOut(found[0], [(a, b) for a, b, _ in got], others, settled, lacking, older)


_PERIOD = re.compile(r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
                     r"nov(?:ember)?|dec(?:ember)?|(?:to|yester)day|days?|weeks?|months?|quarters?|years?)(?:ly)?")


def _column(name) -> str:
    return re.sub(r"[\W_]+", "", str(name or "").casefold())


def typed_for(a: str, b: str) -> bool:
    """One word written short for the other, letters left out between its first and last ("rte": rate, "strt": start,
    "amt": amount, a column "St Dt": start date)."""
    a, b = sorted((a, b), key=len)
    if len(a) < 2 or len(b) < 4 or len(a) == len(b) or a[0] != b[0] or a[-1] not in (b[-1], b.rstrip("aeiou")[-1:]):
        return False
    left = iter(b)
    return all(c in left for c in a)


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
    """What the rows of one record do not agree on: each column name that several of them have with different values, and where and of
    when each value stands. The newest sheet's "rate" was somebody's share of it; the rate itself stood in four others."""
    got: dict[str, dict[str, list]] = {}
    names: dict[str, str] = {}
    # another month's row differs in everything: said once below, not column by column (read_out tells what the question names)
    for r, how in [(r, "") for r in found] + [x for r in found for x in r.before if x[1] == "version"]:
        twice = Counter(_column(h) for h in r.header)
        for name, v in zip(map(str, r.header), r.cells):
            key, v = _column(name), " ".join(v.split())
            if len(key) < 3 or not v or key in _COUNTER or twice[key] > 1 or mask_value(column_token(name), v) != v:
                continue
            names.setdefault(key, " ".join(name.split())[:40])
            same = next((k for k in got.setdefault(key, {}) if _same(k, v)), v)
            got[key].setdefault(same, []).append((r, how))
    where = {"": "", "version": ", an older version of that list"}
    out = []
    for key, by in got.items():
        if len(by) > 1:
            out.append(f"- {mask(names[key])}: " + "; ".join(
                f"{mask(v)[:60]} (" + ", ".join(dict.fromkeys(f"@{r.att} sheet {mask(r.tab)[:30]}, {r.date[:10]}{where[how]}" for r, how in rs[:3])) + ")"
                for v, rs in sorted(by.items(), key=lambda x: (min(h != "" for _r, h in x[1]), -len(x[1])))[:4]) + (
                    f"; … {len(by) - 4} more values" if len(by) > 4 else ""))
    return ["What is not the same in every row:", *out[:8], *([f"- and {len(out) - 8} more columns"] if len(out) > 8 else [])] if out else []


_COUNTER = {"sno", "slno", "srno", "serialno", "serialnumber", "row", "rowno"}      # a row's own number in its list


def _same(a: str, b: str) -> bool:
    """One value written two ways: "61.5" and "61.50", "Ravi Kumar" and "Kumar, Ravi", "Contoso" and "Contoso Inc." (values.compare),
    or a word with a letter left out inside it ("Acive", "Active"). Never two values that only look alike: Active and Inactive, Paid
    and Not Paid, $75/hr and $75/yr were once taken for one, and what the rows do not agree on went unsaid."""
    if not a or not b:
        return a == b
    if compare(a, b) != "other":
        return True
    s, l = sorted((a.casefold(), b.casefold()), key=len)
    return len(s) >= 5 and len(l) == len(s) + 1 and l.isalpha() and s.isalpha() and s[0] == l[0] and s[-1] == l[-1] and \
        any(l[:i] + l[i + 1:] == s for i in range(1, len(l) - 1))


def longer(a: str, b: str) -> bool:
    """One is the other with more words after it ("ICS", "ICS Global Soft"): told, but no other value to choose between."""
    p, q = sorted((re.findall(r"[^\W_]+", t.casefold()) for t in (a, b)), key=len)
    return bool(p) and q[:len(p)] == p and not re.search(r"\d", a + b)
