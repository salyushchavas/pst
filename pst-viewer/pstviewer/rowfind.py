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
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable

from . import closest
from .collect import shown_columns
from .mask import column_token, mask_value
from .textutil import emails_in, fold, phones_in, unaccented
from .values import compare, phone_key, to_date

MAX_KINDS = 7           # kinds of table shown, one row of each
MAX_WORDS = 8
MAX_CELL = 90
MAX_ROW = 520
SCAN_ROWS = 300_000     # a mailbox with no more rows is read whole (a tenth of a second); a larger one by the files its text index
                        # names, and those that hold rows no text of theirs does
MAX_HELD = 120          # different rows a search may hold before they are too many to show a few of
NAME_ROWS = 40          # a word that names a record stands in no more different cells
MAX_STATES = 4          # other states of one record told
LIST_ROWS = 3_000       # rows of a list compared with another list's, to tell whether they are one list at two times
ABOVE_ROWS = 300        # rows above a row looked at for a line of its own ("Terminated")
HELD = 0.6              # the least share of the query's weight a row (with its columns' names) holds


NAME_FILES = 200        # in a large mailbox a word is judged by this many of the spreadsheets that hold it
_FILES = ("SELECT t.blob FROM ix.att_text t WHERE t.rowid IN (SELECT rowid FROM ix.fts_att WHERE fts_att MATCH ?) "
          "AND t.blob IN (SELECT blob FROM ix.sheet_tables)")
