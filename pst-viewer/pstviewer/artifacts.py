"""make_file: the files Ask makes on request (an Excel workbook, a CSV or a zip of CSVs, a PDF or a Word document),
built by code from tables and the AI's words, laid out as a declarative spec says.

The AI never types the rows of a file. It writes a spec: the format, a title, and parts in order: its words
(markdown), tables (a source's columns chosen, ordered and renamed; filtered; sorted; split into one sheet, section
or CSV per value of a column; totals and subtotals; highlighted cells; computed columns written as real Excel
formulas), charts, and summary tables from another source; or, for a workbook, its sheets one by one. Code reads
every row of every source and writes them.

- No row is lost. Every row a table's filter keeps is written: a workbook goes on over more sheets past Excel's row
  limit, a PDF or a Word file holds every row (pages are written as they fill), a CSV holds them all. After
  writing, the rows written are counted against the rows kept; a file that came out short is never returned.
- Data is never a formula. A value from a source is written as text or a number; only computed columns and totals
  are formulas, made by code from a checked template (formulas.py) that refers to cells of its own row and never
  holds their words. CSV cells that a spreadsheet would run as a formula get a leading apostrophe.
- Every problem with a spec comes back as a message for the AI (MadeFile.error), never as an exception.

Sources are anything with `columns` and `rows()` (each call a fresh pass over the same rows, from the first);
optional: `title`, and `rows_with_source()` giving (row, provenance) pairs for a Source column. ListSource wraps
rows held in memory. Nothing here knows where a table came from.
"""

from __future__ import annotations

import csv
import io
import logging
import math
import json
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable, Iterator, Protocol, Sequence, runtime_checkable

from . import askexport, charts, config, docxdoc, formulas, pdfdoc, values, xlsx
from .charts import NumberFormat, SpecError
from .export import csv_cell
from .pdfdoc import Figure, Grid, Para

log = logging.getLogger(__name__)
_SURROGATES = re.compile("[\ud800-\udfff]")     # half of a broken character: no UTF-8 file can hold one

FORMATS = ("xlsx", "csv", "pdf", "docx")
MEDIA = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "csv": "text/csv; charset=utf-8", "zip": "application/zip", "pdf": "application/pdf",
         "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
MAX_PARTS = 500
MAX_SPLIT = 5_000                 # sheets, sections or CSV files one split may make
MAX_COMPUTED = 50
MAX_RULES = 50
MAX_TEXT = 500_000                # characters of the AI's words in one text part
MAX_NAME = 80                     # characters of a file name
MAX_SUMMARY = 3_000               # characters of the summary the AI reads back
LONG_DOCUMENT = 100_000           # table rows past which a PDF or Word summary suggests a workbook or CSV instead
SNO = "S.No"
OVERVIEW = "Overview"
CHART_W = 468.0                   # a chart's width on a page, points
EXCEL_CELL = xlsx.MAX_CELL_UNITS  # the most characters (UTF-16 units) a workbook cell holds
COLORS = {"yellow": "#FFF2CC", "red": "#FDE2E1", "green": "#E2F5E7", "blue": "#DCEBFB", "orange": "#FDE9D9",
          "purple": "#ECE5FB", "grey": "#ECEEF1", "gray": "#ECEEF1", "pink": "#FCE4EF", "teal": "#DDF3F0"}
DEFAULT_HIGHLIGHT = COLORS["yellow"]
RULES = ("duplicates", "unique", "equals", "not_equals", "contains", "not_contains", "starts_with", "ends_with",
         "greater", "less", "greater_or_equal", "less_or_equal", "between", "empty", "not_empty", "in", "scale")
FILTER_OPS = tuple(r for r in RULES if r not in ("duplicates", "unique", "scale")) + ("not_in",)
_OPS = {"=": "equals", "==": "equals", "eq": "equals", "is": "equals", "equal": "equals", "!=": "not_equals",
        "<>": "not_equals", "ne": "not_equals", "not_equal": "not_equals", ">": "greater", "gt": "greater",
        "greater_than": "greater", "<": "less", "lt": "less", "less_than": "less", ">=": "greater_or_equal",
        "gte": "greater_or_equal", "<=": "less_or_equal", "lte": "less_or_equal", "dupes": "duplicates",
        "duplicate": "duplicates", "blank": "empty", "not_blank": "not_empty", "has": "contains",
        "color_scale": "scale", "colour_scale": "scale", "one_of": "in", "startswith": "starts_with",
        "endswith": "ends_with"}
AGGREGATES = {"sum": ("SUM", 9), "average": ("AVERAGE", 1), "min": ("MIN", 5), "max": ("MAX", 4),
              "count": ("COUNTA", 3)}
_AGG_ALIASES = {"mean": "average", "avg": "average", "total": "sum", "counta": "count"}


# ------------------------------------------------------------------------------------------------ sources

@runtime_checkable
class TableSource(Protocol):
    """A table make_file and charts read. rows(): every row from the first, each call a fresh pass over the same
    rows. Optional: title, and rows_with_source() ((row, provenance text) pairs, for a Source column)."""
    columns: Sequence[str]

    def rows(self) -> Iterable[Sequence[Any]]: ...


@dataclass
class ListSource:
    """A table held in memory: columns, rows, and optionally each row's provenance (shown in a Source column)."""
    columns: list
    data: list
    sources: list | None = None
    title: str = ""

    def rows(self) -> Iterator[Sequence[Any]]:
        return iter(self.data)

    def rows_with_source(self) -> Iterator[tuple[Sequence[Any], str]]:
        if self.sources is None:
            raise SpecError("this table has no provenance for its rows")
        if len(self.sources) != len(self.data):
            raise SpecError("this table's provenance does not match its rows")
        return iter(zip(self.data, self.sources, strict=True))


def as_source(obj) -> TableSource:
    """A source from a TableSource, {"columns": [...], "rows": [...], "sources": [...]}, or rows with the header
    first."""
    if hasattr(obj, "columns") and callable(getattr(obj, "rows", None)):
        return obj
    if isinstance(obj, dict) and "columns" in obj:
        return ListSource(list(obj["columns"]), list(obj.get("rows") or []), obj.get("sources"),
                          str(obj.get("title") or ""))
    if isinstance(obj, (list, tuple)) and obj and isinstance(obj[0], (list, tuple)):
        return ListSource(list(obj[0]), [list(r) for r in obj[1:]])
    raise SpecError("a source must be a table: columns and rows")


def _has_provenance(src) -> bool:
    if isinstance(src, ListSource):
        return src.sources is not None
    return callable(getattr(src, "rows_with_source", None))


# ------------------------------------------------------------------------------------------------ the result

@dataclass
class MadeFile:
    """A file make_file made: unpacks as (name, data, media_type, summary). error: what was wrong (then there is
    no file, and the summary is the error); details: what is in it, per table and sheet, and each chart as the chat
    draws it."""
    name: str
    data: bytes
    media_type: str
    summary: str
    error: str = ""
    details: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.error

    def __iter__(self):
        return iter((self.name, self.data, self.media_type, self.summary))


def _failed(message: str) -> MadeFile:
    text = f"The file was not made: {message}"
    return MadeFile("", b"", "", text, text)


# ------------------------------------------------------------------------------------------------ the spec

@dataclass
class _Col:
    name: str                      # its heading in the file
    src: int | None = None         # the source column it shows (None: S.No, a computed or a Source column)
    kind: str = "data"             # data, sno, computed, provenance
    fmt: Any = None                # NumberFormat, "date" or None
    width: float | None = None
    formula: formulas.Compiled | None = None


@dataclass
class _Rule:
    col: int                       # the file's column it tests
    rule: str
    value: Any = None
    color: str = DEFAULT_HIGHLIGHT
    row: bool = False              # fill the whole row


@dataclass
class _Filter:
    col: int                       # the source column it tests
    op: str
    value: Any = None


@dataclass
class _TableSpec:
    where: str                     # "part 2 (table from 'invoices')", for messages
    source_name: str
    source: Any
    title: str
    sheet: str
    cols: list[_Col]
    filters: list[_Filter]
    sort: list[tuple[int, bool]]   # (the file's column, descending)
    split: int | None
    split_name: str
    split_order: str
    totals: dict[int, str]         # the file's column -> sum, average, min, max or count
    auto_totals: bool              # totals: true (every column of numbers, once their kinds are known)
    subtotal: int | None
    rules: list[_Rule]
    freeze: bool
    summary: bool = False


@dataclass
class _Part:
    kind: str                      # text, table, chart
    where: str
    text: str = ""
    table: _TableSpec | None = None
    chart_spec: dict | None = None
    chart_source: str = ""


@dataclass
class _Spec:
    fmt: str
    title: str
    file_name: str
    parts: list[_Part]
    sheets: list[tuple[str, list[_Part]]] | None


def _norm(s) -> str:
    return " ".join(str(s).split()).casefold()


def _find(columns: Sequence[str], name, what: str, where: str) -> int:
    """A column by its name (exact, else without case or extra spaces), or by its number from 0."""
    if isinstance(name, int) and not isinstance(name, bool) and 0 <= name < len(columns):
        return name
    if name is None or str(name).strip() == "":
        raise SpecError(f"{where}: {what} is missing.")
    for i, c in enumerate(columns):
        if str(c) == str(name):
            return i
    for i, c in enumerate(columns):
        if _norm(c) == _norm(name):
            return i
    shown = ", ".join(f"'{c}'" for c in list(columns)[:50]) + (", …" if len(columns) > 50 else "")
    raise SpecError(f"{where}: {what} '{name}' is not a column. The columns are: {shown}.")


def _color(value, where: str) -> str:
    if value is None or value == "":
        return DEFAULT_HIGHLIGHT
    s = str(value).strip()
    if s.casefold() in COLORS:
        return COLORS[s.casefold()]
    if re.fullmatch(r"#?[0-9A-Fa-f]{6}", s):
        return "#" + s.lstrip("#").upper()
    raise SpecError(f"{where}: color '{value}' is not a colour name ({', '.join(sorted(COLORS))}) or #RRGGBB.")


