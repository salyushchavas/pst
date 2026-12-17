"""A small Excel (.xlsx) writer that lays a sheet out like a document: a title, paragraphs and headings across the
width of the tables under them, and real tables (a bold shaded header, thin borders, padded cells, numbers as
numbers, dates as dates, text that wraps), each separated from the next by one blank row of the same height. Row
heights follow the wrapped lines (measured in Calibri); a paragraph too long for one row (Excel's limit is 409 points)
is split over several. A table at the top of a sheet, or one asked to keep its header, keeps the header in view and
prints it on every page; a long such table under too many words for that gets a sheet of its own.

Text is always written as an inline string and never as a formula, so nothing from a mailbox can run in Excel.
Numbers, dates and true/false values are written as such, so columns sort and filter properly.
"""

from __future__ import annotations

import math
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
from xml.sax.saxutils import escape

MAX_CELL_UNITS = 32_767                  # Excel's limit, in UTF-16 code units
CUT_SUFFIX = "…(cut)"
MAX_ROWS = 1_048_576                     # rows in a sheet
MAX_DATA_ROWS = MAX_ROWS - 1             # rows below a header at the top of a sheet
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_SURROGATES = re.compile(r"[\ud800-\udfff]")
_BAD_SHEET = re.compile(r"[\[\]:*?/\\]")
_EPOCH = date(1899, 12, 30)              # Excel's day 0 (1900 date system, with its leap-year quirk built in)

# widths in characters, heights in points
MIN_W, MAX_W, SNO_W, SLACK = 8, 50, 7, 3
TEXT_W = 100                             # a sheet of words only: the width they are set in
TEXT_MIN = 90                            # words over narrower tables than this still get this much width
LINE = {11: 15.0, 12: 16.5, 13: 18.0, 16: 21.5}
ROW_H, HEAD_H, SPACE_H = 20.0, 26.0, 12.0
MAX_ROW_H = 409.0                        # the tallest row Excel allows
CELL_PAD_H = 6.0                         # a cell's room above and below its lines
HEAD_ROOM = 10.0                         # a heading's row: room above its words (they sit at its bottom)
FREEZE_MAX = 250.0                       # a table's header is kept in view when no more than this is above it
SPILL_ROWS = 20                          # a longer table whose header cannot be kept in view gets a sheet of its own

# Calibri's letters (Carlito's metrics, the same widths), 1/1000 em, for " " to "~": the lines a value takes in its
# cell are counted from these, so a row is as tall as its words and no taller
_CALIBRI = (226, 326, 401, 498, 507, 715, 682, 221, 303, 303, 498, 498, 250, 306, 252, 386, 507, 507, 507, 507, 507,
            507, 507, 507, 507, 507, 268, 268, 498, 498, 498, 463, 894, 579, 544, 533, 615, 488, 459, 631, 623, 252,
            319, 520, 420, 855, 646, 662, 517, 673, 543, 459, 487, 642, 567, 890, 519, 487, 468, 307, 386, 307, 498,
            498, 291, 479, 525, 423, 525, 498, 305, 471, 525, 229, 239, 455, 229, 799, 525, 527, 525, 525, 349, 391,
            335, 525, 452, 715, 433, 453, 395, 314, 460, 314, 498)
_CALIBRI_BOLD = (226, 326, 438, 498, 507, 729, 705, 233, 312, 312, 498, 498, 258, 306, 267, 430, 507, 507, 507, 507,
                 507, 507, 507, 507, 507, 507, 276, 276, 498, 498, 498, 463, 898, 606, 561, 529, 630, 488, 459, 637,
                 631, 267, 331, 547, 423, 874, 659, 676, 532, 686, 563, 473, 495, 653, 591, 906, 551, 520, 478, 325,
                 430, 325, 498, 498, 300, 494, 537, 418, 537, 503, 316, 474, 537, 246, 255, 480, 246, 813, 537, 538,
                 537, 537, 355, 399, 347, 537, 473, 745, 459, 474, 397, 344, 475, 344, 498)