# files with rows that are not in their text: a hidden sheet, or a sheet longer than the text
_PARTLY = ("SELECT b.blob FROM ix.sheet_tabs b WHERE b.hidden = 1 UNION SELECT t.blob FROM ix.att_text t WHERE t.status = 'truncated' "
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
    # rows with this name in other files or sheets of this kind where they say something else, the newest first: (row, its "version" (an
    # older state of the list), "entry" (the same record at another date: another month, another order) or "other" (nothing shows that
    # it is the same record: it may be another person of that name))
    before: list[tuple["Row", str]] = field(default_factory=list)
    at: tuple = field(default_factory=tuple)        # (blob, tab, seg): its table
    title: str = ""                                 # the lines right above its table
    above: str = ""                                 # the line of one cell that stands above it in its table ("Terminated")


def _held(word: str, text: str) -> bool:
    """A word at the start of one of the text's words; a long one inside one too (a name typed without its space). Both folded."""
    return re.search(r"(?<![^\W_])" + re.escape(word), text) is not None or (len(word) >= 6 and word in text)


def find(conn: sqlite3.Connection, words: list[str], limit: int = MAX_KINDS, asked: list[str] = ()) -> list[Row]:
    """The rows that hold these words, one of each kind of table. asked: the question's own words: of rows that hold the words
    alike, the one with the most of the asked columns filled comes first ("vendor, rate and start date")."""
    words = [w for w in dict.fromkeys(fold(w) for w in words) if len(w) > 1][:MAX_WORDS]
    if not words:
        return []
    total = conn.execute("SELECT COUNT(*) FROM ix.sheet_rows").fetchone()[0]
    if not total:
        return []
    within, args = "", []
    if total > SCAN_ROWS:
        found = {w: [r[0] for r in conn.execute(_FILES, (f'"{w}"*',))] for w in words if '"' not in w}
        near = sorted((b for b in found.values() if b), key=len)[:2]
        blobs = list(dict.fromkeys([*list(dict.fromkeys(b for bs in near for b in bs))[:400], *(r[0] for r in conn.execute(_PARTLY))]))
        if not blobs:
            return []
        within, args = " AND r.blob IN (SELECT value FROM json_each(?))", [json.dumps(blobs)]
    held = closest.holds(conn, "r.cells")
    got = conn.execute(f"SELECT {', '.join([f'SUM({held})'] * len(words))} FROM ix.sheet_rows r WHERE r.role = 'data'{within}",
                       [*(a for w in words for a in closest.holds_args(w)), *args]).fetchone()
    count = {w: n or 0 for w, n in zip(words, got)}
    known = [w for w in words if count[w]]
    if not known:
        return []
    weight = {w: math.log(1 + total / (count[w] + 0.5)) for w in known}
    rare = sorted(known, key=lambda w: count[w])[:2]
    rows = conn.execute(
        "SELECT r.blob, r.tab, r.seg, r.row_no, r.cells, t.header, t.title, b.name AS tab_name FROM ix.sheet_rows r "
        "JOIN ix.sheet_tables t ON t.blob = r.blob AND t.tab = r.tab AND t.seg = r.seg "
        "LEFT JOIN ix.sheet_tabs b ON b.blob = r.blob AND b.tab = r.tab WHERE r.role = 'data' AND ("
        + " OR ".join([held] * len(rare)) + f"){within} LIMIT 20000", [*(a for w in rare for a in closest.holds_args(w)), *args]).fetchall()
    whole = sum(weight.values())
    kept = []
    for r in rows:
        try:
            header, cells = json.loads(r["header"] or "[]"), [str(c or "") for c in json.loads(r["cells"] or "[]")]
        except ValueError:
            continue
        said, names = fold(" ".join(cells)), fold(" ".join(str(h or "") for h in header))
        own = [w for w in known if _held(w, said)]
        score = sum(weight[w] for w in known if w in own or _held(w, names)) / whole
        if score >= HELD and any(w in own for w in rare):
            kept.append((score, r, header, cells))
    if not kept or len({r["cells"] for _s, r, _h, _c in kept}) > MAX_HELD:
        return []                       # words that hundreds of rows hold name no record ("outstanding payments")
    sent = {}
    for a in conn.execute(
            "SELECT a.blob, a.id, a.item_id, a.filename, i.date FROM attachments a JOIN items i ON i.id = a.item_id "
            "WHERE a.inline = 0 AND a.blob IN (SELECT value FROM json_each(?)) "
            "ORDER BY i.dup_of IS NOT NULL, coalesce(i.date, '') = '', i.date, a.id",
            (json.dumps(list({r["blob"] for _s, r, _h, _c in kept})),)):
        sent.setdefault(a["blob"], a)   # the first email that brought the file: a list forwarded again in June is no list of June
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
                  beside=table[(r["blob"], r["tab"], r["seg"])] - 1, at=(r["blob"], r["tab"], r["seg"]), title=str(r["title"] or ""))
        seen[kind] += 1
        each.setdefault(kind, []).append(((r["blob"], r["tab"], r["seg"]), row))
        old = kinds.get(kind)
        if old is None:
            kinds[kind] = row
        else:
            kinds[kind] = max(old, row, key=lambda x: (x.score, x.date, x.row_no))
    for kind, row in kinds.items():
        row.older = seen[kind] - 1 - row.beside
        row.before = _other_states(conn, row, each[kind], table, known)
    ends = {w for w in map(fold, asked) if len(w) >= 3} - set(known)

    def fits(x: Row) -> int:
        return len(set().union(*(words for _n, _v, words in _asked_columns(x, ends))))
    out = sorted(kinds.values(), key=lambda x: (-x.score, -fits(x), [-ord(c) for c in x.date[:10]]))[:limit]
    for row in out:
        row.above = _line_above(conn, row)
    return out


def _line_above(conn: sqlite3.Connection, row: Row) -> str:
    """The nearest line of one cell above a row in its table: often the heading of the rows under it ("Terminated", "East"), which says
    what no cell of the row does. It can be a record with nothing but a name as well, so it is shown as what it is, a line above."""
    if sum(1 for c in row.cells if c.strip()) < 2:
        return ""
    for cells, in conn.execute("SELECT cells FROM ix.sheet_rows WHERE blob = ? AND tab = ? AND seg = ? AND row_no < ? AND role IN ('data', 'note') "
                               "ORDER BY row_no DESC LIMIT ?", (*row.at, row.row_no, ABOVE_ROWS)):
        filled = [c for c in map(str, json.loads(cells or "[]")) if c.strip()]
        if len(filled) == 1 and len(filled[0]) <= 60 and any(c.isalpha() for c in filled[0]):
            return " ".join(filled[0].split())
    return ""


