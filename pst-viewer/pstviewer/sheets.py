"""Every row of every sheet of a spreadsheet attachment, read by code with its structure kept: sheet names, hidden
sheets, row numbers, cells by column position, and each table in the sheet with its own header.

Formats: xlsx/xlsm/xltx/xltm (Office Open XML), xlsb (Excel binary, read here with the standard library), xls/xlt
(Excel 97-2003, through xlrd), ods/ots/fods (OpenDocument, read here with the standard library), csv and tsv. A
file whose name says one format and whose bytes say another (an .xls that is really an .xlsx) is read as what its
bytes say (sniff).

Why a second reader next to doctext: doctext turns a workbook into text for search and for the AI, and it stops at
a character budget (PreindexOptions.max_doc_chars), at 5,000 rows a sheet and skips hidden sheets. Records have to
come from every row, so this reader has no character cap. Its only caps are safety limits (rows per sheet, cells
per row, cells per sheet, decompressed bytes per file, cells the OpenDocument "repeated" attributes of one file may
make, all its sheets together), and
a sheet that reaches one says so in its status ("truncated", with a note naming the limit): a sheet never ends
quietly.

One worksheet may hold several tables (stacked, with blank rows or a new header row between them, or side by side
with blank columns between them), notes, sub-headings, "Label: value" blocks and totals. _segments splits a sheet
into segments: each table with its own header, title and rows, and every row that belongs to no table in a text
segment. Every non-empty row of the sheet is in exactly one segment (a row is split only where two side-by-side
tables share it), with a role: header, data, summary (a total or average row: flagged, never dropped), note, text.
A row number is in a segment once: parts of one row that reach the same table (two column blocks of a band) are
merged. A sheet that is one table reads as it always did.

Like doctext it only reads: no XML parser (nothing in a file can make it expand or fetch anything), zip parts are
decompressed in small chunks against a byte budget, and a worksheet is read as a stream of rows, so a large sheet
never sits in memory as one string. read() never raises; a file it cannot open comes back with its status.

Index use: preindex runs read() in a document reader process (docworker) for each distinct spreadsheet blob and
stores the tabs in ix.sheet_tabs, the segments in ix.sheet_tables and the rows in ix.sheet_rows (indexdb.SCHEMA).
doctext reads xls, xlsb and ods text through read_rows(), so att_text has their text too."""

from __future__ import annotations

import bisect
import codecs
import csv
import functools
import hashlib
import heapq
import io
import posixpath
import os
import re
import struct
import time
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable, Iterator

from . import doctext, values
from .textutil import clean_text, fold

# Excel's own grid: no workbook holds more rows or columns, so these never cut an xlsx/xls/ods sheet; only a csv or
# tsv can be longer. A sheet that reaches one is truncated and its note says by how much (see _Rows.sheet): rows
# past the cap are still counted (for COUNT_SECONDS at most), so the tab names the exact number not read.
# PSTV_SHEET_MAX_ROWS / PSTV_SHEET_MAX_CELLS_PER_ROW: lower caps for a small server (the docworker reads them too)
MAX_ROWS_PER_SHEET = int(os.environ.get("PSTV_SHEET_MAX_ROWS") or 1_048_576)
MAX_CELLS_PER_ROW = int(os.environ.get("PSTV_SHEET_MAX_CELLS_PER_ROW") or 16_384)
MAX_CELLS_PER_SHEET = 40_000_000         # stops a sheet of blank-padded rows; about 2 GB of cells in memory
COUNT_SECONDS = 20.0                     # how long rows past a cap are counted before the count says "at least"
MAX_SHEET_BYTES = 1024 ** 3              # decompressed worksheet and shared-string bytes read from one file
MAX_STYLED_XLS = 8 * 1024 * 1024         # a larger .xls is read without its styles, and so without its merged cells
MAX_RECORD = 16 * 1024 * 1024            # one .xlsb record (real ones are a few KB)
GROUP_ROWS = 500                         # rows above a total looked at for the name of its group
HEADER_SCAN = 15                         # a table's header is looked for among this many first non-empty rows
MAX_TITLE_CHARS = 2000                   # the title text kept on a table (its rows are all kept, in full)
MAX_VALUES_PER_COLUMN = 2000             # distinct values remembered per column while a sheet is split
MAX_COLUMN_RUNS = 32                     # blank-column-separated runs a band may be split at (more: one block)

XLSX_EXTS = ("xlsx", "xlsm", "xltx", "xltm")
XLS_EXTS = ("xls", "xlt")
ODS_EXTS = ("ods", "ots")
EXTS = (*XLSX_EXTS, "xlsb", *XLS_EXTS, *ODS_EXTS, "fods", "csv", "tsv")     # read here
UNREADABLE_EXTS = ("numbers",)          # spreadsheets this reader cannot open: reported, never skipped quietly
# Statuses of a file that could not be read at all (or only partly, for too_slow from the document reader).
FILE_FAILURES = ("locked", "aes_unreadable", "unsupported", "too_large", "failed", "too_slow")
ROLES = ("header", "data", "summary", "note", "text")

_CHUNK = 64 * 1024
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


@dataclass(slots=True)
class Segment:
    """One table or one block of text in a sheet. rows: (row number in the sheet, cells, role). The cells start at
    first_col (column A is 1); a table's are aligned to its header by position (a row may be shorter than the
    header: missing cells are empty). A table's own header row is among its rows with role "header", and so are
    later rows that repeat it exactly."""
    seg: int                         # position in the sheet, from 0: top to bottom, then left to right
    kind: str                        # "table" | "text"
    first_row: int = 0
    last_row: int = 0
    first_col: int = 1
    last_col: int = 1
    header_row: int = 0              # the header's row number; 0 for text, or a table with no header-like row
    header: list[str] = field(default_factory=list)
    title: str = ""                  # the text rows right above the table, one line per row (capped; rows whole)
    rows: list[tuple[int, list[str], str]] = field(default_factory=list)
    repeated_headers: int = 0        # later rows that repeated the header

    @property
    def n_rows(self) -> int:
        """Rows other than header rows."""
        return sum(1 for _, _, role in self.rows if role != "header")


@dataclass(slots=True)
class Tab:
    """One sheet. `segments` are its tables and text blocks. header_row, header, title and `rows` are those of its
    main table (the one with the most rows; a sheet that is one table has only it): `rows` = (row number, cells)
    under the header, header rows left out. Row numbers are the sheet's own (Excel's), so gaps show blank rows."""
    name: str
    index: int                       # position in the workbook, from 0 (hidden sheets included)
    hidden: bool = False
    header_row: int = 0              # the main table's header row; 0 when no row looked like a header
    header: list[str] = field(default_factory=list)
    rows: list[tuple[int, list[str]]] = field(default_factory=list)
    status: str = "ok"               # ok|truncated|empty, or why the sheet could not be read (failed, too_large...)
    note: str = ""                   # a short code (rows|columns|cells|size|csv|repeat...), never sheet text
    title: str = ""                  # the main table's title rows ("Weekly tracker - June"), one line per row
    repeated_headers: int = 0        # rows that repeated a header exactly, in every table of the sheet
    segments: list[Segment] = field(default_factory=list)

    @property
    def n_rows(self) -> int:
        """Rows read other than header rows, in every segment."""
        if self.segments:
            return sum(s.n_rows for s in self.segments)
        return len(self.rows)

    @property
    def n_tables(self) -> int:
        return sum(1 for s in self.segments if s.kind == "table")


@dataclass(slots=True)
class Workbook:
    """A file's tabs. With read(on_tab=...) the tabs are handed over one by one and `tabs` stays empty."""
    status: str                      # ok|truncated|empty or one of FILE_FAILURES
    tabs: list[Tab] = field(default_factory=list)
    note: str = ""
    n_tabs: int = 0
    n_rows: int = 0


@dataclass(slots=True)
class RawSheet:
    """One sheet as its reader read it: the non-empty rows as (row number, cells aligned from column A), before
    any table is found. agg: row numbers with a total-like formula (SUM, AVERAGE...)."""
    name: str
    index: int
    hidden: bool
    rows: list[tuple[int, list[str]]]
    status: str = "ok"
    note: str = ""
    agg: set[int] = field(default_factory=set)
    merged: list[tuple[int, int, int, int]] = field(default_factory=list)    # merged cells: first row, last row, first and last column (from 0)


class _Handed(Exception):
    """An error raised by the caller's callback: it is the caller's, so read() raises it again (never "damaged")."""


class _Stop(Exception):
    """A safety limit was reached inside a sheet: what was read so far is kept and the tab says which limit."""

    def __init__(self, note: str):
        super().__init__(note)
        self.note = note


def read(path: Path, ext: str, on_tab: Callable[[Tab], None] | None = None) -> Workbook:
    """Every sheet of the file, split into its tables and text. With `on_tab`, each tab is passed on as soon as it
    is read and not kept (so only one sheet is in memory at a time). Never raises for a bad file."""
    book = Workbook("ok")

    def take(raw: RawSheet) -> None:
        tab = _shape(raw)
        book.n_tabs += 1
        book.n_rows += tab.n_rows
        if tab.status not in ("ok", "empty"):
            book.status = "truncated"
        if on_tab is None:
            book.tabs.append(tab)
            return
        try:
            on_tab(tab)
        except Exception as exc:
            raise _Handed() from exc

    return _read(path, ext, take, book)


def read_rows(path: Path, ext: str, on_sheet: Callable[[RawSheet], None]) -> Workbook:
    """Every sheet's non-empty rows as read, before tables are found (doctext's text of xls, xlsb and ods). The
    Workbook returned has the file's status and counts, no tabs."""
    book = Workbook("ok")

    def take(raw: RawSheet) -> None:
        book.n_tabs += 1
        book.n_rows += len(raw.rows)
        if raw.status not in ("ok", "empty") or raw.note:
            book.status = "truncated"
        try:
            on_sheet(raw)
        except Exception as exc:
            raise _Handed() from exc

    return _read(path, ext, take, book)


def _read(path: Path, ext: str, take: Callable[[RawSheet], None], book: Workbook) -> Workbook:
    ext = (ext or "").lower().lstrip(".")
    if ext not in EXTS:
        return Workbook("unsupported", note="type")
    try:
        size = Path(path).stat().st_size
    except OSError:
        return Workbook("failed", note="missing")
    if size > doctext.MAX_FILE:
        return Workbook("too_large", note="file_size")
    try:
        kind = sniff(Path(path), ext)
        if kind in ("csv", "tsv"):
            take(_csv_sheet(Path(path), "\t" if kind == "tsv" else None))
        elif kind == "xlsx":
            _xlsx(Path(path), take)
        elif kind == "xlsb":
            _xlsb(Path(path), take)
        elif kind == "xls":
            _xls(Path(path), take)
        else:
            _ods(Path(path), take, flat=kind == "fods")
    except _Handed as handed:
        raise handed.__cause__ from None
    except doctext.Unreadable as exc:
        book.status, book.note = exc.code, book.note or exc.code
    except MemoryError:
        book.status, book.note = "too_large", "memory"
    except Exception:
        book.status, book.note = "failed", "damaged"
    if book.status == "ok" and not book.n_rows:
        book.status = "empty"
    return book


def sniff(path: Path, ext: str) -> str:
    """The format the file's bytes say: xlsx, xlsb, ods, fods, xls, csv or tsv (for a csv/tsv name, its own). A
    zip is told apart by its parts and an OLE container by its streams. Raises doctext.Unreadable: locked (an
    encrypted Office file is an OLE container holding an EncryptedPackage), unsupported (a web page saved as
    .xls), failed."""
    ext = (ext or "").lower().lstrip(".")
    if ext in ("csv", "tsv"):
        return ext
    with open(path, "rb") as fh:
        head = fh.read(512)
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
        except (zipfile.BadZipFile, OSError, ValueError):
            raise doctext.Unreadable("failed") from None
        if "xl/workbook.bin" in names:
            return "xlsb"
        if "xl/workbook.xml" in names or any(n.startswith("xl/worksheets/") for n in names):
            return "xlsx"
        if "content.xml" in names:
            return "ods"
        if ext in XLSX_EXTS:
            return "xlsx"
        raise doctext.Unreadable("unsupported")
    if head.startswith(_OLE):
        data = Path(path).read_bytes()
        if "EncryptedPackage".encode("utf-16-le") in data:
            raise doctext.Unreadable("locked")
        if "Workbook".encode("utf-16-le") in data or "Book".encode("utf-16-le") in data:
            return "xls"
        raise doctext.Unreadable("locked" if ext in XLSX_EXTS or ext == "xlsb" else "failed")
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if text.startswith(b"<"):
        if b"opendocument" in head.lower() or ext == "fods":
            return "fods"
        raise doctext.Unreadable("unsupported")         # a web page or an XML spreadsheet saved under this name
    if head[:2] in (b"\x09\x00", b"\x09\x02", b"\x09\x04", b"\x09\x08") and ext in XLS_EXTS:
        return "xls"                                    # an old BIFF stream with no OLE container
    if head and _plain_text(head):
        return "csv"                                    # a spreadsheet export that is really comma or tab text
    raise doctext.Unreadable("failed")


def _plain_text(head: bytes) -> bool:
    """Bytes that read as text: no NUL, almost all printable, at least one line break or delimiter."""
    if b"\x00" in head:
        return False
    sample = head.decode("utf-8", "replace")
    printable = sum(1 for ch in sample if ch.isprintable() or ch in "\r\n\t")
    return printable >= 0.98 * len(sample) and any(d in sample for d in (",", ";", "\t", "\n"))


def row_hash(cells: list[str]) -> str:
    """sha1 of the row's cells, case-folded with spaces collapsed and trailing blanks dropped: the same row in a
    re-sent version of a workbook has the same hash, wherever it sits."""
    norm = [" ".join(c.split()).casefold() for c in cells]
    while norm and not norm[-1]:
        norm.pop()
    return hashlib.sha1("\x1f".join(norm).encode("utf-8", "surrogatepass")).hexdigest()


def _segment_to_json(s: Segment) -> dict:
    return {"seg": s.seg, "kind": s.kind, "first_row": s.first_row, "last_row": s.last_row,
            "first_col": s.first_col, "last_col": s.last_col, "header_row": s.header_row, "header": s.header,
            "title": s.title, "rows": [[n, cells, role] for n, cells, role in s.rows],
            "repeated_headers": s.repeated_headers}