DIGIT_PX = 7.0                           # the width of "0" in Calibri 11 on screen: a column 1 wide is this many pixels
INDENT_PX = 10.0                         # one level of indent: three spaces
SAFETY = 1.05                            # rather a line too many than one cut off (Excel on another screen, a Mac)

INK, GREY, RULE, HEAD_FILL = "FF1C232E", "FF6B7582", "FFC5CDD6", "FFE7EDF4"
CODE_FILL = "FFF4F6F8"                   # a code block's band
DATE_FMT, DATETIME_FMT = 164, 165
_BUILTIN_FMTS = {"0": 1, "0.00": 2, "#,##0": 3, "#,##0.00": 4}


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _clean(s: str) -> str:
    """Text Excel can hold: no lone surrogates or control characters, at most 32,767 UTF-16 code units."""
    s = _BAD_XML.sub("", _SURROGATES.sub("", s))
    if len(s) > MAX_CELL_UNITS // 2 and len(s.encode("utf-16-le")) // 2 > MAX_CELL_UNITS:
        room = MAX_CELL_UNITS - len(CUT_SUFFIX.encode("utf-16-le")) // 2
        cut = s[:room]
        while len(cut.encode("utf-16-le")) // 2 > room:
            cut = cut[:-1]
        s = cut + CUT_SUFFIX
    return s


def _sheet_name(name: str, used: set[str]) -> str:
    base = _BAD_SHEET.sub(" ", _SURROGATES.sub("", _BAD_XML.sub("", name or ""))).strip().strip("'")[:31].strip()
    base = base.strip("'") or "Sheet"
    if base.casefold() == "history":
        base = "History_"                # Excel reserves "History"
    out, i = base, 2
    while out.casefold() in used:
        suffix = f" ({i})"
        out = base[:31 - len(suffix)].rstrip() + suffix
        i += 1
    used.add(out.casefold())
    return out


def _serial(value: date) -> float:
    if isinstance(value, datetime):
        delta = value.replace(tzinfo=None) - datetime(1899, 12, 30)
        return delta.days + delta.seconds / 86400
    return float((value - _EPOCH).days)


# ------------------------------------------------------------------------------------------------ styles