def _keys(d: dict, allowed: set[str], where: str) -> None:
    extra = sorted(str(k) for k in d if k not in allowed)
    if extra:
        raise SpecError(f"{where}: unknown field(s) {', '.join(extra)}; it takes: {', '.join(sorted(allowed))}.")


def _width(v, where: str) -> float | None:
    if v is None:
        return None
    try:
        w = float(v)
    except (TypeError, ValueError) as e:
        raise SpecError(f"{where}: a width is a number of characters, from 2 to 255.") from e
    if not 2 <= w <= 255:
        raise SpecError(f"{where}: a width is a number of characters, from 2 to 255.")
    return w


def _op(raw, allowed: tuple, where: str) -> str:
    op = str(raw or "").strip().lower().replace(" ", "_")
    op = _OPS.get(op, op)
    if op not in allowed:
        raise SpecError(f"{where}: '{raw}' is not one of: {', '.join(allowed)}.")
    return op


def _check_value(op: str, value, where: str) -> None:
    if op in ("empty", "not_empty", "duplicates", "unique", "scale"):
        return
    if op == "between":
        if not (isinstance(value, list) and len(value) == 2):
            raise SpecError(f"{where}: between takes two values, as [10, 20].")
        return
    if op in ("in", "not_in"):
        if not isinstance(value, list) or not value:
            raise SpecError(f"{where}: {op} takes a list of values.")
        return
    if value is None or isinstance(value, (list, dict)):
        raise SpecError(f"{where}: {op} needs one value (\"value\": ...).")


def _source_names(sources: dict) -> str:
    return ", ".join(f"'{k}'" for k in list(sources)[:40]) or "(none)"


def _source(sources: dict, name: str, where: str):
    if name in sources:
        return sources[name]
    for k, v in sources.items():
        if _norm(k) == _norm(name):
            return v
    raise SpecError(f"{where}: there is no source named '{name}'. Sources: {_source_names(sources)}.")


_TABLE_KEYS = {"type", "source", "title", "heading", "sheet", "columns", "computed", "filter", "filters", "sort",
               "split_by", "sheet_name", "split_order", "totals", "subtotal_by", "highlight", "freeze_header",
               "widths", "sno", "source_column"}
_CHART_KEYS = ("chart_type", "x", "y", "series", "agg", "format", "y_format", "x_format", "sort", "stacked", "mode",
               "top", "x_label", "y_label")


_ONLY_A_COLUMN = re.compile(r"\s*=\s*\[([^\[\]]+)\]\s*")


def _renamed(p: dict, cols: list, computed: list) -> list:
    """The computed columns left once those that only repeat a column under a better name ("=[still_owed]" called "Still open") have named that
    column instead: the file showed each of them twice. A column anything else of the table refers to keeps its own name."""
    left = []
    for c in computed:
        m = _ONLY_A_COLUMN.fullmatch(str(c.get("formula") or "")) if isinstance(c, dict) and set(c) <= {"name", "as", "formula"} else None
        name = str(c.get("name") or c.get("as") or "") if m else ""
        col = next((x for x in cols if x.kind == "data" and _norm(x.name) == _norm(m.group(1))), None) if m else None
        rest = json.dumps([{k: v for k, v in p.items() if k not in ("columns", "computed")}, [o for o in computed if o is not c]], ensure_ascii=False, default=str) if col else ""
        if col is None or not name or col.name in rest or any(_norm(x.name) == _norm(name) for x in cols if x is not col):
            left.append(c)
        else:
            col.name = name
    return left


def _columns_of(p: dict, columns: list[str], where: str, src) -> list[_Col]:
    cols: list[_Col] = []
    if p.get("sno", True) is not False:
        cols.append(_Col(SNO, None, "sno"))
    wanted = p.get("columns")
    if wanted is None:
        wanted = list(range(len(columns)))
    if not isinstance(wanted, list) or not wanted:
        raise SpecError(f"{where}: columns must be a list of column names (or objects with name, as, format).")
    if cols and wanted == list(range(len(columns))) and len(columns) > 1 and _norm(columns[0]) == _norm(SNO):
        wanted = wanted[1:]     # the source's own S.No column: the file's one S.No stands for it
    for c in wanted:
        if cols and isinstance(c, str) and len(wanted) > 1 and _norm(c) == _norm(SNO):
            continue            # named S.No in columns: the file's one S.No stands for it (never two)
        if isinstance(c, dict):
            _keys(c, {"name", "column", "as", "format", "width"}, f"{where}, a column")
            ref = c.get("name", c.get("column"))
            i = _find(columns, ref, "column", where)
            fmt = charts.parse_format(c.get("format"), f"{where}, column '{ref}' format")
            cols.append(_Col(str(c.get("as") or columns[i]), i, "data", fmt, _width(c.get("width"), where)))
        else:
            i = _find(columns, c, "column", where)
            cols.append(_Col(columns[i], i, "data"))
    computed = p.get("computed") or []
    if not isinstance(computed, list):
        raise SpecError(f"{where}: computed must be a list such as [{{\"name\": \"Total\", \"formula\": "
                        "\"=C{row}*D{row}\"}].")
    if len(computed) > MAX_COMPUTED:
        raise SpecError(f"{where}: at most {MAX_COMPUTED} computed columns.")
    computed = _renamed(p, cols, computed)
    placed: list[tuple[_Col, str]] = []
    for c in computed:
        if not isinstance(c, dict) or not c.get("formula"):
            raise SpecError(f"{where}: each computed column needs a name and a formula, such as "
                            "{\"name\": \"Total\", \"formula\": \"=C{row}*D{row}\"}.")
        _keys(c, {"name", "as", "formula", "after", "before", "format", "width"}, f"{where}, computed")
        name = str(c.get("name") or c.get("as") or f"Computed {len(placed) + 1}")
        col = _Col(name, None, "computed", charts.parse_format(c.get("format"), f"{where}, computed '{name}' format"),
                   _width(c.get("width"), where))
        anchor = c.get("after") or c.get("before")
        if anchor:
            k = _find([x.name for x in cols], anchor, "after/before column", where)
            cols.insert(k + (1 if c.get("after") else 0), col)
        else:
            cols.append(col)
        placed.append((col, str(c["formula"])))
    prov = p.get("source_column")
    if prov:
        if not _has_provenance(src):
            raise SpecError(f"{where}: this source has no provenance for its rows; leave out source_column.")
        cols.append(_Col(prov if isinstance(prov, str) else "Source", None, "provenance"))
    names = [c.name for c in cols]
    seen: set[str] = set()
    for n in names:
        if _norm(n) in seen:
            raise SpecError(f"{where}: two columns are named '{n}'; rename one with \"as\".")
        seen.add(_norm(n))
    if len(cols) > formulas.MAX_COLUMNS:
        raise SpecError(f"{where}: a sheet holds at most {formulas.MAX_COLUMNS:,} columns.")
    # each formula is read against the file's own columns: A is the first (S.No when it is there)
    compiled: dict[int, formulas.Compiled] = {}
    for col, template in placed:
        k = cols.index(col)
        try:
            col.formula = formulas.compile_formula(template, names, k)
        except formulas.FormulaError as e:
            text = str(e)
            listing = formulas._column_list(names)
            raise SpecError(f"{where}: computed column '{col.name}' (column {formulas.col_letter(k)}): {text}"
                            + ("" if listing in text else f" The file's columns are: {listing}.")) from e
        compiled[k] = col.formula
    try:
        formulas.order(compiled)
    except formulas.FormulaError as e:
        raise SpecError(f"{where}: {e}") from e
    widths = p.get("widths") or {}
    if not isinstance(widths, dict):
        raise SpecError(f"{where}: widths must be an object such as {{\"Client\": 30}}.")
    for k, v in widths.items():
        cols[_find(names, k, "widths column", where)].width = _width(v, where)
    return cols


def _filters_of(p: dict, columns: list[str], cols: list[_Col], where: str) -> list[_Filter]:
    """Filters test the source's columns (a column may be filtered on without being shown)."""
    fl = p.get("filter", p.get("filters")) or []
    if isinstance(fl, dict):
        fl = [fl]
    if not isinstance(fl, list):
        raise SpecError(f"{where}: filter must be a list such as [{{\"column\": \"Status\", \"op\": \"equals\", "
                        "\"value\": \"Paid\"}].")
    if len(fl) > MAX_RULES:
        raise SpecError(f"{where}: at most {MAX_RULES} filters.")
    out = []
    for f in fl:
        if not isinstance(f, dict):
            raise SpecError(f"{where}: each filter is an object with column, op and value.")
        _keys(f, {"column", "op", "value", "values"}, f"{where}, filter")
        ref = f.get("column")
        try:
            ci = _find(columns, ref, "filter column", where)
        except SpecError:
            shown = next((c for c in cols if c.src is not None and _norm(c.name) == _norm(ref)), None)
            if shown is None:
                raise
            ci = shown.src
        op = _op(f.get("op"), FILTER_OPS, f"{where}, filter on '{ref}'")
        value = f.get("value", f.get("values"))
        _check_value(op, value, f"{where}, filter on '{ref}'")
        out.append(_Filter(ci, op, value))
    return out


def _sort_of(p: dict, names: list[str], where: str) -> list[tuple[int, bool]]:
    raw = p.get("sort") or []
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, list):
        raise SpecError(f"{where}: sort is a column name (\"-Amount\" for largest first) or a list of them.")
    out = []
    for s in raw:
        if isinstance(s, dict):
            _keys(s, {"column", "desc", "descending", "order"}, f"{where}, sort")
            desc = bool(s.get("desc") or s.get("descending")) or str(s.get("order", "")).lower().startswith("desc")
            out.append((_find(names, s.get("column"), "sort column", where), desc))
        else:
            text = str(s).strip()
            desc = text.startswith("-") and _norm(text) not in {_norm(n) for n in names}
            out.append((_find(names, text[1:] if desc else text, "sort column", where), desc))
    return out