def tab_to_json(tab: Tab) -> dict:
    segments = tab.segments
    if not segments and (tab.rows or tab.header):
        # a Tab made by hand (tests, older callers): its one table
        segments = [_compat_segment(tab)]
    return {"name": tab.name, "index": tab.index, "hidden": tab.hidden, "status": tab.status, "note": tab.note,
            "segments": [_segment_to_json(s) for s in segments]}


def tab_from_json(d: dict) -> Tab:
    """A Tab from tab_to_json's dict (as sent by a document reader). Raises ValueError/TypeError/KeyError when the
    shape is wrong."""
    segments = []
    for s in d["segments"]:
        rows = []
        for r in s["rows"]:
            role = str(r[2])
            if role not in ROLES:
                raise ValueError("role")
            rows.append((int(r[0]), [str(c) for c in r[1]], role))
        segments.append(Segment(seg=int(s["seg"]), kind="text" if s["kind"] == "text" else "table",
                                first_row=int(s["first_row"]), last_row=int(s["last_row"]),
                                first_col=int(s["first_col"]), last_col=int(s["last_col"]),
                                header_row=int(s["header_row"]), header=[str(h) for h in s["header"]],
                                title=str(s.get("title") or "")[:MAX_TITLE_CHARS], rows=rows,
                                repeated_headers=int(s.get("repeated_headers") or 0)))
    tab = Tab(name=str(d["name"]), index=int(d["index"]), hidden=bool(d["hidden"]), status=str(d["status"])[:20],
              note=str(d.get("note") or "")[:40], segments=segments)
    _set_main(tab)
    return tab


def _compat_segment(tab: Tab) -> Segment:
    rows = [(n, cells, "data") for n, cells in tab.rows]
    if tab.header_row:
        rows.insert(0, (tab.header_row, list(tab.header), "header"))
    nums = [n for n, _, _ in rows] or [0]
    width = max([len(tab.header)] + [len(c) for _, c, _ in rows] + [1])
    return Segment(seg=0, kind="table", first_row=min(nums), last_row=max(nums), first_col=1, last_col=width,
                   header_row=tab.header_row, header=list(tab.header), title=tab.title, rows=rows,
                   repeated_headers=tab.repeated_headers)


def _set_main(tab: Tab) -> None:
    """The compatibility fields (header_row, header, title, rows) from the tab's main table."""
    tables = [s for s in tab.segments if s.kind == "table"]
    tab.repeated_headers = sum(s.repeated_headers for s in tab.segments)
    if not tables:
        tab.header_row, tab.header, tab.title, tab.rows = 0, [], "", []
        return
    main = max(tables, key=lambda s: (s.n_rows, -s.seg))
    tab.header_row, tab.header, tab.title = main.header_row, list(main.header), main.title
    tab.rows = [(n, cells) for n, cells, role in main.rows if role != "header"]


# ------------------------------------------------------------------------------------------------- cells

def _clean(value: str) -> str:
    """A cell as written: control characters removed (tabs and new lines kept, a "\r\n" made "\n"), its spaces
    and line breaks left as they are (a two-line address stays two lines, "  R-12  " keeps its spaces). A cell of
    white space alone is empty. Tables are found on a folded copy (_fold_ws), and lookups ignore spacing."""
    if not value:
        return ""
    if not (value.isascii() and value.isprintable()):
        value = clean_text(value)
    return value if value.strip() else ""


def _clean_name(value: str) -> str:
    """A sheet's name on one line: control characters removed, runs of white space made one space."""
    return " ".join(_clean(value).split())


_ODD_SPACE = re.compile(r"\A\s|\s\Z|\s\s|[^\S ]")


def cut_of(note: str | None) -> tuple[str, int | None, bool]:
    """A truncated tab's note read back: (what was cut: "rows" | "cells" | "columns" | the limit's code, how many
    rows (cells for "columns") were not kept or None when unknown, whether that count is only "at least")."""
    kind, _, n = str(note or "").partition(":")
    more = n.endswith("+")
    n = n.rstrip("+")
    return kind, (int(n) if n.isdigit() else None), more


def _fold_ws(c: str) -> str:
    """A cell with its white space folded (one space between words, none at the ends): what tables are found on."""
    return " ".join(c.split()) if c and _ODD_SPACE.search(c) else c


def _number(raw: str) -> str:
    """A number as written in the file, except float noise (0.30000000000000004 -> 0.3): Excel keeps 15
    significant digits, so that is what it shows."""
    if len(raw) > 16 and "." in raw:
        try:
            f = float(raw)
        except ValueError:
            return raw
        if f == f and abs(f) != float("inf"):
            return format(f, ".15g")
    return raw


def _float_text(v: float) -> str:
    """A binary number (xls, xlsb) as Excel shows it in General format: whole numbers without ".0", 15
    significant digits at most."""
    if v != v or v in (float("inf"), float("-inf")):
        return ""
    if v.is_integer() and abs(v) < 1e15:
        return str(int(v))
    return format(v, ".15g")


# ------------------------------------------------------------------------------------------------- number formats
# A number is shown as its cell's number format shows it where the format changes what the value IS to a person: a
# ZIP code or id kept as a number with format 00000 keeps its leading zeros ("02134", not "2134"), a percent is a
# percent ("12.5%", not "0.125"), money keeps its currency ("$1,234.50"). Digits are never dropped: where the format
# shows fewer decimals than the number has, the number's own decimals are kept (a total over the column stays
# exact). Formats this does not follow (scientific, fractions, scaling by 1,000, conditions, text) leave the number
# as stored. num() and percent() in SQL read all of these back as numbers.

_FMT_SKIP = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.')


def _sections(code: str) -> list[str]:
    out, cur, i = [], "", 0
    while i < len(code):
        ch = code[i]
        if ch == '"':
            j = code.find('"', i + 1)
            j = len(code) - 1 if j < 0 else j
            cur += code[i:j + 1]
            i = j + 1
            continue
        if ch == "\\" and i + 1 < len(code):
            cur += code[i:i + 2]
            i += 2
            continue
        if ch == ";":
            out.append(cur)
            cur = ""
        else:
            cur += ch
        i += 1
    out.append(cur)
    return out


def _tokens(section: str) -> list[tuple[str, str]] | None:
    """A format section as (kind, text) tokens: "d" a digit placeholder (0 # ?), "." "," "%" and "lit" literal
    text. None for a section this does not follow."""
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(section):
        ch = section[i]
        if ch == '"':
            j = section.find('"', i + 1)
            j = len(section) if j < 0 else j
            out.append(("lit", section[i + 1:j]))
            i = j + 1
            continue
        if ch == "\\" and i + 1 < len(section):
            out.append(("lit", section[i + 1]))
            i += 2
            continue
        if ch == "[":
            j = section.find("]", i)
            if j < 0:
                return None
            inner = section[i + 1:j]
            if inner.startswith("$"):
                out.append(("lit", inner[1:].split("-", 1)[0]))
            elif inner[:1] in "<>=" or inner.lower().startswith(("h", "m", "s")):
                return None                     # conditions and elapsed times
            i = j + 1                           # a colour or locale
            continue
        if ch in "_*":                          # space as wide as the next character / fill: nothing shown
            i += 2
            continue
        if ch in "0#?":
            out.append(("d", ch))
        elif ch in ".,%":
            out.append((ch, ch))
        elif ch in "eE/@" or ch.isalpha():
            return None                         # scientific, fractions, text, dates
        else:
            out.append(("lit", ch))
        i += 1
    return out


def render_number(text: str, code: str) -> str | None:
    """A stored number (as text) shown under an Excel number format, or None to keep it as stored."""
    import decimal
    try:
        d = decimal.Decimal(text)
    except (decimal.InvalidOperation, ValueError):
        return None
    if not d.is_finite():
        return None
    sections = _sections(code)
    neg = d < 0
    if neg and len(sections) >= 2 and sections[1].strip():
        section, sign = sections[1], ""
        d = -d
    elif d == 0 and len(sections) >= 3 and sections[2].strip():
        section, sign = sections[2], ""
    else:
        section, sign = sections[0], "-" if neg else ""
        d = abs(d)
    toks = _tokens(section)
    if not toks or not any(k == "d" for k, _ in toks):
        return None
    if any(k == "%" for k, _ in toks):
        d = d * 100
    dot = next((i for i, (k, _) in enumerate(toks) if k == "."), None)
    digit_at = [i for i, (k, _) in enumerate(toks) if k == "d"]
    int_part = [i for i in digit_at if dot is None or i < dot]
    frac_part = [i for i in digit_at if dot is not None and i > dot]
    commas = [i for i, (k, _) in enumerate(toks) if k == ","]
    if commas and (not int_part or max(commas) > max(int_part)):
        return None                             # 0, or 0,, : scaling by a thousand
    group = bool(commas)
    # the number's own digits, never fewer decimals than it has
    whole, _, frac = format(d.normalize(), "f").partition(".")
    whole = whole.lstrip("0")
    min_frac = sum(1 for i in frac_part if toks[i][1] == "0")
    frac = frac + "0" * max(0, min_frac - len(frac))
    holders = [toks[i][1] for i in int_part]
    inside = range(min(int_part), max(int_part) + 1) if int_part else range(0)
    lits_inside = any(toks[i][0] == "lit" for i in inside)
    if group and lits_inside:
        return None
    filled: dict[int, str] = {}
    if lits_inside:
        # an id pattern (000-00-0000): digits fill the placeholders from the right, extra ones go before the first
        digits = list(whole)
        for i in reversed(int_part):
            filled[i] = digits.pop() if digits else {"0": "0", "#": "", "?": " "}[toks[i][1]]
        if digits:
            filled[int_part[0]] = "".join(digits) + filled[int_part[0]]
    elif int_part:
        n_zero = sum(1 for h in holders if h == "0")
        body = whole.zfill(n_zero) if n_zero else whole
        if group and body:
            grouped = f"{int(body):,}"
            body = "0" * max(0, len(body) - len(str(int(body)))) + grouped if body.startswith("0") and int(body) \
                else grouped if int(body) else body
        filled[int_part[0]] = body
        for i in int_part[1:]:
            filled[i] = ""
    out = []
    for i, (k, v) in enumerate(toks):
        if k == "d" and (dot is None or i < dot):
            out.append(filled.get(i, ""))
            if dot is None and frac and int_part and i == int_part[-1]:
                out.append("." + frac)          # a whole-number format over a fraction: its digits are kept
        elif k == "d":
            j = frac_part.index(i)
            if j < len(frac):
                out.append(frac[j] if i != frac_part[-1] else frac[j:])
            else:
                out.append({"0": "0", "#": "", "?": " "}[v])
        elif k == ".":
            if frac or min_frac:
                out.append(".")
        elif k == ",":
            continue
        else:
            out.append(v)
    shown = "".join(out).strip()
    if not shown or not any(c.isdigit() for c in shown):
        return None
    return sign + shown


class _Rows:
    """Collects one sheet's non-empty rows as cell lists aligned from column A (or a csv's first column), within
    the caps."""

    def __init__(self) -> None:
        self.rows: list[tuple[int, list[str]]] = []
        self.cells = 0
        self.note = ""                       # the first cap reached
        self.last_no = 0
        self.full = ""                       # the row or cell cap reached ("rows" | "cells"): later rows are counted
        self.unread = 0                      # non-empty rows past that cap (not kept)
        self.unread_more = False             # counting stopped at COUNT_SECONDS: at least `unread`
        self.count_until = 0.0
        self.cut_cells = 0                   # cells past MAX_CELLS_PER_ROW columns (not kept)
        self.agg: set[int] = set()
        self.merged: list[tuple[int, int, int, int]] = []

    def add(self, row_no: int | None, cells: dict[int, str], agg: bool = False) -> None:
        """Past a cap, rows are counted and not kept; raises _Stop when counting has gone on for COUNT_SECONDS."""
        row_no = row_no if row_no and row_no > self.last_no else self.last_no + 1
        self.last_no = row_no
        if not cells:
            return
        if self.full:
            self.unread += 1
            if self.unread % 4096 == 0 and time.monotonic() > self.count_until:
                self.unread_more = True
                raise _Stop(self.full)
            return
        lst = [""] * (max(cells) + 1)
        for col, v in cells.items():
            lst[col] = v
        self.cells += len(lst)
        if self.cells > MAX_CELLS_PER_SHEET:
            self._cap("cells")
            self.unread += 1
            return
        self.rows.append((row_no, lst))
        if agg:
            self.agg.add(row_no)
        if len(self.rows) >= MAX_ROWS_PER_SHEET:
            self._cap("rows")

    def _cap(self, which: str) -> None:
        self.full = which
        self.count_until = time.monotonic() + COUNT_SECONDS

    def skip(self, n: int) -> None:
        """n empty rows (an OpenDocument row repeated n times with nothing in it)."""
        self.last_no += max(0, n)

    def capped(self, cells: dict[int, str]) -> dict[int, str]:
        """Cells past MAX_CELLS_PER_ROW columns are left out, and the sheet notes it."""
        if cells and max(cells) >= MAX_CELLS_PER_ROW:
            self.note = self.note or "columns"
            kept = {c: v for c, v in cells.items() if c < MAX_CELLS_PER_ROW}
            self.cut_cells += len(cells) - len(kept)
            return kept
        return cells

    def sheet(self, name: str, index: int, hidden: bool, status: str = "ok", note: str = "") -> RawSheet:
        """The sheet as read. A cap reached is named in its note with how much was not kept: "rows:10001" (rows
        past the row cap; "rows:10001+" when counting stopped first), "cells:N" (rows past the cell cap),
        "columns:N" (cells past the last column)."""
        cap = self.full if self.unread else ""          # exactly the cap read is the whole sheet
        note = note or cap or self.note
        if cap and note == cap:
            note = f"{cap}:{self.unread}{'+' if self.unread_more else ''}"
        elif note == "columns" and self.cut_cells:
            note = f"columns:{self.cut_cells}"
        return RawSheet(name=name, index=index, hidden=hidden, rows=self.rows, status=status, note=note,
                        agg=self.agg, merged=self.merged)


# ------------------------------------------------------------------------------------------------- headers

_NUMBER = re.compile(r"[-+(]?\s*[$€£₹¥]?\s*[\d,]*\.?\d+(?:[eE][-+]?\d+)?\s*\)?\s*%?")
_DATE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}"
                   r"|\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AaPp][Mm])?")