def _other_states(conn: sqlite3.Connection, row: Row, each: list[tuple[tuple, Row]], table: Counter, words: list[str]) -> list[tuple[Row, str]]:
    """What other files and sheets with the same headings say of this name, where it is something else: one of each, the newest first.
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
        out.append((r, _how(conn, row, r, words)))
        if len(out) == MAX_STATES:
            break
    return out


def _how(conn: sqlite3.Connection, a: Row, b: Row, words: list[str]) -> str:
    """What row `b` of another file or sheet is to row `a` with the same headings and the same name: an older "version" of it only when
    something shows that both lists are one list (Row.before). Two teams' lists with the same headings each had a Ravi Kumar, and one
    man's rate was told as the other's of before."""
    pairs = _pairs(a, b)
    same, differs = _who(pairs)
    if differs:
        return "other"
    here = [k for k, c in enumerate(a.cells) if any(_held(w, fold(c)) for w in words)]
    if not (same or _alike(a, pairs, here) or _one_list(conn, a, b, here)):
        return "other"
    when = [{m for t in (r.tab, r.title) for m in _WHEN.findall(fold(t))} for r in (a, b)]
    if when[0] and when[1] and when[0] != when[1] or any(x and y and (d := to_date(x)) and (e := to_date(y)) and d != e for _h, x, y in pairs):
        return "entry"
    names = [_WHEN.sub("", re.sub(r"[\W_]+", " ", fold(r.tab))).strip() for r in (a, b)]
    if a.at[0] == b.at[0] or names[0] != names[1] and not all(n in _NO_NAME for n in names) and (not a.title or a.title != b.title):
        return "entry" if same else "other"     # two sheets of one file, or "Active" and "Closed": two lists, not one at two times
    return "version"


_WHEN = re.compile(r"\d+|(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|"
                   r"dec(?:ember)?)(?![a-z])")
_NO_NAME = frozenset(("", "sheet", "main", "data", "table", "tabelle", "feuil", "feuille", "hoja", "foglio", "blad", "planilha", "arkusz"))
_NUMBER_OF_ITS_OWN = re.compile(r"(?<![a-z])(?:id|ids|no|nr|nos|num|number|code|ref|reference|ssn|badge)(?![a-z])(?! of\b)|#")


def _who(pairs: list[tuple[str, str, str]]) -> tuple[bool, bool]:
    """(an email address, a phone or a number of its own that both rows hold, one in which they differ)."""
    same = differs = False
    for h, x, y in pairs:
        if not x or not y:
            continue
        for a, b in ((set(emails_in(x)), set(emails_in(y))), (set(phones_in(x)), set(phones_in(y)))):
            if a and b:
                same, differs = same or bool(a & b), differs or not a & b
                break
        else:
            if _NUMBER_OF_ITS_OWN.search(fold(h)) and re.search(r"\d", x) and re.search(r"\d", y) and not to_date(x):
                same, differs = same or _same(x, y), differs or not _same(x, y)
    return same, differs


def _alike(a: Row, pairs: list[tuple[str, str, str]], here: list[int]) -> bool:
    """Do the rows agree on nearly all they say besides the name (three cells or more, three of four)?"""
    name = {_column(a.header[k]) for k in here if k < len(a.header)}
    both = [_same(x, y) for h, x, y in pairs if x and y and _column(h) not in name]
    return sum(both) >= 3 and sum(both) * 4 >= 3 * len(both)


def _one_list(conn: sqlite3.Connection, a: Row, b: Row, here: list[int]) -> bool:
    """Do the two tables name the same others: at least half of the shorter one's rows, by the columns that hold the name?"""
    if not here:
        return False

    def named(r: Row) -> set[tuple]:
        out = set()
        for cells, row_no in conn.execute("SELECT cells, row_no FROM ix.sheet_rows WHERE blob = ? AND tab = ? AND seg = ? AND role = 'data' LIMIT ?",
                                          (*r.at, LIST_ROWS)):
            cells = [str(c or "") for c in json.loads(cells or "[]")]
            key = tuple(" ".join(sorted(re.findall(r"[^\W_]+", fold(cells[k])))) if k < len(cells) else "" for k in here)
            if row_no != r.row_no and any(key):
                out.add(key)
        return out
    x, y = named(a), named(b)
    return bool(x & y) and len(x & y) * 2 >= min(len(x), len(y))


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
        names = re.findall(r"[^\W_]+", fold(str(h or "")))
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
    older: list[tuple[str, str, Row]] = field(default_factory=list)     # a column's value in an older version of the same list, and
    # nothing else: what another list with these headings says of the name stands in `others`, as it may be another person's