def _totals_of(p: dict, names: list[str], cols: list[_Col], where: str) -> tuple[dict[int, str], bool]:
    raw = p.get("totals")
    if raw is True:
        return {}, True
    if raw in (None, False):
        return {}, p.get("subtotal_by") is not None
    out: dict[int, str] = {}
    if isinstance(raw, (list, str)):
        for k in ([raw] if isinstance(raw, str) else raw):
            out[_find(names, k, "totals column", where)] = "sum"
    elif isinstance(raw, dict):
        for k, fn in raw.items():
            fn = str(fn).strip().lower()
            fn = _AGG_ALIASES.get(fn, fn)
            if fn not in AGGREGATES:
                raise SpecError(f"{where}: total '{fn}' for '{k}' is not one of: {', '.join(AGGREGATES)}.")
            out[_find(names, k, "totals column", where)] = fn
    else:
        raise SpecError(f"{where}: totals is true, a list of columns, or an object such as {{\"Amount\": \"sum\"}}.")
    for k in out:
        if cols[k].kind == "sno":
            raise SpecError(f"{where}: S.No has no total.")
    return out, False


def _rules_of(p: dict, names: list[str], where: str) -> list[_Rule]:
    hl = p.get("highlight") or []
    if isinstance(hl, dict):
        hl = [hl]
    if not isinstance(hl, list):
        raise SpecError(f"{where}: highlight must be a list such as [{{\"column\": \"Invoice\", \"rule\": "
                        "\"duplicates\", \"color\": \"yellow\"}].")
    if len(hl) > MAX_RULES:
        raise SpecError(f"{where}: at most {MAX_RULES} highlight rules.")
    out = []
    for h in hl:
        if not isinstance(h, dict):
            raise SpecError(f"{where}: each highlight is an object with column, rule and color.")
        _keys(h, {"column", "rule", "op", "value", "values", "color", "colour", "row"}, f"{where}, highlight")
        ci = _find(names, h.get("column"), "highlight column", where)
        rule = _op(h.get("rule", h.get("op")), RULES, f"{where}, highlight on '{h.get('column')}'")
        value = h.get("value", h.get("values"))
        _check_value(rule, value, f"{where}, highlight on '{h.get('column')}'")
        out.append(_Rule(ci, rule, value, _color(h.get("color", h.get("colour")), where), bool(h.get("row"))))
    return out


def _table_spec(p: dict, where: str, sources: dict, summary: bool) -> _TableSpec:
    _keys(p, _TABLE_KEYS, where)
    name = p.get("source")
    if not isinstance(name, str) or not name.strip():
        raise SpecError(f"{where}: give the source table's name (\"source\": ...). Sources: {_source_names(sources)}.")
    src = _source(sources, name, where)
    columns = [str(c) for c in src.columns]
    where = f"{where} (table from '{name}')"
    cols = _columns_of(p, columns, where, src)
    names = [c.name for c in cols]
    filters = _filters_of(p, columns, cols, where)
    sort = _sort_of(p, names, where)
    split = _find(names, p["split_by"], "split_by column", where) if p.get("split_by") else None
    subtotal = _find(names, p["subtotal_by"], "subtotal_by column", where) if p.get("subtotal_by") else None
    split_order = str(p.get("split_order") or "value").lower()
    if split_order not in ("value", "first"):
        raise SpecError(f"{where}: split_order is \"value\" (sorted by the value) or \"first\" (as they come).")
    totals, auto = _totals_of(p, names, cols, where)
    rules = _rules_of(p, names, where)
    title = " ".join(str(p.get("title") or p.get("heading") or "").split())
    sheet = " ".join(str(p.get("sheet") or title or ("Summary" if summary else "")).split())    # "": not given
    split_name = str(p.get("sheet_name") or "{value}")
    if "{value}" not in split_name:
        split_name += " {value}"
    return _TableSpec(where, name, src, title, sheet, cols, filters, sort, split, split_name, split_order, totals,
                      auto, subtotal, rules, p.get("freeze_header", True) is not False, summary)


def _text_part(p: dict, where: str, words) -> _Part:
    _keys(p, {"type", "text", "markdown", "words"}, where)
    text = p.get("text", p.get("markdown"))
    if text is None:
        key = p.get("words", True)
        if isinstance(words, dict):
            if key not in words:
                raise SpecError(f"{where}: there are no words named '{key}'. Words: "
                                + ", ".join(f"'{k}'" for k in list(words)[:20]) + ".")
            text = words[key]
        elif isinstance(words, str) and words.strip() and key in (True, "all", ""):
            text = words
        else:
            raise SpecError(f"{where}: a text part needs \"text\" (markdown).")
    text = str(text)
    if len(text) > MAX_TEXT:
        raise SpecError(f"{where}: the text is {len(text):,} characters; at most {MAX_TEXT:,}.")
    return _Part("text", where, text=text)


def _chart_part(p: dict, where: str, sources: dict) -> _Part:
    _keys(p, {"type", "source", "chart", "title", "data_table"} | set(_CHART_KEYS), where)
    name = p.get("source")
    if not isinstance(name, str) or not name.strip():
        raise SpecError(f"{where}: a chart needs its source table's name (\"source\": ...). Sources: "
                        f"{_source_names(sources)}.")
    _source(sources, name, where)
    cs = p.get("chart")
    if cs is None:
        cs = {k: v for k, v in p.items() if k in _CHART_KEYS}
        if "chart_type" in cs:
            cs["type"] = cs.pop("chart_type")
    if not isinstance(cs, dict):
        raise SpecError(f"{where}: chart must be an object (type, x, y, ...).")
    cs = dict(cs)
    for k in ("title", "data_table"):
        if k in p and k not in cs:
            cs[k] = p[k]
    return _Part("chart", where, chart_spec=cs, chart_source=name)


def _parse(spec: dict, sources: dict, words) -> _Spec:
    if not isinstance(spec, dict):
        raise SpecError("the file spec must be an object with format, title and parts.")
    _keys(spec, {"format", "title", "file_name", "parts", "sheets"}, "The file spec")
    fmt = str(spec.get("format") or "").strip().lower().lstrip(".")
    fmt = {"excel": "xlsx", "xls": "xlsx", "spreadsheet": "xlsx", "word": "docx", "doc": "docx"}.get(fmt, fmt)
    if fmt not in FORMATS:
        raise SpecError(f"format '{spec.get('format')}' is not one of: {', '.join(FORMATS)}.")
    title = " ".join(str(spec.get("title") or "").split())[:300]
    parts_raw, sheets_raw = spec.get("parts"), spec.get("sheets")
    if sheets_raw is not None and fmt != "xlsx":
        raise SpecError("sheets are for an Excel file (format xlsx); give parts for csv, pdf and docx.")
    if parts_raw is not None and sheets_raw is not None:
        raise SpecError("give either parts or sheets, not both.")
    if parts_raw is None and sheets_raw is None:
        raise SpecError("the file spec needs parts: a list of text, table, chart and summary parts, in order.")
    count = 0

    def parse_parts(raw, prefix: str) -> list[_Part]:
        nonlocal count
        if not isinstance(raw, list) or not raw:
            raise SpecError(f"{prefix}parts must be a non-empty list.")
        out = []
        for k, p in enumerate(raw, 1):
            count += 1
            if count > MAX_PARTS:
                raise SpecError(f"a file has at most {MAX_PARTS} parts.")
            where = f"{prefix}part {k}"
            if isinstance(p, str):
                p = {"type": "text", "text": p}
            if not isinstance(p, dict):
                raise SpecError(f"{where}: a part is an object with a type: text, table, chart or summary.")
            kind = str(p.get("type") or "").strip().lower()
            if kind in ("text", "words", "markdown", "paragraph"):
                out.append(_text_part(p, where, words))
            elif kind in ("table", "summary"):
                out.append(_Part("table", where, table=_table_spec(p, where, sources, kind == "summary")))
            elif kind == "chart":
                out.append(_chart_part(p, where, sources))
            else:
                raise SpecError(f"{where}: type '{p.get('type')}' is not one of: text, table, chart, summary.")
        return out

    parts: list[_Part] = []
    sheets = None
    if sheets_raw is not None:
        if not isinstance(sheets_raw, list) or not sheets_raw:
            raise SpecError("sheets must be a non-empty list of {\"name\": ..., \"parts\": [...]}.")
        sheets = []
        for k, sh in enumerate(sheets_raw, 1):
            if not isinstance(sh, dict):
                raise SpecError(f"sheet {k}: an object with name and parts.")
            _keys(sh, {"name", "parts"}, f"sheet {k}")
            ps = parse_parts(sh.get("parts"), f"sheet {k}, ")
            if len(ps) > 1 and any(p.kind == "table" and p.table.split is not None for p in ps):
                raise SpecError(f"sheet {k}: a table split into sheets must be the only part of its sheet.")
            sheets.append((str(sh.get("name") or f"Sheet {k}"), ps))
            parts += ps
    else:
        parts = parse_parts(parts_raw, "")
    if fmt == "csv" and not any(p.kind == "table" for p in parts):
        raise SpecError("a CSV file holds tables: add a table part.")
    name = str(spec.get("file_name") or title or "file")
    return _Spec(fmt, title, name, parts, sheets)


# ------------------------------------------------------------------------------------------------ values

def _plain(v):
    return v.value if isinstance(v, xlsx.Formula) else v


class _Exact(float):
    """A decimal from the source with more digits than a float keeps: a float in every sum, comparison and
    workbook cell (Excel holds 15 digits), its exact digits in a CSV, PDF or Word cell."""
    __slots__ = ("text",)

    def __new__(cls, d: Decimal):
        out = super().__new__(cls, float(d))
        out.text = str(d)
        return out