_KEY_VALUE = re.compile(r"[^:]{1,30}:\s+\S")
# The words a total's label is made of, accents and case folded. _TOTALS say a total by themselves; _MAYBE can be a record's own
# word too ("Balance", "Count": only a row that adds up is a total); _PLAIN may stand beside either ("Total hours", "Total for May").
_TOTALS = frozenset("""total totals subtotal subtotals sum gesamt gesamtsumme gesamtbetrag summe zwischensumme endsumme somme soustotal
    totale subtotale somma totaal subtotaal eindtotaal suma soma totalt summa toplam razem celkem osszesen yhteensa
    итого всего 合计 合計 总计 總計 小计 小計 総計""".split())
_MAYBE = frozenset("""balance payable due overall net gross average avg mean median count saldo solde restbetrag zahlbetrag payer pagar
    durchschnitt mittelwert anzahl moyenne nombre promedio recuento media conteggio gemiddelde aantal""".split())
_MEANS = frozenset("average avg mean median durchschnitt mittelwert moyenne promedio media gemiddelde overall".split())
_COUNTS = frozenset("count anzahl nombre recuento conteggio aantal".split())
_PLAIN = frozenset("""grand sub final all for of the in on per to and incl excl including excluding with without before after tax taxes vat
    gst amount amounts paid unpaid open outstanding opening closing invoiced billed hours hrs days weeks months years minutes qty quantity
    billable worked working regular overtime number no cost costs price prices value rate rows items records entries units this month week year date ytd mtd usd eur gbp inr
    cad aud chf jpy general geral generale betrag netto brutto stunden der die das und fur im aus ht ttc montant heures de du des la le les
    et pour a importe neto horas del el los las y para por importo ore di do e em q1 q2 q3 q4 h1 h2
    january february march april may june july august september october november december jan feb mar apr jun jul aug sep sept oct nov dec
    januar februar marz mai juni juli oktober dezember janvier fevrier mars avril juin juillet aout septembre octobre novembre decembre
    enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre""".split())
_ANY_TOTAL = re.compile("|".join(sorted(map(re.escape, _TOTALS | _MAYBE), key=len, reverse=True)))
_NOTE_START = re.compile(r"(?:\*|†|notes?\b|n\.?b\.?\b|source\b|remarks?\b)", re.I)


@functools.lru_cache(maxsize=65536)
def _label_like(c: str) -> bool:
    """Could this cell be a column name? Short text with letters, not a number, date, address, link or a
    "Label: value" pair (those are data, or a title block's lines)."""
    if not c or len(c) > 60 or "@" in c or "://" in c or c.endswith(doctext.NO_RESULT):
        return False
    letters = sum(ch.isalpha() for ch in c)
    if not letters or sum(ch.isdigit() for ch in c) > letters:
        return False
    return not (_NUMBER.fullmatch(c) or _DATE.fullmatch(c) or _KEY_VALUE.match(c))


def _is_number(c: str) -> bool:
    return bool(c) and _NUMBER.fullmatch(c) is not None


_MONEY = re.compile(r"[-(]?\s*(?:[$€£₹¥]|(?:Rs|USD|EUR|GBP|INR)\b\.?)\s*\d[\d,.]*\)?", re.I)


def _header_like(cells: list[str]) -> bool:
    """Two or more cells, most of them column-name-like, and no amount of money among them: "Lena Moreau | $34,000.00 | Lena Moreau" is
    the first record of a list without a heading."""
    filled = [c for c in cells if c]
    if len(filled) < 2 or any(_MONEY.fullmatch(c) for c in filled):
        return False
    return sum(1 for c in filled if _label_like(c)) * 2 > len(filled)


_NAMED_PERIOD = re.compile(r"[^\W\d_]{1,12}\.?\d{0,2}[\s\-/.'’]{0,3}(?:19|20)\d\d|(?:19|20)\d\d[\s\-/]{0,3}[^\W\d_]{1,12}\.?\d{0,2}"
                           r"|\d{1,2}[\s\-]{1,3}[^\W\d_]{3,12}\.?[\s\-,]{1,3}(?:19|20)?\d\d")          # "Jan 2024", "Q1 2024", "FY2024", "3 June 2024"
# "6/3", "06/03/2024", "3.6.", "6/3 - 6/9"; never "10.5", which is a number
_DAY_SPAN = re.compile(r"\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{1,2}\.\d{1,2}\.(?:\d{2,4})?"
                       r"|\d{1,2}[/.]\d{1,2}(?:[/.]\d{0,4})?\s*(?:-|–|to)\s*\d{1,2}[/.]\d{1,2}(?:[/.]\d{0,4})?")
_YEAR = re.compile(r"(?:19|20)\d\d")
_YEAR_MONTH = re.compile(r"((?:19|20)\d\d)[-/](\d{1,2})|(\d{1,2})[-/]((?:19|20)\d\d)")
MANY_DAYS = 7               # so many whole numbers in a row, each one more than the last, are days or weeks and no amounts


@functools.lru_cache(maxsize=65536)
def _period(c: str) -> tuple[str, int | None] | None:
    """(kind, its place in time) of a cell that is a year, a month, a date or a span of days; the place is None when it does not
    say one by itself."""
    if not c or len(c) > 24:
        return None
    if _YEAR.fullmatch(c):
        return "year", int(c)
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?: 00:00)?", c)
    if m:
        try:
            return "date", date(int(m.group(1)), int(m.group(2)), int(m.group(3))).toordinal()
        except ValueError:
            return None
    m = _YEAR_MONTH.fullmatch(c)
    if m:
        year, month = int(m.group(1) or m.group(4)), int(m.group(2) or m.group(3))
        return ("month", year * 12 + month) if 1 <= month <= 12 else None
    return ("named", None) if _DAY_SPAN.fullmatch(c) or _NAMED_PERIOD.fullmatch(c) else None


def _period_heading(cells: list[str], below: list[tuple[int, list[str]]]) -> bool:
    """Is the row a heading of years, months or dates ("Region | 2022 | 2023 | 2024") over the values under it? Its other cells are
    column names, its periods are of one kind and follow each other, and the cells under them are something else: a record's
    dates stand over dates, its years over years. Two years alone must be next to each other, as amounts can look like years,
    and one period or two stand over numbers: a date over "TBD" is a record's."""
    kinds: Counter = Counter()
    at: dict[int, tuple[str, int | None]] = {}
    days: list[int] = []
    for i, c in enumerate(cells):
        if not c:
            continue
        p = _period(c)
        if p is not None:
            at[i] = p
            kinds[p[0]] += 1
        elif c.isdigit() and len(c) <= 2:
            days.append(i)
        elif not _label_like(c):
            return False
    if not at and len(days) >= MANY_DAYS and all(int(cells[b]) == int(cells[a]) + 1 for a, b in zip(days, days[1:])):
        kind, at = "day", {i: ("day", int(cells[i])) for i in days}
    elif not at or days or len(kinds) > 1:
        return False
    else:
        kind = next(iter(kinds))
    places = [v for _k, v in at.values()]
    if None in places:
        if len({cells[i].casefold() for i in at}) < len(at):
            return False
    else:
        steps = [b - a for a, b in zip(places, places[1:])]
        if steps and not (all(x > 0 for x in steps) or all(x < 0 for x in steps)):
            return False
        if kind == "year" and (not steps or len(steps) == 1 and abs(steps[0]) != 1):
            return False
    vals = [row[i] for _, row in below[:5] for i in at if i < len(row) and row[i]]
    same = sum(1 for v in vals if (_period(v) or ("",))[0] == kind)
    if len(at) < 3 and (len(vals) < 2 or sum(1 for v in vals if _amount(v) is not None) * 3 < 2 * len(vals)):
        return False
    return bool(vals) and same * 3 <= len(vals)


def _heading_like(cells: list[str], below: list[tuple[int, list[str]]]) -> bool:
    return _header_like(cells) or _period_heading(cells, below)


def _header_at(rows: list[tuple[int, list[str]]]) -> int | None:
    """Position of the header among the first HEADER_SCAN non-empty rows: a row whose cells are mostly
    column-name-like (or a heading of years, months or dates), with the most non-empty cells; near ties (within a quarter) go to
    the earliest, because a header with a blank cell has fewer cells than the full data rows under it. None: no row looks like one."""
    cands: list[tuple[int, int]] = []
    records: list[frozenset[int]] = []              # rows with an amount of money: nothing under one, shaped like it, is a heading
    for k, (_, cells) in enumerate(rows[:HEADER_SCAN]):
        filled = [c for c in cells if c]
        if len(filled) > 1 and any(_MONEY.fullmatch(c) for c in filled):
            records.append(_filled(cells))
            continue
        labels = sum(1 for c in filled if _label_like(c))
        if filled and (labels * 2 > len(filled) and not any(len(r) > 2 and _jaccard(_filled(cells), r) >= 0.6 for r in records)
                       or len(filled) > 1 and _period_heading(cells, rows[k + 1:k + 6])):
            cands.append((k, len(filled)))
    if not cands:
        return None
    top = max(n for _, n in cands)
    return next(k for k, n in cands if n * 4 >= top * 3)


def _norm_row(cells: list[str]) -> list[str]:
    out = [c.casefold() for c in cells]
    while out and not out[-1]:
        out.pop()
    return out


def _filled(cells: list[str]) -> frozenset[int]:
    return frozenset(i for i, c in enumerate(cells) if c)


def _jaccard(a: frozenset[int], b: frozenset[int]) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def _is_text_row(cells: list[str]) -> bool:
    """A line of text rather than a row of a table: one cell (a title, sub-heading or note), "Label: value"
    cells only, or a label ending in ":" and its value."""
    filled = [c for c in cells if c]
    if len(filled) == 1:
        return True
    if all(_KEY_VALUE.match(c) for c in filled):
        return True
    return len(filled) == 2 and filled[0].rstrip().endswith(":")


def _note_like(cells: list[str]) -> bool:
    """A text row inside a table that is a note rather than a record with most cells empty: "Label: value"
    lines, a sentence, or a line starting like a footnote. A short single cell ("Rhea Castellan", "East") stays
    a data row: a record is kept when its other cells are blank."""
    filled = [c for c in cells if c]
    if not filled:
        return False
    if all(_KEY_VALUE.match(c) for c in filled) or filled[0].rstrip().endswith(":"):
        return True
    first = filled[0]
    return len(filled) == 1 and (len(first) > 80 or len(first.split()) >= 8 or bool(_NOTE_START.match(first)))


def _group_names(upper: list[str], lower: list[str], below: list[tuple[int, list[str]]]) -> bool:
    """Does `upper` read as group names over the column names in `lower` (two header rows)? Group names span
    several columns: written once over a merged range, the upper row has fewer cells than the lower one; written
    out in every column, it repeats a name. A row as full as the one under it with every name different is a
    header in its own right, and the row under it the first record (one with "TBD" or "N/A" where a date or a
    number goes): taking that record as the header would drop it from the table's rows and name every column
    after its values. So is a lower row holding a number, date or address over a column of such values (a
    serial number over serial numbers): column names are words, whatever the row above repeats."""
    names = [c.casefold() for c in upper if c]
    if not (len(names) < sum(1 for c in lower if c) or len(set(names)) < len(names)):
        return False
    return not _value_over_values(lower, below)


def _value_over_values(cells: list[str], below: list[tuple[int, list[str]]]) -> bool:
    """The row holds a number, date or address over a column whose rows under it hold such values (a serial
    number over serial numbers): it is a record like them, not a row of column names."""
    for i, c in enumerate(cells):
        if c and not _label_like(c):
            vals = [b[i] for _, b in below if i < len(b) and b[i]]
            if vals and sum(1 for v in vals if not _label_like(v)) * 3 >= 2 * len(vals):
                return True
    return False


@functools.lru_cache(maxsize=65536)
def _total_words(c: str) -> tuple[str, str, str] | None:
    """(how sure, what it measures, whose) when a cell reads as a total's label: "total" (that word alone: "Total", "Sub-total",
    "Grand total"), "of" (with plain words beside it, or said of someone: "Total hours", "Total for May", "Total for Contoso"), "maybe" ("Balance", "Average", "Count": a
    record can be called that), or "named" (before or after other words: "Contoso Total", and "Total Quality Logistics"; whose =
    those words)."""
    low = fold(c)
    if len(c) > MAX_LABEL or not _ANY_TOTAL.search(low):
        return None
    words = re.findall(r"[^\W_]+", re.sub(r"\([^()]*\)", " ", low))
    said = set(words)
    measure = "mean" if said & _MEANS else "count" if said & _COUNTS and not said & _TOTALS else "sum"
    other = [w for w in words if not (w in _TOTALS or w in _MAYBE or w in _PLAIN or w.isdigit())]
    if not other:
        if not said & _TOTALS:
            return ("maybe", measure, "") if said & _MAYBE else None
        return ("total" if said <= _TOTALS | {"grand", "sub", "general", "geral", "generale"} else "of"), measure, ""
    ends = [k for k, w in enumerate(words) if w in _TOTALS]
    if not ends:
        return None
    if ends[-1] == len(words) - 1:
        rest = words[:ends[-1]]
        rest = rest[:-1] if rest and rest[-1] in ("sub", "grand") else rest
    elif ends[0] == 0 or ends[0] == 1 and words[0] in ("sub", "grand"):
        rest = words[ends[0] + 1:]
        if len(rest) > 1 and rest[0] in ("for", "of", "de", "fur", "pour", "per", "di"):
            return "of", measure, ""                  # "Total for Lena Moreau" is nobody's name
    else:
        return None
    return "named", measure, " ".join(rest)


MAX_LABEL = 160             # a total's label holds its group's name: "Total for <a customer>:<a project>"


def _total_label(cells: list[str]) -> tuple[int, str, str, str] | None:
    """(its column, how sure, what it measures, whose) of the cell that reads as a total's label, in a row that holds a number: the
    first word of the row, or one of the two after it when nothing but a total's words stands there ("Contoso | Total | 300"). A word that
    can be a record's own ("Net", "Balance") is one only as the first word of a row with at most one more: ".NET" is a skill."""
    if not _ANY_TOTAL.search(fold("\n".join(cells))):
        return None                       # nearly every row: one look at all of it
    seen = 0
    for i, c in enumerate(cells):
        if not c or not _label_like(c.rstrip(" :.")[:60]) or len(c) > MAX_LABEL:
            continue
        got = _total_words(c)
        if got and got[0] == "maybe" and (seen or sum(1 for k, x in enumerate(cells) if k != i and x and _label_like(x)) > 1):
            got = None
        if got and (got[0] != "named" or not seen):
            return (i, *got) if any(_amount(x) is not None for k, x in enumerate(cells) if k != i and x) else None
        seen += 1
        if seen == 3:
            return None
    return None


