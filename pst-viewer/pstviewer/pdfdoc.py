"""A small PDF writer for Ask's downloads, laid out like a clean document: the question as the title, the answer's
words (headings, paragraphs with bold, bulleted and numbered lists, quotes), every table where it stands (a real
table: a shaded header repeated on each page, light borders, cells that wrap and are never cut), then the Sources.
Plain Python, no extra package.

Pages are US Letter with 0.75 in margins: portrait, or landscape when a table has more than six columns or would not
fit. Every page prints on the Letter paper an office printer holds: a table too wide even for landscape gets smaller
text (never below 6.5 pt), never larger paper.

The text uses PDF's built-in Helvetica in the Windows-1252 character set, which every PDF reader has, so nothing is
embedded. A character outside that set is drawn as its nearest look-alike (a no-break hyphen as "-", "₹" as "Rs.");
one with none (Greek, Cyrillic, CJK, Indic scripts, emoji) is shown as "?" (unshown() counts them, so a caller can
say so); the Excel, Word and CSV downloads keep every character.

Every row is drawn, however long the table: each page is compressed as soon as it is full, a table's rows are
measured one at a time as they are drawn, and a table given as LazyRows is made a row at a time too, so memory
stays a page's worth plus the file. A row taller than a page goes on over the next
page (its header repeated), never cut. A Figure (a chart) is drawn as vector paths and text."""
from __future__ import annotations

import bisect
import itertools
import math
import re
import time
import zlib
from array import array
from dataclasses import dataclass, field
from typing import Callable

# ------------------------------------------------------------------------------------------------ what a file holds


@dataclass
class Para:
    """Words of the answer: kind "p" (a paragraph), "h" (a heading, its level), "li" (a list item, its depth and its
    marker: "-" for a bullet, "3." for a number), "quote" or "code" (a code block: its lines exactly as written, in
    a fixed-width font). runs: (text, bold) pieces; a "\\n" in them is a line break. A "note" is a short grey line
    (a table cut for this file)."""
    runs: list[tuple[str, bool]]
    kind: str = "p"
    level: int = 2
    depth: int = 0
    marker: str = ""

    @property
    def text(self) -> str:
        return "".join(t for t, _ in self.runs)


class LazyRows:
    """A long table's rows of cell texts, made as they are drawn rather than held: make() is a fresh pass of (row,
    extra) pairs (extra: the row's fills, {column: (r, g, b)}, or None), count how many it gives.

    Reading rows[r] moves forward through one pass, keeping the last WINDOW rows (a step further back starts a new
    pass); its first HEAD rows are kept once read (the layout is measured on them), so memory stays a page's worth
    however long the table. A pass that gives fewer rows than counted leaves the missing rows blank and sets made
    (the rows that pass gave), so the writer's count can say the file came out short."""
    WINDOW = 2_048
    HEAD = 400

    def __init__(self, make: Callable, count: int):
        self._make, self._count = make, count
        self._it = None
        self._pos = 0
        self._kept: dict[int, tuple] = {}
        self._head: list | None = None
        self.made: int | None = None            # set when a pass gave other than `count` rows

    def __len__(self) -> int:
        return self._count

    def pairs(self):
        """A fresh pass of (row, extra), exactly `count` of them (a short pass padded with blank rows)."""
        n = 0
        for item in self._make():
            if n == self._count:
                if self.made is None:
                    self.made = n + 1                     # more than counted
                return
            yield item
            n += 1
        if n < self._count:
            self.made = n if self.made is None else min(self.made, n)
            for _ in range(self._count - n):
                yield [], None

    def __iter__(self):
        return (row for row, _ in self.pairs())

    def _item(self, r: int) -> tuple:
        if r < 0:
            r += self._count
        if not 0 <= r < self._count:
            raise IndexError(r)
        hit = self._kept.get(r)
        if hit is not None:
            return hit
        if self._it is None or r < self._pos:
            self._it, self._pos = self.pairs(), 0
            self._kept.clear()
        while self._pos <= r:
            self._kept[self._pos] = next(self._it)
            self._kept.pop(self._pos - self.WINDOW, None)
            self._pos += 1
        return self._kept[r]

    def __getitem__(self, k):
        if isinstance(k, slice):
            start, stop, step = k.indices(self._count)
            if start == 0 and step == 1 and stop <= self.HEAD:
                if self._head is None:
                    self._head = [row for row, _ in itertools.islice(self.pairs(), self.HEAD)]
                return self._head[:stop]
            return list(itertools.islice(iter(self), start, stop, step))
        return self._item(k)[0]

    def extra(self, r: int):
        return self._item(r)[1]

    def shade(self, r: int, c: int):
        """A cell's fill, from its row's extra: a Grid's shade."""
        fills = self._item(r)[1]
        return fills.get(c) if fills else None


@dataclass
class Grid:
    """A table: its column headings and rows of cell texts (a list, or LazyRows made as they are drawn). align:
    "center" (S.No), "right" (numbers) or "left" per column; muted: the (row, column) cells shown in grey (a value
    not read yet)."""
    columns: list[str]
    rows: list[list[str]] | LazyRows
    align: list[str] = field(default_factory=list)
    muted: set = field(default_factory=set)
    title: str = ""
    groups: list[int] | array = field(default_factory=list)   # a table as records: each record's first row
    shade: Callable | None = None                     # shade(row, column) -> (r, g, b) fill of a cell, or None
    strong: set = field(default_factory=set)          # rows in bold on a light band (totals, subtotals)
    tally: list = field(default_factory=lambda: [0])  # rows of the table drawn whole (a records layout counts
    #                                                   each record once)

    def alignment(self, i: int) -> str:
        return self.align[i] if i < len(self.align) else "left"

    def group_of(self, r: int) -> int:
        """Which record row r belongs to (each row is one when the table is not records)."""
        if not self.groups:
            return r
        return bisect.bisect_right(self.groups, r) - 1

    def is_start(self, r: int) -> bool:
        """Is row r the first of its record (every row is, when the table is not records)?"""
        if not self.groups:
            return True
        k = bisect.bisect_left(self.groups, r)
        return k < len(self.groups) and self.groups[k] == r

    def is_end(self, r: int) -> bool:
        """Is row r the last of its record (every row is, when the table is not records)?"""
        return r == len(self.rows) - 1 or self.is_start(r + 1)

    def record_end(self, r: int) -> int:
        """The row after the record that row r is in."""
        k = bisect.bisect_right(self.groups, r)
        return self.groups[k] if k < len(self.groups) else len(self.rows)


RECORD_COLUMNS = ["Field", "Value"]


def records(g: Grid) -> Grid:
    """A table too wide for the page as records: one group of rows per row of it, S.No on the first of them, then
    each column's name and its value (a blank value left out), so nothing is set in tiny type or cut."""
    sno = bool(g.columns) and g.alignment(0) == "center"
    first = 1 if sno else 0
    if isinstance(g.rows, LazyRows):
        return _lazy_records(g, sno, first)
    rows: list[list[str]] = []
    muted: set = set()
    groups: list[int] = []
    origin: list[tuple[int, int]] = []          # each record row: the table's (row, column) it shows
    strong: set = set()
    for r, row in enumerate(g.rows):
        groups.append(len(rows))
        for rec, i in _record_rows(g, sno, first, r, row):
            rows.append(rec)
            origin.append((r, i))
            if (r, i) in g.muted:
                muted.add((len(rows) - 1, 2))
        if r in g.strong:
            strong.update(range(groups[-1], len(rows)))
    shade = None
    if g.shade is not None:
        base = g.shade

        def shade(rr: int, c: int):
            orow, ocol = origin[rr]
            return base(orow, ocol) if c == 2 and ocol >= 0 else None
    return Grid([g.columns[0] if sno else "S.No"] + RECORD_COLUMNS, rows, ["center", "left", "left"], muted,
                g.title, groups, shade, strong, g.tally)


