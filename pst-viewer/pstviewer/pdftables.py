"""The tables of a PDF as rows and columns, and its "Label: value" lines, each with its page.

A PDF has no tables, only words with their places and lines drawn between them (pdfpage.py). Here they become what a spreadsheet's
rows are (sheets.Segment): a header, records, totals, with the row and the column of every value. Nothing here knows an invoice from a
timesheet or a school's timetable: only where things stand, what is a number, a date or a word, and what adds up.

- Lines whose words stand under each other are one table; drawn lines cut its cells and hold a cell of several lines together.
- A value stays in its own column; an empty cell stays empty. A record's words that go on on the next line are joined to it.
- A table that goes on on the next page keeps the header of the page before (its note says so).
- Every table is checked with arithmetic: do the rows add up to the total written under them, and is one column the product of two others?
  The result stands with the table (`check`), so a sum over it can be trusted or doubted; nothing is put right.
- What cannot be told apart (two values in one cell's place, a header that cannot be found) is said in the table's note, never guessed.

Not read here: pictures (a scanned page has only OCR text, without places), and text written upwards. The file's status says which."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import pdfpage, sheets
from .pdfpage import Line, Piece

GAP = 0.95                  # of the letters' size: words further apart than this are two cells
NEAR = 3.0                  # points: places this close are one
APART = 2.4                 # of the letters' size: from one line of a cell to its next
BREAK = 5.0                 # of the letters' size: more space than this ends a table without drawn lines
MAX_PAGES = 200
MAX_LINES = 1500            # of one page
MAX_COLUMNS = 60
LONG = 70                   # a column whose middle cell is longer is prose
MAX_LABEL, MAX_VALUE = 60, 300
MAX_FIELDS = 400            # of one page

JOINED, HEADED, TWO_IN_ONE, NO_HEADER = "wrapped lines joined", "header from page", "two values in one cell's place", "no header found"


@dataclass(slots=True)
class Table:
    page: int                                   # from 1
    title: str
    header: list[str]
    header_row: int                             # the header's line on the page; 0 when it has none of its own
    rows: list[tuple[int, list[str], str]]      # (line on the page, cells, role: header|data|summary|note)
    places: list[tuple[float, float]] = field(default_factory=list)
    note: str = ""
    check: str = ""


@dataclass(slots=True)
class Field:
    page: int
    line: int
    label: str
    value: str


@dataclass(slots=True)
class Book:
    status: str = "ok"                          # ok | empty | failed ...: how the file was read
    note: str = ""
    tables: list[Table] = field(default_factory=list)
    fields: list[Field] = field(default_factory=list)
    pages: int = 0                              # looked at
    pages_total: int = 0
    unplaced: int = 0                           # pages whose words could not be placed: they have their plain text only


# ------------------------------------------------------------------------------------------------- what a cell is

_NUMBERISH = re.compile(r"[-+(]?\s*(?:[$€£₹¥]|(?:US)?\$|(?:Rs|USD|EUR|GBP|INR|CAD|AUD)\b\.?)?\s*[-(]?\d[\d,.' ]*\)?-?\s*(?:%|hrs?\.?|hours?|USD|EUR|GBP|INR|CR|DR|[$€£₹])?"
                        r"(?:\s*/\s*\w{2,5})?", re.I)
_DAY = re.compile(r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s*)?(?:\d{1,2}[-/. ]\d{1,2}[-/. ]\d{2,4}|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[-/]\d{1,2}|"
                  r"\d{1,2}(?:st|nd|rd|th)?[-\s]+[a-z]{3,9}\.?,?[-\s]+\d{2,4}|[a-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{2,4}|\d{1,2}[-\s][a-z]{3})"
                  r"(?:\s*\(?(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?\)?)?", re.I)
_WEEKDAY = re.compile(r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?", re.I)
_HOUR = re.compile(r"\d{1,2}[:.]\d\d(?:[:.]\d\d)?\s*(?:[ap]\.?m\.?)?|\d{1,2}\s*[ap]\.?m\.?", re.I)
_OWED = re.compile(r"\b(?:balance|due|paid|payments?|credits?|tax|vat|gst|discount|shipping|freight|deposit)\b", re.I)       # under a total: more figures of it
_LETTER = re.compile(r"[^\W\d_]")
_PAIR = re.compile(r"\s*([^\W\d_#][^:\n]{0,58}?|#)\s*:\s*(?!//|\d\d\b(?!\d*[./-]))(\S.*)")
_CODE = re.compile(r"([^\W\d_][\w .&/'-]{0,40}?(?:#|\bno\b\.?|\bnumber\b|\bid\b)|#)\s*:?\s*((?=[\w./-]*\d)[A-Z0-9][\w./-]{0,40})", re.I)


def _typed(c: str) -> bool:
    """A number, an amount or a day, with nothing else in the cell."""
    return bool(c) and any(ch.isdigit() for ch in c) and (
        _NUMBERISH.fullmatch(c) is not None or _DAY.fullmatch(c) is not None or _HOUR.fullmatch(c) is not None)


def _label(c: str) -> bool:
    """Words that can stand for what a value is: short, no sentence, no line of an address or a contract's point."""
    c = c.strip(" :")
    return c == "#" or (_named(c) and len(c.split()) <= 7 and not c[0].islower() and len(c) > 1 and not re.fullmatch(r"\(?\w{1,3}[.)]", c)
                        and not re.match(r"\d", c) and not re.search(r"[,;]\s", c))


def _says(c: str) -> bool:
    """Something is written there: no blank line of a form."""
    return re.search(r"[^\W_]", c) is not None


def _named(c: str) -> bool:
    """Words that can name a column or a value."""
    return bool(c) and len(c) <= MAX_LABEL and _LETTER.search(c) is not None and not _typed(c) and "@" not in c and "://" not in c


# ------------------------------------------------------------------------------------------------- places on the page

@dataclass(slots=True)
class _Row:
    n: int                  # the line on the page, from 1
    y: float
    size: float
    pieces: list[Piece]


@dataclass(slots=True)
class _Grid:
    """A table of drawn lines: the places of its column and row lines."""
    xs: list[float]
    ys: list[float]                                   # from the top
    across: list[tuple[float, float, float]]
    down: list[tuple[float, float, float]]


def _distinct(values, near: float = NEAR) -> list[float]:
    out: list[list[float]] = []
    for v in sorted(values):
        if out and v - out[-1][-1] <= near:
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(g) / len(g) for g in out]