@functools.lru_cache(maxsize=65536)
def _amount(c: str) -> tuple[float, float] | None:
    """(number, half its last written decimal) of a cell that is a number, as rounded amounts add up only about; None for a date
    or words."""
    if not c or len(c) > 40:
        return None
    try:
        v = float(c)
        if v != v or v in (float("inf"), float("-inf")):
            return None
    except ValueError:
        if not any(ch.isdigit() for ch in c) or _DATE.fullmatch(c):
            return None
        v = values.to_number(c)
        if v is None:
            return None
    m = re.search(r"[.,](\d+)\D*$", c)
    n = len(m.group(1)) if m and not re.search(r"\d[,.]\d{3}\D*$", c) else 0
    return float(v), 0.5 * 10 ** -n if n else 0.0


class _Sums:
    """What the rows above add up to in each column: all of them, those since the last total, and the totals themselves."""
    __slots__ = ("all", "since", "totals", "last")

    def __init__(self, other: "_Sums | None" = None):
        self.all = {k: list(v) for k, v in other.all.items()} if other else {}
        self.since = {k: list(v) for k, v in other.since.items()} if other else {}
        self.totals = {k: list(v) for k, v in other.totals.items()} if other else {}
        self.last = other.last if other else {}

    @staticmethod
    def _add(to: dict[int, list], nums: dict[int, tuple[float, float]]) -> None:
        for i, (v, half) in nums.items():
            got = to.setdefault(i, [0.0, 0, 0.0])
            got[0] += v
            got[1] += 1
            got[2] += half

    def row(self, nums: dict[int, tuple[float, float]]) -> None:
        self._add(self.all, nums)
        self._add(self.since, nums)

    def total(self, nums: dict[int, tuple[float, float]]) -> None:
        self._add(self.totals, nums)
        self.since, self.last = {}, nums

    def says(self, i: int, num: tuple[float, float], measure: str, least: int, whole: dict[int, list]) -> bool:
        """Is the number in column `i` the sum (or the average, or the count) of at least `least` numbers above it, of the whole
        table, of the totals above, or what is left of the last total?"""
        v, half = num
        for held in (self.since.get(i), self.all.get(i), whole.get(i), self.totals.get(i)):
            if not held or held[1] < least:
                continue
            want = held[1] if measure == "count" else held[0]
            slack = max(half, 1e-9) + abs(want) * 1e-9 + min(held[2], abs(want) * 0.005)
            if want and abs(v - want) <= slack:
                return True
            if measure == "mean" and held[1] > 1 and abs(v - held[0] / held[1]) <= max(half, 0.005) + 1e-9:
                return True
        last, since = self.last.get(i), self.since.get(i)
        return bool(last and since and measure == "sum" and any(abs(v - w) <= half + since[2] + 1e-6 for w in (
            last[0] + since[0], last[0] - since[0]) if w))


# ------------------------------------------------------------------------------------------------- segments

class _Table:
    """A table being built while a sheet is split: its header, rows (absolute column positions) and what its
    columns hold (how many cells, how many typed: numbers, dates, addresses... rather than words)."""

    def __init__(self, header: tuple[int, list[str]] | None, title: str, agg: set[int], groups: list[str] | None = None):
        self.groups = groups                   # the row of group names over the column names, when the sheet has two heading rows
        self.header_row = header[0] if header else 0
        self.header_cells = list(header[1]) if header else []
        self.header_key = _norm_row(self.header_cells) if header else None
        self.pattern = _filled(self.header_cells) if header else frozenset()
        self.title = title
        self.agg = agg
        self.rows: list[tuple[int, list[str], str]] = []
        self.labelled: set[int] = set()        # rows with a cell that reads as a total's label
        self.at: dict[int, int] = {}           # row number -> its position in self.rows (a row is in a table once)
        if header:
            self.at[header[0]] = 0
            self.rows.append((header[0], list(header[1]), "header"))
        self.repeated = 0
        self.n_cells: Counter = Counter()
        self.n_typed: Counter = Counter()
        self.values: dict[int, set[str]] = {}
        self.data_rows = 0
        self.first_filled = 0          # data rows with a value in the table's first column
        self.span: list[int] | None = None                  # first and last column any row fills
        self.key_first = 0
        if header:
            self._widen(self.header_cells, 0)
            self.key_first = self.span[0] if self.span else 0

    def _widen(self, cells: list[str], lo: int) -> None:
        first = next((i for i in range(lo, len(cells)) if cells[i]), None)
        if first is None:
            return
        last = len(cells) - 1
        while last > first and not cells[last]:
            last -= 1
        if self.span is None:
            self.span = [first, last]
        else:
            self.span[0], self.span[1] = min(self.span[0], first), max(self.span[1], last)

    def is_repeat(self, cells: list[str]) -> bool:
        key = self.header_key
        if not key:
            return False
        i = self.key_first             # most rows differ in the header's first cell: no need to fold them all
        if i >= len(cells) or cells[i].casefold() != key[i]:
            return False
        return _norm_row(cells) == key

    def add_repeat(self, n: int, cells: list[str]) -> None:
        if n in self.at:
            self._merge(n, cells, "header", 0)
            return
        self.repeated += 1
        self.at[n] = len(self.rows)
        self.rows.append((n, cells, "header"))
        self._widen(cells, 0)

    def add(self, n: int, cells: list[str], role: str | None = None, lo: int = 0) -> None:
        """`lo`: the cells before it are known to be empty (a block's first column), so loops start there: a
        table far right of column A costs no more than one at column A."""
        if role is None:
            role = self._first_role(n, cells[lo:] if lo else cells)
        if n in self.at:
            self._merge(n, cells, role, lo)
            return
        self.at[n] = len(self.rows)
        self.rows.append((n, cells, role))
        self._widen(cells, lo)
        if role == "data":
            self._count(cells, lo)

    def _first_role(self, n: int, cells: list[str]) -> str:
        """The role a row has while the sheet is split: whether a row that reads as a total is one is settled when the table is
        whole (_settle_totals)."""
        if n in self.agg:
            return "summary"
        got = _total_label(cells)
        if got:
            self.labelled.add(n)
        return "summary" if got and got[1] in ("total", "of") else "data"

    def _merge(self, n: int, cells: list[str], role: str, lo: int) -> None:
        """Another part of a row the table holds already (two column blocks of one band going on with this
        table): the parts become one row, so each row number is in the table once with all its cells (stored
        twice, one part would overwrite the other)."""
        k = self.at[n]
        _, old, old_role = self.rows[k]
        width = max(len(old), len(cells))
        merged = [(old[i] if i < len(old) else "") or (cells[i] if i < len(cells) else "") for i in range(width)]
        roles = {old_role, role}
        if roles <= {"header"}:
            new_role = "header"
        elif roles & {"data", "summary"}:
            new_role = "summary" if "summary" in roles else self._first_role(n, merged)
        else:
            new_role = "note"
        self.rows[k] = (n, merged, new_role)
        self._widen(cells, lo)
        if old_role == "data" and new_role != "data":
            self.data_rows -= 1              # its cells stay in the column profile: they were a record's
        if new_role == "data":
            self._count(cells if old_role == "data" else merged, lo if old_role == "data" else 0,
                        new_row=old_role != "data")

    def _count(self, cells: list[str], lo: int, new_row: bool = True) -> None:
        """A data row's cells into the column profile (how many cells, how many typed, which values)."""
        if new_row:
            self.data_rows += 1
        if not self.pattern:
            self.pattern = _filled(cells)
        for i in range(lo, len(cells)):
            c = cells[i]
            if not c:
                continue
            self.n_cells[i] += 1
            if not _label_like(c):
                self.n_typed[i] += 1
            seen = self.values.setdefault(i, set())
            if len(seen) < MAX_VALUES_PER_COLUMN:
                seen.add(c.casefold())

    def add_text(self, rows: list[tuple[int, list[str]]]) -> None:
        """Text rows found inside or right after the table: notes, or records with most cells blank."""
        for n, cells in rows:
            self.add(n, cells, "note" if _note_like(cells) and not _total_label(cells) else None)

    def typed(self, i: int) -> float | None:
        """The share of the column's cells that are typed, or None when it has fewer than two."""
        n = self.n_cells[i]
        return self.n_typed[i] / n if n >= 2 else None

    def fits(self, cells: list[str]) -> bool:
        """A cell holds a value this column already holds: the row is data, never a new header."""
        return any(c and c.casefold() in self.values.get(i, ()) for i, c in enumerate(cells))

    def holds_kind(self, cells: list[str]) -> bool:
        """A cell holds a number, date or address where the column holds those: the row is a record of this
        table (a column name is a word), so it is never taken as a new header."""
        for i, c in enumerate(cells):
            if c and not _label_like(c):
                t = self.typed(i)
                if t is not None and t >= 2 / 3:
                    return True
        return False

    def partial_record(self, cells: list[str], pattern: frozenset[int]) -> bool:
        """The row fills only columns the header names, each a column of words holding words: a record with its
        other cells blank (rows like it under it line up with it, not with the header), not a new header."""
        filled = _filled(cells)
        if not filled or not filled <= pattern:
            return False
        for i in filled:
            t = self.typed(i)
            if t is None or t >= 2 / 3:
                return False
        return True

    def type_break(self, cells: list[str]) -> bool:
        """Most of the typed columns the row fills hold a column-name-like word in it."""
        hits = total = 0
        for i, c in enumerate(cells):
            t = self.typed(i)
            if c and t is not None and t >= 2 / 3:
                total += 1
                hits += _label_like(c)
        return total > 0 and hits * 2 > total

    def profile_changed(self, below: list[tuple[int, list[str]]]) -> bool:
        """The rows under a candidate header hold another kind of value than this table's rows do, or fill a
        column this table never filled."""
        if not below or self.data_rows < 2:
            return False
        cols: dict[int, list[bool]] = {}
        for _, cells in below:
            for i, c in enumerate(cells):
                if c:
                    cols.setdefault(i, []).append(not _label_like(c))
        for i, kinds in cols.items():
            if not self.n_cells[i]:
                if self.data_rows >= 3:
                    return True
                continue
            t = self.typed(i)
            if t is not None and abs(sum(kinds) / len(kinds) - t) >= 0.6:
                return True
        return False

    def columns(self) -> tuple[int, int]:
        return (self.span[0], self.span[1]) if self.span else (0, 0)

    def segment(self) -> Segment:
        self._settle_totals()
        c0, c1 = self.columns()
        rows = [(n, _trim(cells[c0:c1 + 1]), role) for n, cells, role in self.rows]
        head = self._names()[c0:c1 + 1] if self.header_row else []
        width = max([len(head)] + [len(cells) for _, cells, _ in rows] + [1])
        header = [head[i] if i < len(head) and head[i] else f"Column {i + 1}" for i in range(width)]
        nums = [n for n, _, _ in rows]
        return Segment(seg=0, kind="table", first_row=min(nums), last_row=max(nums), first_col=c0 + 1,
                       last_col=c1 + 1, header_row=self.header_row, header=header, title=self.title,
                       rows=sorted(rows, key=lambda r: r[0]), repeated_headers=self.repeated)

    def _names(self) -> list[str]:
        """The column names, with the group names written over them where they are needed: a column with no name of its own takes
        the one above it, and a name used more than once says its group ("January Hours", "February Hours")."""
        names = list(self.header_cells)
        if not self.groups:
            return names
        names += [""] * (len(self.groups) - len(names))
        used = Counter(c.casefold() for c in names if c)
        group = ""
        for i, c in enumerate(names):
            group = (self.groups[i] if i < len(self.groups) else "") or group
            if not c:
                names[i] = self.groups[i] if i < len(self.groups) else ""
            elif used[c.casefold()] > 1 and group and group.casefold() != c.casefold():
                names[i] = f"{group} {c}"
        return names

    def _settle_totals(self) -> None:
        """Which rows that read as a total are one. A total's number is the sum of the rows it stands under (_Sums.says), so a record
        whose name only begins with such a word stays a record. A row that says "Total" and nothing else beside its numbers, where a
        total stands (the last row of its group), is a total without that: there is no record it could be. Every other row whose
        numbers do not tell stays data, where it is seen. A row with a name ("Total Quality Logistics") that adds up is no total
        when a total under it counts it in. A last row with no label at all is a total when it adds up."""
        rows = self.rows
        first = self.columns()[0]
        maybe: dict[int, tuple[int, str, str, str] | None] = {}
        for k, (n, cells, role) in enumerate(rows):
            if role in ("data", "summary"):
                got = _total_label(cells) if n in self.labelled else None
                if got or n in self.agg:
                    maybe[k] = got
                elif role == "summary":
                    rows[k] = (n, cells, "data")
        k = len(rows) - 1
        n, cells, role = rows[k]
        if role == "data" and k not in maybe and (first >= len(cells) or not cells[first]) and all(
                _amount(c) is not None for c in cells if c) and sum(1 for r in rows if r[2] == "data") >= 3:
            maybe[k] = (-1, "unnamed", "sum", "")
        if not maybe:
            return
        cols = {i for k in maybe for i, c in enumerate(rows[k][1]) if c and _amount(c) is not None}
        at_first = min((got[0] for got in maybe.values() if got and got[0] >= 0), default=0)
        cols -= {i for i in cols if i < at_first and self._running_number(i)}

        def nums(cells: list[str]) -> dict[int, tuple[float, float]]:
            return {i: a for i in cols if i < len(cells) and (a := _amount(cells[i])) is not None}

        whole: dict[int, list] = {}
        for k, (n, cells, role) in enumerate(rows):
            if role == "data" and k not in maybe:
                _Sums._add(whole, nums(cells))
        sums = _Sums()                       # the rows above, with the named totals not settled yet read as totals
        counted: _Sums | None = None         # the same with those read as records
        open_: list[int] = []

        def settle(as_totals: bool) -> None:
            nonlocal sums, counted
            for k in open_:
                rows[k] = (rows[k][0], rows[k][1], "summary" if as_totals else "data")
            if not as_totals and counted is not None:
                sums = counted
            open_.clear()
            counted = None

        for k, (n, cells, role) in enumerate(rows):
            if role in ("header", "note"):
                continue
            here = nums(cells)
            if k not in maybe:
                sums.row(here)
                if counted is not None:
                    counted.row(here)
                continue
            got = maybe[k]
            if n in self.agg or got is None:
                is_total, unsure = True, False
            else:
                at, how, measure, whose = got
                above = rows[k - 1][1] if k and rows[k - 1][2] != "header" else []
                bare = not any(c and i != at and _amount(c) is None and not ((_total_words(c) or ("",))[0] in ("total", "of") or (
                    i < at and i < len(above) and above[i] == c)) for i, c in enumerate(cells))
                named = how == "named" and self._is_group(k, whose)
                least = 1 if how in ("total", "of") or named or how == "unnamed" and sums.last else 2
                some = any(sums.says(i, x, measure, least, whole) for i, x in here.items())
                if how == "named" and not named:
                    is_total = bare and bool(here) and all(sums.says(i, x, measure, least, whole) for i, x in here.items())
                    unsure = is_total
                else:
                    is_total, unsure = some, False
                    if not is_total and counted is not None and any(
                            counted.says(i, x, measure, least, whole) for i, x in here.items()):
                        settle(False)
                        is_total = True
                    elif not is_total and how == "total" and bare:
                        after = rows[k + 1] if k + 1 < len(rows) else None
                        is_total = (after is None or after[2] in ("header", "note") or k + 1 in maybe or after[0] > n + 1
                                    or [bool(_amount(c)) for c in after[1] if c] == [False])     # the next group's name alone
            if not is_total:
                rows[k] = (n, cells, "data")
                sums.row(here)
                if counted is not None:
                    counted.row(here)
                continue
            rows[k] = (n, cells, "summary")
            if unsure:
                counted = counted or _Sums(sums)
                counted.row(here)
                open_.append(k)
            elif open_:
                settle(True)
            sums.total(here)

    def _running_number(self, i: int) -> bool:
        """Does column `i` number the rows (1, 2, 3...)? Its third number is the sum of the two above it, and no total."""
        said = [cells[i] for _n, cells, role in self.rows if role in ("data", "summary") and i < len(cells) and cells[i]]
        nums = [int(c) for c in said if c.isdigit() and len(c) < 7]
        return len(nums) > 1 and len(nums) == len(said) and sum(b == a + 1 for a, b in zip(nums, nums[1:])) * 5 >= 4 * (len(nums) - 1)

    def _is_group(self, k: int, whose: str) -> bool:
        """Do the rows right above row `k` belong to the group a total names ("Contoso Total" under Contoso's rows)? A group's name may
        stand in its first row only, the cells under it left blank."""
        if not whose:
            return False
        words = whose.split()
        blank: set[int] | None = None
        for j in range(k - 1, max(-1, k - 1 - GROUP_ROWS), -1):
            _n, cells, role = self.rows[j]
            if role == "summary":
                break
            if role != "data":
                continue
            for i, c in enumerate(cells):
                if c and (blank is None or i in blank) and _amount(c) is None and _plain_words(c) == words:
                    return True
            empty = {i for i in range(len(self.header_cells) or len(cells)) if i >= len(cells) or not cells[i]}
            blank = empty if blank is None else blank & empty
            if not blank:
                break
        return False