def _record_rows(g: Grid, sno: bool, first: int, r: int, row: list):
    """Row r of a table as its record's rows: (S.No or "", column name, value, the table's column shown)."""
    number = str(row[0]) if sno and row else str(r + 1)
    out = 0
    for i in range(first, len(g.columns)):
        value = row[i] if i < len(row) else ""
        if value is None or not str(value).strip():
            continue
        yield [number if not out else "", g.columns[i], str(value)], i
        out += 1
    if not out:
        yield [number, "", ""], -1              # every value blank: its number still shows


def _lazy_records(g: Grid, sno: bool, first: int) -> Grid:
    """records() of a table whose rows are made as they are drawn: one pass finds where each record starts (an
    array of numbers, not the rows), then the record rows are made as they are drawn too."""
    src: LazyRows = g.rows
    groups = array("q")
    muted: set = set()
    strong: set = set()
    n = 0
    for r, row in enumerate(src):
        groups.append(n)
        for _rec, i in _record_rows(g, sno, first, r, row):
            if (r, i) in g.muted:
                muted.add((n, 2))
            n += 1
        if r in g.strong:
            strong.update(range(groups[-1], n))
    own_shade = g.shade is not None and getattr(g.shade, "__self__", None) is src

    def make():
        for r, (row, fills) in enumerate(src.pairs()):
            for rec, i in _record_rows(g, sno, first, r, row):
                if i < 0 or g.shade is None:
                    fill = None
                else:
                    fill = (fills or {}).get(i) if own_shade else g.shade(r, i)
                yield rec, ({2: fill} if fill else None)

    rows = LazyRows(make, n)
    return Grid([g.columns[0] if sno else "S.No"] + RECORD_COLUMNS, rows, ["center", "left", "left"], muted,
                g.title, groups, rows.shade if g.shade is not None else None, strong, g.tally)


@dataclass
class Figure:
    """A drawing (a chart): primitives laid out in a box `width` by `height` points, origin at its top left
    (charts.scene). chart: the chart it draws (Word draws it natively)."""
    width: float
    height: float
    prims: list
    title: str = ""
    chart: object = None


# ------------------------------------------------------------------------------------------------ measures

LETTER = (612.0, 792.0)
# landscape Letter only: Legal or Tabloid paper is shrunk or cropped by a printer loaded with Letter, so a table too
# wide for it gets smaller text instead
LANDSCAPES = ((792.0, 612.0),)
PAGE_W, PAGE_H = LANDSCAPES[0]           # landscape Letter (kept for callers that ask what a wide page is)
PAGE_SIZES = LANDSCAPES
PORTRAIT_MAX_COLUMNS = 6                 # a table with more columns goes on a landscape page
MARGIN = 54.0                            # 0.75 in
FOOT = 24.0                              # room under the text for the page number
MIN_SIZE = 6.5                           # table text is never set smaller than this
RECORDS_BELOW = 7.0                      # a table that needs smaller text than this to fit is laid out as records
SHORT_CELL = 18                          # a value this short is never wrapped: "(908) 555-0157", "Jun 17, 2024"
LONG_PIECE = 120.0                       # a long value's widest unbreakable piece is given at most this much width
WHOLE_WORD = 170.0                       # a word ("<kenji.halvorsen@freemail.test>") is kept whole up to this wide
NOT_STATED = "Not stated"                # never written by the downloads (kept for the web page's gap style)
_BREAK_AFTER = "@./-_"                   # where a word too long for its column may break: "ravi.kumar@" | "x.test"
# " - " between words ("Submission - Bianca Holtz - Java"): the dash stays at the end of its line, so a line never
# starts with "- Java", which reads as a bullet point
_DASH = re.compile(r" ([-\u2013\u2014]) ")
NBSP = "\u00a0"

TITLE_SIZE = 17.0
H2_SIZE = 13.5
H3_SIZE = 11.5
TEXT_SIZE = 10.5
BODY_SIZE = 9.0                          # table text
HEAD_SIZE = 9.0                          # table headings
META_SIZE = 9.0
NOTE_SIZE = 8.5
FOOT_SIZE = 8.0
LEADING = 1.35                           # line height of the words
CELL_LEADING = 1.3                       # line height in a table cell
CELL_PAD = 6.0                           # left and right inside a cell
CELL_PAD_Y = 4.0                         # top and bottom inside a cell
PARA_AFTER = 8.0
HEAD_BEFORE = 16.0
HEAD_AFTER = 6.0
ITEM_AFTER = 4.0
CODE_SIZE = 9.0                          # a code block's lines (Courier)
CODE_PAD = 6.0                           # room around them on their grey band
CODE_FILL = (0.957, 0.965, 0.973)
TABLE_GAP = 12.0                         # before and after a table
INDENT = 18.0                            # a list item under another
MARK_W = 16.0                            # a list item's marker, before its words
BULLET_SCALE = 1.5                       # a bullet drawn this much larger than the words beside it
MAX_PAGES = 0                            # when above 0: a document longer than this is cut, its last page says so

# colours (r, g, b)
INK = (0.11, 0.14, 0.18)
GREY = (0.42, 0.46, 0.51)
RULE = (0.78, 0.81, 0.85)
HEAD_FILL = (0.906, 0.929, 0.957)
ZEBRA = (0.973, 0.979, 0.987)

# Character widths of Helvetica and Helvetica-Bold (Adobe's AFM metrics, 1/1000 em) for ASCII 32 to 126;
# other characters use the width of their nearest ASCII look-alike or 556. Oblique fonts are as wide as upright.
_W = {
    "F1": [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556,
           556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278,
           500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469,
           556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500,
           278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584],
    "F2": [278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556,
           556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278,
           556, 722, 611, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584,
           556, 333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611, 611, 611, 389, 556,
           333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584],
}
_W["F3"] = _W["F1"]                      # Helvetica-Oblique
_W["F4"] = _W["F2"]                      # Helvetica-BoldOblique
_W["F5"] = [600] * 95                    # Courier: a code block's lines, every letter as wide
_EXTRA = {NBSP: 278, "•": 350, "–": 556, "—": 1000, "…": 1000, "‘": 222, "’": 222, "“": 333, "”": 333}
# characters Windows-1252 lacks that the AI writes (gpt-oss dates as "2024‑07‑15" with no-break hyphens, a minus
# sign, thin spaces): their nearest look-alike it has, never "?"
_FOLD = str.maketrans({"\u00a0": " ", "\t": " ", "\r": " ",
                       "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2043": "-", "\u2212": "-", "\ufe63": "-",
                       "\uff0d": "-", "\u2015": "—",
                       "\u2000": " ", "\u2001": " ", "\u2002": " ", "\u2003": " ", "\u2004": " ", "\u2005": " ",
                       "\u2006": " ", "\u2007": " ", "\u2008": " ", "\u2009": " ", "\u200a": " ", "\u202f": " ",
                       "\u205f": " ", "\u3000": " ",
                       "\u200b": "", "\u200c": "", "\u200d": "", "\u2060": "", "\ufeff": "",
                       "\u2032": "'", "\u2033": '"', "\u2035": "'", "\u201b": "'", "\u201f": '"',
                       "\u2024": ".", "\u2027": "-", "\u2044": "/", "\u2215": "/", "\u2217": "*",
                       "\u2264": "<=", "\u2265": ">=", "\u2260": "!=", "\u2192": "->", "\u2190": "<-",
                       "\u21d2": "=>", "\u2248": "~", "\u2713": "v", "\u2714": "v", "\u2717": "x", "\u2718": "x",
                       # currency signs the built-in fonts lack, as their usual letters
                       "\u20b9": "Rs.", "\u20a8": "Rs", "\u20a9": "KRW ", "\u20bd": "RUB ", "\u20ba": "TRY ",
                       "\u20b1": "PHP ", "\u20aa": "ILS ", "\u20ab": "VND ", "\u20b4": "UAH ", "\u20a6": "NGN ",
                       "\u0e3f": "THB ", "\u20b8": "KZT ", "\u20bf": "BTC "})
_CP1252_OK: dict[str, bool] = {}