def _empty(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _is_error(v) -> bool:
    return getattr(v, "is_error", False) is True


def _typed(value, fmt):
    """A source value as the file keeps it. A column given a number format reads "1,250" and "$40.00" as numbers
    (and "12%" as 0.12 when its format is percent), a date column "2024-06-17" as a day; a value that cannot be
    read so stays as written: never lost."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            return str(value)
        if value == value.to_integral_value():
            value = int(value)
        else:
            f = float(value)
            value = f if Decimal(repr(f)) == value else _Exact(value)
    elif isinstance(value, float) and not math.isfinite(value):
        return str(value)
    elif isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if fmt is None or value is None or not isinstance(value, str):
        return value
    if fmt == "date":
        d = charts.to_date(value)
        return d if d is not None else value
    n = charts.to_number(value)
    if n is None or (value.strip().endswith("%") and fmt.kind != "percent"):
        return value
    return n


def _cmp_pair(a, b):
    """Two values made comparable: as numbers, as days, else as text (without case)."""
    a = _plain(a)
    na = None if isinstance(a, (date, datetime)) else charts.to_number(a)
    nb = None if isinstance(b, (date, datetime)) else charts.to_number(b)
    if na is not None and nb is not None:
        return na, nb
    da, db = charts.to_date(a), charts.to_date(b)
    if da is not None and db is not None:
        return _moment(da), _moment(db)
    return _norm("" if a is None else a), _norm("" if b is None else b)


def _moment(d: date) -> datetime:
    if isinstance(d, datetime):
        return d.replace(tzinfo=None)
    return datetime(d.year, d.month, d.day)


def _test(v, op: str, value) -> bool:
    """Whether a value passes a filter or matches a highlight rule."""
    v = _plain(v)
    if op == "empty":
        return _empty(v)
    if op == "not_empty":
        return not _empty(v)
    if op in ("in", "not_in"):
        hit = any(a == b for a, b in (_cmp_pair(v, x) for x in value))
        return hit if op == "in" else not hit
    if op in ("contains", "not_contains", "starts_with", "ends_with"):
        text, part = _norm("" if v is None else _label_text(v)), _norm(value)
        hit = (part in text if op in ("contains", "not_contains") else
               text.startswith(part) if op == "starts_with" else text.endswith(part))
        return hit if op != "not_contains" else not hit
    if op == "between":
        if _empty(v):
            return False
        a1, lo = _cmp_pair(v, value[0])
        a2, hi = _cmp_pair(v, value[1])
        try:
            lo, hi = (lo, hi) if lo <= hi else (hi, lo)
            return type(a1) is type(lo) and type(a2) is type(hi) and lo <= a1 <= hi
        except TypeError:
            return False
    if _empty(v) and op not in ("equals", "not_equals"):
        return False
    a, b = _cmp_pair(v, value)
    try:
        return {"equals": a == b, "not_equals": a != b, "greater": a > b, "less": a < b,
                "greater_or_equal": a >= b, "less_or_equal": a <= b}[op]
    except TypeError:
        return False


def _dup_key(v):
    """Values that count as the same (duplicates, split groups, subtotal parts): text without case or extra spaces
    ("Acme" and "ACME "), a number however it is typed (3 and 3.0); TRUE is never the number 1."""
    v = _plain(v)
    if _empty(v):
        return None
    if isinstance(v, str):
        return ("s", _norm(v))
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, int):
        return ("n", v)
    if isinstance(v, float):
        return ("n", int(v) if v.is_integer() else v)
    return ("v", v)


def _sort_key(v):
    """An order over mixed values: numbers, then days, then text (numbers in it in order: "Item 2" before
    "Item 10"), then TRUE/FALSE, then errors. (Blanks are put last by _sorted.)"""
    v = _plain(v)
    if isinstance(v, bool):
        return (3, int(v))
    if isinstance(v, (int, float)):
        return (0, v)
    if isinstance(v, (date, datetime)):
        return (1, (_moment(v) - datetime(1970, 1, 1)).total_seconds())
    if _is_error(v):
        return (4, str(v))
    return (2, tuple(int(t) if t.isdigit() else t for t in re.split(r"(\d+)", _norm(v))))


def _label_text(v) -> str:
    v = _plain(v)
    if isinstance(v, datetime):
        if (v.hour, v.minute, v.second) == (0, 0, 0):
            return charts.day_text(v)
        return f"{charts.day_text(v)} {v:%H:%M:%S}" if v.second else f"{charts.day_text(v)} {v:%H:%M}"
    if isinstance(v, date):
        return charts.day_text(v)
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return " ".join(_SURROGATES.sub("", str(v)).split())


def _label(v) -> str:
    """A split or subtotal value as a sheet name, a heading or a label."""
    return "(blank)" if _empty(_plain(v)) else _label_text(v)


def _sorted(rows: list, keys: list[tuple[int, bool]]) -> list:
    """Rows sorted by the keys in order (stable), blanks last whichever way a key sorts."""
    for col, desc in reversed(keys):
        filled = [r for r in rows if not _empty(_plain(r[col]))]
        blank = [r for r in rows if _empty(_plain(r[col]))]
        filled.sort(key=lambda r, c=col: _sort_key(r[c]), reverse=desc)
        rows = filled + blank
    return rows


# ------------------------------------------------------------------------------------------------ preparing a table

class _Acc:
    """What a total over a column needs, gathered a value at a time (a long table is not held): as Excel's SUM,
    AVERAGE, MIN, MAX (numbers and days; an error in the range is the result) and COUNTA (every cell not empty)."""
    __slots__ = ("count", "filled", "total", "carry", "lo", "hi", "error")

    def __init__(self):
        self.count = self.filled = 0
        self.total = self.carry = 0.0
        self.lo = self.hi = None
        self.error = None

    def add(self, v) -> None:
        v = _plain(v)
        if v is None or (isinstance(v, str) and v == ""):
            return
        self.filled += 1
        if _is_error(v):
            self.error = self.error or v
            return
        if isinstance(v, bool) or not isinstance(v, (int, float, date)):
            return
        x = formulas.serial(v) if isinstance(v, date) else v
        if isinstance(x, int) and abs(x) >= 1 << 1023:
            self.error = self.error or formulas.NUM       # past any float: Excel's SUM gives #NUM!
            return
        self.count += 1
        t = self.total + x                      # Neumaier's sum: no drift over a million rows
        self.carry += (self.total - t) + x if abs(self.total) >= abs(x) else (x - t) + self.total
        self.total = t
        self.lo = x if self.lo is None or x < self.lo else self.lo
        self.hi = x if self.hi is None or x > self.hi else self.hi

    def result(self, fn: str):
        if fn == "count":
            return self.filled
        if self.error is not None:
            return self.error
        if fn == "sum":
            return formulas._tidy(self.total + self.carry)
        if fn == "average":
            return formulas._tidy((self.total + self.carry) / self.count) if self.count else formulas.DIV0
        if fn == "min":
            return formulas._tidy(self.lo) if self.count else 0
        return formulas._tidy(self.hi) if self.count else 0


@dataclass
class _Group:
    """One sheet, section or CSV of a table: its label (a split value; None when not split), its body rows (its
    data rows, with subtotal rows among them), which body rows are subtotals, and its total rows."""
    label: str | None
    rows: Any                      # a list, or a _View (rows read again from the source on each pass)
    data_rows: int = 0
    strong: set = field(default_factory=set)
    foot: list = field(default_factory=list)
    parts: list = field(default_factory=list)      # subtotals: (start, stop, value) of each part of the data rows
    accs: dict = field(default_factory=dict)       # column -> _Acc over its data rows
    skip: set = field(default_factory=set)         # body rows that total the others: in the file, in none of its totals
    hl_next: int = 0               # the next body row whose highlights are counted
    written: Any = None            # what wrote it: the workbook's table, the page's Grid, or a CSV's row count


@dataclass
class _Prepared:
    spec: _TableSpec
    columns: list[str]
    kinds: list[str] = field(default_factory=list)     # sno, number, date or text per column
    places: list[int] = field(default_factory=list)    # decimals per column
    groups: list[_Group] = field(default_factory=list)
    read: int = 0                  # rows read from the source
    kept: int = 0                  # rows its filters kept: every one of them is in the file
    dups: dict = field(default_factory=dict)          # column -> the values that repeat
    ranges: dict = field(default_factory=dict)        # column -> (lowest, highest), for colour scales
    funcs: dict = field(default_factory=dict)         # column -> its total's function
    highlighted: int = 0
    long_cells: int = 0            # cells longer than a workbook cell holds
    broken_cells: int = 0          # cells holding half of a broken character (left out of every file)
    unshown_cells: int = 0         # cells holding characters the PDF's built-in font cannot draw
    notes: list[str] = field(default_factory=list)


_END = object()


class _View:
    """A table's rows read again from its source on each pass (a long table with no sort or split is never held
    in memory): filtered, typed, numbered and computed as they come."""

    def __init__(self, make, count: int):
        self._make, self._count = make, count
        self.changed = False        # a pass gave more rows than the first: the source changed while being read

    def __len__(self) -> int:
        return self._count

    def __iter__(self):
        it = iter(self._make())
        for k in range(self._count):
            row = next(it, _END)
            if row is _END:
                return              # fewer rows: the writers' tallies find it
            if k == self._count - 1 and next(it, _END) is not _END:
                self.changed = True     # looked ahead before the last row, as a writer may stop at it
            yield row
        if not self._count and next(it, _END) is not _END:
            self.changed = True


class _Stats:
    """What a pass over a table's rows learns: each column's kind (all numbers, all days, else text), whether its
    numbers are whole, the values that repeat (duplicate highlights), each range (colour scales), and cells too
    long for a workbook."""

    def __init__(self, ts: _TableSpec):
        n = len(ts.cols)
        self.ts = ts
        self.num, self.day, self.other = [0] * n, [0] * n, [0] * n
        self.whole = [True] * n
        dup_cols = {r.col for r in ts.rules if r.rule in ("duplicates", "unique")}
        self.dups = {c: Counter() for c in dup_cols}
        self.scale = {r.col for r in ts.rules if r.rule == "scale"}
        self.ranges: dict[int, list] = {}
        self.long = self.broken = self.unshown = 0

    def add(self, row: list) -> None:
        for i, v in enumerate(row):
            v = _plain(v)
            t = type(v)
            if v is None:
                continue
            if t is int or t is float:
                self.num[i] += 1
                if t is float and not v.is_integer():
                    self.whole[i] = False
                if i in self.scale:
                    r = self.ranges.setdefault(i, [v, v])
                    r[0], r[1] = min(r[0], v), max(r[1], v)
            elif t is str:
                if not v.strip():
                    continue
                self.other[i] += 1
                if not v.isascii():
                    if _SURROGATES.search(v):
                        self.broken += 1
                    if pdfdoc.unshown(v):
                        self.unshown += 1
                if len(v) > EXCEL_CELL // 2 and len(v.encode("utf-16-le", "surrogatepass")) // 2 > EXCEL_CELL:
                    self.long += 1
            elif isinstance(v, date):
                self.day[i] += 1
            elif not _is_error(v):
                self.other[i] += 1
        for c, cnt in self.dups.items():
            k = _dup_key(row[c])
            if k is not None:
                cnt[k] += 1

    def done(self, prep: _Prepared) -> None:
        for i, c in enumerate(self.ts.cols):
            if c.kind == "sno":
                kind = "sno"
            elif self.num[i] and not self.other[i] and not self.day[i]:
                kind = "number"
            elif self.day[i] and not self.other[i] and not self.num[i]:
                kind = "date"
            else:
                kind = "text"
            prep.kinds.append(kind)
            fmt = c.fmt
            if isinstance(fmt, NumberFormat) and (fmt.decimals is not None or fmt.kind != "number"):
                prep.places.append(fmt.places())
            else:
                prep.places.append(0 if self.whole[i] else 2)
        prep.dups = {c: {k for k, n in cnt.items() if n > 1} for c, cnt in self.dups.items()}
        prep.ranges = {c: (v[0], v[1]) for c, v in self.ranges.items()}
        prep.long_cells, prep.broken_cells, prep.unshown_cells = self.long, self.broken, self.unshown


def _rows_of(ts: _TableSpec, counter: list[int], money: dict[int, dict] | None = None) -> Iterator[list]:
    """The source's rows its filters keep, as the file's rows with S.No and computed cells still empty; counter[0]
    counts the rows read, money the currencies written in each column that is kept as numbers."""
    prov = any(c.kind == "provenance" for c in ts.cols)
    it = ts.source.rows_with_source() if prov else ((r, None) for r in ts.source.rows())
    picks = [(c.src, c.fmt, c.kind == "provenance") for c in ts.cols]
    flt = ts.filters
    for row, src in it:
        counter[0] += 1
        if flt and not all(_test(row[f.col] if f.col < len(row) else None, f.op, f.value) for f in flt):
            continue
        out = []
        for ci, fmt, is_prov in picks:
            if ci is not None:
                v = row[ci] if ci < len(row) else None
                if money is not None and isinstance(fmt, NumberFormat) and isinstance(v, str):
                    charts.money_in(v, money.setdefault(len(out), {}))
                out.append(_typed(v, fmt))
            else:
                out.append(("" if src is None else str(src)) if is_prov else None)
        yield out


def _finish(ts: _TableSpec, row: list, sno: int, order: list[int]) -> list:
    """A row with its S.No and its computed cells: formulas, each with the value it computes."""
    if ts.cols[0].kind == "sno":
        row[0] = sno
    for k in order:
        f = ts.cols[k].formula
        row[k] = xlsx.Formula(f.pieces, f.evaluate(lambda i, row=row: _plain(row[i])))
    return row


def _prepare(ts: _TableSpec) -> _Prepared:
    """A table's rows, read and checked: kept as a re-readable view when it needs no sort, split or subtotals, else
    sorted and grouped in memory; its kinds, repeats and ranges; its total rows."""
    computed = {k: c.formula for k, c in enumerate(ts.cols) if c.formula is not None}
    order = formulas.order(computed) if computed else []
    prep = _Prepared(ts, [c.name for c in ts.cols])
    stats = _Stats(ts)
    total_cols = [i for i, c in enumerate(ts.cols) if c.kind != "sno"] if (ts.totals or ts.auto_totals) else []
    counter = [0]
    money: dict[int, dict] = {}
    own, own_cols = values.TotalRows(), sorted(ts.totals) or total_cols
    if not ts.sort and ts.split is None and ts.subtotal is None:
        def view():
            for k, row in enumerate(_rows_of(ts, [0]), 1):
                yield _finish(ts, row, k, order)
        accs = {i: _Acc() for i in total_cols}
        kept = 0
        for k, row in enumerate(_rows_of(ts, counter, money), 1):
            _finish(ts, row, k, order)
            kept += 1
            stats.add(row)
            for i, acc in accs.items():
                acc.add(row[i])
            if own_cols:
                own.add([_plain(row[i]) for i in own_cols], _words(row))
        prep.read, prep.kept = counter[0], kept
        found = own.done()
        prep.groups = [_Group(None, _View(view, kept), kept, accs=accs, skip={k for k, how in found.items() if how == "total"})]
    else:
        rows = []
        for k, row in enumerate(_rows_of(ts, counter, money), 1):
            rows.append(_finish(ts, row, k, order))
            if own_cols:
                own.add([_plain(row[i]) for i in own_cols], _words(row))
        prep.read, prep.kept = counter[0], len(rows)
        found = own.done()
        totals = {id(rows[k]) for k, how in found.items() if how == "total"}
        rows = _sorted(rows, ts.sort)
        renumber = ts.cols[0].kind == "sno" and any(0 in computed[k].refs for k in order)
        for col, what in ((ts.split, "split_by"), (ts.subtotal, "subtotal_by")):
            merged = _merged(rows, col) if col is not None else 0
            if merged:
                prep.notes.append(f"{what} '{prep.columns[col]}': values that differ only in capitals or spaces "
                                  f"are one group ({merged:,} group{'s hold' if merged != 1 else ' holds'} such "
                                  "variants), named by its first value.")
        for label, grows in _split(ts, rows):
            g = _Group(label, grows, len(grows))
            if ts.subtotal is not None:
                parts: dict = {}
                for r in grows:
                    parts.setdefault(_dup_key(r[ts.subtotal]), []).append(r)
                g.rows = [r for rs in parts.values() for r in rs]
                at = 0
                for rs in parts.values():
                    g.parts.append((at, at + len(rs), rs[0][ts.subtotal]))
                    at += len(rs)
            for k, r in enumerate(g.rows, 1):
                if ts.cols[0].kind == "sno":
                    r[0] = k
                    if renumber:
                        _finish(ts, r, k, order)
                stats.add(r)
            g.accs = {i: _Acc() for i in total_cols}
            g.skip = {k for k, r in enumerate(g.rows) if id(r) in totals}
            for i, acc in g.accs.items():
                for r in g.rows:
                    acc.add(r[i])
            prep.groups.append(g)
    for i, seen in money.items():
        if said := charts.one_money(ts.cols[i].fmt, seen, f"{ts.where}: column '{prep.columns[i]}'",
                                    "Leave its number format and total out (the amounts then stay as written), or make one table for "
                                    "each with sql first (currency(x) and per(x) say which a value is)."):
            prep.notes.append(said)
        name = charts.per_heading(prep.columns[i], seen)
        if name != prep.columns[i] and _norm(name) not in {_norm(c) for c in prep.columns}:
            prep.columns[i] = name
            prep.notes.append(f"Its heading in the file is '{name}': the numbers alone do not say it.")
    stats.done(prep)
    _totals(prep)
    prep.notes += charts.total_note({k: (how, own.names[k]) for k, how in found.items()}, "in the file, and left out of its totals")
    return prep


def _words(row: list) -> list[str]:
    """A row's words (its names, days and texts) for values.TotalRows; "" where a cell is blank or a number."""
    return [(v if v.strip() else "") if isinstance(v, str) else _label_text(v) if isinstance(v, date) else "" for v in map(_plain, row)]