def read_out(found: list[Row], words: list[str], asked: list[str]) -> ReadOut | None:
    """The asked columns of the first row, and what other rows of the same record say in them; None when the question names no
    column of it, or the rows are many records. None too when it asks for a part of what a row totals (its December, two of its
    months) or mostly for something no column names: a row's "Total Hours" is no answer to those."""
    asks = {fold(w) for w in asked} - {fold(w) for w in words}
    ends = {w for w in asks if len(w) >= 3}
    if not found or found[0].beside:
        return None
    row = fold(" ".join(found[0].cells))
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


def _shown(r: Row) -> tuple[list[str], int, int]:
    """(the row's filled cells with their columns' names as far as one line takes them, how many more it has, how many of those shown are
    cut)."""
    said, cut, size, left = [], 0, 0, 0
    for k, (name, v) in enumerate(zip(shown_columns([str(h or "") for h in r.header]) + [""] * len(r.cells), r.cells)):
        v = " ".join(v.split())
        if not v:
            continue
        v = str(mask_value(column_token(name), v))
        cell = f"{name or f'Column {k + 1}'}: {v if len(v) <= MAX_CELL else v[:MAX_CELL].rstrip() + ' […]'}"
        if left or said and size + len(cell) > MAX_ROW:
            left += 1
            continue
        said.append(cell)
        size += len(cell) + 2
        cut += len(v) > MAX_CELL
    return said, left, cut


def whole(r: Row) -> bool:
    """Does lines() show everything this row holds: each filled column, and each cell to its end?"""
    _said, left, cut = _shown(r)
    return not left and not cut


def lines(found: list[Row], mask: Callable[[str], str], day: Callable[[str], str]) -> list[str]:
    """One line for each row: where it stands (its table's title, a line above it), its cells with their columns' names, and what of it
    is not shown. A row cut without a word was read as all there is."""
    out = []
    for r in found:
        said, left, cut = _shown(r)
        lacks = [f"{left} more column{'s' if left > 1 else ''} of this row {'are' if left > 1 else 'is'} not shown"] if left else []
        lacks += [f"{cut} long cell{'s' if cut > 1 else ''} of this row {'are' if cut > 1 else 'is'} cut"] if cut else []
        more = f" […; {' and '.join(lacks)}: read them with sql over sheet_records (row_no {r.row_no}) or read_file @{r.att}]" if lacks else ""
        more += f" ({r.beside} more row{'s' if r.beside > 1 else ''} of this table hold it too: sql over sheet_records " \
                "lists them all)" if r.beside else ""
        more += f" ({r.older} more in other sheets or files of this kind)" if r.older > 0 else ""
        # a line of group names ("January | February") is in the columns' names already
        title = " / ".join(x for x in (" ".join(t.split()) for t in r.title.split("\n")) if x and " | " not in x)
        where = f', under "{mask(title)[:80]}"' if title else ""
        where += f', below the line "{mask(r.above)[:60]}"' if r.above else ""
        out.append(f"@{r.att} {mask(r.file)[:80]} | in #{r.item} ({day(r.date)[:10]}) | sheet {mask(r.tab)[:40]}, row "
                   f"{r.row_no}{where} | {mask('; '.join(said))}{more}")
    return out