def _has_cp1252(ch: str) -> bool:
    ok = _CP1252_OK.get(ch)
    if ok is None:
        try:
            ch.encode("cp1252")
            ok = True
        except UnicodeEncodeError:
            ok = False
        _CP1252_OK[ch] = ok
    return ok


def _fold(text: str) -> str:
    """Text as the built-in fonts (Windows-1252) can show it: a character they lack as its nearest look-alike
    (_FOLD, else its plain form: "ﬁ" as "fi", "①" as "1"), "?" only when there is none."""
    import unicodedata
    out = []
    for ch in str(text).translate(_FOLD):
        if ord(ch) < 128 or _has_cp1252(ch):
            out.append(ch)
            continue
        plain = unicodedata.normalize("NFKD", ch)
        plain = "".join(c for c in plain if not unicodedata.combining(c))
        out.append(plain if plain and all(_has_cp1252(c) for c in plain) else ch)
    return "".join(out)


def unshown(text) -> int:
    """How many characters of `text` the built-in fonts cannot draw, not even as a look-alike: each is shown as "?"
    (Greek, Cyrillic, CJK, Indic scripts, emoji)."""
    s = str(text)
    if s.isascii():
        return 0
    return sum(1 for ch in _fold(s) if ord(ch) >= 128 and ch != NBSP and not _has_cp1252(ch) and ch.isprintable())


def _char_width(font: str, ch: str) -> int:
    o = ord(ch)
    if 32 <= o <= 126:
        return _W[font][o - 32]
    if ch in _EXTRA:
        return _EXTRA[ch]
    import unicodedata
    base = unicodedata.normalize("NFKD", ch)[:1]
    if base and 32 <= ord(base) <= 126:
        return _W[font][ord(base) - 32]
    return 556


def text_width(text: str, font: str = "F1", size: float = BODY_SIZE) -> float:
    return sum(_char_width(font, c) for c in text) * size / 1000.0


def _clean(text) -> str:
    """One line of text as the built-in fonts can show it."""
    s = "" if text is None else str(text)
    s = _fold(s).replace("\n", " ")
    return "".join(c if c.isprintable() else " " for c in s)


def _glue(text: str) -> str:
    """A dash between words joined to the word before it with a no-break space (drawn as a space)."""
    return _DASH.sub(NBSP + r"\1 ", text)


def _encode(text: str) -> bytes:
    raw = _fold(text).replace(NBSP, " ").encode("cp1252", errors="replace")   # a glued dash's space is a space
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _pieces(word: str) -> list[str]:
    """A word cut where it breaks cleanly, after @ . / - _ ("ravi.kumar@", "freemail.", "test")."""
    out, cur = [], ""
    for ch in word:
        cur += ch
        if ch in _BREAK_AFTER:
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def _split_word(w: str, width: float, font: str, size: float, room: float) -> list[str]:
    """A word wider than `width` as pieces: the first fits in `room`, each other in `width`; it breaks after
    @ . / - _ where it can, and only a piece still too wide is cut between letters."""
    out, cur, limit = [], "", room
    for piece in _pieces(w):
        if text_width(cur + piece, font, size) <= limit:
            cur += piece
            continue
        if cur:
            out.append(cur)
            cur, limit = "", width
        if len(piece) > 1 and text_width(piece, font, size) > limit:
            parts = _cut_letters(piece, font, size, limit, width)
            out += parts[:-1]
            piece, limit = parts[-1], width
        cur = piece
    if cur:
        out.append(cur)
    return out


def _cut_letters(piece: str, font: str, size: float, first: float, width: float) -> list[str]:
    """A piece too wide for a line, cut between letters in one pass (a 40,000-letter value takes no longer than
    its length): the first part fits `first`, each other `width`, each at least one letter."""
    scale = size / 1000.0
    out, start, used, limit = [], 0, 0.0, first
    for i, ch in enumerate(piece):
        w = _char_width(font, ch) * scale
        if used + w > limit and i > start:
            out.append(piece[start:i])
            start, used, limit = i, 0.0, width
        used += w
    out.append(piece[start:])
    return out


def wrap(text: str, width: float, font: str = "F1", size: float = BODY_SIZE, max_lines: int = 0) -> list[str]:
    """Lines of at most `width` points. A word wider than that breaks after @ . / - _ where it can ("ravi.kumar@"
    over "freemail.test"), and only a piece still too wide is cut between letters. With max_lines, the last line
    ends in "..."."""
    lines: list[str] = []
    cur = ""
    for w in (x for x in _glue(_clean(text)).split(" ") if x):
        trial = f"{cur} {w}" if cur else w
        if text_width(trial, font, size) <= width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
            cur = ""
        if text_width(w, font, size) <= width:
            cur = w
            continue
        parts = _split_word(w, width, font, size, width)
        lines += parts[:-1]
        cur = parts[-1] if parts else ""
    if cur:
        lines.append(cur)
    if max_lines and len(lines) > max_lines:
        last = lines[max_lines - 1]
        while last and text_width(last + "...", font, size) > width:
            last = last[:-1]
        lines = lines[:max_lines - 1] + [last.rstrip() + "..."]
    return lines or [""]


def wrap_runs(runs: list[tuple[str, str]], width: float, size: float) -> list[list[tuple[str, str]]]:
    """Words in several fonts ((text, font) pieces: "Here are the " plain, "latest emails" bold) as lines of at most
    `width` points, each a list of (text, font) pieces. A "\\n" starts a new line; a piece glued to the word before
    it ("**Bold**,") never breaks from it."""
    lines: list[list[tuple[str, str]]] = []
    for para in _split_lines(runs):
        # words: each a list of (text, font) pieces glued together, with whether a space comes before it
        words: list[tuple[bool, list[tuple[str, str]]]] = []
        gap = False
        for text, font in para:
            k = 0
            for tok in _tokens(_glue(_clean(text))):
                if tok == " ":
                    gap = True
                    continue
                if words and not gap and k == 0 and words[-1][1]:
                    words[-1][1].append((tok, font))
                else:
                    words.append((gap, [(tok, font)]))
                gap = False
                k += 1
        line: list[tuple[str, str]] = []
        used = 0.0
        for gap, pieces in words:
            w = sum(text_width(t, f, size) for t, f in pieces)
            space = text_width(" ", pieces[0][1], size) if line and gap else 0.0
            if used + space + w <= width:
                if space:
                    line.append((" ", pieces[0][1]))
                line += pieces
                used += space + w
                continue
            if line:
                lines.append(line)
                line, used = [], 0.0
            if w <= width:
                line, used = list(pieces), w
                continue
            for t, f in pieces:                       # a word wider than the line: cut where it can
                for part in _split_word(t, width, f, size, width - used):
                    pw = text_width(part, f, size)
                    if line and used + pw > width:
                        lines.append(line)
                        line, used = [], 0.0
                    line.append((part, f))
                    used += pw
        lines.append(line)
    return [_merge(x) for x in lines] or [[]]