def _merged(rows: list, col: int) -> int:
    """How many groups of a column's values (as _dup_key groups them) hold more than one way of writing a value
    ("Acme" and "ACME")."""
    seen: dict = {}
    for r in rows:
        v = _plain(r[col])
        if isinstance(v, str):
            seen.setdefault(_dup_key(v), set()).add(" ".join(v.split()))
    return sum(1 for forms in seen.values() if len(forms) > 1)


def _split(ts: _TableSpec, rows: list) -> list[tuple[str | None, list]]:
    if ts.split is None:
        return [(None, rows)]
    by: dict = {}
    for r in rows:
        by.setdefault(_dup_key(r[ts.split]), []).append(r)
    keys = list(by)
    if len(keys) > MAX_SPLIT:
        name = ts.cols[ts.split].name
        raise SpecError(f"{ts.where}: split_by '{name}' has {len(keys):,} different values; a file holds at most "
                        f"{MAX_SPLIT:,} sheets, sections or CSV files. Split by a column with fewer values, filter "
                        "the table, or keep it in one table sorted by that column.")
    if ts.split_order == "value":
        keys.sort(key=lambda k: (k is None, _sort_key(by[k][0][ts.split]) if k is not None else (0,)))
    return [(_label(by[k][0][ts.split]), by[k]) for k in keys]