def _plain_words(c: str) -> list[str]:
    return re.findall(r"[^\W_]+", fold(c))


def _trim(cells: list[str]) -> list[str]:
    out = list(cells)
    while out and not out[-1]:
        out.pop()
    return out


def _one_per_row(rows: list[tuple[int, list[str]]]) -> list[tuple[int, list[str]]]:
    """Parts of the same row (from two column blocks) made one row: a segment holds each row number once."""
    out: dict[int, list[str]] = {}
    for n, cells in rows:
        old = out.get(n)
        if old is None:
            out[n] = list(cells)
            continue
        if len(old) < len(cells):
            old.extend([""] * (len(cells) - len(old)))
        for i, c in enumerate(cells):
            if c and not old[i]:
                old[i] = c
    return list(out.items())


def _text_segment(rows: list[tuple[int, list[str]]]) -> Segment:
    rows = _one_per_row(rows)
    cols = [i for _, cells in rows for i, c in enumerate(cells) if c]
    c0, c1 = min(cols), max(cols)
    nums = [n for n, _ in rows]
    return Segment(seg=0, kind="text", first_row=min(nums), last_row=max(nums), first_col=c0 + 1, last_col=c1 + 1,
                   rows=[(n, _trim(cells[c0:c1 + 1]), "text") for n, cells in sorted(rows, key=lambda r: r[0])])


def text_line(cells: list[str]) -> str:
    """A text row as one line: its non-empty cells joined by " | ", except after a label ending in ":" ("Client:"
    "Northwind" reads "Client: Northwind")."""
    out = ""
    for c in cells:
        if c:
            out += (" " if out.endswith(":") else " | " if out else "") + c
    return out


def _title(rows: list[tuple[int, list[str]]]) -> str:
    return "\n".join(text_line(cells) for _, cells in rows)[:MAX_TITLE_CHARS]


def _restrict(rows: list[tuple[int, list[str]]], c0: int, c1: int) -> list[tuple[int, list[str]]]:
    """The rows' cells in columns c0..c1 (positions kept), rows left empty dropped."""
    out = []
    for n, cells in rows:
        part = [""] * c0 + cells[c0:c1 + 1]
        part = _trim(part)
        if any(part):
            out.append((n, part))
    return out


class _Splitter:
    """Splits one sheet's non-empty rows into segments (see the module docstring)."""

    def __init__(self, agg: set[int]):
        self.agg = agg
        self.done: list[Segment] = []
        self.tables: list[_Table] = []
        self.pending: list[tuple[int, list[str]]] = []      # text rows not placed yet
        self.open: list[tuple[_Table, int, int]] = []       # tables the next band may go on with, and their columns
        self.gap = 0                                        # blank rows right above the band being split
        self.split = False                                  # the band is split into blocks at blank columns

    def run(self, rows: list[tuple[int, list[str]]]) -> list[Segment]:
        last = None
        for band in self._bands(rows):
            self.gap = band[0][0] - last - 1 if last is not None else 0
            last = band[-1][0]
            touched: list[tuple[_Table, int, int]] = []
            blocks = self._blocks(band)
            if len(blocks) > 1 and self.open:
                blocks = self._rejoin(blocks)
            self.split = len(blocks) > 1
            for c0, c1, block in blocks:
                self._block(c0, c1, block, touched)
            if touched:
                self.open = touched
        if self.pending:
            self.done.append(_text_segment(self.pending))
        segs = self.done + [t.segment() for t in self.tables]
        segs.sort(key=lambda s: (s.first_row, s.first_col))
        for k, s in enumerate(segs):
            s.seg = k
        return segs

    @staticmethod
    def _bands(rows):
        """Runs of rows with no blank row between them."""
        band: list[tuple[int, list[str]]] = []
        for row in rows:
            if band and row[0] > band[-1][0] + 1:
                yield band
                band = []
            band.append(row)
        if band:
            yield band

    def _blocks(self, band):
        """The band's column groups, left to right: split at a blank column only where both sides look like
        tables of their own (each with a column-name-like header and rows under it, and headers on different rows,
        a column name used again, or rows that do not line up: a quarter of them filled on one side only).
        Otherwise a blank column is a spacer inside one table. Each column run's rows are found once (a set of
        row numbers), so the cost stays near the number of cells however many blank columns the sheet has; past
        MAX_COLUMN_RUNS runs the band is one block (every cell is still kept)."""
        occupied = sorted({i for _, cells in band for i, c in enumerate(cells) if c})
        runs: list[list[int]] = []
        for i in occupied:
            if runs and i == runs[-1][1] + 1:
                runs[-1][1] = i
            else:
                runs.append([i, i])
        if len(runs) == 1 or len(runs) > MAX_COLUMN_RUNS:
            return [(runs[0][0], runs[-1][1], _restrict(band, runs[0][0], runs[-1][1]))]
        run_of = {i: k for k, (c0, c1) in enumerate(runs) for i in range(c0, c1 + 1)}
        filled: list[set[int]] = [set() for _ in runs]       # the band's rows with a cell in each run
        for n, cells in band:
            for i, c in enumerate(cells):
                if c:
                    filled[run_of[i]].add(n)
        by_no = dict(band)
        groups = [[*runs[0], filled[0]]]
        for run, rows in zip(runs[1:], filled[1:]):
            left = groups[-1]
            if self._side_by_side(by_no, left, (run[0], run[1], rows)):
                groups.append([*run, rows])
            else:
                left[1] = run[1]
                left[2] = left[2] | rows
        return [(c0, c1, _restrict([(n, by_no[n]) for n in sorted(rows)], c0, c1)) for c0, c1, rows in groups]

    def _rejoin(self, blocks):
        """Neighbouring blocks that would both go on with the same open table are one block again: the table
        above spans the blank column (a spacer inside it), and two blocks going on with it would give it every
        row twice, as two half rows (a name cut off from its other cells). Blocks that start a table of their
        own stay apart."""
        out = [blocks[0]]
        for blk in blocks[1:]:
            a = out[-1]
            table = self._open_for(a[0], a[1])
            if (table is not None and table is self._open_for(blk[0], blk[1])
                    and self._would_continue(table, a, self.pending) and self._would_continue(table, blk, [])):
                rows = sorted(_one_per_row(a[2] + blk[2]))
                out[-1] = (a[0], blk[1], rows)
            else:
                out.append(blk)
        return out

    def _would_continue(self, table: _Table, block, pending) -> bool:
        """Would _block go on with `table` for this block (the same test, without placing anything)?"""
        c0, c1, rows = block
        if c0 == c1:
            return False
        k = 0
        while k < len(rows) and _is_text_row(rows[k][1]):
            k += 1
        if k == len(rows):
            return False
        return self._continues(table, rows[k:], titled=bool(pending or k), cols=(c0, c1))

    @staticmethod
    def _side_by_side(by_no: dict[int, list[str]], left, right) -> bool:
        """left/right: (first column, last column, row numbers with a cell there)."""
        (l0, l1, nl_all), (r0, r1, nr_all) = left, right
        if len(nl_all) < 2 or len(nr_all) < 2 or l0 == l1 and r0 == r1:
            return False

        def head(c0: int, c1: int, nums: set[int]):
            top = [(n, [""] * c0 + by_no[n][c0:c1 + 1]) for n in heapq.nsmallest(HEADER_SCAN, nums)]
            at = _header_at(top)
            return None if at is None or not _heading_like(top[at][1], top[at + 1:]) else top[at]

        hl, hr = head(l0, l1, nl_all), head(r0, r1, nr_all)
        if hl is None or hr is None:
            return False
        nl, nr = {n for n in nl_all if n > hl[0]}, {n for n in nr_all if n > hr[0]}
        if not nl or not nr:
            return False
        if hl[0] != hr[0]:
            return True
        if {c.casefold() for c in hl[1] if c} & {c.casefold() for c in hr[1] if c}:
            return True
        return len(nl & nr) / len(nl | nr) < 0.75

    def _block(self, c0: int, c1: int, rows, touched) -> None:
        if c0 == c1:
            # one column next to wider rows: titles, notes, a record's lone cell; placed with what follows
            self.pending.extend(rows)
            return
        k = 0
        while k < len(rows) and _is_text_row(rows[k][1]):
            k += 1
        lead, rest = rows[:k], rows[k:]
        if not rest:
            self.pending.extend(lead)
            return
        cols = (c0, c1) if self.split else None
        cur = self._open_for(c0, c1)
        if cur is not None and self._continues(cur, rest, titled=bool(self.pending or lead), cols=cols):
            cur.add_text(self.pending + lead)
            self.pending = []
            self._scan(cur, rest, touched, c0, c1)
            return
        text = self.pending + lead
        at = _header_at(rest)
        if at:
            text += rest[:at]
        if text:
            self.done.append(_text_segment(text))
        self.pending = []
        over = rest[at - 1] if at else None       # group names over the column names ("January" over "Hours", "Amount")
        if over is not None and not (over[0] == rest[at][0] - 1 and len(_filled(over[1])) > 1
                                     and _group_names(over[1], rest[at][1], rest[at + 1:at + 4])):
            over = None
        table = self._new(rest[at] if at is not None else None, _title(text), over[1] if over else None)
        self._scan(table, rest[at + 1:] if at is not None else rest, touched, c0, c1)

    def _new(self, header, title: str, groups: list[str] | None = None) -> _Table:
        table = _Table(header, title, self.agg, groups)
        self.tables.append(table)
        return table

    def _open_for(self, c0: int, c1: int) -> _Table | None:
        """The open table whose columns most overlap c0..c1 (at least half of the block's)."""
        best, best_n = None, 0
        for table, t0, t1 in self.open:
            n = min(c1, t1) - max(c0, t0) + 1
            if n > best_n:
                best, best_n = table, n
        return best if best is not None and best_n * 2 >= c1 - c0 + 1 else None

    def _continues(self, table: _Table, rest, titled: bool, cols: tuple[int, int] | None = None) -> bool:
        """After blank rows: does this block go on with the table above? A repeat of its header goes on with it
        (a printed page's header) unless text stands above it: then it is a new section with the same columns,
        and its title ("Closed", "July") belongs to its rows. `cols`: the block's columns when its band was
        split at a blank column (its rows are cut to them)."""
        n, cells = rest[0]
        if table.is_repeat(cells):
            return not titled
        if not _heading_like(cells, rest[1:6]):
            return True
        return not self._new_header(table, cells, rest[1:4], titled, gap=max(1, self.gap), cols=cols)

    @staticmethod
    def _new_header(table: _Table, cells: list[str], below, titled: bool, gap: int,
                    cols: tuple[int, int] | None = None) -> bool:
        """Is this column-name-like row the header of a new table rather than a row of `table`? Evidence: the
        rows under it line up with it and not with the table's header; or text right above it (a title) with
        rows under it that it names; or it names typed columns and the rows under it hold other kinds of values;
        or, after `gap` blank rows, it holds column names only (see _after_gap). `cols`: the block's columns when
        its band was split at a blank column: the rows under the row fill only those, so the row is lined up
        against the part of the table's header over them (not the whole width, which any cut row would miss)."""
        if (gap or titled) and not table.is_repeat(cells) and _period_heading(cells, below):
            return True                     # years, months or dates over other values: no record of the table above
        if (not _header_like(cells) or table.is_repeat(cells) or table.fits(cells) or table.holds_kind(cells)
                or _value_over_values(cells, below)):
            return False
        ph = _filled(cells)
        pt = table.pattern
        if cols is not None:
            pt = frozenset(i for i in pt if cols[0] <= i <= cols[1])
        jac = _jaccard(ph, pt)
        if below:
            closer = sum(_jaccard(_filled(b), ph) - _jaccard(_filled(b), pt) for _, b in below) / len(below)
            if jac < 0.6 and closer > 0.2 and not table.partial_record(cells, pt):
                return True
        names_typed = False
        for i, c in enumerate(cells):
            if c and _label_like(c):
                vals = [b[i] for _, b in below if i < len(b) and b[i]]
                if vals and sum(1 for v in vals if not _label_like(v)) * 3 >= 2 * len(vals):
                    names_typed = True
                    break
        # when in doubt a row stays data: a record read as a header would be missing from the table's rows
        if titled and below and (names_typed or gap and jac < 0.9):
            return True
        if names_typed and not table.header_row:
            # a table with no header so far: a row naming typed values under it is the header
            return True
        if names_typed and not table.data_rows and _group_names(table.header_cells, cells, below):
            # a header with no rows yet that reads as group names over this row (two header rows)
            return True
        if names_typed and table.type_break(cells) and table.profile_changed(below):
            return True
        return bool(gap and below) and _Splitter._after_gap(table, cells, below, gap)

    @staticmethod
    def _after_gap(table: _Table, cells: list[str], below, gap: int) -> bool:
        """After a blank row, the most common way a second table starts: a row of new column names (none of its
        cells a value the table holds, every one column-name-like). It is a header when the rows under it hold
        other kinds of values than the table's rows (numbers where the table has words, or the reverse), or when
        it puts a word where the table holds numbers, dates or addresses and the rows under it hold such values
        there again (a new table over the same kinds of values). After two or more blank rows one row under it
        is enough to show the change of kinds (after one blank row, two). A row of words over rows of words in a
        table of words stays data: nothing tells a record from a header there, and a record read as a header
        would be missing from its table's rows."""
        if not all(_label_like(c) for c in cells if c):
            return False
        if len(below) >= (1 if gap >= 2 else 2) and table.profile_changed(below):
            return True
        if table.type_break(cells):
            typed = [i for i, c in enumerate(cells) if c and (table.typed(i) or 0) >= 2 / 3]
            hits = 0
            for i in typed:
                vals = [b[i] for _, b in below if i < len(b) and b[i]]
                hits += bool(vals) and sum(1 for v in vals if not _label_like(v)) * 3 >= 2 * len(vals)
            if hits * 2 > len(typed):
                return True
        return False

    def _scan(self, table: _Table, rows, touched, c0: int, c1: int) -> None:
        held: list[tuple[int, list[str]]] = []
        for k, (n, cells) in enumerate(rows):
            tail = cells[c0:] if c0 else cells          # the cells before c0 are empty: tests need not walk them
            repeat = table.is_repeat(cells)
            if repeat and held and all(not _note_like(c) for _, c in held):
                # a title right above a repeat of the header: a new section with the same columns
                self.done.append(_text_segment(held))
                table = self._new((n, cells), _title(held))
                held = []
                continue
            if repeat:
                table.add_text(held)
                held = []
                table.add_repeat(n, cells)
                continue
            if _is_text_row(tail):
                held.append((n, cells))
                continue
            if (_header_like(tail) or held and _period_heading(cells, rows[k + 1:k + 6])) and self._new_header(
                    table, cells, rows[k + 1:k + 4], titled=bool(held), gap=0, cols=(c0, c1) if self.split else None):
                title = _title(held)
                groups = None
                if not held and len(table.rows) == 1 and table.header_row:
                    # two header rows (group names over the column names): the upper one titles the table
                    self.tables.remove(table)
                    groups = table.header_cells
                    held = [(table.header_row, table.header_cells)]
                    title = "\n".join(x for x in (table.title, _title(held)) if x)[:MAX_TITLE_CHARS]
                if held:
                    self.done.append(_text_segment(held))
                table = self._new((n, cells), title, groups)
                held = []
                continue
            table.add_text(held)
            held = []
            table.add(n, cells, lo=c0)
        table.add_text(held)
        for t, _, _ in touched:
            if t is table:
                return
        touched.append((table, c0, c1))