class _Styles:
    """The workbook's fonts, fills, borders and cell formats, each added once as the sheets ask for it."""

    def __init__(self):
        self.fonts: list[str] = []
        self.fills = ['<fill><patternFill patternType="none"/></fill>', '<fill><patternFill patternType="gray125"/></fill>']
        self.borders = ["<border><left/><right/><top/><bottom/><diagonal/></border>"]
        self.xfs: list[str] = []
        self._ids: dict[tuple, int] = {}
        self.numfmts: dict[str, int] = {}     # number formats of our own ("0.0", "#,##0.000"), from 166
        self.font(11)                    # font 0, format 0: the workbook's default
        self.xf()

    def _add(self, items: list[str], xml: str) -> int:
        if xml not in items:
            items.append(xml)
        return items.index(xml)

    def font(self, size: int = 11, *, bold: bool = False, italic: bool = False, color: str = INK,
             mono: bool = False) -> int:
        name, family = ("Consolas", 3) if mono else ("Calibri", 2)
        return self._add(self.fonts, f'<font>{"<b/>" if bold else ""}{"<i/>" if italic else ""}<sz val="{size}"/>'
                                     f'<color rgb="{color}"/><name val="{name}"/><family val="{family}"/></font>')

    def number_format(self, code: str | None) -> int:
        """The id of a number format ("#,##0" for 1,250, "0.00" for 4.50); 0 (General) for None."""
        if not code:
            return 0
        if code in _BUILTIN_FMTS:
            return _BUILTIN_FMTS[code]
        return self.numfmts.setdefault(code, DATETIME_FMT + 1 + len(self.numfmts))

    def xf(self, *, size: int = 11, bold: bool = False, italic: bool = False, color: str = INK, fill: str = "",
           border: bool = False, fmt: int = 0, h: str = "left", v: str = "center", wrap: bool = False,
           indent: int = 0, mono: bool = False) -> int:
        key = (size, bold, italic, color, fill, border, fmt, h, v, wrap, indent, mono)
        if key in self._ids:
            return self._ids[key]
        font = self.font(size, bold=bold, italic=italic, color=color, mono=mono)
        fill_id = self._add(self.fills, f'<fill><patternFill patternType="solid"><fgColor rgb="{fill}"/>'
                                        '<bgColor indexed="64"/></patternFill></fill>') if fill else 0
        border_id = self._add(self.borders, "<border>" + "".join(
            f'<{k} style="thin"><color rgb="{RULE}"/></{k}>' for k in ("left", "right", "top", "bottom"))
            + "<diagonal/></border>") if border else 0
        align = f'<alignment horizontal="{h}" vertical="{v}"' + (' wrapText="1"' if wrap else "") + \
            (f' indent="{indent}"' if indent else "") + "/>"
        self.xfs.append(f'<xf numFmtId="{fmt}" fontId="{font}" fillId="{fill_id}" borderId="{border_id}" xfId="0" '
                        f'applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
                        f"{align}</xf>")
        self._ids[key] = len(self.xfs) - 1
        return self._ids[key]

    def xml(self) -> str:
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                # dates as "Jun 17, 2024": the same in every country, never "6/17/24" read as 17 June elsewhere
                f'<numFmts count="{2 + len(self.numfmts)}"><numFmt numFmtId="{DATE_FMT}" formatCode="mmm d, yyyy"/>'
                f'<numFmt numFmtId="{DATETIME_FMT}" formatCode="mmm d, yyyy h:mm"/>'
                + "".join(f'<numFmt numFmtId="{i}" formatCode="{escape(c, {chr(34): "&quot;"})}"/>'
                          for c, i in self.numfmts.items()) + "</numFmts>"
                f'<fonts count="{len(self.fonts)}">{"".join(self.fonts)}</fonts>'
                f'<fills count="{len(self.fills)}">{"".join(self.fills)}</fills>'
                f'<borders count="{len(self.borders)}">{"".join(self.borders)}</borders>'
                '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                f'<cellXfs count="{len(self.xfs)}">{"".join(self.xfs)}</cellXfs>'
                '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


# ------------------------------------------------------------------------------------------------ a sheet

@dataclass
class _Table:
    columns: list[str]
    rows: list[list]
    align: list[str]
    muted: set
    autofilter: bool
    formats: list = field(default_factory=list)
    keep_header: bool = False
    name: str = ""


@dataclass
class Sheet:
    """A sheet laid out like a document (title, words, tables), or holding one table from A1 (its header kept in
    view, sortable and filterable). Values: str, int, float, bool, date, datetime or None (an empty cell)."""
    name: str
    document: bool = False
    parts: list = field(default_factory=list)

    def title(self, text: str) -> None:
        self.parts.append(("title", text))

    def heading(self, text: str, level: int = 2) -> None:
        self.parts.append(("heading", text, level))

    def text(self, runs: list[tuple[str, bool]] | str, kind: str = "p", *, depth: int = 0, marker: str = "") -> None:
        """A paragraph ("p"), a list item ("li", with its marker and how deep it is), a quote or a short grey
        note. runs: (text, bold) pieces."""
        if isinstance(runs, str):
            runs = [(runs, False)]
        self.parts.append(("text", list(runs), kind, depth, marker))

    def table(self, columns: list[str], rows: list[list], align: list[str] | None = None, *,
              muted: set | None = None, autofilter: bool = False, formats: list | None = None,
              keep_header: bool = False, name: str = "") -> None:
        """A table: align "center" (S.No), "right" (numbers) or "left" per column; muted: (row, column) cells in
        grey italics (a value not read yet); formats: a number format per column ("#,##0", "0.00"; None: as
        written). keep_header: its header stays in view on screen and prints on every page, words above it or not
        (when what is above is too tall to keep in view, a long table also gets a sheet of its own, named name)."""
        self.parts.append(("table", _Table(list(columns), rows, list(align or []), set(muted or ()), autofilter,
                                           list(formats or []), keep_header, name)))