def _totals(prep: _Prepared) -> None:
    """Each group's total row (and subtotal rows): formulas over its rows, each with the value it computes."""
    ts = prep.spec
    funcs = {i: "sum" for i, k in enumerate(prep.kinds) if k == "number"} if ts.auto_totals else {}
    funcs.update(ts.totals)
    for k, fn in funcs.items():
        if fn != "count" and prep.kinds[k] == "text":
            raise SpecError(f"{ts.where}: column '{prep.columns[k]}' holds text, so it has no {fn}. Give it a "
                            "number format if its values are numbers written as text, or count it instead "
                            f"(\"totals\": {{\"{prep.columns[k]}\": \"count\"}}).")
        if fn == "sum" and prep.kinds[k] == "date":
            raise SpecError(f"{ts.where}: column '{prep.columns[k]}' holds days, which do not add up; use min, max "
                            "or count.")
    prep.funcs = funcs
    if not funcs:
        if ts.auto_totals:
            prep.notes.append("No column holds numbers, so there is no total row.")
        return
    for g in prep.groups:
        if g.skip:                     # the totals over the rows that are no totals themselves
            g.accs = {k: _Acc() for k in funcs}
            for at, r in enumerate(g.rows):
                if at not in g.skip:
                    for k, acc in g.accs.items():
                        acc.add(r[k])
    if _has_its_total(prep):
        prep.funcs = {}
        prep.notes.append("Its last row is already the total of the others, so no second total row is added.")
        return
    label = ts.subtotal if ts.subtotal is not None and ts.subtotal not in funcs else next(
        (i for i, c in enumerate(ts.cols) if i not in funcs and c.kind != "sno"),
        0 if ts.cols[0].kind == "sno" else None)
    for g in prep.groups:
        if g.parts:
            body, strong, skip = [], set(), set()
            for a, b, value in g.parts:
                start = len(body)
                skip |= {start + k - a for k in g.skip if a <= k < b}
                body += g.rows[a:b]
                if all(k in g.skip for k in range(a, b)):
                    continue                    # only the data's own totals: no part of it
                sub: list = [None] * len(ts.cols)
                if label is not None:
                    sub[label] = f"{_label(value)} subtotal"
                for k, fn in funcs.items():
                    acc = _Acc()
                    for at in range(a, b):
                        if at not in g.skip:
                            acc.add(g.rows[at][k])
                    sub[k] = _range_formula(f"SUBTOTAL({AGGREGATES[fn][1]},", k, start, start + b - a - 1, acc.result(fn), skip)
                strong.add(len(body))
                body.append(sub)
            g.rows, g.strong, g.skip = body, strong, skip
        n = len(g.rows)
        tot: list = [None] * len(ts.cols)
        if label is not None:
            tot[label] = "Total"
        for k, fn in funcs.items():
            value = g.accs[k].result(fn)
            if not g.data_rows or len(g.skip) >= g.data_rows:
                tot[k] = value
            elif g.parts:
                tot[k] = _range_formula(f"SUBTOTAL({AGGREGATES[fn][1]},", k, 0, n - 1, value, g.skip)
            else:
                tot[k] = _range_formula(f"{AGGREGATES[fn][0]}(", k, 0, n - 1, value, g.skip)
        g.foot = [tot]


def _has_its_total(prep: _Prepared) -> bool:
    """Is a table's last row already the total row asked for: one table, sums only, each of them in that row?"""
    ts, g = prep.spec, prep.groups[0] if len(prep.groups) == 1 else None
    if g is None or g.parts or len(g.rows) - 1 not in g.skip or any(fn != "sum" for fn in prep.funcs.values()):
        return False
    last = None
    for last in g.rows:
        pass
    return ts.split is None and all(isinstance(x := _plain(last[k]), (int, float)) and not _is_error(s := g.accs[k].result("sum"))
                                    and abs(x - s) <= max(0.0051 * g.data_rows, 1e-9 * abs(s)) for k in prep.funcs)


MAX_RANGES = 200                # of one formula's ranges (Excel takes 255); past it a total is written as its number


def _range_formula(head: str, col: int, first: int, last: int, value, skip: set = frozenset()):
    """A formula over rows first to last of its table (counted from its first data row), in column col, but those in skip: a range
    for each run between them ("SUM(D2:D3,D5:D6)")."""
    letter = formulas.col_letter(col)
    gaps = sorted(k for k in skip if first <= k <= last)
    runs = [(a, b) for a, b in zip([first, *(k + 1 for k in gaps)], [*(k - 1 for k in gaps), last], strict=True) if a <= b]
    if len(runs) > MAX_RANGES:
        return value
    pieces: list = [head]
    for a, b in runs:
        pieces += [f"{',' if len(pieces) > 1 else ''}{letter}", ("first", a), f":{letter}", ("first", b)]
    return xlsx.Formula([*pieces, ")"], value)


def _fills(prep: _Prepared, row: list) -> dict[int, str] | None:
    """A row's highlight colours ({column: "#RRGGBB"}), from the table's rules in order (a later rule wins a
    cell)."""
    out: dict[int, str] = {}
    for r in prep.spec.rules:
        v = _plain(row[r.col]) if r.col < len(row) else None
        if r.rule == "scale":
            if not isinstance(v, (int, float)) or isinstance(v, bool) or r.col not in prep.ranges:
                continue
            lo, hi = prep.ranges[r.col]
            color = charts.SCALE_FILLS[0 if hi == lo else round((v - lo) / (hi - lo) * (len(charts.SCALE_FILLS) - 1))]
        elif r.rule == "duplicates":
            color = r.color if _dup_key(v) in prep.dups.get(r.col, ()) else None
        elif r.rule == "unique":
            k = _dup_key(v)
            color = r.color if k is not None and k not in prep.dups.get(r.col, ()) else None
        else:
            color = r.color if _test(v, r.rule, r.value) else None
        if color:
            if r.row:
                out.update(dict.fromkeys(range(len(row)), color))
            else:
                out[r.col] = color
    return out or None


def _counted_fills(prep: _Prepared, g: _Group, at: int, row: list) -> dict[int, str] | None:
    """A body row's highlights, each row's counted once however often it is written (a workbook may write a table
    twice: under words and on a sheet of its own)."""
    if at in g.strong:
        return None
    got = _fills(prep, row)
    if at == g.hl_next:
        g.hl_next += 1
        if got:
            prep.highlighted += len(got)
    return got


# ------------------------------------------------------------------------------------------------ values in files