def _grids(page: pdfpage.Page) -> list[_Grid]:
    """The drawn tables of the page: lines that touch, with two columns or more."""
    across = [a for a in page.across if a[2] - a[1] > 8]
    down = [d for d in page.down if d[2] - d[1] > 5]
    if len(down) < 3 or len(across) < 2 or len(across) * len(down) > 4_000_000:
        return []
    parent = list(range(len(across) + len(down)))

    def top(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, (y, x0, x1) in enumerate(across):
        for j, (x, y0, y1) in enumerate(down):
            if x0 - NEAR <= x <= x1 + NEAR and y0 - NEAR <= y <= y1 + NEAR:
                parent[top(i)] = top(len(across) + j)
    groups: dict[int, tuple[list, list]] = {}
    for i, a in enumerate(across):
        groups.setdefault(top(i), ([], []))[0].append(a)
    for j, d in enumerate(down):
        groups.setdefault(top(len(across) + j), ([], []))[1].append(d)
    out = []
    for a, d in groups.values():
        xs, ys = _distinct(x for x, _0, _1 in d), _distinct(y for y, _0, _1 in a)[::-1]
        if len(xs) >= 3 and len(ys) >= 2 and len(xs) <= MAX_COLUMNS:
            out.append(_Grid(xs, ys, a, d))
    return sorted(out, key=lambda g: -g.ys[0])


def _in_grid(r: _Row, g: _Grid) -> bool:
    mid = r.y + r.size * 0.3
    return g.ys[-1] - NEAR < mid < g.ys[0] + NEAR and any(g.xs[0] - NEAR < (p.x0 + p.x1) / 2 < g.xs[-1] + NEAR for p in r.pieces)


_WHOLE = re.compile(r"[$€£₹]?\d[\d,]*[.:]\d\d")


def _apart(pieces: list[Piece]) -> list[Piece]:
    """Two amounts or two times in one run of words ("12:00 12:00", "17.00 50.25") are two values: their columns only stand close."""
    return [x for p in pieces for x in ([Piece(a, b, w, [(a, b, w)]) for a, b, w in p.words] if len(p.words) > 1 and all(
        _WHOLE.fullmatch(w) for _a, _b, w in p.words) else [p])]


def _rows(page: pdfpage.Page) -> list[_Row]:
    """The page's lines as pieces that stand apart, cut also where a line is drawn between two words."""
    out = []
    for n, line in enumerate(page.lines[:MAX_LINES], 1):
        mid = line.y + line.size * 0.3
        cuts = sorted(x for x, y0, y1 in page.down if y0 - 1 <= mid <= y1 + 1 and y1 - y0 >= 1.2 * line.size)     # shorter: a drawing
        got = [p for p in _apart(pdfpage.pieces(line, GAP * line.size, cuts)) if re.search(r"\w|[#$€£₹%✓✔☑]", p.text) and p.text.strip("_- .")]
        if got:
            out.append(_Row(n, line.y, line.size, got))
    return out


def _near(a: Piece, b: Piece) -> bool:
    return abs(a.x0 - b.x0) <= NEAR or abs(a.x1 - b.x1) <= NEAR or abs((a.x0 + a.x1) - (b.x0 + b.x1)) <= 2 * NEAR


def _over(a, b) -> bool:
    return min(a.x1, b.x1) - max(a.x0, b.x0) > 0


def _stands_under(r: _Row, others: list[_Row]) -> bool:
    """Do the row's cells stand where those of rows near by do: most of them under one, none across two?"""
    if len(r.pieces) < 2:
        return False
    for o in others:
        if len(o.pieces) < 2:
            continue
        mine, theirs = _parted(r.pieces, o.pieces), _parted(o.pieces, r.pieces)
        met = sum(any(_near(p, q) for q in theirs) for p in mine)
        under = sum(sum(_over(p, q) for q in theirs) == 1 for p in mine)
        across = sum(sum(_over(p, q) for q in theirs) > 1 for p in mine)
        least = min(len(mine), len(theirs))
        if not across and under >= (least if least < 4 else least - 1) and (met * 2 >= least or least >= 3):
            return True
    return False


def _parted(pieces: list[Piece], over: list[Piece]) -> list[Piece]:
    """The pieces, each heading of two columns ("rate hours/units") in two where the other row has two values under it."""
    if len(pieces) < 3 or len(over) < 3:
        return pieces
    cols = [(q.x0, q.x1) for q in over]
    return [x for p in pieces for x in _split_over(p, cols)]


def _blocks(rows: list[_Row]) -> list[list[_Row]]:
    """Runs of rows whose cells stand under each other, with the lines between them that belong to one (a cell that goes on)."""
    out: list[list[_Row]] = []
    run: list[_Row] = []
    loose: list[_Row] = []
    for k, r in enumerate(rows):
        near = [o for o in rows[max(0, k - 4):k + 5] if o is not r and abs(o.y - r.y) <= 4 * BREAK * r.size]
        last = (loose or run or [r])[-1]
        if run and last.y - r.y > BREAK * max(r.size, last.size):
            out.append(run)
            run, loose = [], []
        if _stands_under(r, near):
            run += [*loose, r]
            loose = []
        elif run and len(loose) < 3:
            loose.append(r)
        elif run:
            out.append(run)
            run, loose = [], []
    if run:
        out.append(run)
    return [b for whole in out for b in _parts(whole) if sum(len(r.pieces) >= 2 for r in b) >= 2]


_NO_NAME = re.compile(r"n/?a|tbd|none|yes|no|nil|x|-+", re.I)


def _day_numbers(names: list[str]) -> bool:
    """Three days or more of a month, one after the other: "17", "18", "19"."""
    days = [int(x) for x in names if re.fullmatch(r"\d{1,2}", x) and 1 <= int(x) <= 31]
    return len(days) >= 3 and sum(b - a == 1 or b == 1 and a >= 28 for a, b in zip(days, days[1:])) >= len(days) - 2


def _parts(block: list[_Row]) -> list[list[_Row]]:
    """A run of lines cut where a new heading stands: a row of three names or more, each once, over a row with values. The lines of a letterhead over
    a table, or two tables of one page close together, else lay their columns over each other."""
    cuts = [0]
    for k, r in enumerate(block):
        words = [one_line(p.text) for p in r.pieces]
        if k and k > cuts[-1] and len(words) >= 3 and all(_named(w) and not _NO_NAME.fullmatch(w) and not w.endswith(":") and not _PAIR.fullmatch(w) for w in words) \
                and len({w.casefold() for w in words}) * 3 >= 2 * len(words):
            under = next((o for o in block[k + 1:k + 4] if any(_typed(p.text) for p in o.pieces)), None)
            above = block[k - 1]
            wrapped = len(above.pieces) >= 2 and not any(_typed(p.text) or p.text.endswith(":") for p in above.pieces) and above.y - r.y < 1.6 * r.size
            if len(words) - sum(_WEEKDAY.fullmatch(w) is not None for w in words) < 3 and _day_numbers([one_line(p.text) for p in above.pieces]):
                wrapped = True                  # "17" over "Sun": one heading
            if under is not None and len(under.pieces) >= 2 and _stands_under(under, [r]) and not wrapped:
                cuts.append(k)
    return [block[a:b] for a, b in zip(cuts, [*cuts[1:], len(block)])]


# ------------------------------------------------------------------------------------------------- columns

def _columns(block: list[_Row]) -> list[tuple[float, float]]:
    """The columns of a table without drawn lines: where, over its rows, words stand and where none do. The rows that hold values say it
    first, as a heading is often wider than its column; then come the columns only a heading stands over. A cell that reaches over the gap
    between two columns in a row or two (a long remark) does not close it."""
    many = [r for r in block if len(r.pieces) >= 2]
    valued = [r for r in many if any(_typed(p.text) for p in r.pieces)]
    voting = valued or many
    cols = _occupied([(p.x0, p.x1) for r in voting for p in r.pieces if not _lies_across(p, voting)], len(voting) // 12)
    if not valued:
        return cols
    for r in many:
        for p in r.pieces:
            if not any(min(p.x1, b) > max(p.x0, a) for a, b in cols):
                cols = sorted([*cols, (p.x0, p.x1)])
    return cols


def _lies_across(p: Piece, rows: list[_Row]) -> bool:
    """Words that lie over two values standing side by side in another row (a project's name across the days of a timesheet) are of no one column."""
    return not _typed(p.text) and any(sum(_typed(q.text) and _over(p, q) for q in r.pieces) > 1 for r in rows)


def _occupied(spans: list[tuple[float, float]], allow: int) -> list[tuple[float, float]]:
    """The stretches covered by more than `allow` of the spans."""
    ends = sorted([(a, 1) for a, _b in spans] + [(b, -1) for _a, b in spans], key=lambda e: (e[0], e[1]))
    out: list[tuple[float, float]] = []
    depth, start = 0, None
    for x, d in ends:
        depth += d
        if start is None and depth > allow:
            start = x
        elif start is not None and depth <= allow:
            if x - start > 0.01:
                out.append((start, x))
            start = None
    return out


def _split_over(p: Piece, cols: list[tuple[float, float]]) -> list[Piece]:
    """A heading of two columns that stand close ("rate hours/units") as two pieces: each of its words over one column only, and few words."""
    over = [k for k, (a, b) in enumerate(cols) if min(p.x1, b) - max(p.x0, a) > 0.5]
    if len(over) < 2 or len(p.words) < len(over) or len(p.words) > 3 * len(over) or any(map(str.isdigit, p.text)):
        return [p]
    out: dict[int, Piece] = {}
    for x0, x1, w in p.words:
        k = min(over, key=lambda k: max(cols[k][0] - (x0 + x1) / 2, (x0 + x1) / 2 - cols[k][1], 0.0))
        if k in out:
            out[k].text += " " + w
            out[k].x1 = x1
        else:
            out[k] = Piece(x0, x1, w)
    return [out[k] for k in over] if len(out) == len(over) else [p]


def _place(p: Piece, cols: list[tuple[float, float]]) -> int:
    """The column a piece stands in: the one it shares most width with, else the nearest."""
    best = max(range(len(cols)), key=lambda k: (min(p.x1, cols[k][1]) - max(p.x0, cols[k][0])))
    return best


def _cells(r: _Row, cols: list[tuple[float, float]], heading: bool = False) -> tuple[list[str], bool]:
    """The row's cells in their columns, and whether two stood in one place. heading: it may name two columns in one run of words; a name or a
    remark under the heading is never cut in two."""
    out, twice = [""] * len(cols), False
    for p in [q for p in r.pieces for q in (_split_over(p, cols) if heading and len(r.pieces) > 1 else [p])]:
        k = _place(p, cols)
        if out[k]:
            twice = True
            out[k] += "  " + p.text
        else:
            out[k] = p.text
    return out, twice


def _join_halves(cells: list[list[str]], cols: list[tuple[float, float]]) -> tuple[list[list[str]], list[tuple[float, float]]]:
    """Two columns next to each other of which no row fills both, one holding only a heading, are one: its heading stands at the left
    and its numbers at the right."""
    k = 0
    while k + 1 < len(cols):
        a = [i for i, c in enumerate(cells) if c[k]]
        b = [i for i, c in enumerate(cells) if c[k + 1]]
        if a and b and not set(a) & set(b) and (len(a) == 1 or len(b) == 1):
            head, rest = (a, b) if len(a) == 1 else (b, a)
            words = cells[head[0]][k] or cells[head[0]][k + 1]
            if head[0] < min(rest) and _named(words):
                cells = [[*c[:k], c[k] or c[k + 1], *c[k + 2:]] for c in cells]
                cols = [*cols[:k], (cols[k][0], cols[k + 1][1]), *cols[k + 2:]]
                continue
        k += 1
    return cells, cols


# ------------------------------------------------------------------------------------------------- rows

def _continues(upper: list[str], lower: list[str]) -> bool:
    """Is `lower` the rest of `upper`'s cells: only words, only under words, and fewer cells than a record has?"""
    filled = [k for k, c in enumerate(lower) if c]
    if not filled or len(filled) >= max(2, sum(bool(c) for c in upper)):
        return False
    return all(upper[k] and not _typed(upper[k]) and not _typed(lower[k]) for k in filled) and not (
        filled[0] == 0 and len(filled) == 1 and any(_typed(c) for c in upper) and lower[0][:1].isupper() and sheets._total_words(lower[0]) is not None)


def _joined(a: list[str], b: list[str]) -> list[str]:
    return [f"{x}\n{y}" if x and y else x or y for x, y in zip(a, b)]


def _records(lines: list[tuple[_Row, list[str]]], bands: list[float]) -> tuple[list[tuple[int, list[str]]], bool]:
    """The lines as records: those between two drawn lines that hold one record's values are one, and so are words that go on on the
    next line. bands: the heights of the lines drawn across the table, from the top."""
    groups: list[list[tuple[_Row, list[str]]]] = []
    band = None
    for r, cells in lines:
        mid = r.y + r.size * 0.3
        now = sum(y > mid for y in bands)
        if groups and bands and now == band:
            groups[-1].append((r, cells))
        else:
            groups.append([(r, cells)])
        band = now
    if not bands:
        groups = [list(lines)]
    out: list[tuple[int, list[str]]] = []
    joined = False
    for g in groups:
        typed = [sum(_typed(cells[k]) for _r, cells in g) for k in range(len(g[0][1]))]
        if bands and len(g) > 1 and max(typed) <= 1 and len(groups) > 2:
            cells = g[0][1]
            for _r, more in g[1:]:
                cells = _joined(cells, more)
            out.append((g[0][0].n, cells))
            joined = True
            continue
        last: _Row | None = None
        for r, cells in g:
            if last is not None and last.y - r.y <= APART * max(r.size, last.size) * 0.75 and _continues(
                    [c.rsplit("\n", 1)[-1] for c in out[-1][1]], cells):
                out[-1] = (out[-1][0], _joined(out[-1][1], cells))
                joined = True
            else:
                out.append((r.n, cells))
            last = r
    return out, joined


def _heading(records: list[tuple[int, list[str]]]) -> list[tuple[int, list[str]]]:
    """A heading written over two or three lines ("Bill" over "Rate") made one: rows of words above the first row with a number, when
    joined they name more columns than any alone."""
    for k, (n, c) in enumerate(records[1:4], 1):                # the days' numbers over their names: "17" over "Sun"
        days = [i for i, x in enumerate(c) if _WEEKDAY.fullmatch(x)]
        if len(days) >= 3 and all(records[k - 1][1][i].isdigit() for i in days) and not any(x and a and i not in days for i, (x, a) in enumerate(zip(c, records[k - 1][1]))):
            return [*records[:k - 1], (records[k - 1][0], [" ".join(x for x in (a, b) if x) for a, b in zip(records[k - 1][1], c)]), *records[k + 1:]]
    first = next((k for k, (_n, c) in enumerate(records) if sum(map(_typed, c)) >= 1), None)
    if not first or first < 2 or first > 4:
        return records
    upper = [c for _n, c in records[:first]]
    if not all(all(_named(x) for x in c if x) for c in upper):
        return records
    start = first - 1
    width = lambda c: sum(bool(x) for x in c)        # noqa: E731
    while start > 0 and width(upper[start - 1]) >= 2 and width([a or b for a, b in zip(upper[start - 1], upper[start])]) > max(width(upper[start]), width(upper[start - 1])):
        start -= 1
        upper[start] = [" ".join(x for x in (a, b) if x) for a, b in zip(upper[start], upper[start + 1])]
    return records if start == first - 1 else [*records[:start], (records[start][0], upper[start]), *records[first:]]


def _is_heading(c: list[str]) -> bool:
    """A row that can name columns: words, days or years, no label with its value."""
    filled = [x for x in c if x]
    if len(filled) < 2 or any(x.rstrip().endswith(":") and len(filled) < 4 or _PAIR.fullmatch(x.replace("\n", " ")) for x in filled):
        return False
    flat = [one_line(x) for x in filled]
    days = sum(_DAY.fullmatch(x) is not None or _WEEKDAY.fullmatch(x) is not None for x in flat)
    return sum(_named(x) for x in flat) * 2 > len(flat) and not any(_NUMBERISH.fullmatch(x) and not _DAY.fullmatch(x) and not x.isdigit() for x in flat) or days >= 3 and days * 2 > len(flat)


def _from_header(records: list[tuple[int, list[str]]]) -> tuple[list[tuple[int, list[str]]], int | None]:
    """The records from their heading on, and how many lines stood over it. The heading is the fullest row of words over the first rows with values,
    in the columns those fill: the lines of a letterhead or a form over a table are none ("Invoice #: | 77")."""
    best, most = None, 0
    for k, (_n, c) in enumerate(records[:sheets.HEADER_SCAN]):
        if not _is_heading(c):
            continue
        under = [x for _n, x in records[k + 1:k + 6]]
        held = sum(bool(v) and any(x[i] for x in under) for i, v in enumerate(c))
        values = sum(any(_typed(x) for x in u) for u in under)
        if held >= 2 and values and held * 4 > most * 5:
            best, most = k, held
    if best is None:
        return records, None
    above = records[:best]
    full = sum(bool(x) for x in records[best][1])
    if above and sum(sum(bool(x) for x in c) >= full and any(map(_typed, c)) for _n, c in above) >= 2:
        return records, None                    # records of a table of their own stand over it
    return records[best:], best


def _segments(records: list[tuple[int, list[str]]], headed: bool) -> list["sheets.Segment"]:
    """The records as a spreadsheet's rows are split. A heading of days, which a spreadsheet's reader takes for values, is given as words."""
    rows = [(n, sheets._trim(c)) for n, c in records]
    if not headed:
        return sheets._segments(rows)
    said = {f"Heading {chr(65 + i // 26)}{chr(65 + i % 26)}\u2060": one_line(x) or f"Column {i + 1}" for i, x in enumerate(rows[0][1])}
    out = sheets._segments([(rows[0][0], list(said)), *rows[1:]])
    for s in out:
        s.header = [said.get(h, h) for h in s.header]
        s.rows = [(n, [said.get(x, x) for x in c], role) for n, c, role in s.rows]
    return out


# ------------------------------------------------------------------------------------------------- one table

def _grid_columns(g: _Grid) -> list[tuple[float, float]]:
    return list(zip(g.xs, g.xs[1:]))


def _drop_empty(cells: list[list[str]], cols: list[tuple[float, float]]) -> tuple[list[list[str]], list[tuple[float, float]]]:
    keep = [k for k in range(len(cols)) if any(c[k] for c in cells)]
    return [[c[k] for k in keep] for c in cells], [cols[k] for k in keep]


def _table(block: list[_Row], page: int, grid: _Grid | None, across: list[tuple[float, float, float]], above: str) -> tuple[list[Table], list[tuple[int, str, str]]]:
    """The tables of one block of lines, and the label and value pairs of a block that is a form."""
    cols = _grid_columns(grid) if grid is not None else _columns(block)
    if len(cols) < 2 or len(cols) > MAX_COLUMNS:
        return [], []
    first = next((k for k, r in enumerate(block) if any(_typed(p.text) for p in r.pieces)), len(block))
    placed = [(r, *_cells(r, cols, k < first)) for k, r in enumerate(block)]
    twice = sum(t for _r, _c, t in placed)
    cells, cols = _drop_empty([c for _r, c, _t in placed], cols)
    if grid is None:
        cells, cols = _join_halves(cells, cols)
    if len(cols) < 2:
        return [], []
    if grid is not None:
        bands = grid.ys
    else:
        left, right = min(p.x0 for r in block for p in r.pieces), max(p.x1 for r in block for p in r.pieces)
        bands = _distinct((y for y, x0, x1 in across if block[-1].y - 8 < y < block[0].y + 20 and min(x1, right) - max(x0, left) > 0.6 * (right - left)), 2)[::-1]
        if len(bands) < len(block) / 4:         # a line under the heading and one over the total hold no cell together
            bands = []
    records, joined = _records([(r, c) for (r, _c, _t), c in zip(placed, cells)], bands)
    records = _heading(records)
    records, over = _from_header(records)
    pairs = _form(records)
    if pairs is not None:
        return [], pairs
    long = [statistics.median([len(c[k].split("\n")[0]) for _n, c in records if c[k]] or [0]) for k in range(len(cols))]
    if sum(n > LONG for n in long) > 1 or min(long) > LONG / 2:
        return [], []                           # two columns of prose
    out = []
    for s in _segments(records, over is not None):
        t = _kept(s, cols, page, above, joined, twice, len(block))
        if t is not None:
            out.append(t)
    return out, []


def _kept(s: "sheets.Segment", cols: list[tuple[float, float]], page: int, above: str, joined: bool, twice: int, n_lines: int) -> Table | None:
    """A segment that is a table: two rows or more under each other, or a heading and one record; at least one column of values."""
    if s.kind != "table":
        return None
    data = [c for _n, c, role in s.rows if role == "data"]
    width = s.last_col - s.first_col + 1
    typed = [sum(k < len(c) and _typed(c[k]) for c in data) for k in range(width)]
    full = [sum(k < len(c) and bool(c[k]) for c in data) for k in range(width)]
    if not data or width < 2:
        return None
    # what is no list: no heading and no column of values; a heading alone; words side by side
    if not s.header_row and (len(data) < 3 or not any(t * 3 >= 2 * f >= 4 for t, f in zip(typed, full))):
        return None
    if s.header_row and sum(1 for c in s.header if not re.fullmatch(r"Column \d+", c)) < 2:
        return None
    if not any(typed) and (len(data) < 2 or width < 3 or sum(map(sum, [[bool(x) for x in c] for c in data])) < 0.6 * width * len(data)):
        return None
    if width == 2 and not (typed[1] * 3 >= 2 * full[1] > 0 and s.header_row):
        return None
    if s.header_row and sum(_typed(h) for h in s.header) * 3 >= sum(not re.fullmatch(r"Column \d+", h) for h in s.header) and not _day_numbers(
            s.header) and sum(_DAY.fullmatch(one_line(h)) is not None for h in s.header) < 3:
        # figures name no column ("Totals | 0 | 72.00"): its first line is a record like the others
        s.rows = [(n, c, "data" if role == "header" else role) for n, c, role in s.rows]
        s.header, s.header_row = [f"Column {i + 1}" for i in range(len(s.header))], 0
    rows = _after_total(_adds_up(s.rows), typed)
    data = [c for _n, c, role in rows if role == "data"]
    header, places = list(s.header), cols[s.first_col - 1:s.last_col]
    rows, header, places = _labels_moved(rows, header, places)
    title = above or next((x for x in reversed(s.title.split("\n")) if _named(x) and not _PAIR.fullmatch(x) and " | " not in x), "")
    notes = [JOINED] if joined else []
    if twice:
        notes.append(TWO_IN_ONE)
    if not s.header_row:
        notes.append(NO_HEADER)
    return Table(page, title, header, s.header_row, rows, places, "; ".join(notes))


def _adds_up(rows: list[tuple[int, list[str], str]]) -> list[tuple[int, list[str], str]]:
    """A row that is the sum of all records over it, in two columns or more, or in one over two records or more, and fills fewer columns than they do
    ("Gross Pay | $400.00 | $4,000.00"), is a total though its name does not say so."""
    if any(role == "summary" for _n, _c, role in rows):
        return rows
    sums: dict[int, float] = {}
    counts: dict[int, int] = {}
    widest = 0
    out = []
    for n, c, role in rows:
        if role == "data":
            nums = {k: v[0] for k, x in enumerate(c) if x and _NUMBERISH.fullmatch(x) and (v := sheets._amount(_plain(x))) is not None}
            filled = sum(bool(x) for x in c)
            same = [k for k, v in nums.items() if v and counts.get(k) and abs(sums[k] - v) < 0.006]
            # under one record alone it is the total only where it leaves half of the record's cells empty ("Balance due" of an invoice of one line)
            if nums and len(same) == len(nums) and filled < widest and (
                    len(same) >= 2 or min(counts[k] for k in same) >= 2 or filled * 2 <= widest):
                role = "summary"
            else:
                widest = max(widest, filled)
                for k, v in nums.items():
                    sums[k], counts[k] = sums.get(k, 0.0) + v, counts.get(k, 0) + 1
        out.append((n, c, role))
    return out


def _after_total(rows: list[tuple[int, list[str], str]], typed: list[int]) -> list[tuple[int, list[str], str]]:
    """What stands under a total is no record of the table ("Balance Due | $310") unless it fills the columns the records fill: with a number it is
    one more total, else a remark. Counted as a record it would be added up again."""
    first = next((k for k, r in enumerate(rows) if r[2] == "summary"), None)
    data = [c for _n, c, role in rows[:first] if role == "data"] if first is not None else []
    if not data:
        return rows
    width = max(map(len, data))
    filled = [k for k in range(width) if sum(k < len(c) and bool(c[k]) for c in data) * 5 >= 3 * len(data)]
    out = list(rows[:first + 1])
    for n, c, role in rows[first + 1:]:
        held = sum(k < len(c) and bool(c[k]) for k in filled)
        if role == "data" and (held * 2 <= len(filled) or held < 2 or any(sheets._ANY_TOTAL.search(sheets.fold(x)) or _OWED.search(x) for x in c if x and not _typed(x))):
            role = "summary" if any(_typed(x) and not _DAY.fullmatch(x) for x in c) and any(_named(x) for x in c) else "note"
        out.append((n, c, role))
    return out


def _labels_moved(rows, header, places):
    """A column no heading names and no record fills holds only the totals' labels: they move to the empty cell beside it and the column goes."""
    k = 0
    while k < len(header):
        if re.fullmatch(r"Column \d+", header[k]) and len(header) > 2 and any(r[2] == "data" for r in rows) and not any(
                k < len(c) and c[k] for _n, c, role in rows if role in ("data", "header")):
            new = []
            for n, c, role in rows:
                c = c + [""] * (len(header) - len(c))
                to = next((i for i in (*range(k - 1, -1, -1), *range(k + 1, len(c))) if not c[i]), None) if c[k] else None
                if c[k] and to is None:
                    break
                if to is not None:
                    c[to] = c[k]
                new.append((n, sheets._trim(c[:k] + c[k + 1:]), role))
            else:
                rows, header, places = new, header[:k] + header[k + 1:], places[:k] + places[k + 1:]
                continue
        k += 1
    names, seen = [], {}
    for i, h in enumerate(header):
        h = re.sub(r"^Column \d+$", f"Column {i + 1}", h)
        seen[h.casefold()] = seen.get(h.casefold(), 0) + 1
        names.append(h if seen[h.casefold()] == 1 else f"{h} ({seen[h.casefold()]})")        # two halves of a page name their columns alike
    return rows, names, places


def _form(records: list[tuple[int, list[str]]]) -> list[tuple[int, str, str]] | None:
    """The pairs of a block that is a form ("Consultant Name | Ravi", "Date: | 4 May | Terms: | Net 30"), None when it is a table. Of two
    columns only one whose second holds values under a heading of its own is a table."""
    rows = [(n, [c for c in cells if c]) for n, cells in records]
    rows = [(n, c) for n, c in rows if len(c) > 1]
    if not rows:
        return None
    colons = sum(any(x.rstrip().endswith(":") or _PAIR.match(x) for x in c) for _n, c in rows)
    if colons * 2 > len(rows):
        out = []
        for n, c in rows:
            k = 0
            while k < len(c):
                m = _PAIR.match(c[k])
                if m:
                    out.append((n, m.group(1), m.group(2)))
                elif c[k].rstrip().endswith(":") and k + 1 < len(c) and not c[k + 1].rstrip().endswith(":"):
                    out.append((n, c[k].rstrip(" :"), c[k + 1]))
                    k += 1
                k += 1
        return out
    if len(records[0][1]) != 2:
        return _boxed(records)
    right = [c[1] for _n, c in rows]
    if _named(right[0]) and len(right) > 1 and sum(map(_typed, right[1:])) * 3 >= 2 * len(right[1:]):
        return None
    # no colons: the left column is short names, each once, and beside them stand their values
    left = [c[0] for _n, c in rows]
    if len(rows) >= 3 and sum(map(_label, left)) * 5 >= 4 * len(rows) and len({x.casefold() for x in left}) == len(left) and \
            any(any(ch.isdigit() for ch in x) for x in right) and not any(any(ch.isdigit() for ch in x) for x in left):
        return [(n, c[0], c[1]) for n, c in rows if _label(c[0])]
    return []


def _kind(c: str) -> str:
    c = one_line(c)
    return "day" if _DAY.fullmatch(c) else "number" if _typed(c) else "words"


def _boxed(records: list[tuple[int, list[str]]]) -> list[tuple[int, str, str]] | None:
    """The pairs of a block with a column of labels beside a column of their values ("INVOICE | 5521", "DATE | 03/14/2025", "TERMS | Net 60"), often
    with an address at its left. The values of a list's column are of one kind; those of a form are a number, a day and words. None: no form."""
    width = max(len(c) for _n, c in records)
    rows = [(n, c + [""] * (width - len(c))) for n, c in records]
    out: list[tuple[int, str, str]] = []
    used: set[int] = set()
    for k in range(width - 1):
        both = [(n, c[k], c[k + 1]) for n, c in rows if c[k] and c[k + 1]]
        names = [one_line(a).casefold() for _n, a, _b in both]
        if k in used or len(both) < 2 or len(both) * 4 < 3 * len(rows) or not all(_label(a) for _n, a, _b in both) or len(set(names)) < len(names):
            continue
        kinds = {_kind(b) for _n, _a, b in both}
        if len(kinds) >= 2 and "day" in kinds:
            out += [(n, a, b) for n, a, b in both]
            used |= {k, k + 1}
    if not out:
        return None
    for k in set(range(width)) - used:
        cells = [(n, c[k]) for n, c in rows if c[k]]
        if len(cells) >= 2 and _label(cells[0][1]):
            out.append((cells[0][0], cells[0][1], "\n".join(v for _n, v in cells[1:])))
        elif cells and any(map(_typed, (v for _n, v in cells))):
            return None                     # values beside the form that no label names: it stays a table
    return out


# ------------------------------------------------------------------------------------------------- label and value

def _fields(rows: list[_Row], used: set[int]) -> list[tuple[int, str, str]]:
    """The page's labels with their values: "Label: value", a label with its value beside it, or over it. used: the lines of tables' records.
    What was taken as a value is no label, and no value of a second one."""
    out: list[tuple[int, str, str]] = []
    taken: set[int] = set()

    def take(n: int, label: str, value: str, *pieces: Piece) -> None:
        taken.update(map(id, pieces))
        out.append((n, label, value))
    free = [(k, r) for k, r in enumerate(rows) if r.n not in used]
    for k, r in free:                                       # said with a colon or a number sign
        for j, p in enumerate(r.pieces):
            text = p.text.strip()
            after = r.pieces[j + 1] if j + 1 < len(r.pieces) else None
            if id(p) in taken:
                continue
            if m := _PAIR.fullmatch(text):
                take(r.n, m.group(1), m.group(2), p)
            elif text.endswith(":") and _named(text):
                if after is not None and not after.text.rstrip().endswith(":") and not _PAIR.fullmatch(after.text):
                    take(r.n, text, after.text, p, after)
                elif under := _below(p, rows, k, used, taken):
                    take(r.n, text, "\n".join(q.text for q in under), p, *under)
            elif m := _CODE.fullmatch(text):
                take(r.n, m.group(1), m.group(2), p)
    for k, r in free:                                       # a label over a number, an amount or a day
        for p in r.pieces:
            if id(p) not in taken and _label(p.text) and (under := _below(p, rows, k, used, taken, typed=True)):
                take(r.n, p.text, under[0].text, p, *under)
    for k, r in free:                                       # beside it
        for p, q in zip(r.pieces, r.pieces[1:]):
            if id(p) not in taken and id(q) not in taken and _label(p.text) and _typed(q.text):
                take(r.n, p.text, q.text, p, q)
    for k, r in free:                                       # a name over the lines of its address
        for p in r.pieces:
            if id(p) not in taken and _label(p.text) and len(under := _below(p, rows, k, used, taken)) >= 2 and any(
                    any(ch.isdigit() for ch in q.text) for q in under) and all(len(q.text) <= MAX_LABEL for q in under):
                take(r.n, p.text, "\n".join(q.text for q in under), p, *under)
    return out


def _below(p: Piece, rows: list[_Row], k: int, used: set[int], taken: set[int], typed: bool = False) -> list[Piece]:
    """What stands right under a label: a number, an amount or a day (typed), or lines one under the other."""
    got: list[Piece] = []
    y, size = rows[k].y, rows[k].size
    for r in rows[k + 1:k + 8]:
        if y - r.y > (APART if typed else APART * 0.75) * max(size, r.size) or r.n in used:
            break
        q = next((q for q in r.pieces if abs(q.x0 - p.x0) <= 2 * NEAR or typed and _near(p, q)), None)
        if q is None:
            if any(_over(p, q) for q in r.pieces):
                break
            continue
        if typed:
            return [q] if _typed(q.text) and id(q) not in taken else []
        if id(q) in taken or q.text.rstrip().endswith(":") or _PAIR.fullmatch(q.text):
            break
        got.append(q)
        y, size = r.y, r.size
    return got


# ------------------------------------------------------------------------------------------------- arithmetic

def _amounts(t: Table, role: str) -> list[dict[int, tuple[float, float]]]:
    return [{k: v for k, c in enumerate(cells) if c and _NUMBERISH.fullmatch(c) and not _DAY.fullmatch(c) and (v := sheets._amount(_plain(c))) is not None}
            for _n, cells, r in t.rows if r == role]


def _plain(c: str) -> str:
    return re.sub(r"(?i)\s*(?:/\s*\w{2,5}|hrs?\.?|hours?|USD|EUR|GBP|INR|CR|DR)$", "", c).strip()


def number(c: str) -> float | None:
    """The amount a value is, when it is nothing else ("$1,200.00"); None for words, days and codes."""
    c = one_line(c)
    got = sheets._amount(_plain(c)) if _NUMBERISH.fullmatch(c) and not _DAY.fullmatch(c) else None
    return None if got is None else got[0]


def _figure(v: float) -> str:
    return f"{v:,.2f}".rstrip("0").rstrip(".") if v == round(v) else f"{v:,.2f}"


def check(t: Table, fields: list[Field]) -> str:
    """What arithmetic says of a table: the products along its rows, and its rows against the total written under them (in the table or beside it on
    the page). "" when there is nothing to hold it against."""
    data = _amounts(t, "data")
    said = []
    width = len(t.header)
    for a, b, c in ((a, b, c) for c in range(width - 1, 1, -1) for b in range(c - 1, 0, -1) for a in range(b)):
        full = [r for r in data if a in r and b in r and c in r]
        good = [r for r in full if abs(r[a][0] * r[b][0] - r[c][0]) <= r[c][1] + abs(r[a][0]) * r[b][1] + abs(r[b][0]) * r[a][1] + 0.011]
        if good and len(good) * 2 > len(full) and any(r[a][0] not in (0, 1) and r[b][0] not in (0, 1) for r in good):
            names = [f'"{one_line(t.header[k])}"' for k in (a, b, c)]
            said.append(f"{names[2]} is {names[0]} x {names[1]} in {'every row' if len(good) == len(full) else f'{len(good)} of {len(full)} rows'}")
            break
    totals = _amounts(t, "summary")
    beside = {round(v[0], 2) for f in fields if sheets._total_words(f.label) and (v := sheets._amount(_plain(f.value))) is not None}
    for k in range(width - 1, 0, -1):
        have = [r[k] for r in data if k in r]
        if not have or len(have) < 2 and re.fullmatch(r"Column \d+", t.header[k]):
            continue                        # one figure under no name that a total elsewhere happens to equal is no proof
        whole = sum(v for v, _h in have)
        slack = 0.011 + sum(h for _v, h in have) * 0.02
        said_total = [r[k][0] for r in totals if k in r]
        if any(abs(v - whole) <= slack for v in said_total) or (not said_total and any(abs(v - whole) <= slack for v in beside) and len({v for v, _h in have} | {0}) > 1):
            said.append(f'the rows of "{one_line(t.header[k])}" add up to the total written, {_figure(whole)}')
            break
        if said_total and len(have) > 0:
            said.append(f'the rows of "{one_line(t.header[k])}" add up to {_figure(whole)}, the total written says {_figure(said_total[-1])}: not settled')
            break
    return "; ".join(said)


def one_line(s: str) -> str:
    return " ".join(s.split())


# ------------------------------------------------------------------------------------------------- the page and the file

def read_page(got: pdfpage.Page, page: int, before: Table | None = None) -> tuple[list[Table], list[Field]]:
    """The tables and the fields of one page. before: the last table of the page before, which may go on here."""
    rows = _rows(got)
    tables: list[Table] = []
    pairs: list[tuple[int, str, str]] = []
    done: set[int] = set()
    for g in _grids(got):
        inside = [r for r in rows if r.n not in done and _in_grid(r, g)]
        inside = [_Row(r.n, r.y, r.size, [p for p in r.pieces if g.xs[0] - NEAR < (p.x0 + p.x1) / 2 < g.xs[-1] + NEAR]) for r in inside]
        if len(inside) < 2:
            continue
        found, form = _table(inside, page, g, got.across, _above(rows, inside[0]))
        if found or form:
            top = min((t.header_row or t.rows[0][0] for t in found), default=0)       # what stands over its heading is read by itself
            done |= {r.n for r in inside if r.n >= top}
            tables += found
            pairs += form
    for block in _blocks([r for r in rows if r.n not in done]):
        found, form = _table(block, page, None, got.across, _above(rows, block[0]))
        tables += found
        pairs += form
        done |= {n for n, _l, _v in form}
    tables.sort(key=lambda t: t.rows[0][0])
    if tables and before is not None:
        _go_on(before, tables[0])
    used = done | {n for t in tables for n, _c, role in t.rows if role in ("data", "header")}
    for t in tables:                    # and the lines a record of several goes on over
        got = [(n, role) for n, _c, role in t.rows]
        used |= {n for (a, role), (b, _r) in zip(got, got[1:]) if role in ("data", "header") for n in range(a, b)}
    pairs += _fields(rows, used)
    pairs += [(n, *pair) for t in tables for n, cells, role in t.rows if role == "summary" and (pair := _total_pair(cells))]
    own: dict[int, set[tuple[int, str]]] = {}               # what a table says itself proves nothing of it
    for t in tables:
        t.check = check(t, [])
        rows_of = [(n, c) for n, c, role in t.rows if role == "data"]
        if len(rows_of) == 1 and t.header_row and " x " not in t.check and not any(role == "summary" for _n, _c, role in t.rows):
            # one line of values under its names ("INVOICE # | DATE | TOTAL DUE"): each is said once by the document
            said = [(rows_of[0][0], h, v) for h, v in zip(t.header, rows_of[0][1]) if v and not re.fullmatch(r"Column \d+", h)]
            own[id(t)] = {(n, one_line(h).strip(" :")) for n, h, _v in said}
            pairs += said
    fields, seen = [], set()
    for n, label, value in sorted(pairs, key=lambda p: p[0]):
        label, value = one_line(label).strip(" :"), value.strip()[:MAX_VALUE]
        if _label(label) and _says(value) and (n, label, value) not in seen and len(fields) < MAX_FIELDS:
            seen.add((n, label, value))
            fields.append(Field(page, n, label, value))
    for t in tables:
        t.check = check(t, [f for f in fields if (f.line, f.label) not in own.get(id(t), ())])
    return tables, fields


def _total_pair(cells: list[str]) -> tuple[str, str] | None:
    """A total's label with its last number: the words nearest before it ("Phone # | 555-0100 | Balance Due | $310" is no phone of $310)."""
    at = next((k for k in range(len(cells) - 1, -1, -1) if _typed(cells[k])), None)
    value = cells[at] if at is not None else ""
    label = next((c for c in reversed(cells[:at or 0]) if c and _named(c)), "")
    return (label, value) if label and value else None


def _above(rows: list[_Row], first: _Row) -> str:
    """The line right over a table that is one piece of words: its title."""
    k = next((k for k, r in enumerate(rows) if r.n == first.n), 0)
    if k and len(rows[k - 1].pieces) == 1 and rows[k - 1].y - first.y <= 3.5 * first.size:
        text = rows[k - 1].pieces[0].text.strip()
        return text if _named(text) and not _PAIR.fullmatch(text) else ""
    return ""


def _go_on(before: Table, t: Table) -> None:
    """A table at the top of a page with no heading, its columns where those of the last table of the page before stood, goes on from it."""
    if t.header_row or len(t.places) != len(before.places) or not all(
            min(a[1], b[1]) - max(a[0], b[0]) > 0 for a, b in zip(t.places, before.places)):
        return
    t.header = list(before.header)
    t.note = "; ".join(x for x in [*(n for n in t.note.split("; ") if n and n != NO_HEADER), f"{HEADED} {before.page}"])


def read(path: Path, on_page: Callable[[int, int], None] | None = None, max_pages: int = MAX_PAGES) -> Book:
    """The tables and fields of a PDF file. Never raises for a bad file."""
    book = Book()
    try:
        from pypdf import PdfReader
        with open(path, "rb") as fh:
            reader = PdfReader(fh)
            if reader.is_encrypted and not reader.decrypt(""):
                return Book("locked", "password")
            book.pages_total = len(reader.pages)
            last: Table | None = None
            for i in range(min(book.pages_total, max_pages)):
                try:
                    got = pdfpage.read(reader.pages[i])
                    tables, fields = read_page(got, i + 1, last)
                except pdfpage.Unplaced:
                    book.unplaced += 1
                    last = None
                    continue
                finally:
                    book.pages = i + 1
                book.tables += tables
                book.fields += fields
                last = tables[-1] if tables else None
                if on_page:
                    on_page(i + 1, book.pages_total)
    except MemoryError:
        return Book("too_large", "memory", book.tables, book.fields, book.pages, book.pages_total)
    except Exception:       # noqa: BLE001 - damaged, or locked in a way not read here: the text reader says why
        return Book("failed", "damaged", book.tables, book.fields, book.pages, book.pages_total)
    if not book.tables and not book.fields:
        book.status = "empty"
    elif book.pages < book.pages_total:
        book.status, book.note = "truncated", f"pages:{book.pages_total - book.pages}"
    return book


def to_json(book: Book) -> dict:
    return {"status": book.status, "note": book.note, "pages": book.pages, "pages_total": book.pages_total, "unplaced": book.unplaced,
            "tables": [[t.page, t.title, t.header, t.header_row, t.rows, t.note, t.check] for t in book.tables],
            "fields": [[f.page, f.line, f.label, f.value] for f in book.fields]}


def from_json(d: dict) -> Book:
    return Book(str(d["status"])[:20], str(d["note"])[:40],
                [Table(int(p), str(title), [str(h) for h in header], int(hr), [(int(n), [str(c) for c in cells], str(role)) for n, cells, role in rows],
                       [], str(note), str(chk)) for p, title, header, hr, rows, note, chk in d["tables"]],
                [Field(int(p), int(n), str(label), str(value)) for p, n, label, value in d["fields"]],
                int(d["pages"]), int(d["pages_total"]), int(d["unplaced"]))


__all__ = ["Book", "to_json", "from_json", "Field", "Table", "check", "read", "read_page", "number", "MAX_PAGES", "NO_HEADER", "TWO_IN_ONE"]