def _segments(rows: list[tuple[int, list[str]]], agg: set[int] | None = None) -> list[Segment]:
    """A sheet's non-empty rows (cells aligned from column A) as tables and text."""
    if not rows:
        return []
    agg = agg or set()
    cols = {i for _, cells in rows for i, c in enumerate(cells) if c}
    if len(cols) == 1:
        return _one_column(rows, agg)
    return _Splitter(agg).run(rows)


def _one_column(rows, agg: set[int]) -> list[Segment]:
    """A sheet with one column is one list: its header is the first column-name-like row, as for any sheet; the
    rows above it are its title."""
    at = _header_at(rows)
    under = rows[at + 1:] if at is not None else rows
    if under and all(_note_like(cells) for _, cells in under):
        # "Label: value" lines or sentences, perhaps under a title ("Monthly report" / "Client: Northwind"): a
        # cover sheet, not a list whose column is named by the title
        return [_text_segment(rows)]
    out: list[Segment] = []
    above = rows[:at] if at else []
    if above:
        out.append(_text_segment(above))
    table = _Table(rows[at] if at is not None else None, _title(above), agg)
    for n, cells in rows[at + 1:] if at is not None else rows:
        if table.is_repeat(cells):
            table.add_repeat(n, cells)
        else:
            table.add(n, cells)
    out.append(table.segment())
    for k, s in enumerate(out):
        s.seg = k
    return out


def _shape(raw: RawSheet) -> Tab:
    """Tables and text of one sheet as read."""
    status, note = raw.status, raw.note
    if note and status == "ok":
        status = "truncated"
    tab = Tab(name=raw.name, index=raw.index, hidden=raw.hidden, status=status, note=note)
    if not raw.rows:
        if status == "ok":
            tab.status = "empty"
        return tab
    # tables are found on folded copies of the cells (white space folded); the cells kept are the ones as written
    rows, written = raw.rows, {}
    for k, (n, cells) in enumerate(rows):
        folded = [_fold_ws(c) for c in cells]
        if any(f is not c for f, c in zip(folded, cells)):
            if rows is raw.rows:
                rows = list(raw.rows)
            rows[k] = (n, folded)
            written[n] = cells
    tab.segments = _segments(rows, raw.agg)
    if written:
        _restore_written(tab.segments, written)
    if raw.merged:
        _fill_merged(tab.segments, raw.merged)
    _set_main(tab)
    return tab


def _fill_merged(segments: list[Segment], merged: list[tuple[int, int, int, int]]) -> None:
    """The value of a merged cell in every record it covers: a vendor merged over three rows is the vendor of the three. Done when
    the tables are found, on records only: a title merged across the sheet stays one cell, and so does a line that is nothing but
    one merged cell; across, only columns with a name of their own are filled. A number is repeated with a remark
    (doctext.merged_value), so it is added up once."""
    for seg in segments:
        if seg.kind != "table":
            continue
        numbers = [n for n, _cells, _role in seg.rows]
        off = seg.first_col - 1
        for r1, r2, c1, c2 in merged:
            k = bisect.bisect_left(numbers, r1)
            if k == len(numbers) or numbers[k] != r1 or seg.rows[k][2] != "data" or not 0 <= c1 - off < len(seg.header):
                continue
            top = seg.rows[k][1]
            value = top[c1 - off] if c1 - off < len(top) else ""
            if not value or r1 == r2 and sum(1 for c in top if c) < 2:
                continue
            across = [i for i in range(c1 - off, min(c2 - off, len(seg.header) - 1) + 1)
                      if i == c1 - off or seg.header[i] != f"Column {i + 1}"]
            for j in range(k, bisect.bisect_right(numbers, r2)):
                n, cells, role = seg.rows[j]
                if role != "data":
                    continue
                new = cells + [""] * (across[-1] + 1 - len(cells))
                for i in across:
                    if not new[i]:
                        new[i] = doctext.merged_value(value)
                seg.rows[j] = (n, _trim(new), role)


def _restore_written(segments: list[Segment], written: dict[int, list[str]]) -> None:
    """Each segment row's cells as written (the folded copy found the tables): by column, where the written cell
    folds to the cell the segment holds (anything else, a merged or moved cell, stays as found)."""
    for seg in segments:
        off = seg.first_col - 1
        for k, (n, cells, role) in enumerate(seg.rows):
            orig = written.get(n)
            if orig is None:
                continue
            new = list(cells)
            for i, c in enumerate(cells):
                j = off + i
                if c and j < len(orig) and orig[j] is not c and _fold_ws(orig[j]) == c:
                    new[i] = orig[j]
            seg.rows[k] = (n, new, role)


# ------------------------------------------------------------------------------------------------- xlsx

_P = r"(?:[A-Za-z_][\w.-]*:)?"           # an optional namespace prefix (<x:row>, written by some programs)
_ROW = re.compile(rf"<{_P}row\b([^>]*?)(?:/>|>(.*?)</{_P}row>)", re.S)
_ROW_OPEN = re.compile(rf"<{_P}(?:row|mergeCell)\b")
_ROW_OR_MERGED = re.compile(rf"{_ROW.pattern}|<{_P}mergeCell\s+([^>]*?)/?>", re.S)     # the merged cells stand after the rows
_MERGED_REF = re.compile(r'(?:^|\s)ref="([A-Za-z]{1,3})(\d+):([A-Za-z]{1,3})(\d+)"')
_CELL = re.compile(rf"<{_P}c\b([^>]*?)(?:/>|>(.*?)</{_P}c>)", re.S)
_SI = re.compile(rf"<{_P}si\b[^>]*?(?:/>|>(.*?)</{_P}si>)", re.S)
_SI_OPEN = re.compile(rf"<{_P}si\b")
_V = re.compile(rf"<{_P}v(?:\s[^>]*)?>([^<]*)</{_P}v>")
_T = re.compile(rf"<{_P}t(?:\s[^>]*)?>([^<]*)</{_P}t>")
_F = re.compile(rf"<{_P}f\b([^>]*?)(?:/>|>([^<]*)</{_P}f>)")
_RPH = re.compile(rf"<{_P}rPh\b.*?</{_P}rPh>", re.S)
_SHEET = re.compile(rf"<{_P}sheet\b([^>]*)/?>")
_ROW_R = re.compile(r'(?:^|\s)r="(\d+)"')
_CELL_ATTR = {k: re.compile(rf'(?:^|\s){k}="([^"]*)"') for k in ("r", "t", "s")}
_SI_ATTR = re.compile(r'(?:^|\s)si="(\d+)"')
# a formula that totals, counts or averages a range of several rows that does not hold its own row: its row sums
# up rows of the table. A range inside one row (SUM(B5:H5), a row's own total in a column of totals) or one that
# ends at its own row (SUM(B$2:B5), a running total down a column) does not make its row a summary.
_AGG = re.compile(r"(?:^|[^A-Za-z_.])(?:_xlfn\.)?(?:SUM|SUBTOTAL|AGGREGATE|AVERAGEA?|COUNTA?|MEDIAN)\s*\(", re.I)
# B2:B9, or [.B2:.B9] in OpenDocument; not a range of another sheet (May!B2:B9, [May.B2:.B9]), whose rows are none of this table's
_RANGE = re.compile(r"(?:(?<=\[\.)|(?<![\w!.'\]]))([A-Za-z]{1,3})(\d+)\s*:\s*\.?([A-Za-z]{1,3})(\d+)")


def _sums_rows(formula: str, row: int) -> bool:
    if not _AGG.search(formula):
        return False
    for m in _RANGE.finditer(formula.replace("$", "")):
        a, b = sorted((int(m.group(2)), int(m.group(4))))
        if a != b and not a <= row <= b:
            return True
    return False



class _Budget:
    """Decompressed bytes still allowed from one file (worksheets and shared strings together)."""

    def __init__(self, n: int):
        self.left = n

    def take(self, n: int) -> None:
        self.left -= n
        if self.left < 0:
            raise doctext.Unreadable("too_large", "This file is too large to read here.")


def _chunks(z: zipfile.ZipFile, name: str, budget: _Budget) -> Iterator[bytes]:
    """One zip part's decompressed bytes in chunks, counted against the file's budget."""
    info = z.getinfo(name)
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise doctext.Unreadable("unsupported", "This file uses a kind of compression that cannot be read here.")
    if info.flag_bits & 0x1:
        raise doctext.Unreadable("locked")
    with z.open(info) as fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                return
            budget.take(len(chunk))
            yield chunk


class _Stream:
    """The matches of `pattern` in a stream of bytes (a zip part, or a file), read in chunks: only an unfinished
    element is kept between chunks."""

    def __init__(self, chunks: Iterator[bytes], pattern: re.Pattern, opener: re.Pattern):
        self.chunks, self.pattern, self.opener = chunks, pattern, opener

    def __iter__(self) -> Iterator[re.Match]:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        buf = ""
        it = iter(self.chunks)
        while True:
            chunk = next(it, b"")
            buf += decoder.decode(chunk, final=not chunk)
            end = 0
            for m in self.pattern.finditer(buf):
                yield m
                end = m.end()
            if not chunk:
                return
            rest = buf[end:]
            opened = None
            for opened in self.opener.finditer(rest):
                pass
            # an element that has begun stays; otherwise only a tail that may be the start of its tag
            buf = rest[opened.start():] if opened else rest[-40:]


def _xlsx(path: Path, take: Callable[[RawSheet], None]) -> None:
    budget = _Budget(MAX_SHEET_BYTES)
    with doctext._SafeZip(path) as z:
        shared = _shared_strings(z, budget)
        wb = z.part("xl/workbook.xml") or ""
        epoch = doctext._EPOCH_1904 if re.search(r'date1904="(?:1|true)"', wb) else doctext._EPOCH_1900
        is_date, has_time = doctext._date_styles(z)
        ctx = (shared, is_date, has_time, epoch, doctext.style_codes(z))
        for index, (part, name, hidden) in enumerate(_sheet_parts(z, wb)):
            take(_sheet(z, part, name, index, hidden, ctx, budget))