def names(conn: sqlite3.Connection, words: list[str]) -> list[str]:
    """Of a question's words, those that name a record: they stand in a few rows, in cells of their own, in no column's name and in
    few emails ("Haddad", an invoice's number), unlike the words a list is asked for with ("vendor", "need", "everyone")."""
    words = [w for w in dict.fromkeys(w.casefold() for w in words) if len(w) >= 4][:16]
    if not words:
        return []
    # the columns' names; "Worker: Ravi Kumar" in the heading row of a form is no column's name but its first line
    heads = {fold(h) for h in _headings(conn)}
    forms = [h for h in heads if ":" in h]
    heads = " ".join(h for h in heads if ":" not in h)
    large = conn.execute("SELECT COUNT(*) FROM ix.sheet_rows").fetchone()[0] > SCAN_ROWS
    partly = [r[0] for r in conn.execute(_PARTLY)] if large else []
    has = closest.holds(conn, "cells")
    many = max(20, conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] // 20)
    out = []
    for w in words:
        plain = fold(w)
        if _held(plain, heads):
            continue
        within, args = "", []
        if large:                           # only files whose text holds the word, and of very many only some
            if '"' in w:
                continue
            blobs = [r[0] for r in conn.execute(_FILES + " LIMIT ?", (f'"{w}"*', NAME_FILES))] + partly
            if not blobs:
                continue
            within, args = " AND blob IN (SELECT value FROM json_each(?))", [json.dumps(blobs)]
        cells = {c for r in conn.execute(f"SELECT cells FROM ix.sheet_rows WHERE role = 'data' AND {has}{within} GROUP BY row_hash LIMIT ?",
                                         (*closest.holds_args(w), *args, NAME_ROWS + 1))
                 for c in map(str, json.loads(r[0] or "[]")) if _held(plain, fold(c))}
        # a name fills a cell of its own; "started" stands in a remark
        short = sum(len(c.split()) <= 4 for c in cells)
        if not cells and not any(_held(plain, h) for h in forms) or len(cells) > NAME_ROWS or short * 2 < len(cells):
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
        return any(_held(fold(w), fold(h)) for h in _headings(conn) if ":" not in h)
    except (sqlite3.Error, ValueError):
        return False


def ordinary(conn: sqlite3.Connection, w: str) -> bool:
    """A word the emails write in small letters more often than not ("people", "recent"); a name has its capital."""
    small = big = 0
    for r in conn.execute("SELECT substr(i.body_text, 1, 20000) FROM items i WHERE i.id IN (SELECT rowid FROM fts WHERE fts "
                          "MATCH ? ORDER BY rowid DESC LIMIT 25)", (f'"{w}"',)):
        for m in re.finditer(r"(?<![\w@./\-])" + re.escape(unaccented(w)) + r"(?![\w@/\-]|\.\w)", unaccented(r[0] or ""), re.I):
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
    for r, how in [(r, "") for r in found] + [x for r in found for x in r.before if x[1] != "entry"]:
        twice = Counter(_column(h) for h in r.header)
        for name, v in zip(map(str, r.header), r.cells):
            key, v = _column(name), " ".join(v.split())
            if len(key) < 3 or not v or key in _COUNTER or twice[key] > 1 or mask_value(column_token(name), v) != v:
                continue
            names.setdefault(key, " ".join(name.split())[:40])
            same = next((k for k in got.setdefault(key, {}) if _same(k, v)), v)
            got[key].setdefault(same, []).append((r, how))
    where = {"": "", "version": ", an older version of that list", "other": ", another row with this name; it may be another person"}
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


# -------------------------------------------------------------------------------------------------- two of one name
# Two people (or two firms) of one name. A name is no proof of who somebody is: two patients called the same were given one balance, two customers one set of trips. What does tell people apart is what stands beside the name: an address, a phone, a number the list gives each of its people. The kind of a list and of its columns is read from its values, never from words like "account" or "patient": a list of people names nearly each of them once, so a name that stands twice there with two different numbers is worth a word; in a list of invoices the same customer stands many times, and that says nothing.
MOST_ROWS = 3000        # of one table, to see what its columns are
EACH_ONCE = 0.75        # of the names of a list of people (or firms) stand once, at least
OWN_VALUE = 0.9         # of the values of a column that tells them apart are different, at least


@dataclass(frozen=True)
class SameName:
    name: str
    file: str
    column: str
    values: tuple[str, ...]


def _texts(raw) -> list[str]:
    try:
        got = json.loads(raw or "[]")
    except ValueError:
        return []
    return [" ".join(str(v if v is not None else "").split()) for v in got] if isinstance(got, list) else []