def _px(text: str, size: float = 11, bold: bool = False) -> float:
    """How wide `text` is on screen, in pixels, in Calibri."""
    widths = _CALIBRI_BOLD if bold else _CALIBRI
    units = 0
    for ch in text:
        o = ord(ch)
        units += widths[o - 32] if 32 <= o <= 126 else 1000 if o >= 0x2E80 else 520
    return units * size * 96 / 72 / 1000


def _text_len(value) -> int:
    """A value's width in characters (the width of "0"): its longest line, wide letters counted wider."""
    if isinstance(value, datetime):
        return 18
    if isinstance(value, date):
        return 12
    if isinstance(value, bool):
        return 5
    if isinstance(value, (int, float)):
        return len(f"{value:,}")
    return max((max(len(x), math.ceil(_px(x) / DIGIT_PX)) for x in str(value).split("\n")), default=0)


def _room(width: float, indent: int = 1) -> float:
    """The pixels a cell `width` characters wide has for its words: less its margins and its indent."""
    return max(20.0, DIGIT_PX * width - 6.0 - INDENT_PX * indent)


def _lines(text: str, width: float, size: float = 11, bold: bool = False, indent: int = 1) -> int:
    """Lines `text` takes in a cell `width` characters wide, words wrapped whole as Excel wraps them (a word longer
    than the line breaks over lines)."""
    room = _room(width, indent)
    space = _px(" ", size, bold)
    n = 0
    for para in str(text).split("\n"):
        used, k = 0.0, 1
        for w in para.split():
            wide = _px(w, size, bold) * SAFETY
            if used and used + space + wide > room:
                k, used = k + 1, 0.0
            if wide > room:
                k += int(wide // room)
                used = wide % room
            else:
                used += (space if used else 0.0) + wide
        n += k
    return max(1, n)


def _height(lines: int, size: float = 11, pad: float = CELL_PAD_H, least: float = ROW_H) -> float:
    return min(MAX_ROW_H, max(least, lines * LINE.get(int(size), size * 1.36) + pad))


def _pieces(runs: list[tuple[str, bool]], width: float, indent: int, size: float = 11) -> list[list[tuple[str, bool]]]:
    """A paragraph too long for one row (Excel's rows are at most 409 points tall) as pieces that each fit one:
    cut between sentences where it can, else between words. Most paragraphs are one piece."""
    most = int((MAX_ROW_H - CELL_PAD_H - 20) // LINE.get(int(size), 15.0))
    text = "".join(t for t, _ in runs)
    if _lines(text, width, size, indent=indent) <= most:
        return [runs]
    words: list[tuple[str, bool]] = []                 # each word with the space or line break after it
    for t, bold in runs:
        for piece in re.findall(r"\S+\s*|\s+", t):
            words.append((piece, bold))
    out: list[list[tuple[str, bool]]] = []
    cur: list[tuple[str, bool]] = []
    for w in words:
        trial = "".join(x for x, _ in cur) + w[0]
        if cur and _lines(trial.rstrip(), width, size, indent=indent) > most:
            # cut after the last sentence in the second half of the piece, else here
            ends = [k for k, (x, _) in enumerate(cur) if re.search(r"[.!?:;]\s*$", x)]
            cut = ends[-1] + 1 if ends and ends[-1] + 1 >= len(cur) // 2 else len(cur)
            out.append(cur[:cut])
            cur = cur[cut:]
        cur.append(w)
    if cur:
        out.append(cur)
    merged = []
    for piece in out:
        joined: list[tuple[str, bool]] = []
        for t, bold in piece:
            if joined and joined[-1][1] == bold:
                joined[-1] = (joined[-1][0] + t, bold)
            else:
                joined.append((t, bold))
        if joined:
            joined[-1] = (joined[-1][0].rstrip(), joined[-1][1])
        merged.append([x for x in joined if x[0]])
    return [p for p in merged if p]


class _Writer:
    def __init__(self, sheet: Sheet, styles: _Styles):
        self.s, self.st = sheet, styles
        self.rows: list[str] = []
        self.merges: list[str] = []
        self.r = 0
        self.above = 0.0                   # the height of the rows written so far
        self.freeze = 0                    # the header row kept in view
        self.titles = 0                    # the header row printed on every page
        self.unfrozen: list[_Table] = []   # tables whose header could not be kept in view
        self.filter = ""
        tables = [p[1] for p in sheet.parts if p[0] == "table"]
        self.widths = self._widths(tables)
        # the words are set across the widest table (at least TEXT_MIN characters wide: a narrower table leaves
        # the words a column of their own beside it)
        span = max((len(t.columns) for t in tables), default=0)
        total = sum(self.widths[:span])
        if sheet.document and total < TEXT_MIN:
            self.widths = self.widths[:span] + [TEXT_MIN - total if span else TEXT_W]
            span, total = span + 1, max(TEXT_MIN, total) if span else TEXT_W
        self.span, self.span_w = max(1, span), max(total, 1.0)

    @staticmethod
    def _widths(tables: list[_Table]) -> list[float]:
        """Each column as wide as its longest value plus SLACK (S.No narrow), within MIN_W and MAX_W; a sheet's
        tables share its columns, so each is as wide as the widest table needs it."""
        out: list[float] = []
        for t in tables:
            for i, head in enumerate(t.columns):
                if t.align[i:i + 1] == ["center"] and i == 0:
                    w = max(SNO_W, len(str(len(t.rows))) + 4, len(str(head)) + SLACK)
                else:
                    longest = max([math.ceil(_text_len(head) * 1.08)] + [_text_len(r[i]) for r in t.rows[:5000]
                                                                         if i < len(r) and r[i] is not None])
                    w = max(MIN_W, min(MAX_W, longest + SLACK))
                if i < len(out):
                    out[i] = max(out[i], w)
                else:
                    out.append(w)
        return out

    # ------------------------------------------------------------------ cells
    def _cell(self, c: int, value, style: int) -> str:
        ref = f"{_col(c)}{self.r}"
        if value is None or value == "":
            return f'<c r="{ref}" s="{style}"/>'
        if isinstance(value, bool):
            return f'<c r="{ref}" s="{style}" t="b"><v>{1 if value else 0}</v></c>'
        if isinstance(value, (int, float)) and math.isfinite(value):
            return f'<c r="{ref}" s="{style}"><v>{repr(value) if isinstance(value, float) else value}</v></c>'
        if isinstance(value, (date, datetime)):
            num = _serial(value)
            shown = repr(num) if isinstance(value, datetime) else str(int(num))
            return f'<c r="{ref}" s="{style}"><v>{shown}</v></c>'
        text = _clean(str(value))
        return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'

    def _row(self, cells: list[str], height: float) -> None:
        height = min(MAX_ROW_H, height)
        self.above += height
        self.rows.append(f'<row r="{self.r}" ht="{height:.1f}" customHeight="1">{"".join(cells)}</row>')

    def _next(self) -> bool:
        if self.r >= MAX_ROWS:
            return False
        self.r += 1
        return True

    def space(self, h: float = SPACE_H) -> None:
        if self.r and self._next():
            self._row([], h)

    def _wide(self, xml_value, style: int, height: float) -> None:
        """One row of words across the paragraph width (its cells merged)."""
        if not self._next():
            return
        cells = [f'<c r="A{self.r}" s="{style}" t="inlineStr"><is>{xml_value}</is></c>']
        cells += [f'<c r="{_col(c)}{self.r}" s="{style}"/>' for c in range(1, self.span)]
        self._row(cells, height)
        if self.span > 1:
            self.merges.append(f"A{self.r}:{_col(self.span - 1)}{self.r}")

    @staticmethod
    def _runs_xml(runs: list[tuple[str, bool]], *, size: int = 11, italic: bool = False, color: str = INK) -> str:
        out = []
        for text, bold in runs:
            if not text:
                continue
            rpr = (f'<rPr><rFont val="Calibri"/><family val="2"/>{"<b/>" if bold else ""}{"<i/>" if italic else ""}'
                   f'<color rgb="{color}"/><sz val="{size}"/></rPr>')
            out.append(f'<r>{rpr}<t xml:space="preserve">{escape(_clean(text))}</t></r>')
        return "".join(out) or '<t xml:space="preserve"></t>'

    # ------------------------------------------------------------------ parts
    def title(self, text: str) -> None:
        style = self.st.xf(size=16, bold=True, wrap=True, v="center", indent=1)
        n = _lines(text, self.span_w, 16, True)
        self._wide(f'<t xml:space="preserve">{escape(_clean(text))}</t>', style, _height(n, 16, 12))

    def heading(self, text: str, level: int) -> None:
        size = 13 if level <= 2 else 12
        style = self.st.xf(size=size, bold=True, wrap=True, v="bottom", indent=1)
        n = _lines(text, self.span_w, size, True)
        self._wide(f'<t xml:space="preserve">{escape(_clean(text))}</t>', style, _height(n, size, HEAD_ROOM + 3))

    def words(self, runs: list[tuple[str, bool]], kind: str, depth: int, marker: str) -> None:
        italic = kind in ("quote", "note")
        color = GREY if italic else INK
        indent = 1
        if kind == "li":
            mark = "•" if marker in ("", "-") and not depth else "–" if marker in ("", "-") else marker
            runs = [(mark + "  ", False)] + list(runs)
            indent = 2 + 2 * depth
        elif kind == "quote":
            indent = 3
        if kind == "code":
            # a code block: its lines exactly as written (indents kept), fixed-width, on a light grey band; long
            # ones as many rows as they need, cut between lines
            style = self.st.xf(size=10, wrap=True, v="center", indent=2, fill=CODE_FILL, mono=True)
            text = "".join(t for t, _ in runs)
            lines, cur = [], []
            for ln in text.split("\n"):
                if cur and _lines("\n".join(cur + [ln]), self.span_w, 10, indent=2) * LINE[11] > MAX_ROW_H - 30:
                    lines.append(cur)
                    cur = []
                cur.append(ln)
            lines.append(cur)
            for chunk in lines:
                body = "\n".join(chunk)
                n = _lines(body, self.span_w, 10, indent=2)
                self._wide(f'<t xml:space="preserve">{escape(_clean(body))}</t>', style, _height(n, 10))
            return
        style = self.st.xf(italic=italic, color=color, wrap=True, v="center", indent=indent)
        # a paragraph taller than a row can be goes on as many rows as it needs, one under the other
        for piece in _pieces(runs, self.span_w, indent):
            n = _lines("".join(t for t, _ in piece), self.span_w, 11, indent=indent)
            self._wide(self._runs_xml(piece, italic=italic, color=color), style, _height(n))

    def table(self, t: _Table) -> None:
        if not self._next():
            return
        first = self.r
        head_cells, n = [], 1
        for i, h in enumerate(t.columns):
            align = t.align[i] if i < len(t.align) else "left"
            indent = 0 if align == "center" else 1
            style = self.st.xf(bold=True, fill=HEAD_FILL, border=True, h=align, wrap=True, indent=indent)
            head_cells.append(self._cell(i, h, style))
            n = max(n, _lines(str(h), self.widths[i], 11, True, indent))
        self._row(head_cells, _height(n, pad=10, least=HEAD_H))
        if self._first_block() is t or t.keep_header:
            # the header stays in view as the rows scroll, and prints at the top of every page; not when the words
            # above it would fill the window
            self.titles = self.titles or first
            if self.above <= FREEZE_MAX and not self.freeze:
                self.freeze = first
            elif not self.freeze:
                self.unfrozen.append(t)
        styles = {}

        def style_of(i: int, value, muted: bool) -> int:
            align = t.align[i] if i < len(t.align) else "left"
            kind = ("muted" if muted else "date" if isinstance(value, datetime) else "day" if isinstance(value, date)
                    else "num" if isinstance(value, (int, float)) and not isinstance(value, bool) else "text")
            fmt = t.formats[i] if i < len(t.formats) and kind == "num" else None
            key = (i, align, kind) if fmt else (align, kind)
            if key not in styles:
                styles[key] = self.st.xf(
                    border=True, h=align, italic=kind == "muted", color=GREY if kind == "muted" else INK,
                    fmt=(DATE_FMT if kind == "day" else DATETIME_FMT if kind == "date"
                         else self.st.number_format(fmt)),
                    wrap=kind in ("text", "muted"), indent=0 if align == "center" else 1)
            return styles[key]

        room = MAX_ROWS - self.r
        rows = t.rows if len(t.rows) <= room else t.rows[:max(0, room - 1)]
        for r, row in enumerate(rows):
            if not self._next():
                break
            cells, n = [], 1
            for i in range(len(t.columns)):
                value = row[i] if i < len(row) else None
                cells.append(self._cell(i, value, style_of(i, value, (r, i) in t.muted)))
                if isinstance(value, str) and value:
                    align = t.align[i] if i < len(t.align) else "left"
                    n = max(n, _lines(value, self.widths[i], indent=0 if align == "center" else 1))
            self._row(cells, _height(n))
        if len(rows) < len(t.rows) and self._next():
            note = f"… {len(t.rows) - len(rows):,} more rows are not shown: a sheet holds at most {MAX_ROWS:,} rows."
            self._row([self._cell(0, note, self.st.xf(italic=True, color=GREY, indent=1))], ROW_H)
        if t.autofilter and not self.filter and t.columns:
            self.filter = f"A{first}:{_col(len(t.columns) - 1)}{first + max(len(rows), 1)}"

    def _first_block(self):
        for p in self.s.parts:
            if p[0] != "title":
                return p[1] if p[0] == "table" else p
        return None

    def build(self) -> None:
        """The parts one under the other, one SPACE_H row between each two (none between the items of a list); a
        heading's own row has room above its words."""
        prev = None
        for part in self.s.parts:
            kind = part[0]
            if kind == "title":
                self.title(part[1])
            else:
                if not (kind == "text" and part[2] == "li" and prev == "li"):
                    self.space()
                if kind == "heading":
                    self.heading(part[1], part[2])
                elif kind == "text":
                    self.words(part[1], part[2], part[3], part[4])
                else:
                    self.table(part[1])
            prev = part[2] if kind == "text" else kind

    def xml(self) -> str:
        self.build()
        used = self.widths if self.s.document else self.widths[:max(1, max(
            (len(p[1].columns) for p in self.s.parts if p[0] == "table"), default=1))]
        cols = "".join(f'<col min="{c + 1}" max="{c + 1}" width="{w:.1f}" customWidth="1"/>'
                       for c, w in enumerate(used))
        grid = "" if not self.s.document else ' showGridLines="0"'
        if self.freeze:
            view = (f'<sheetView workbookViewId="0"{grid}><pane ySplit="{self.freeze}" topLeftCell="A{self.freeze + 1}" '
                    f'activePane="bottomLeft" state="frozen"/><selection pane="bottomLeft" '
                    f'activeCell="A{self.freeze + 1}" sqref="A{self.freeze + 1}"/></sheetView>')
        else:
            view = f'<sheetView workbookViewId="0"{grid}/>'
        wide = sum(used) > 105
        merges = (f'<mergeCells count="{len(self.merges)}">' + "".join(f'<mergeCell ref="{m}"/>' for m in self.merges)
                  + "</mergeCells>") if self.merges else ""
        filt = f'<autoFilter ref="{self.filter}"/>' if self.filter else ""
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
                f'<sheetViews>{view}</sheetViews><sheetFormatPr defaultRowHeight="15"/><cols>{cols}</cols>'
                f'<sheetData>{"".join(self.rows)}</sheetData>{filt}{merges}'
                '<pageMargins left="0.5" right="0.5" top="0.6" bottom="0.6" header="0.3" footer="0.3"/>'
                f'<pageSetup paperSize="1" orientation="{"landscape" if wide else "portrait"}" fitToWidth="1" '
                'fitToHeight="0"/></worksheet>')


def _ref(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def workbook(sheets: list, *, widths: dict | None = None, freeze_header: bool = True, **_ignored) -> bytes:
    """An .xlsx file of `sheets`: Sheet objects, or (name, rows) pairs whose first row is a table's header.
    (widths and freeze_header are for (name, rows) pairs: the widths follow the content and the header stays in
    view.)"""
    styles = _Styles()
    used: set[str] = set()
    made: list[tuple[str, str, _Writer]] = []
    for s in sheets:
        if not isinstance(s, Sheet):
            name, rows = s
            rows = rows or [[""]]
            s = Sheet(name)
            s.table([("" if h is None else h) for h in rows[0]], rows[1:], autofilter=len(rows) > 1)
        w = _Writer(s, styles)
        made.append((_sheet_name(s.name, used), w.xml(), w))
        # a long table under more words than leave room to keep its header in view: also on a sheet of its own,
        # where its header stays in view
        for t in w.unfrozen:
            if len(t.rows) > SPILL_ROWS:
                own = Sheet(t.name or "Table")
                own.table(t.columns, t.rows, t.align, muted=t.muted, autofilter=True, formats=t.formats)
                ow = _Writer(own, styles)
                made.append((_sheet_name(own.name, used), ow.xml(), ow))
    names = [n for n, _, _ in made]
    defined = []
    for i, (name, _, w) in enumerate(made):
        if w.filter:
            a, b = w.filter.split(":")
            ref = re.sub(r"([A-Z]+)(\d+)", r"$\1$\2", a) + ":" + re.sub(r"([A-Z]+)(\d+)", r"$\1$\2", b)
            defined.append(f'<definedName name="_xlnm._FilterDatabase" localSheetId="{i}" hidden="1">'
                           f"{escape(_ref(name))}!{ref}</definedName>")
        if w.titles:
            defined.append(f'<definedName name="_xlnm.Print_Titles" localSheetId="{i}">'
                           f"{escape(_ref(name))}!${w.titles}:${w.titles}</definedName>")
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                             for i in range(1, len(made) + 1))
                   + "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                   "</Relationships>")
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                   '<bookViews><workbookView activeTab="0"/></bookViews><sheets>'
                   + "".join(f'<sheet name="{escape(n, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>'
                             for i, n in enumerate(names, 1))
                   + "</sheets>" + (f"<definedNames>{''.join(defined)}</definedNames>" if defined else "")
                   + "</workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                             for i in range(1, len(made) + 1))
                   + f'<Relationship Id="rId{len(made) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                   "</Relationships>")
        for i, (_, xml, _) in enumerate(made, 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", xml)
        z.writestr("xl/styles.xml", styles.xml())
    return buf.getvalue()