def _display(value, fmt, places: int, kind: str) -> str:
    """A value as the PDF and Word files show it: a number in its column's format, a day written out."""
    value = _plain(value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and (fmt == "date" or kind == "date") and 0 < value < 2958466:
        return charts.day_text(formulas.from_serial(value))
    if isinstance(value, (date, datetime)):
        return _label_text(value)
    if isinstance(value, (int, float)):
        if isinstance(fmt, NumberFormat):
            return fmt.text(value, places)
        return value.text if isinstance(value, _Exact) else values.plain_number(value)
    return str(value)


def _csv_value(value) -> str:
    """A value as a CSV cell: numbers whole (a float's shortest exact form, a source decimal's own digits), days
    as ISO dates, words as written (one that a spreadsheet would run as a formula after an apostrophe)."""
    value = _plain(value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if _is_error(value):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, _Exact):
        return value.text
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e17 else repr(value)
    if isinstance(value, int):
        return str(value)
    value = str(value)
    return csv_cell(_SURROGATES.sub("", value) if not value.isascii() else value)


def _excel_format(prep: _Prepared, i: int) -> str | None:
    fmt = prep.spec.cols[i].fmt
    if isinstance(fmt, NumberFormat):
        return fmt.excel(prep.places[i])
    if fmt == "date" or prep.kinds[i] == "date":
        return "mmm d, yyyy"       # a total or a formula that gives a day
    return None


def _align(prep: _Prepared) -> list[str]:
    return ["center" if k == "sno" else "right" if k == "number" else "left" for k in prep.kinds]


# ------------------------------------------------------------------------------------------------ make_file

@dataclass
class _Built:
    """A part ready for a writer."""
    kind: str
    where: str
    text: str = ""
    prep: _Prepared | None = None
    chart: charts.Chart | None = None


def make_file(spec: dict, sources: dict, words: str | dict | None = None) -> MadeFile:
    """The file a spec describes, from these sources (name -> table) and the AI's words (its answer, or named
    pieces of it, placed by text parts). Never raises: a problem comes back as MadeFile.error, written for the AI.
    Unpacks as (file name, bytes, media type, summary)."""
    try:
        srcs = {str(k): as_source(v) for k, v in (sources or {}).items()}
        return _make(_parse(spec, srcs, words), srcs)
    except (SpecError, formulas.FormulaError) as e:
        return _failed(str(e))
    except Exception as e:          # a fault of ours, or a source that failed while it was read
        log.warning("make_file failed: %s", type(e).__name__)      # never a traceback: it may quote the rows
        return _failed(f"an error while building it ({type(e).__name__}). Nothing was written; try a simpler spec.")


def _make(spec: _Spec, sources: dict) -> MadeFile:
    built: dict[int, _Built] = {}
    for p in spec.parts:
        if p.kind == "text":
            built[id(p)] = _Built("text", p.where, text=p.text)
        elif p.kind == "table":
            built[id(p)] = _Built("table", p.where, prep=_prepare(p.table))
        else:
            try:
                chart = charts.build(p.chart_spec, _source(sources, p.chart_source, p.where))
            except SpecError as e:
                raise SpecError(f"{p.where} (chart from '{p.chart_source}'): {e}") from e
            built[id(p)] = _Built("chart", p.where, chart=chart)
    if spec.fmt == "xlsx":
        data, kind, listing = _xlsx(spec, built)
    elif spec.fmt == "csv":
        data, kind, listing = _csv(spec, built)
    else:
        data, kind, listing = _paper(spec, built)
    changed = [f"{b.where}" + (f" ('{g.label}')" if g.label is not None else "")
               for b in built.values() if b.kind == "table" for g in b.prep.groups if getattr(g.rows, "changed", False)]
    if changed:
        log.warning("make_file: a source changed while the file was built (%d tables)", len(changed))
        raise SpecError("its table changed while the file was built (" + "; ".join(changed) + ": a later read of the "
                        "source gave more rows than the first), so it is not given. Make it again from a source "
                        "that does not change.")
    short = _short(built)
    if short:
        log.warning("make_file: a file came out short (%d tables)", len(short))
        raise SpecError("it came out short (" + "; ".join(short) + "), so it is not given rather than given "
                        "with rows missing.")
    name = _file_name(spec.file_name, kind)
    tables = [b for b in built.values() if b.kind == "table"]
    details = {"format": kind, "parts": [b.kind for b in built.values()], "sheets": listing,
               "tables": [{"where": b.where, "source": b.prep.spec.source_name, "read": b.prep.read,
                           "kept": b.prep.kept, "groups": [g.label for g in b.prep.groups],
                           "rows": [g.data_rows for g in b.prep.groups], "columns": b.prep.columns,
                           "highlighted": b.prep.highlighted, "broken_cells": b.prep.broken_cells,
                           **({"unshown_cells": b.prep.unshown_cells} if spec.fmt == "pdf" else {})}
                          for b in tables],
               "charts": [b.chart.as_dict() for b in built.values() if b.kind == "chart"]}
    return MadeFile(name, data, MEDIA[kind], _summary(spec, built, name, data, listing), "", details)


def _short(built: dict) -> list[str]:
    """The tables whose body rows written are not the rows they kept (no file is given then)."""
    out = []
    for b in built.values():
        if b.kind != "table":
            continue
        for g in b.prep.groups:
            w = g.written
            want = len(g.rows)
            if w is None:
                got = 0
            elif isinstance(w, int):
                got = w                                     # CSV rows written
            elif isinstance(w, Grid):
                # each row is counted as it is drawn whole; a pass over the source that gave other than the rows
                # counted is short too
                got = min(len(w.rows), w.tally[0]) - len(g.foot)
                made = getattr(w.rows, "made", None)
                if made is not None:
                    got = min(got, made - len(g.foot)) if made < len(w.rows) else made - len(g.foot)
            else:
                got = w.tally[0]                            # a workbook's table, over all its sheets
            if got != want:
                label = f" ('{g.label}')" if g.label is not None else ""
                out.append(f"{b.where}{label}: {max(0, got):,} of {want:,} rows written")
    return out


def _file_name(raw: str, ext: str) -> str:
    name = re.sub(r'[\x00-\x1f\\/:*?"<>|\ud800-\udfff]+', " ", str(raw))
    name = " ".join(name.split()).strip(" .")
    for e in (ext, "xlsx", "csv", "pdf", "docx", "zip"):
        if name.lower().endswith("." + e):
            name = name[:-len(e) - 1].rstrip(" .")
            break
    name = name[:MAX_NAME].rstrip(" .") or "file"
    return f"{name}.{ext}"


# ------------------------------------------------------------------------------------------------ Excel

def _sheet_words(sheet: xlsx.Sheet, text: str) -> None:
    """The AI's markdown on a sheet laid out like a document, as askexport writes the chat's answer."""
    for b in askexport._words(text):
        if isinstance(b, askexport.Table):
            askexport._sheet_table(sheet, b, autofilter=False)
        elif b.kind == "h":
            sheet.heading(str(b), b.level or 2)
        else:
            sheet.text(askexport._runs(b), b.kind, depth=b.depth, marker=b.marker)


def _sheet_table(sheet: xlsx.Sheet, prep: _Prepared, g: _Group, keep_header: bool = False) -> None:
    ts = prep.spec
    fill = None
    if ts.rules:
        def fill(at: int, row, g=g):
            got = _counted_fills(prep, g, at, row)
            return {k: "FF" + v.lstrip("#").upper() for k, v in got.items()} if got else None
    g.written = sheet.table(
        prep.columns, g.rows, _align(prep), autofilter=not g.strong,
        formats=[_excel_format(prep, i) for i in range(len(prep.columns))], keep_header=keep_header,
        name=_group_name(ts, g, ts.title or str(getattr(ts.source, "title", "") or ts.source_name)), foot=g.foot,
        strong=g.strong, fill=fill, widths=[c.width for c in ts.cols],
        freeze=ts.freeze)


def _group_name(ts: _TableSpec, g: _Group, base: str = "") -> str:
    return ts.split_name.replace("{value}", g.label) if g.label is not None else (base or ts.sheet or "Table")


def _table_name(spec: _Spec, ts: _TableSpec) -> str:
    """A table's sheet or file name when the spec gives none: the file's title when it is the only table, else
    its source's title or name."""
    if ts.sheet:
        return ts.sheet
    if spec.title and sum(1 for p in spec.parts if p.kind == "table") == 1:
        return spec.title
    return str(getattr(ts.source, "title", "") or ts.source_name)


def _xlsx(spec: _Spec, built: dict) -> tuple[bytes, str, list]:
    """A workbook: the words and charts on a first sheet, then each table (each part of a split table) on a sheet
    of its own; or the sheets the spec lists, in order."""
    sheets: list[xlsx.Sheet] = []
    names: set[str] = set()
    listing: list[dict] = []

    def add(raw: str, document: bool = False) -> xlsx.Sheet:
        sh = xlsx.Sheet(xlsx._sheet_name(raw, names), document)
        sheets.append(sh)
        listing.append({"sheet": sh.name, "rows": 0, "label": None})
        return sh

    def table_sheets(b: _Built, base: str) -> None:
        for g in b.prep.groups:
            sh = add(_group_name(b.prep.spec, g, base))
            _sheet_table(sh, b.prep, g)
            listing[-1].update(rows=g.data_rows, label=g.label)

    def document(sh: xlsx.Sheet, bs: list[_Built]) -> None:
        tables = sum(len(b.prep.groups) for b in bs if b.kind == "table")
        for b in bs:
            if b.kind == "text":
                _sheet_words(sh, b.text)
            elif b.kind == "chart":
                sh.chart(b.chart)
            else:
                for g in b.prep.groups:
                    head = b.prep.spec.title or ""
                    if g.label is not None:
                        head = f"{head + ': ' if head else ''}{b.prep.columns[b.prep.spec.split]} {g.label}"
                    if head:
                        sh.heading(head, 2)
                    _sheet_table(sh, b.prep, g, keep_header=tables == 1)
                    listing[-1]["rows"] += g.data_rows

    if spec.sheets is None:
        words = [built[id(p)] for p in spec.parts if built[id(p)].kind in ("text", "chart")]
        if words:
            overview = add(OVERVIEW, document=True)
            if spec.title and _titled(spec):
                overview.title(spec.title)
            document(overview, words)
        for p in spec.parts:
            b = built[id(p)]
            if b.kind == "table":
                table_sheets(b, _table_name(spec, b.prep.spec))
    else:
        for raw, parts in spec.sheets:
            bs = [built[id(p)] for p in parts]
            if len(bs) == 1 and bs[0].kind == "table":
                table_sheets(bs[0], raw)
            else:
                document(add(raw, document=True), bs)
    recalc = any(b.kind == "table" and (b.prep.funcs or any(c.formula for c in b.prep.spec.cols))
                 for b in built.values())
    data = xlsx.workbook(sheets, recalc=recalc)
    # the workbook's own sheets: a table longer than a sheet goes on over the next ones ("Data (2)")
    planned = {x["sheet"] for x in listing}
    moved = {name: (title, sh.name) for sh in sheets for title, name in sh.moved}
    for name in _workbook_sheets(data):
        if name in moved:
            listing.append({"sheet": name, "rows": None, "label": None, "chart": moved[name][0],
                            "chart_of": moved[name][1]})
        elif name not in planned:
            listing.append({"sheet": name, "rows": None, "label": None, "continued": True})
    return data, "xlsx", listing


def _workbook_sheets(data: bytes) -> list[str]:
    from xml.etree import ElementTree as ET
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(z.read("xl/workbook.xml"))
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    return [e.get("name") for e in root.iter(f"{ns}sheet")]


# ------------------------------------------------------------------------------------------------ CSV

def _write_csv(out, prep: _Prepared, g: _Group) -> int:
    """A group as CSV (BOM, header, every row, its totals; lines end CRLF): the body rows written."""
    w = csv.writer(out, lineterminator="\r\n")
    out.write("\ufeff")
    w.writerow([csv_cell(_SURROGATES.sub("", str(c))) for c in prep.columns])
    n = 0
    for r in g.rows:
        w.writerow([_csv_value(v) for v in r])
        n += 1
    for r in g.foot:
        w.writerow([_csv_value(v) for v in r])
    return n


def _csv(spec: _Spec, built: dict) -> tuple[bytes, str, list]:
    """One table: one CSV. More (several tables, or a split): a zip of CSVs, one per table or part. A CSV holds
    no words or charts (the summary says they were left out)."""
    files: list[tuple[str, _Prepared, _Group]] = []
    used: set[str] = set()
    for p in spec.parts:
        b = built[id(p)]
        if b.kind != "table":
            continue
        for g in b.prep.groups:
            base = _group_name(b.prep.spec, g, _table_name(spec, b.prep.spec))
            files.append((_unique_file(base, used) + ".csv", b.prep, g))
    if len(files) == 1:
        name, prep, g = files[0]
        raw = io.BytesIO()
        text = io.TextIOWrapper(raw, encoding="utf-8", newline="")      # encoded as it is written: no text copy
        g.written = _write_csv(text, prep, g)
        text.flush()
        text.detach()
        return raw.getvalue(), "csv", [{"file": name, "rows": g.data_rows, "label": g.label}]
    raw = io.BytesIO()
    listing = []
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as z:
        for name, prep, g in files:
            with z.open(name, "w", force_zip64=len(g.rows) > 1_000_000) as f:
                text = io.TextIOWrapper(f, encoding="utf-8", newline="")
                g.written = _write_csv(text, prep, g)
                text.flush()
                text.detach()
            listing.append({"file": name, "rows": g.data_rows, "label": g.label})
    return raw.getvalue(), "zip", listing


def _unique_file(base: str, used: set[str]) -> str:
    name = re.sub(r'[\x00-\x1f\\/:*?"<>|\ud800-\udfff]+', " ", str(base))
    name = " ".join(name.split()).strip(" .")[:100].strip(" .") or "table"
    out, k = name, 2
    while out.casefold() in used:
        out = f"{name} ({k})"
        k += 1
    used.add(out.casefold())
    return out


# ------------------------------------------------------------------------------------------------ PDF and Word

def _grid(prep: _Prepared, g: _Group, title: str) -> Grid:
    """A group as a table of a page: its rows' texts and highlights made as they are drawn (never held: a page's
    worth at a time, LazyRows), its subtotal and total rows in bold."""
    shown = [(c.fmt, prep.places[i], prep.kinds[i]) for i, c in enumerate(prep.spec.cols)]
    rules = bool(prep.spec.rules)
    body, foot = g.rows, g.foot

    def make():
        for r, row in enumerate(body):
            got = _counted_fills(prep, g, r, row) if rules else None
            yield ([_display(v, *shown[i]) for i, v in enumerate(row)],
                   {c: pdfdoc._rgb(color) for c, color in got.items()} if got else None)
        for row in foot:
            yield [_display(v, *shown[i]) for i, v in enumerate(row)], None

    n = len(body)
    rows = pdfdoc.LazyRows(make, n + len(foot))
    strong = set(g.strong) | set(range(n, n + len(foot)))
    return Grid(list(prep.columns), rows, _align(prep), set(), title, [], rows.shade if rules else None, strong)


def _chart_blocks(chart: charts.Chart) -> list:
    """A chart as a drawing (Word draws it natively), and its data as a table under it."""
    height, prims = charts.scene(chart, CHART_W)
    out: list = [Figure(CHART_W, height, prims, chart.title, chart)]
    if chart.data_table:
        cols, rows, fmts = chart.table()
        places = [f.places([r[i] for r in rows]) if isinstance(f, NumberFormat) else 0 for i, f in enumerate(fmts)]
        text = [[_display(v, f if isinstance(f, NumberFormat) else None, places[i], "")
                 for i, (v, f) in enumerate(zip(r, fmts, strict=True))] for r in rows]
        out.append(Grid(list(cols), text, ["left" if f in ("text", None) else "right" for f in fmts], set(),
                        f"Data: {chart.title}" if chart.title else "Chart data"))
    return out


def _titled(spec: _Spec) -> bool:
    """Is the file's title written on top? Only of a file with words of its own (a report); one of data alone holds
    the data and nothing else (config.FILES_DATA_ONLY), and the title still names the file."""
    return not config.FILES_DATA_ONLY or any(p.kind == "text" for p in spec.parts)


def _paper(spec: _Spec, built: dict) -> tuple[bytes, str, list]:
    """A PDF or a Word document: the parts in order; a split table as a section per value, each under its own
    heading."""
    blocks: list = []
    listing: list[dict] = []
    for p in spec.parts:
        b = built[id(p)]
        if b.kind == "text":
            for w in askexport._words(b.text):
                if isinstance(w, askexport.Table):
                    blocks.append(askexport._grid(w))
                else:
                    blocks.append(Para(askexport._runs(w), w.kind, level=w.level or 2, depth=w.depth,
                                       marker=w.marker))
        elif b.kind == "chart":
            blocks += _chart_blocks(b.chart)
        else:
            prep, ts = b.prep, b.prep.spec
            if ts.title or ts.summary:
                blocks.append(Para([(ts.title or "Summary", True)], "h", level=2))
            for g in prep.groups:
                if g.label is not None:
                    blocks.append(Para([(f"{prep.columns[ts.split]}: {g.label}", True)], "h",
                                       level=3 if ts.title else 2))
                g.written = _grid(prep, g, g.label or ts.title)
                blocks.append(g.written)
                listing.append({"section": g.label or ts.title or ts.source_name, "rows": g.data_rows,
                                "label": g.label})
    title = (spec.title or "Report") if _titled(spec) else None
    data = pdfdoc.render(title, blocks) if spec.fmt == "pdf" else docxdoc.render(title, blocks)
    return data, spec.fmt, listing


# ------------------------------------------------------------------------------------------------ the summary

def _shape(f: formulas.Compiled) -> str:
    """A computed column's formula as Excel holds it, its row written {row}: "F{row}*G{row}"."""
    return "".join("{row}" if p is None else p for p in f.pieces)


def _unshown(built: dict) -> dict[tuple[str, str], int]:
    """What a PDF shows as "?" (characters its built-in font cannot draw): table cells (headings included), chart
    labels, and characters of the AI's words."""
    cells = labels = chars = 0
    for b in built.values():
        if b.kind == "table":
            cells += b.prep.unshown_cells + sum(1 for c in b.prep.columns if pdfdoc.unshown(c))
        elif b.kind == "chart":
            ch = b.chart
            texts = [ch.title, ch.x_label, ch.y_label, *ch.labels, *(s.name for s in ch.series)]
            labels += sum(1 for t in texts if t and isinstance(t, str) and pdfdoc.unshown(t))
        else:
            chars += pdfdoc.unshown(b.text)
    return {("table cell", "table cells"): cells, ("chart label", "chart labels"): labels,
            ("character of your words", "characters of your words"): chars}


def _summary(spec: _Spec, built: dict, file_name: str, data: bytes, listing: list) -> str:
    """What is in the file, in a few lines the AI can tell the user from: its sheets or sections, each table's
    rows and columns (with their letters and formulas), totals, highlights and charts, and that every row read is
    in it."""
    size = len(data)
    shown = f"{size / 1_048_576:.1f} MB" if size >= 1_048_576 else f"{max(1, round(size / 1024))} KB"
    kind = {"xlsx": "Excel workbook", "csv": "CSV", "pdf": "PDF", "docx": "Word document"}[spec.fmt]
    if file_name.endswith(".zip"):
        kind = f"zip of {len(listing):,} CSV files"
    lines = [f"Made {file_name} ({kind}, {shown})."]
    if spec.fmt == "xlsx":
        names = [x["sheet"] for x in listing if not x.get("continued") and not x.get("chart_of")]
        more = [x["sheet"] for x in listing if x.get("continued")]
        lines.append(f"{len(names):,} sheet{'s' if len(names) != 1 else ''}: " + ", ".join(names[:12])
                     + (f", … and {len(names) - 12:,} more" if len(names) > 12 else "") + ".")
        if more:
            lines.append(f"A table longer than a sheet holds ({xlsx.MAX_ROWS:,} rows) goes on over {len(more):,} more "
                         f"sheet{'s' if len(more) != 1 else ''}: " + ", ".join(more[:6])
                         + (", …" if len(more) > 6 else "") + ".")
        for x in listing:
            if x.get("chart_of"):
                lines.append(f"Chart '{x['chart']}' had no room left under the rows of sheet '{x['chart_of']}', so it "
                             f"is on a sheet of its own: '{x['sheet']}'.")
    unit = "sheets" if spec.fmt == "xlsx" else "CSV files" if spec.fmt == "csv" else "sections"
    for b in built.values():
        if b.kind == "table":
            prep, ts = b.prep, b.prep.spec
            line = f"{'Summary table' if ts.summary else 'Table'} from '{ts.source_name}': {prep.kept:,} rows"
            if ts.filters:
                line += f" (its filters kept {prep.kept:,} of {prep.read:,})"
            if ts.split is not None:
                sizes = [g.data_rows for g in prep.groups]
                line += (f", split by {prep.columns[ts.split]} into {len(prep.groups):,} {unit}"
                         + (f" ({min(sizes):,} to {max(sizes):,} rows each)" if sizes else ""))
            cols = ", ".join(f"{formulas.col_letter(i)} {c.name}" + (f" (formula ={_shape(c.formula)})" if c.formula
                                                                         else "") for i, c in enumerate(ts.cols))
            line += f". Columns: {cols}."
            if prep.funcs:
                what = ", ".join(f"{fn} of {prep.columns[k]}" for k, fn in prep.funcs.items())
                line += (f" Subtotals by {prep.columns[ts.subtotal]} and a total row" if ts.subtotal is not None
                         else " A total row") + (" on each part" if len(prep.groups) > 1 else "") + f" ({what})."
            if ts.rules and spec.fmt != "csv":
                line += f" Highlighted cells: {prep.highlighted:,}."
            if prep.long_cells and spec.fmt == "xlsx":
                line += (f" {prep.long_cells:,} cells are longer than a cell holds ({EXCEL_CELL:,} characters) and "
                         "end with a mark saying they were cut; a CSV holds them whole.")
            if prep.broken_cells:
                n = prep.broken_cells
                line += (f" {n:,} cell{'s' if n != 1 else ''} held half of a broken character (from a damaged "
                         f"source), which no file can hold; it was left out of {'them' if n != 1 else 'it'}.")
            lines.append(line + "".join(" " + n for n in prep.notes))
        elif b.kind == "chart" and spec.fmt != "csv":
            ch = b.chart
            n = len(ch.labels) if ch.type != "scatter" else sum(len(s.values) for s in ch.series)
            line = (f"Chart '{ch.title}' ({ch.type}{', stacked' if ch.stacked else ''}, {n:,} "
                    f"{'points' if ch.type == 'scatter' else 'x values'}, {len(ch.series)} series"
                    + (", its data in a table under it" if ch.data_table or spec.fmt == "xlsx" else "") + ").")
            lines.append(line + "".join(" " + n for n in ch.notes))
    texts = sum(1 for b in built.values() if b.kind == "text")
    if spec.fmt == "csv":
        left = sum(1 for b in built.values() if b.kind != "table")
        if left:
            lines.append(f"A CSV holds tables only: {left} text or chart part{'s were' if left != 1 else ' was'} "
                         "left out.")
    elif texts:
        lines.append(f"Your words: {texts} part{'s' if texts != 1 else ''}"
                     + (f", on the {OVERVIEW} sheet." if spec.fmt == "xlsx" and spec.sheets is None else "."))
    rows = sum(b.prep.kept for b in built.values() if b.kind == "table")
    if spec.fmt in ("pdf", "docx") and rows > LONG_DOCUMENT:
        lines.append(f"It is a long document ({rows:,} table rows); an Excel or CSV file is easier to sort, filter and "
                     "search.")
    if spec.fmt == "pdf":
        lost = _unshown(built)
        if any(lost.values()):
            where = [f"{n:,} {one if n == 1 else many}" for (one, many), n in lost.items() if n]
            lines.append("The PDF's built-in font cannot draw some characters (Greek, Cyrillic, CJK, Indic scripts, "
                         "emoji…): they show as '?' in " + ", ".join(where) + ". The Excel, Word and CSV files keep "
                         "every character; offer one of them.")
    tables = [b for b in built.values() if b.kind == "table"]
    if tables:
        lines.append(("Every row the filters kept" if any(b.prep.spec.filters for b in tables) else "Every row")
                     + " is in the file (counted after writing).")
    out = " ".join(lines)
    return out if len(out) <= MAX_SUMMARY else out[:MAX_SUMMARY - 10].rsplit(" ", 1)[0] + " …"