def _tells_apart(column: list[str]) -> bool:
    """Whether a column's values are such as belong to one person or firm: addresses, phones, or numbers and codes of their own; never amounts, days, hours."""
    filled = [v for v in column if v]
    if len(filled) < 4 or len(set(map(str.casefold, filled))) < OWN_VALUE * len(filled) - 1:
        return False
    if sum("@" in v for v in filled) * 2 > len(filled):
        return True
    if sum(bool(phone_key(v)) and len(re.sub(r"\D", "", v)) >= 9 for v in filled) * 2 > len(filled):
        return True
    codes = [v for v in filled if re.fullmatch(r"(?=[\w/#-]*\d)[\w/#-]{3,24}", v) and not to_date(v)]
    if len(codes) < 0.9 * len(filled):
        return False
    # bare numbers are codes only when they are written alike ("00418", "00973"): 90, 310 and 1040 are amounts
    return len({len(v) for v in codes}) <= 2 and (any(re.search(r"[^\W\d_]", v) or v.startswith("0") for v in codes) or min(len(v) for v in codes) >= 4)


def same_name(conn: sqlite3.Connection, names: list[tuple[str, str]], most: int = 3) -> list[SameName]:
    """For names of two words (as asked): the lists of people in which one stands in several rows with a value of its own in each."""
    out: list[SameName] = []
    for a, b in names[:4]:
        held = closest.holds(conn, "r.cells")
        by: dict[tuple, list[tuple[int, list[str]]]] = defaultdict(list)
        for blob, tab, seg, no, cells in conn.execute(f"SELECT r.blob, r.tab, r.seg, r.row_no, r.cells FROM ix.sheet_rows r WHERE r.role = 'data' AND {held} AND {held} LIMIT 400",
                                                      (*closest.holds_args(a), *closest.holds_args(b))):
            by[(blob, tab, seg)].append((no, _texts(cells)))
        for (blob, tab, seg), rows in by.items():
            if len(rows) < 2 or len(out) >= most:
                continue
            spots = [{k for k, v in enumerate(c) if {fold(a), fold(b)} <= set(re.findall(r"[^\W_]+", fold(v))) and len(v.split()) <= 4} for _no, c in rows]
            at = min(set.intersection(*spots), default=None) if all(spots) else None
            if at is None:
                continue
            table = [_texts(c) for (c,) in conn.execute("SELECT cells FROM ix.sheet_rows WHERE blob = ? AND tab = ? AND seg = ? AND role = 'data' LIMIT ?", (blob, tab, seg, MOST_ROWS))]
            named = [fold(c[at]) for c in table if at < len(c) and c[at]]
            if len(named) < 4 or len(set(named)) < EACH_ONCE * len(named):
                continue
            header, file = conn.execute("SELECT t.header, x.filename FROM ix.sheet_tables t LEFT JOIN ix.att_text x ON x.blob = t.blob WHERE t.blob = ? AND t.tab = ? AND t.seg = ?",
                                        (blob, tab, seg)).fetchone()
            head = _texts(header)
            for k in range(max(len(c) for _n, c in rows)):
                own = [c[k] if k < len(c) else "" for _n, c in rows]
                if k != at and all(own) and len(set(map(str.casefold, own))) == len(own) and _tells_apart([c[k] if k < len(c) else "" for c in table]):
                    column = head[k] if k < len(head) and head[k] else f"column {k + 1}"
                    found = SameName(rows[0][1][at], str(file or ""), column, tuple(mask_value(column_token(column), v) for v in own[:5]))
                    if not any((f.name.casefold(), f.file, set(f.values)) == (found.name.casefold(), found.file, set(found.values)) for f in out):
                        out.append(found)
                    break
    return out


def same_name_note(x: SameName, quoted) -> str:
    return (f"{quoted(x.name)} stands in {len(x.values)} rows of {quoted(x.file)}, a list in which nearly every name stands once, each with another {quoted(x.column)}: "
            f"{', '.join(quoted(v) for v in x.values)}. That is one name and most likely {len(x.values)} different people or firms. Never add their values together and never give one's fact for the "
            "other: say that there are several of this name and give each its own, told apart by that value, or ask which one is meant.")