def _shared_strings(z: doctext._SafeZip, budget: _Budget) -> list[str]:
    name = "xl/sharedStrings.xml"
    if name not in z.names:
        return []
    out: list[str] = []
    for m in _Stream(_chunks(z.z, name, budget), _SI, _SI_OPEN):
        inner = _RPH.sub("", m.group(1) or "")
        out.append(_clean(doctext._unescape("".join(_T.findall(inner)))))
    return out


def _sheet_parts(z: doctext._SafeZip, wb: str) -> list[tuple[str, str, bool]]:
    """(zip part, sheet name, hidden) in workbook order."""
    targets = _rel_targets(z.part("xl/_rels/workbook.xml.rels") or "")
    out: list[tuple[str, str, bool]] = []
    for m in _SHEET.finditer(wb):
        attrs = m.group(1)
        name = re.search(r'(?:^|\s)name="([^"]*)"', attrs)
        rid = re.search(r'\b\w+:id="([^"]*)"', attrs)
        hidden = bool(re.search(r'(?:^|\s)state="(?:hidden|veryHidden)"', attrs))
        if not rid or rid.group(1) not in targets:
            continue
        out.append((_part_path(targets[rid.group(1)]), _clean_name(doctext._unescape(name.group(1))) if name else "",
                    hidden))
    if not out and not _SHEET.search(wb):
        parts = [n for n in z.names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)]
        parts.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        out = [(n, n.rsplit("/", 1)[-1][:-4], False) for n in parts]
    return out


def _rel_targets(rels: str) -> dict[str, str]:
    targets = dict(re.findall(r'<(?:\w+:)?Relationship\b[^>]*?Id="([^"]+)"[^>]*?Target="([^"]+)"', rels))
    targets.update({k: v for v, k in re.findall(r'<(?:\w+:)?Relationship\b[^>]*?Target="([^"]+)"[^>]*?Id="([^"]+)"',
                                               rels)})
    return targets