def _split_lines(runs: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    out: list[list[tuple[str, str]]] = [[]]
    for text, font in runs:
        for k, part in enumerate(str(text).split("\n")):
            if k:
                out.append([])
            if part:
                out[-1].append((part, font))
    return out


def _tokens(text: str) -> list[str]:
    out, cur = [], ""
    for ch in text:
        if ch == " ":
            if cur:
                out.append(cur)
                cur = ""
            if not out or out[-1] != " ":
                out.append(" ")
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out


def _merge(line: list[tuple[str, str]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for t, f in line:
        if out and out[-1][1] == f:
            out[-1] = (out[-1][0] + t, f)
        else:
            out.append((t, f))
    return out


# ------------------------------------------------------------------------------------------------ table layout

def _sample(rows: list[list[str]], i: int) -> list[str]:
    return [_clean(r[i]) if i < len(r) else "" for r in rows[:400]]


def column_widths(columns: list[str], rows: list[list[str]], total: float, size: float = BODY_SIZE,
                  head: float = HEAD_SIZE, *, squeeze: bool = True, fill: bool = False) -> list[float] | None:
    """Widths for a table no wider than `total`. No column is narrower than its heading's longest word, its short
    values ("Jun 17, 2024") or its long values' widest unbreakable piece (capped), so nothing is cut in the middle of
    a word. A table that needs less than `total` keeps its own width (fill: it is spread over `total`). When the
    least widths alone are wider than `total`: None, or with `squeeze` every width shrunk to fit.

    The room is shared out where it saves the most lines (_balance), so the rows stay evenly tall: a subject never
    runs to four short lines beside a column with room to spare, nor every email address to two."""
    return _layout(columns, rows, total, size, head, squeeze=squeeze, fill=fill)[0]


def _measures(columns: list[str], rows: list[list[str]], size: float, head: float
              ) -> tuple[list[float], list[float], list[float]]:
    """Per column: the width that sets its longest value on one line (want, at most 250 pt), the least it may
    have (least) and the least that keeps an email address or a file name whole (whole); padding included."""
    want, least, whole = [], [], []
    for i, c in enumerate(columns):
        sample = _sample(rows, i)
        longest = max([text_width(x, "F1", size) for x in sample] + [text_width(_clean(c), "F2", head)])
        need = [text_width(w, "F2", head) for w in _clean(c).split()] + [10.0]
        widest: list[float] = []                       # each long cell's widest word ("<kenji@freemail.test>")
        for x in sample:
            if len(x) <= SHORT_CELL:
                need.append(text_width(x, "F1", size))
            else:
                parts = [w for w in _glue(x).split(" ") if w]
                need.extend(min(LONG_PIECE, max(text_width(piece, "F1", size) for piece in _pieces(w)))
                            for w in parts)
                widest.append(min(WHOLE_WORD, max(text_width(w, "F1", size) for w in parts)) if parts else 0.0)
        widest.sort()
        typical = widest[min(len(widest) - 1, int(len(widest) * WHOLE_SHARE))] if widest else 0.0
        want.append(min(longest, 250.0) + 2 * CELL_PAD + 1.0)
        least.append(max(need) + 2 * CELL_PAD + 1.0)     # + 1: rounding must never push a value onto two lines
        whole.append(max(max(need), typical) + 2 * CELL_PAD + 1.0)
    return want, least, whole


def _fits(columns: list[str], rows: list[list[str]], total: float, size: float = BODY_SIZE) -> bool:
    """Does a table fit `total` points at this text size without a word cut?"""
    return not columns or sum(_measures(columns, rows, size, size)[1]) <= total


def _layout(columns: list[str], rows: list[list[str]], total: float, size: float = BODY_SIZE,
            head: float = HEAD_SIZE, *, squeeze: bool = True, fill: bool = False
            ) -> tuple[list[float] | None, float]:
    """column_widths, and how many lines the rows then take (their cost: see _balance)."""
    if not columns:
        return [], 0.0
    want, least, whole = _measures(columns, rows, size, head)
    if sum(least) > total:
        if not squeeze:
            return None, 0.0
        return [w * total / sum(least) for w in least], float("inf")
    if sum(want) <= total:
        if not fill:
            return want, float(len(rows))
        extra = (total - sum(want)) / len(want)
        return [w + extra for w in want], float(len(rows))
    # an email address or a file name kept whole on its line when there is room for that; and when keeping them
    # whole costs more lines elsewhere than it saves, not
    kept = [max(a, b) for a, b in zip(least, whole, strict=True)]
    words = _word_widths(len(columns), rows, size)
    best = None
    for floor in ([kept, least] if sum(kept) <= total else [least]):
        widths, cost = _balance(floor, want, total, words, text_width(" ", "F1", size))
        if best is None or cost < best[1] - 1e-9:
            best = (widths, cost)
    return _spread(best[0], want, total), best[1]


WHOLE_SHARE = 0.95                       # the addresses and file names kept whole: all but the rarest long ones
BALANCE_ROWS = 150                       # rows the column widths are balanced on (a longer table: its first rows)
SECOND = 0.25                            # each cell's own extra lines, beside its row's height, in what a layout costs


def _word_widths(n: int, rows: list[list[str]], size: float) -> list[list[list[float]]]:
    """Each sampled cell's words, as their widths: [column][row] -> [width of each word]."""
    return [[[text_width(w, "F1", size) for w in _glue(x).split(" ") if w] for x in _sample(rows[:BALANCE_ROWS], i)]
            for i in range(n)]


def _count_lines(words: list[float], space: float, inner: float) -> int:
    """Lines a cell's words take in `inner` points, wrapped as wrap() does (a word too wide is cut over lines)."""
    lines, used = 1, 0.0
    for w in words:
        if used and used + space + w <= inner:
            used += space + w
            continue
        if used:
            lines, used = lines + 1, 0.0
        if w <= inner:
            used = w
        else:
            extra = int(w // max(inner, 1.0))
            lines += extra
            used = w - extra * inner
    return lines


def _balance(floor: list[float], want: list[float], total: float, words: list, space: float
             ) -> tuple[list[float], float]:
    """Widths from `floor` up to `want`, the room shared out where it saves the most lines: again and again the
    column (and how much wider) that takes the most lines off the rows for the points it costs. What a layout costs:
    each row's height in lines, and a little (SECOND) for every extra line of each cell, so two columns that both
    make a row tall are widened one after the other. Returns the widths and that cost."""
    n = len(floor)
    widths = list(floor)
    nrows = len(words[0]) if words else 0
    if not nrows:
        return widths, 0.0
    room = total - sum(widths)
    step = max(1.5, room / 48)
    memo: dict[tuple[int, int], list[int]] = {}

    def col_lines(i: int, k: int) -> list[int]:
        """Column i's lines per row at floor + k steps (or its want)."""
        if (i, k) not in memo:
            w = min(want[i], floor[i] + k * step) if k >= 0 else want[i]
            memo[(i, k)] = [_count_lines(words[i][r], space, w - 2 * CELL_PAD) for r in range(nrows)]
        return memo[(i, k)]

    steps = [0] * n
    lines = [col_lines(i, 0) for i in range(n)]

    def cost(cols: list[list[int]]) -> float:
        return sum(max(c[r] for c in cols) + SECOND * sum(c[r] - 1 for c in cols) for r in range(nrows))

    now = cost(lines)
    while room >= 1.0:
        best = None
        for i in range(n):
            if widths[i] >= want[i] - 0.01:
                continue
            for mult in (1, 2, 4, 8, 16, 32):
                k = steps[i] + mult
                w = min(want[i], floor[i] + k * step)
                delta = w - widths[i]
                if delta > room + 1e-9:
                    break
                trial = lines[:i] + [col_lines(i, k)] + lines[i + 1:]
                gain = now - cost(trial)
                if gain > 1e-9 and (best is None or gain / delta > best[0]):
                    best = (gain / delta, i, k, w, gain)
                if w >= want[i] - 0.01:
                    break
        if best is None:
            break
        _, i, k, w, gain = best
        room -= w - widths[i]
        widths[i], steps[i] = w, k
        lines[i] = col_lines(i, k)
        now -= gain
    return widths, now


def _spread(need: list[float], want: list[float], total: float) -> list[float]:
    """need, with the room left over given to the columns that want more than that (in proportion)."""
    more = [max(0.0, w - n) for w, n in zip(want, need, strict=True)]
    room = total - sum(need)
    if room <= 0 or not sum(more):
        return need
    return [n + room * m / sum(more) for n, m in zip(need, more, strict=True)]


def too_wide(g: Grid) -> bool:
    """Is a table too wide for landscape Letter even in RECORDS_BELOW-point text (without cutting its words)?"""
    return (not g.groups and len(g.columns) > len(RECORD_COLUMNS) + 1 and
            not _fits(g.columns, g.rows, LANDSCAPES[0][0] - 2 * MARGIN, RECORDS_BELOW))


def prepare(blocks: list) -> list:
    """The blocks as the PDF and Word files lay them out: a table too wide for the page as records."""
    return [records(b) if isinstance(b, Grid) and too_wide(b) else b for b in blocks]


def page_for(grids: list[Grid]) -> tuple[float, float]:
    """The paper every page of a document is set on: portrait Letter, else (a table of more than six columns, or
    one that does not fit) landscape Letter."""
    if all(len(g.columns) <= PORTRAIT_MAX_COLUMNS and _fits(g.columns, g.rows, LETTER[0] - 2 * MARGIN)
           for g in grids):
        return LETTER
    return LANDSCAPES[0]


COMPACT_MIN = 7.5                        # text is made up to a point smaller for a neater table, never below this
TALL = 2                                 # ... so that no row takes more lines than this, words kept whole


def _tallest(g: Grid, widths: list[float], size: float) -> int:
    """The most lines a row of the table takes at these widths (its first BALANCE_ROWS rows)."""
    space = text_width(" ", "F1", size)
    words = _word_widths(len(g.columns), g.rows, size)
    n = len(words[0]) if words else 0
    return max([max(_count_lines(words[i][r], space, w - 2 * CELL_PAD) for i, w in enumerate(widths))
                for r in range(n)] or [1])


def grid_layout(g: Grid, total: float) -> tuple[float, list[float]]:
    """(text size, column widths) of a table on a page `total` points wide: the usual size when it fits, else
    smaller text (never below MIN_SIZE), else its words are cut to fit. Up to a point smaller still (never under
    COMPACT_MIN) when only that keeps its email addresses and file names whole and its rows at most TALL lines
    ("partner04@benchnet0." over "test", or a subject over three lines beside a column that cannot give room)."""
    cache = g.__dict__.setdefault("_layouts", {})
    if total in cache:
        return cache[total]
    size = BODY_SIZE
    while size > MIN_SIZE and not _fits(g.columns, g.rows, total, size):
        size = max(MIN_SIZE, size - 0.5)
    if not _fits(g.columns, g.rows, total, size):
        cache[total] = (MIN_SIZE, column_widths(g.columns, g.rows, total, MIN_SIZE, MIN_SIZE) or [])
        return cache[total]
    tries = [size] + [x for x in (size - 0.5, size - 1.0) if x >= COMPACT_MIN]
    made = []
    for s in tries:
        widths = column_widths(g.columns, g.rows, total, s, s, squeeze=False) or []
        whole = _whole_fits(g.columns, g.rows, total, s)
        made.append((s, widths, whole))
        if whole and _tallest(g, widths, s) <= TALL:
            cache[total] = (s, widths)
            return cache[total]
    pick = next((m for m in made if m[2]), made[0])
    cache[total] = (pick[0], pick[1])
    return cache[total]


def _whole_fits(columns: list[str], rows: list[list[str]], total: float, size: float) -> bool:
    """At this size, does each column have room for its email addresses and file names whole (all but the rarest
    long ones)?"""
    _, least, whole = _measures(columns, rows, size, size)
    return sum(max(a, b) for a, b in zip(least, whole, strict=True)) <= total


def grid_height(g: Grid, total: float, limit: float = 0) -> float:
    """About how tall (points) a table is on a page `total` points wide, header included. Stops counting once past
    `limit` (when given)."""
    size, widths = grid_layout(g, total)
    if not widths:
        return 0.0
    lead = size * CELL_LEADING
    height = max(len(wrap(c, w - 2 * CELL_PAD, "F2", size)) for c, w in zip(g.columns, widths)) * lead
    height += 2 * CELL_PAD_Y + 2
    for row in g.rows:
        lines = max(len(wrap(row[i] if i < len(row) else "", w - 2 * CELL_PAD, "F1", size))
                    for i, w in enumerate(widths))
        height += lines * lead + 2 * CELL_PAD_Y
        if limit and height > limit:
            break
    return height


def _fit(columns: list[str], rows: list[list[str]]) -> tuple[float, float, float, list[float]]:
    """(page width, page height, text size, column widths) for a document holding one table."""
    g = Grid(columns, rows)
    pw, ph = page_for([g])
    size, widths = grid_layout(g, pw - 2 * MARGIN)
    return pw, ph, size, widths


# ------------------------------------------------------------------------------------------------ drawing

@dataclass
class _Page:
    ops: list[str] = field(default_factory=list)
    stream: bytes | None = None             # its drawing, compressed once the page is full

    def seal(self) -> None:
        """The page is full: compress what is drawn on it and let the text of its operators go."""
        if self.stream is None:
            self.stream = zlib.compress(self.data())
            self.ops = []

    def text(self, x: float, y: float, s: str, font: str = "F1", size: float = TEXT_SIZE,
             color: tuple = INK) -> None:
        if not s:
            return
        self.ops.append(f"BT /{font} {size:.2f} Tf {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} rg "
                        f"{x:.2f} {y:.2f} Td (")
        self.ops.append(_encode(s).decode("latin-1"))
        self.ops.append(") Tj ET\n")

    def rect(self, x: float, y: float, w: float, h: float, color: tuple) -> None:
        self.ops.append(f"{color[0]:.3f} {color[1]:.3f} {color[2]:.3f} rg {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f\n")

    def line(self, x1: float, y1: float, x2: float, y2: float, color: tuple = RULE, width: float = 0.5) -> None:
        self.ops.append(f"{color[0]:.3f} {color[1]:.3f} {color[2]:.3f} RG {width:.2f} w "
                        f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S\n")

    def data(self) -> bytes:
        return "".join(self.ops).encode("latin-1")

    # -------------------------------------------------------------------------- figures
    def path(self, pts: list[tuple[float, float]], closed: bool) -> None:
        self.ops.append(f"{pts[0][0]:.2f} {pts[0][1]:.2f} m " + " ".join(f"{x:.2f} {y:.2f} l" for x, y in pts[1:])
                        + (" h" if closed else "") + "\n")

    def curve(self, x1: float, y1: float, x2: float, y2: float, x3: float, y3: float) -> None:
        self.ops.append(f"{x1:.2f} {y1:.2f} {x2:.2f} {y2:.2f} {x3:.2f} {y3:.2f} c\n")

    def fill_color(self, color: tuple) -> None:
        self.ops.append(f"{color[0]:.3f} {color[1]:.3f} {color[2]:.3f} rg\n")

    def stroke_color(self, color: tuple, width: float) -> None:
        self.ops.append(f"{color[0]:.3f} {color[1]:.3f} {color[2]:.3f} RG {width:.2f} w 1 J 1 j\n")

    def text_at(self, x: float, y: float, s: str, font: str, size: float, color: tuple, angle: float = 0) -> None:
        """Text at (x, y), turned `angle` degrees (counter-clockwise)."""
        if not s:
            return
        a = math.radians(angle)
        c, n = math.cos(a), math.sin(a)
        self.ops.append(f"BT /{font} {size:.2f} Tf {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} rg "
                        f"{c:.4f} {n:.4f} {-n:.4f} {c:.4f} {x:.2f} {y:.2f} Tm (")
        self.ops.append(_encode(s).decode("latin-1"))
        self.ops.append(") Tj ET\n")


def _fonts(bold: bool, italic: bool = False) -> str:
    return ("F4" if bold else "F3") if italic else ("F2" if bold else "F1")


class _Writer:
    def __init__(self, page_w: float, page_h: float):
        self.pw, self.ph = page_w, page_h
        self.width = page_w - 2 * MARGIN
        self.bottom = MARGIN + FOOT
        self.pages: list[_Page] = []
        self.cut = False
        self.new_page()

    def new_page(self) -> bool:
        if MAX_PAGES and len(self.pages) >= MAX_PAGES:
            self.cut = True
            return False
        if self.pages:
            self.pages[-1].seal()
        self.page = _Page()
        self.pages.append(self.page)
        self.y = self.ph - MARGIN
        self.fresh = True                  # nothing drawn on this page yet: no space before the first block
        return True

    def room(self, h: float) -> bool:
        """Is there room for `h` more points on this page (a new page when not)? False: the document is cut."""
        if self.y - h >= self.bottom:
            return True
        return self.new_page()

    def space(self, h: float) -> None:
        if not self.fresh:
            self.y -= h

    # -------------------------------------------------------------------------- words
    def title(self, text: str) -> None:
        for ln in wrap(text, self.width, "F2", TITLE_SIZE):
            self.y -= TITLE_SIZE * 1.25
            self.page.text(MARGIN, self.y, ln, "F2", TITLE_SIZE)
        self.y -= 9                       # clear of the letters' tails ("g", "y")
        self.page.line(MARGIN, self.y, MARGIN + self.width, self.y, RULE, 0.75)
        self.y -= 16
        self.fresh = False

    def para(self, p: Para, prev: str | None, nxt: str | None, keep: float = 0.0) -> None:
        """A block of words. keep: the height of what comes under a heading that must stay on its page with it
        (a small table whole, or a table's header and first rows)."""
        kind = p.kind
        if kind == "h":
            size = H2_SIZE if p.level <= 2 else H3_SIZE
            self.space(HEAD_BEFORE)
            runs = [(t, "F2") for t, _ in p.runs]
            lines = wrap_runs(runs, self.width, size)
            lead = size * 1.25
            # a heading never ends a page: it keeps the first lines (or the table) under it
            if not self.room(len(lines) * lead + HEAD_AFTER + (keep or TEXT_SIZE * LEADING * 2)):
                return
            for ln in lines:
                self.y -= lead
                self._line(MARGIN, ln, size)
            self.y -= HEAD_AFTER
            self.fresh = False
            return
        if kind == "code":
            self.code(p.text)
            return
        size = NOTE_SIZE if kind == "note" else TEXT_SIZE
        italic = kind in ("quote", "note")
        color = GREY if kind in ("quote", "note") else INK
        x = MARGIN
        if kind == "li":
            x += INDENT * p.depth
            text_x = x + MARK_W
        elif kind == "quote":
            text_x = x + 14
        else:
            text_x = x
        runs = [(t, _fonts(b, italic)) for t, b in p.runs]
        lines = wrap_runs(runs, MARGIN + self.width - text_x, size)
        lead = size * LEADING
        if kind == "li" and prev == "li":
            pass                               # the item above already left ITEM_AFTER
        elif kind == "note":
            self.space(2)
        for k, ln in enumerate(lines):
            if not self.room(lead):
                return
            top = self.y
            self.y -= lead
            base = self.y + (lead - size) / 2 + size * 0.22
            if kind == "li" and k == 0:
                mark = "•" if p.marker in ("", "-") and p.depth == 0 else "–" if p.marker in ("", "-") else p.marker
                if mark == "•":
                    # Helvetica's bullet is small at text size: drawn larger, its middle at the middle of the
                    # lower-case letters beside it (the glyph's middle is 0.33 of its size above its baseline)
                    big = size * BULLET_SCALE
                    self.page.text(x, base + size * 0.27 - big * 0.33, mark, "F1", big, color)
                else:
                    self.page.text(x, base, mark, "F1", size, color)
            if kind == "quote":
                self.page.line(MARGIN + 3, top, MARGIN + 3, self.y, RULE, 2.0)
            self._line(text_x, ln, size, color, base)
            self.fresh = False
        self.y -= ITEM_AFTER if kind == "li" and nxt == "li" else PARA_AFTER

    def code(self, text: str) -> None:
        """A code block: its lines exactly as written (indents kept) in Courier on a light grey band; a line too
        long for the page goes on under itself, never cut."""
        size = CODE_SIZE
        lead = size * 1.35
        per = max(8, int((self.width - 2 * CODE_PAD) / (0.6 * size)))
        lines: list[str] = []
        for raw in _fold(str(text).replace("\t", "    ")).split("\n"):
            raw = "".join(c if c.isprintable() else " " for c in raw).rstrip()
            lines += [raw[k:k + per] for k in range(0, len(raw), per)] or [""]
        self.space(2)
        pad = CODE_PAD / 2
        page = None
        for k, ln in enumerate(lines):
            last = k == len(lines) - 1
            if not self.room(lead + pad * (2 if page is None or last else 1)):
                return
            if page is not self.page:           # the band starts (again, on a new page) with room above it
                page = self.page
                self.page.rect(MARGIN, self.y - pad, self.width, pad, CODE_FILL)
                self.y -= pad
            # the band behind this line (and the room under the last), drawn before its words
            self.page.rect(MARGIN, self.y - lead - (pad if last else 0), self.width, lead + (pad if last else 0),
                           CODE_FILL)
            self.y -= lead
            self.page.text(MARGIN + CODE_PAD, self.y + (lead - size) / 2 + size * 0.22, ln, "F5", size, INK)
            self.fresh = False
        self.y -= pad + PARA_AFTER

    def _line(self, x: float, line: list[tuple[str, str]], size: float, color: tuple = INK,
              base: float | None = None) -> None:
        y = self.y + size * 0.345 if base is None else base
        for text, font in line:
            self.page.text(x, y, text, font, size, color)
            x += text_width(text, font, size)

    # -------------------------------------------------------------------------- tables
    def _measure(self, g: Grid) -> dict:
        """A table's layout: its text size, column widths and header; its rows are measured as they are drawn."""
        size, widths = grid_layout(g, self.width)
        lead = size * CELL_LEADING
        head = [wrap(c, w - 2 * CELL_PAD, "F2", size) for c, w in zip(g.columns, widths, strict=True)]
        head_h = max(len(x) for x in head) * lead + 2 * CELL_PAD_Y + 2
        return {"size": size, "widths": widths, "lead": lead, "head": head, "head_h": head_h}

    @staticmethod
    def _cells(g: Grid, m: dict, r: int) -> tuple[list[list[str]], float]:
        """Row r's cells as wrapped lines (every line: a long value goes on over the page, never cut), and its
        height. A total row is measured in bold."""
        row = g.rows[r]
        font = "F2" if r in g.strong else "F1"
        cells = [wrap(row[i] if i < len(row) else "", w - 2 * CELL_PAD, font, m["size"])
                 for i, w in enumerate(m["widths"])]
        return cells, max(len(c) for c in cells) * m["lead"] + 2 * CELL_PAD_Y

    def keep(self, g: Grid) -> float:
        """What of a table must stay with the heading above it: all of it when it fits on a page, else its header
        and first three rows."""
        if not g.columns:
            return 0.0
        m = self._measure(g)
        limit = (self.ph - 2 * MARGIN - FOOT) * 0.8
        whole = m["head_h"] + TABLE_GAP
        first3 = whole
        for r in range(len(g.rows)):
            whole += self._cells(g, m, r)[1]
            if r < 3:
                first3 = whole
            if whole > limit and r >= 2:
                return first3
        return whole

    def grid(self, g: Grid) -> None:
        if not g.columns:
            return
        m = self._measure(g)
        size, widths, lead, head, head_h = m["size"], m["widths"], m["lead"], m["head"], m["head_h"]
        pad_y = CELL_PAD_Y
        total_w = sum(widths)
        self.space(TABLE_GAP)
        # a table that fits on a page is never split; a longer one starts with its header and first rows together
        if not self.room(self.keep(g) - TABLE_GAP):
            return
        self.fresh = False

        def draw_head() -> None:
            top = self.y
            self.page.rect(MARGIN, top - head_h, total_w, head_h, HEAD_FILL)
            x = MARGIN
            for i, (lines, w) in enumerate(zip(head, widths, strict=True)):
                for k, ln in enumerate(lines):
                    base = top - pad_y - 1 - (k + 1) * lead + (lead - size) / 2 + size * 0.22
                    self._cell_text(ln, x, w, base, "F2", size, INK, g.alignment(i))
                x += w
            self.y = top - head_h
            self._rules(top, self.y, widths, dark=True)

        draw_head()
        page_room = self.ph - 2 * MARGIN - FOOT - head_h
        measured: dict[int, tuple] = {}            # rows measured ahead (a record kept whole, the next row)

        def cells_of(r: int) -> tuple:
            if r not in measured:
                measured[r] = self._cells(g, m, r)
            return measured[r]

        for r in range(len(g.rows)):
            cells, h = cells_of(r)
            if g.groups and r and g.is_start(r):
                # a short record stays on one page (a long one goes on over the page, never leaving it half empty)
                end = g.record_end(r)
                need = sum(cells_of(k)[1] for k in range(r, end)) if end - r <= 40 else page_room
                if self.y - need < self.bottom and need <= page_room * 0.4:
                    if not self.new_page():
                        return
                    draw_head()
            lines_total = max(len(c) for c in cells)
            lo = 0
            while lo < lines_total:
                broke = False
                room_lines = int((self.y - self.bottom - 2 * pad_y + 1e-6) // lead)
                if lo == 0 and h > self.y - self.bottom and h <= page_room:
                    room_lines = 0                    # a row that fits on a page is never split
                if room_lines < 1 or (lo == 0 and room_lines < min(3, lines_total) and self.y < self.ph - MARGIN
                                      - head_h - 1):
                    if not self.new_page():
                        return
                    draw_head()
                    broke = True
                    room_lines = int((self.y - self.bottom - 2 * pad_y + 1e-6) // lead)
                hi = min(lines_total, lo + max(1, room_lines))
                part_h = (hi - lo) * lead + 2 * pad_y
                top = self.y
                strong = r in g.strong
                if strong:
                    self.page.rect(MARGIN, top - part_h, total_w, part_h, TOTAL_FILL)
                elif g.group_of(r) % 2 == 1:
                    self.page.rect(MARGIN, top - part_h, total_w, part_h, ZEBRA)
                if g.shade is not None:
                    x = MARGIN
                    for i, w in enumerate(widths):
                        fill = g.shade(r, i)
                        if fill:
                            self.page.rect(x, top - part_h, w, part_h, fill)
                        x += w
                if (broke or lo) and g.groups and not g.is_start(r) and widths:
                    # a record that goes on over the page: its number again, in grey, at the top of the new page
                    number = g.rows[g.groups[g.group_of(r)]][0]
                    base = top - pad_y - lead + (lead - size) / 2 + size * 0.22
                    self._cell_text(str(number), MARGIN, widths[0], base, "F1", size, GREY, g.alignment(0))
                x = MARGIN
                for i, (lines, w) in enumerate(zip(cells, widths, strict=True)):
                    muted = (r, i) in g.muted
                    font, color = ("F3", GREY) if muted else ("F2" if strong else "F1", INK)
                    for k, ln in enumerate(lines[lo:hi]):
                        base = top - pad_y - (k + 1) * lead + (lead - size) / 2 + size * 0.22
                        self._cell_text(ln, x, w, base, font, size, color, g.alignment(i))
                    x += w
                self.y = top - part_h
                lo = hi
                if lo < lines_total:
                    self._rules(top, self.y, widths, under=True)
                    if not self.new_page():
                        return
                    draw_head()
                    continue
                # a record's rows are one block: no line between them, only under its last
                nxt_h = cells_of(r + 1)[1] if r + 1 < len(g.rows) else 0.0
                last_here = r + 1 < len(g.rows) and self.y - nxt_h < self.bottom
                self._rules(top, self.y, widths, under=not g.groups or g.is_end(r) or last_here)
            measured.pop(r, None)
            if not g.groups or g.is_end(r):
                g.tally[0] += 1
        if not g.rows:
            self.y -= TEXT_SIZE * LEADING
            self.page.text(MARGIN + CELL_PAD, self.y + 3, "No rows.", "F3", BODY_SIZE, GREY)
        self.y -= TABLE_GAP

    # -------------------------------------------------------------------------- figures
    def figure(self, f: Figure) -> None:
        """A chart, its paths and words drawn as vectors; scaled down to the page when wider or taller."""
        scale = min(1.0, self.width / f.width if f.width else 1.0,
                    (self.ph - 2 * MARGIN - FOOT) / f.height if f.height else 1.0)
        h = f.height * scale
        self.space(TABLE_GAP)
        if not self.room(h):
            return
        top, left = self.y, MARGIN
        p = self.page

        def pt(x: float, y: float) -> tuple[float, float]:
            return left + x * scale, top - y * scale

        for prim in f.prims:
            kind = prim[0]
            if kind == "rect":
                _, x, y, w, hh, fill, end = prim
                p.fill_color(_rgb(fill))
                p.path([pt(a, b) for a, b in _bar_outline(x, y, w, hh, end)], True)
                p.ops.append("f\n")
            elif kind == "line":
                _, x1, y1, x2, y2, color, width = prim
                p.stroke_color(_rgb(color), width * scale)
                p.path([pt(x1, y1), pt(x2, y2)], False)
                p.ops.append("S\n")
            elif kind == "poly":
                _, pts, fill, stroke, width, closed = prim
                if len(pts) < 2:
                    continue
                if fill:
                    p.fill_color(_rgb(fill))
                    p.path([pt(a, b) for a, b in pts], True)
                    p.ops.append("f\n")
                if stroke:
                    p.stroke_color(_rgb(stroke), width * scale)
                    p.path([pt(a, b) for a, b in pts], closed)
                    p.ops.append("S\n")
            elif kind == "circle":
                _, cx, cy, r, fill, ring, ring_w = prim
                p.fill_color(_rgb(fill))
                p.stroke_color(_rgb(ring), ring_w * scale)
                _circle(p, *pt(cx, cy), r * scale)
                p.ops.append("B\n")
            elif kind == "wedge":
                _, cx, cy, r, a0, a1, fill = prim
                p.fill_color(_rgb(fill))
                _wedge(p, *pt(cx, cy), r * scale, a0, a1)
                p.ops.append("f\n")
            elif kind == "text":
                _, x, y, text, size, color, anchor, bold, angle = prim
                font = "F2" if bold else "F1"
                size *= scale
                w = text_width(_clean(text), font, size)
                shift = w / 2 if anchor == "middle" else w if anchor == "end" else 0.0
                a = math.radians(angle)
                bx, by = pt(x, y)
                # angle is clockwise in the drawing (y down): counter-clockwise on the page
                p.text_at(bx - shift * math.cos(a), by + shift * math.sin(a), _clean(text), font, size,
                          _rgb(color), -angle)
        self.y = top - h
        self.fresh = False
        self.y -= 6.0

    def _cell_text(self, s: str, x: float, w: float, base: float, font: str, size: float, color: tuple,
                   align: str) -> None:
        if align == "right":
            x = x + w - CELL_PAD - text_width(s, font, size)
        elif align == "center":
            x = x + (w - text_width(s, font, size)) / 2
        else:
            x = x + CELL_PAD
        self.page.text(x, base, s, font, size, color)

    def _rules(self, top: float, bottom: float, widths: list[float], dark: bool = False, under: bool = True) -> None:
        """A row's borders: the line under it, its sides and the lines between its columns."""
        total = sum(widths)
        if under:
            self.page.line(MARGIN, bottom, MARGIN + total, bottom, (0.62, 0.66, 0.71) if dark else RULE,
                           0.6 if dark else 0.5)
        if dark:
            self.page.line(MARGIN, top, MARGIN + total, top, (0.62, 0.66, 0.71), 0.6)
        x = MARGIN
        self.page.line(x, top, x, bottom)
        for w in widths:
            x += w
            self.page.line(x, top, x, bottom)

    def finish(self, title: str) -> bytes:
        total = len(self.pages)
        if self.pages:
            self.pages[-1].seal()
        for n, p in enumerate(self.pages, 1):
            foot = f"Page {n} of {total}"
            if self.cut and n == total:
                foot = "The rest did not fit in this file; the Excel file has all of it.   " + foot
            p.text(self.pw - MARGIN - text_width(foot, "F1", FOOT_SIZE), MARGIN - 6, foot, "F1", FOOT_SIZE, GREY)
        return _assemble(self.pages, title, self.pw, self.ph)


def render(title: str | None, blocks: list) -> bytes:
    """The PDF as bytes: the title, then each block (a Para or a Grid) in order."""
    blocks = prepare(blocks)
    grids = [b for b in blocks if isinstance(b, Grid)]
    pw, ph = page_for(grids)
    w = _Writer(pw, ph)
    if title is not None:           # None: a file of data alone, with nothing on top
        w.title(title or "Answer")
    kinds = [b.kind if isinstance(b, Para) else "table" for b in blocks]
    for k, b in enumerate(blocks):
        if w.cut:
            break
        if isinstance(b, Grid):
            w.grid(b)
        elif isinstance(b, Figure):
            w.figure(b)
        else:
            nxt = blocks[k + 1] if k + 1 < len(blocks) else None
            keep = (w.keep(nxt) if isinstance(nxt, Grid) else nxt.height + TABLE_GAP if isinstance(nxt, Figure)
                    else 0.0) if b.kind == "h" else 0.0
            w.para(b, kinds[k - 1] if k else None, kinds[k + 1] if k + 1 < len(kinds) else None, keep)
    return w.finish("" if title is None else title or "Answer")


def build(title: str, meta: list[str] | None = None, columns: list[str] | None = None,
          rows: list[list[str]] | None = None, paragraphs: list[str] | None = None,
          appendix: list[str] | None = None, appendix_title: str = "Sources",
          after: list[str] | None = None) -> bytes:
    """A PDF of one table: the title, grey lines under it (meta), paragraphs, the table, paragraphs after it and
    an appendix of lines under its own heading."""
    blocks: list = [Para([(m, False)], "note") for m in meta or []]
    blocks += [_para_of(p) for p in paragraphs or []]
    if columns:
        blocks.append(Grid(list(columns), [[str(x) for x in r] for r in rows or []]))
    blocks += [_para_of(p) for p in after or []]
    if appendix:
        blocks.append(Para([(appendix_title, True)], "h", level=2))
        blocks += [Para([(x, False)]) for x in appendix]
    return render(title, blocks)


def _para_of(p) -> Para:
    if isinstance(p, Para):
        return p
    kind = getattr(p, "kind", "p")
    text = str(getattr(p, "body", "") or p) if kind == "li" else str(p)
    return Para([(text, kind == "h")], kind, level=int(getattr(p, "level", 2) or 2),
                depth=int(getattr(p, "depth", 0) or 0), marker=str(getattr(p, "marker", "") or ""))


TOTAL_FILL = (0.945, 0.957, 0.973)


def _rgb(color) -> tuple:
    if isinstance(color, tuple):
        return color
    h = str(color).lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


_K = 0.5523                              # a quarter circle as a cubic curve


def _bar_outline(x: float, y: float, w: float, h: float, end: str | None) -> list[tuple[float, float]]:
    """A bar's outline as points (y down), its data end's corners rounded (a few points per corner)."""
    r = min(2.5, w / 2, h / 2) if end else 0.0
    if r <= 0.3:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]

    def arc(cx: float, cy: float, a0: float) -> list[tuple[float, float]]:
        return [(cx + r * math.cos(math.radians(a0 + d)), cy + r * math.sin(math.radians(a0 + d)))
                for d in (0, 30, 60, 90)]
    if end == "top":
        return [(x, y + h)] + arc(x + r, y + r, 180) + arc(x + w - r, y + r, 270) + [(x + w, y + h)]
    if end == "bottom":
        return [(x, y)] + [(x + w, y)] + arc(x + w - r, y + h - r, 0) + arc(x + r, y + h - r, 90)
    if end == "right":
        return [(x, y)] + arc(x + w - r, y + r, 270) + arc(x + w - r, y + h - r, 0) + [(x, y + h)]
    return [(x + w, y)] + [(x + w, y + h)] + arc(x + r, y + h - r, 90) + arc(x + r, y + r, 180)


def _circle(p: _Page, cx: float, cy: float, r: float) -> None:
    k = _K * r
    p.ops.append(f"{cx + r:.2f} {cy:.2f} m\n")
    p.curve(cx + r, cy + k, cx + k, cy + r, cx, cy + r)
    p.curve(cx - k, cy + r, cx - r, cy + k, cx - r, cy)
    p.curve(cx - r, cy - k, cx - k, cy - r, cx, cy - r)
    p.curve(cx + k, cy - r, cx + r, cy - k, cx + r, cy)
    p.ops.append("h\n")


def _wedge(p: _Page, cx: float, cy: float, r: float, a0: float, a1: float) -> None:
    """A pie part from angle a0 to a1 (degrees clockwise from 12 o'clock) on the page (y up)."""
    def at(a: float) -> tuple[float, float]:
        return cx + r * math.sin(math.radians(a)), cy + r * math.cos(math.radians(a))
    if a1 - a0 >= 359.99:
        _circle(p, cx, cy, r)
        return
    p.ops.append(f"{cx:.2f} {cy:.2f} m {at(a0)[0]:.2f} {at(a0)[1]:.2f} l\n")
    steps = max(1, math.ceil((a1 - a0) / 90))
    d = (a1 - a0) / steps
    for k in range(steps):
        s, e = a0 + k * d, a0 + (k + 1) * d
        alpha = 4 / 3 * math.tan(math.radians(e - s) / 4)
        (x0, y0), (x3, y3) = at(s), at(e)
        # tangents (clockwise on the page)
        t0 = (math.cos(math.radians(s)), -math.sin(math.radians(s)))
        t3 = (math.cos(math.radians(e)), -math.sin(math.radians(e)))
        p.curve(x0 + alpha * r * t0[0], y0 + alpha * r * t0[1], x3 - alpha * r * t3[0], y3 - alpha * r * t3[1],
                x3, y3)
    p.ops.append("h\n")


def _assemble(pages: list[_Page], title: str, page_w: float, page_h: float) -> bytes:
    """The file: each object written straight into it as it is made, a page's compressed drawing let go once it is
    in, so a long table's PDF is held about twice over (the file, and its final copy), not once per step."""
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    count = [0]

    def number() -> int:
        count[0] += 1
        return count[0]

    def put(k: int, *body: bytes) -> int:
        offsets[k] = len(out)
        out.extend(b"%d 0 obj\n" % k)
        for b in body:
            out.extend(b)
        out.extend(b"\nendobj\n")
        return k

    catalog, tree = number(), number()          # written last, once the pages are known
    fonts = {name: put(number(), f"<< /Type /Font /Subtype /Type1 /BaseFont /{base} /Encoding /WinAnsiEncoding >>"
                       .encode())
             for name, base in (("F1", "Helvetica"), ("F2", "Helvetica-Bold"), ("F3", "Helvetica-Oblique"),
                                ("F4", "Helvetica-BoldOblique"), ("F5", "Courier"))}
    res = " ".join(f"/{k} {v} 0 R" for k, v in fonts.items())
    kids = []
    for p in pages:
        # a page compressed when it was full has its footer (added after) in a second stream
        streams = ([p.stream] if p.stream is not None else []) + ([zlib.compress(p.data())] if p.ops else [])
        p.stream, p.ops = b"", []
        contents = []
        for stream in streams or [zlib.compress(b"")]:
            contents.append(put(number(), b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream), stream,
                                b"\nendstream"))
        del streams
        ref = (f"{contents[0]} 0 R" if len(contents) == 1 else "[" + " ".join(f"{c} 0 R" for c in contents) + "]")
        kids.append(put(number(), (f"<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 {page_w:.0f} {page_h:.0f}] "
                                   f"/Resources << /Font << {res} >> >> /Contents {ref} >>").encode()))
    put(catalog, f"<< /Type /Catalog /Pages {tree} 0 R >>".encode())
    put(tree, f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode())
    stamp = time.strftime("D:%Y%m%d%H%M%SZ", time.gmtime())
    info = put(number(), b"<< " + (b"/Title (" + _encode(_clean(title)[:200]) + b") " if title else b"") + b"/Producer (PST Viewer) /CreationDate ("
               + stamp.encode() + b") >>")
    xref = len(out)
    out += f"xref\n0 {count[0] + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(b"%010d 00000 n \n" % offsets[k] for k in range(1, count[0] + 1))
    out += (f"trailer\n<< /Size {count[0] + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n"
            "%%EOF\n").encode()
    return bytes(out)