def _part_path(target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(target if target.startswith("xl/") else "xl/" + target)


def _sheet(z: doctext._SafeZip, part: str, name: str, index: int, hidden: bool, ctx: tuple,
           budget: _Budget) -> RawSheet:
    if part not in z.names:
        return RawSheet(name=name, index=index, hidden=hidden, rows=[], status="failed", note="no_part")
    raw = _Rows()
    status, note = "ok", ""
    shared_agg: dict[str, bool] = {}           # shared formulas: the master cell's formula, by its si
    try:
        for m in _Stream(_chunks(z.z, part, budget), _ROW_OR_MERGED, _ROW_OPEN):
            if m.group(3) is not None:
                if ref := _MERGED_REF.search(m.group(3)):
                    raw.merged.append((int(ref.group(2)), int(ref.group(4)), doctext._col_index(ref.group(1)), doctext._col_index(ref.group(3))))
                continue
            r = _ROW_R.search(m.group(1))
            row_no = int(r.group(1)) if r else raw.last_no + 1
            cells, agg = _xlsx_cells(m.group(2) or "", ctx, shared_agg, row_no)
            raw.add(row_no, raw.capped(cells), agg)
    except _Stop as stop:
        note = stop.note
    except doctext.Unreadable as exc:
        status, note = (exc.code, exc.code) if not raw.rows else ("truncated", "size")
    except MemoryError:
        status, note = ("too_large", "memory") if not raw.rows else ("truncated", "memory")
    return raw.sheet(name, index, hidden, status, note)


def _xlsx_cells(xml: str, ctx: tuple, shared_agg: dict[str, bool], row_no: int) -> tuple[dict[int, str], bool]:
    """({column index from A: text} of one <row>'s non-empty cells (dates as ISO text, like doctext), whether a
    cell totals a range of several rows (SUM, AVERAGE... of a column's cells))."""
    if "</" not in xml:
        return {}, False    # only empty, self-closing cells: a formatted blank row
    shared, is_date, has_time, epoch, codes = ctx
    cells: dict[int, str] = {}
    agg = False
    next_col = 0
    for attrs, inner in _CELL.findall(xml):
        if not inner:
            # an empty cell (only a style, as formatted blank areas have by the thousand): nothing to read. It
            # still takes a place for cells written without r="..." after it.
            next_col += 1
            continue
        ref = _CELL_ATTR["r"].search(attrs)
        col = next_col
        if ref:
            m = doctext._REF.match(ref.group(1))
            if m:
                col = doctext._col_index(m.group(1))
        next_col = col + 1
        f = None
        if "<" in inner and "f" in inner:
            f = _F.search(inner)
            if f:
                si = _SI_ATTR.search(f.group(1))
                if f.group(2):
                    hit = _sums_rows(doctext._unescape(f.group(2)), row_no)
                    if si:
                        shared_agg[si.group(1)] = hit
                    agg = agg or hit
                elif si:
                    agg = agg or shared_agg.get(si.group(1), False)
        kind_m = _CELL_ATTR["t"].search(attrs)
        kind = kind_m.group(1) if kind_m else "n"
        if kind == "inlineStr":
            value = _clean(doctext._unescape("".join(_T.findall(_RPH.sub("", inner)))))
        else:
            v = _V.search(inner)
            raw = v.group(1) if v else ""
            if kind == "s":
                value = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
            elif kind == "b":
                value = "TRUE" if raw == "1" else "FALSE" if raw == "0" else raw
            elif kind in ("str", "e", "d"):
                value = _clean(doctext._unescape(raw))
            else:
                value = raw.strip()
                style = _CELL_ATTR["s"].search(attrs)
                si = int(style.group(1)) if style and style.group(1).isdigit() else 0
                if value and si < len(is_date) and is_date[si]:
                    value = doctext._serial_to_iso(value, epoch, has_time[si])
                else:
                    value = _number(value)
                    if value and si < len(codes) and codes[si]:
                        value = render_number(value, codes[si]) or value
            if f and not raw and kind != "str":
                value = doctext.no_result(doctext._unescape(f.group(2) or ""))
        if value:
            cells[col] = value
    return cells, agg


# ------------------------------------------------------------------------------------------------- xlsb
# Excel's binary workbook: a zip like .xlsx whose parts are streams of records (MS-XLSB). A record is a type (1-2
# bytes, kept here as written, as other readers number them) and a size (1-4 bytes of 7 bits), then its bytes.

_B_ROW, _B_BLANK, _B_RK, _B_ERROR, _B_BOOL, _B_REAL, _B_ST, _B_ISST = 0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07
_B_FSTR, _B_FNUM, _B_FBOOL, _B_FERR = 0x08, 0x09, 0x0A, 0x0B
_B_SI, _B_FMT, _B_XF = 0x13, 0x2C, 0x2F
_B_WBPROP, _B_SHEET, _B_SHEETDATA_END, _B_MERGED = 0x0199, 0x019C, 0x0192, 0x01B0
_B_CELLXFS, _B_CELLXFS_END = 0x04E9, 0x04EA
_ERRORS = {0x00: "#NULL!", 0x07: "#DIV/0!", 0x0F: "#VALUE!", 0x17: "#REF!", 0x1D: "#NAME?", 0x24: "#NUM!",
           0x2A: "#N/A", 0x2B: "#GETTING_DATA"}
_U16, _U32, _I32, _F64 = struct.Struct("<H"), struct.Struct("<I"), struct.Struct("<i"), struct.Struct("<d")


def _records(chunks: Iterator[bytes]) -> Iterator[tuple[int, bytes]]:
    """(type, bytes) of each record in a stream of chunks. A record cut short or larger than MAX_RECORD is
    damage (doctext.Unreadable failed)."""
    buf = bytearray()
    pos = 0
    it = iter(chunks)

    def need(n: int) -> bool:
        nonlocal buf, pos
        while len(buf) - pos < n:
            chunk = next(it, b"")
            if not chunk:
                return False
            if pos:
                del buf[:pos]
                pos = 0
            buf += chunk
        return True

    while need(1):
        rid = buf[pos]
        pos += 1
        if rid & 0x80:
            if not need(1):
                raise doctext.Unreadable("failed")
            rid |= buf[pos] << 8
            pos += 1
        size = 0
        for k in range(4):
            if not need(1):
                raise doctext.Unreadable("failed")
            b = buf[pos]
            pos += 1
            size |= (b & 0x7F) << (7 * k)
            if not b & 0x80:
                break
        if size > MAX_RECORD or not need(size):
            raise doctext.Unreadable("failed")
        yield rid, bytes(buf[pos:pos + size])
        pos += size


def _wide(data: bytes, at: int) -> tuple[str, int]:
    """An XLWideString (a 4-byte count of UTF-16 code units, then the units) at `at`: (text, the offset after
    it). A count of 0xFFFFFFFF is a null string."""
    if at + 4 > len(data):
        return "", len(data)
    n = _U32.unpack_from(data, at)[0]
    at += 4
    if n == 0xFFFFFFFF:
        return "", at
    end = at + 2 * n
    if end > len(data):
        raise doctext.Unreadable("failed")
    return data[at:end].decode("utf-16-le", "replace"), end


def _rk(v: int) -> float:
    """An RkNumber: a 30-bit integer or the top 30 bits of a double, maybe divided by 100."""
    if v & 0x02:
        n = float(_I32.unpack(_U32.pack(v))[0] >> 2)
    else:
        n = _F64.unpack(b"\x00\x00\x00\x00" + _U32.pack(v & 0xFFFFFFFC))[0]
    return n / 100 if v & 0x01 else n


def _xlsb(path: Path, take: Callable[[RawSheet], None]) -> None:
    budget = _Budget(MAX_SHEET_BYTES)
    with doctext._SafeZip(path) as z:
        targets = _rel_targets(z.part("xl/_rels/workbook.bin.rels") or "")
        epoch = doctext._EPOCH_1900
        tabs: list[tuple[str, str, bool]] = []
        for rid, data in _records(_chunks(z.z, "xl/workbook.bin", budget)):
            if rid == _B_WBPROP and len(data) >= 4:
                if _U32.unpack_from(data, 0)[0] & 0x01:
                    epoch = doctext._EPOCH_1904
            elif rid == _B_SHEET and len(data) >= 8:
                state = _U32.unpack_from(data, 0)[0] & 0x03
                rel, at = _wide(data, 8)
                name, _ = _wide(data, at)
                if rel in targets:
                    tabs.append((_part_path(targets[rel]), _clean_name(name), state != 0))
        shared: list[str] = []
        if "xl/sharedStrings.bin" in z.names:
            for rid, data in _records(_chunks(z.z, "xl/sharedStrings.bin", budget)):
                if rid == _B_SI and data:
                    shared.append(_clean(_wide(data, 1)[0]))
        is_date, has_time, codes = _xlsb_dates(z, budget)
        ctx = (shared, is_date, has_time, epoch, codes)
        for index, (part, name, hidden) in enumerate(tabs):
            take(_xlsb_sheet(z, part, name, index, hidden, ctx, budget))


def _xlsb_dates(z: doctext._SafeZip, budget: _Budget) -> tuple[list[bool], list[bool], list[str | None]]:
    if "xl/styles.bin" not in z.names:
        return [], [], []
    custom: dict[int, str] = {}
    ids: list[int] = []
    in_xfs = False
    for rid, data in _records(_chunks(z.z, "xl/styles.bin", budget)):
        if rid == _B_FMT and len(data) >= 2:
            custom[_U16.unpack_from(data, 0)[0]] = _wide(data, 2)[0]
        elif rid == _B_CELLXFS:
            in_xfs = True
        elif rid == _B_CELLXFS_END:
            in_xfs = False
        elif rid == _B_XF and in_xfs and len(data) >= 4:
            ids.append(_U16.unpack_from(data, 2)[0])
    return (*doctext.date_flags(ids, custom), doctext.format_codes(ids, custom))


def _xlsb_sheet(z: doctext._SafeZip, part: str, name: str, index: int, hidden: bool, ctx: tuple,
                budget: _Budget) -> RawSheet:
    if part not in z.names:
        return RawSheet(name=name, index=index, hidden=hidden, rows=[], status="failed", note="no_part")
    shared, is_date, has_time, epoch, codes = ctx
    raw = _Rows()
    status, note = "ok", ""
    row_no: int | None = None
    cells: dict[int, str] = {}
    over = False

    def number(v: float, style: int) -> str:
        if style < len(is_date) and is_date[style]:
            return doctext._serial_to_iso(repr(v), epoch, has_time[style])
        text = _float_text(v)
        if text and style < len(codes) and codes[style]:
            return render_number(text, codes[style]) or text
        return text

    try:
        for rid, data in _records(_chunks(z.z, part, budget)):
            if rid == _B_ROW and len(data) >= 4:
                if row_no is not None:
                    raw.add(row_no, raw.capped(cells))
                row_no, cells = _U32.unpack_from(data, 0)[0] + 1, {}
                continue
            if rid == _B_SHEETDATA_END:
                over = True                 # the merged cells stand after the rows
                continue
            if over:
                if rid == _B_MERGED and len(data) >= 16:
                    r1, r2, c1, c2 = struct.unpack_from("<4I", data, 0)
                    raw.merged.append((r1 + 1, r2 + 1, c1, c2))
                continue
            if rid > _B_FERR or rid == _B_BLANK or len(data) < 8:
                continue
            col = _U32.unpack_from(data, 0)[0]
            style = _U32.unpack_from(data, 4)[0] & 0xFFFFFF
            value = ""
            if rid == _B_RK and len(data) >= 12:
                value = number(_rk(_U32.unpack_from(data, 8)[0]), style)
            elif rid in (_B_REAL, _B_FNUM) and len(data) >= 16:
                value = number(_F64.unpack_from(data, 8)[0], style)
            elif rid in (_B_ERROR, _B_FERR) and len(data) >= 9:
                value = _ERRORS.get(data[8], "#ERROR")
            elif rid in (_B_BOOL, _B_FBOOL) and len(data) >= 9:
                value = "TRUE" if data[8] else "FALSE"
            elif rid in (_B_ST, _B_FSTR):
                value = _clean(_wide(data, 8)[0])
            elif rid == _B_ISST and len(data) >= 12:
                k = _U32.unpack_from(data, 8)[0]
                value = shared[k] if k < len(shared) else ""
            if value and col < 1 << 20:
                cells[col] = value
        if row_no is not None:
            raw.add(row_no, raw.capped(cells))
    except _Stop as stop:
        note = stop.note
    except doctext.Unreadable as exc:
        status, note = (exc.code, exc.code) if not raw.rows else ("truncated", "size")
    except MemoryError:
        status, note = ("too_large", "memory") if not raw.rows else ("truncated", "memory")
    return raw.sheet(name, index, hidden, status, note)


# ------------------------------------------------------------------------------------------------- xls

class _Discard(io.StringIO):
    """xlrd's log: thrown away (a document reader's stdout is its answer channel, and logs never get content)."""

    def write(self, s: str) -> int:
        return len(s)


def _xls(path: Path, take: Callable[[RawSheet], None]) -> None:
    """Excel 97-2003 (BIFF) through xlrd, one sheet at a time. Dates read as dates (xlrd knows which number
    formats are dates); a date with a time of day keeps its time."""
    try:
        import xlrd
    except ImportError:
        raise doctext.Unreadable("unsupported") from None
    data = path.read_bytes()
    damaged = (xlrd.XLRDError, AssertionError, IndexError, KeyError, ValueError, struct.error)

    def open_book(styles: bool):
        return xlrd.open_workbook(file_contents=data, on_demand=True, ragged_rows=True, logfile=_Discard(), verbosity=0,
                                  formatting_info=styles)

    styled = len(data) <= MAX_STYLED_XLS          # xlrd gives the merged cells only when it reads the styles too
    try:
        try:
            book = open_book(styled)
        except damaged as exc:
            if not styled or "encrypt" in str(exc).lower():
                raise
            styled, book = False, open_book(False)
    except xlrd.XLRDError as exc:
        raise doctext.Unreadable("locked" if "encrypt" in str(exc).lower() else "failed") from None
    try:
        epoch = doctext._EPOCH_1904 if book.datemode else doctext._EPOCH_1900
        names = book.sheet_names()
        for index in range(book.nsheets):
            name = _clean_name(names[index]) if index < len(names) else ""
            try:
                try:
                    sh = book.sheet_by_index(index)
                except damaged:
                    if not styled:
                        raise
                    book.release_resources()
                    styled, book = False, open_book(False)          # a damaged style must not cost the rows
                    sh = book.sheet_by_index(index)
            except damaged:
                take(RawSheet(name=name, index=index, hidden=False, rows=[], status="failed", note="damaged"))
                continue
            take(_xls_sheet(sh, name, index, epoch, xlrd))
            book.unload_sheet(index)
    finally:
        book.release_resources()


def _xls_sheet(sh, name: str, index: int, epoch: date, xlrd) -> RawSheet:
    raw = _Rows()
    raw.merged = [(r1 + 1, r2, c1, c2 - 1) for r1, r2, c1, c2 in getattr(sh, "merged_cells", None) or ()]
    note = ""
    try:
        for r in range(sh.nrows):
            cells: dict[int, str] = {}
            for c, (kind, v) in enumerate(zip(sh.row_types(r), sh.row_values(r))):
                if kind in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    continue
                if kind == xlrd.XL_CELL_TEXT:
                    value = _clean(str(v))
                elif kind == xlrd.XL_CELL_NUMBER:
                    value = _float_text(float(v))
                elif kind == xlrd.XL_CELL_DATE:
                    value = doctext._serial_to_iso(repr(float(v)), epoch, float(v) % 1 != 0)
                elif kind == xlrd.XL_CELL_BOOLEAN:
                    value = "TRUE" if v else "FALSE"
                elif kind == xlrd.XL_CELL_ERROR:
                    value = xlrd.error_text_from_code.get(v, "#ERROR")
                else:
                    value = _clean(str(v))
                if value:
                    cells[c] = value
            raw.add(r + 1, raw.capped(cells))
    except _Stop as stop:
        note = stop.note
    return raw.sheet(name, index, int(getattr(sh, "visibility", 0) or 0) != 0, "ok", note)


# ------------------------------------------------------------------------------------------------- ods
# OpenDocument: content.xml (in a zip; a .fods is that XML alone) holds <table:table> sheets of <table:table-row>
# rows of <table:table-cell> cells. A row or cell may say it repeats N times; an empty one is counted, never made,
# and a filled one is made only up to the caps (a crafted file cannot make it explode).

_O_TOKEN = re.compile(
    rf"<{_P}table(?=[\s/>])([^>]*?)(/?)>"
    rf"|</{_P}table\s*>"
    rf"|<{_P}table-row(?=[\s/>])([^>]*?)(?:/>|>(.*?)</{_P}table-row\s*>)"
    rf"|<{_P}style(?=[\s/>])([^>]*?)(?:/>|>(.*?)</{_P}style\s*>)",
    re.S)
_O_OPEN = re.compile(rf"<{_P}(?:table|table-row|style)(?=[\s/>])")
_O_CELL = re.compile(rf"<{_P}(?:covered-)?table-cell(?=[\s/>])([^>]*?)(?:/>|>(.*?)</{_P}(?:covered-)?table-cell\s*>)",
                     re.S)
_O_ANNOTATION = re.compile(rf"<{_P}annotation\b.*?</{_P}annotation\s*>", re.S)
_O_P = re.compile(rf"</{_P}(?:p|h)\s*>")
_O_SPACE = re.compile(rf"<{_P}s\b([^>]*)/>")
_O_BREAK = re.compile(rf"<{_P}(?:tab|line-break)\b[^>]*/>")
_O_TAG = re.compile(r"<[^>]*>")
_O_DURATION = re.compile(r"P(?:\d+D)?T(\d+)H(\d+)M(\d+(?:\.\d+)?)S", re.I)
MAX_REPEAT = 200_000                     # a filled row or cell is made at most this many times
# Cells the repeat attributes of one OpenDocument file may make beyond those written in it, all its sheets
# together: a 1 KB file of a few sheets, each one filled row repeated a million times, would otherwise make
# millions of cells a sheet (the per-sheet caps alone let a small file fill the index with a gigabyte).
MAX_REPEAT_CELLS = 1_000_000


def _attr(attrs: str, name: str) -> str | None:
    m = re.search(rf'(?:^|\s){_P}{name}="([^"]*)"', attrs)
    return doctext._unescape(m.group(1)) if m else None


def _repeat(attrs: str, name: str) -> int:
    v = _attr(attrs, name)
    try:
        return max(1, int(v)) if v else 1
    except ValueError:
        return 1


def _ods(path: Path, take: Callable[[RawSheet], None], flat: bool) -> None:
    budget = _Budget(MAX_SHEET_BYTES)
    if flat:
        _ods_stream(_file_chunks(path, budget), take)
        return
    with doctext._SafeZip(path) as z:
        manifest = z.part("META-INF/manifest.xml") or ""
        if "encryption-data" in manifest:
            raise doctext.Unreadable("locked")
        if "content.xml" not in z.names:
            raise doctext.Unreadable("failed")
        _ods_stream(_chunks(z.z, "content.xml", budget), take)


def _file_chunks(path: Path, budget: _Budget) -> Iterator[bytes]:
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                return
            budget.take(len(chunk))
            yield chunk


def _ods_stream(chunks: Iterator[bytes], take: Callable[[RawSheet], None]) -> None:
    hidden_styles: set[str] = set()
    made = [MAX_REPEAT_CELLS]                               # repeat-made cells the file may still make
    index = 0
    sheet: tuple[str, bool] | None = None
    raw = _Rows()
    note = ""
    for m in _Stream(chunks, _O_TOKEN, _O_OPEN):
        text = m.group(0)
        if m.group(5) is not None:                          # a style: tables hidden by table:display="false"
            attrs, inner = m.group(5), m.group(6) or ""
            if 'family="table"' in attrs and re.search(r'display="false"', inner):
                hidden_styles.add(_attr(attrs, "name") or "")
            continue
        if text.startswith("</"):                           # the sheet ends
            if sheet is not None:
                take(raw.sheet(sheet[0], index, sheet[1], "ok", note))
                index += 1
            sheet, raw, note = None, _Rows(), ""
            continue
        if m.group(3) is not None or m.group(4) is not None:  # a row
            if sheet is None or note:
                continue
            try:
                _ods_row(raw, m.group(3) or "", m.group(4) or "", made)
            except _Stop as stop:
                note = stop.note
            continue
        attrs = m.group(1) or ""                            # a sheet begins
        if sheet is not None:                               # (a table inside a cell: its rows go to the sheet)
            continue
        sheet = (_clean_name(_attr(attrs, "name") or ""), (_attr(attrs, "style-name") or "") in hidden_styles)
        if m.group(2):                                      # <table:table/>: an empty sheet
            take(raw.sheet(sheet[0], index, sheet[1]))
            index += 1
            sheet, raw = None, _Rows()
    if sheet is not None:                                   # cut short (the budget, or a damaged file)
        take(raw.sheet(sheet[0], index, sheet[1], "truncated", note or "size"))


def _ods_row(raw: _Rows, attrs: str, inner: str, made: list[int]) -> None:
    """One <table:table-row>. `made`: the file's repeat budget (MAX_REPEAT_CELLS), shared by its sheets; a row
    whose repeats would go past it stops the sheet (truncated, note "repeat")."""
    times = _repeat(attrs, "number-rows-repeated")
    cells: dict[int, str] = {}
    agg = False
    col = 0
    written = 0
    for cattrs, cinner in _O_CELL.findall(inner):
        n = _repeat(cattrs, "number-columns-repeated")
        value = _ods_value(cattrs, cinner or "")
        formula = _attr(cattrs, "formula")
        if formula and not value and not _attr(cattrs, "value-type"):
            value = doctext.no_result(formula.partition("=")[2])
        down, across = _repeat(cattrs, "number-rows-spanned"), _repeat(cattrs, "number-columns-spanned")
        if value and times == 1 and (down > 1 or across > 1):
            raw.merged.append((raw.last_no + 1, raw.last_no + down, col, col + across - 1))
        if value:
            written += 1
            if col >= MAX_CELLS_PER_ROW:
                raw.note = raw.note or "columns"
                break
            agg = agg or bool(formula and _sums_rows(formula, raw.last_no + 1))
            for c in range(col, min(col + n, MAX_CELLS_PER_ROW)):
                cells[c] = value
            if col + n > MAX_CELLS_PER_ROW:
                raw.note = raw.note or "columns"
        col += n
    if not cells:
        raw.skip(times)
        return
    if times > MAX_REPEAT:
        raw.note = raw.note or "repeat"
    width = len(cells)
    extra = width - written                 # the first copy: cells made by column repeats
    for _ in range(min(times, MAX_REPEAT)):
        if extra > made[0]:
            raise _Stop("repeat")
        made[0] -= extra
        raw.add(None, cells, agg)
        extra = width                       # every further copy is made by the row repeat


def _ods_value(attrs: str, inner: str) -> str:
    kind = _attr(attrs, "value-type") or ""
    if kind in ("float", "percentage", "currency"):
        v = _attr(attrs, "value")
        if v is not None:
            text = _number(v.strip())
            # a percentage shows as one (0.25 is "25%"), as the spreadsheet shows it (F7)
            return (render_number(text, "0%") or text) if kind == "percentage" else text
    elif kind == "date":
        v = (_attr(attrs, "date-value") or "").strip()
        if v:
            day, _, clock = v.partition("T")
            clock = clock[:5]
            return f"{day} {clock}" if clock and clock != "00:00" else day
    elif kind == "time":
        m = _O_DURATION.fullmatch((_attr(attrs, "time-value") or "").strip())
        if m:
            return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
    elif kind == "boolean":
        v = (_attr(attrs, "boolean-value") or "").strip().lower()
        if v in ("true", "false"):
            return v.upper()
    text = ""
    if inner:
        inner = _O_ANNOTATION.sub("", inner)
        inner = _O_SPACE.sub(lambda m: " " * min(_repeat(m.group(1), "c"), 100), inner)
        # as written: paragraphs and line breaks are new lines, tabs are tabs (F11)
        inner = _O_BREAK.sub(lambda m: "\t" if ":tab" in m.group(0)[:12] or m.group(0).startswith("<tab")
                             else "\n", _O_P.sub("\n", inner))
        text = _clean(doctext._unescape(_O_TAG.sub("", inner)).rstrip("\n"))
    if not text and kind == "string":
        # a string held only in office:string-value: some writers leave out the <text:p>
        text = _clean(_attr(attrs, "string-value") or "")
    return text


# ------------------------------------------------------------------------------------------------- csv

def _sniff(text: str) -> str:
    """The delimiter that splits most of the first lines into the same number (above one) of cells: "," ";" tab
    or "|". Quoted cells are honoured, so "Kumar, Ravi" inside quotes does not count as a split."""
    sample = text[:64 * 1024]
    cut = max(sample.rfind("\n"), 0)
    sample = sample[:cut] if cut and len(text) > len(sample) else sample
    best, best_key = ",", (0, 0)
    for d in (",", ";", "\t", "|"):
        try:
            widths = [len(r) for _, r in zip(range(50), csv.reader(io.StringIO(sample), delimiter=d)) if r]
        except csv.Error:
            continue
        multi = [w for w in widths if w > 1]
        if not multi:
            continue
        width, rows = Counter(multi).most_common(1)[0]
        if (rows, width) > best_key:
            best, best_key = d, (rows, width)
    return best


def _csv_sheet(path: Path, delimiter: str | None) -> RawSheet:
    text = doctext._decode(path.read_bytes())
    if delimiter is None:
        delimiter = _sniff(text)
    raw = _Rows()
    status, note = "ok", ""
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    n = 0
    try:
        for n, row in enumerate(reader, 1):
            cells = {i: v for i, v in enumerate(_clean(c) for c in row) if v}
            raw.add(n, raw.capped(cells))
    except _Stop as stop:
        note = stop.note
    except csv.Error:
        note = "csv"           # a damaged line (or a cell over the csv module's size limit): rows before it kept
    if note == "csv" and not raw.rows:
        status = "failed"
    return raw.sheet("", 0, False, status, note)


__all__ = ["cut_of", "render_number", "EXTS", "FILE_FAILURES", "HEADER_SCAN", "MAX_CELLS_PER_ROW", "MAX_CELLS_PER_SHEET", "MAX_ROWS_PER_SHEET",
           "ROLES", "RawSheet", "Segment", "Tab", "UNREADABLE_EXTS", "Workbook", "read", "read_rows", "row_hash",
           "sniff", "tab_from_json", "tab_to_json", "text_line"]
