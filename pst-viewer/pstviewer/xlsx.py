"""A small Excel (.xlsx) writer: typed cells, a bold header row that stays in view, filters and column widths.

Text is always written as an inline string and never as a formula, so nothing from a mailbox can run in Excel.
Numbers, dates and true/false values are written as such, so columns sort and filter properly. An empty value
(None) writes no cell at all.
"""

from __future__ import annotations

import math
import re
import zipfile
from datetime import date, datetime
from io import BytesIO
from xml.sax.saxutils import escape

MAX_CELL_UNITS = 32_767                  # Excel's limit, in UTF-16 code units
CUT_SUFFIX = "…(cut)"
MAX_DATA_ROWS = 1_048_575                # rows below the header (Excel has 1,048,576 rows)
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_SURROGATES = re.compile(r"[\ud800-\udfff]")
_BAD_SHEET = re.compile(r"[\[\]:*?/\\]")
_EPOCH = date(1899, 12, 30)              # Excel's day 0 (1900 date system, with its leap-year quirk built in)

# Style ids (cellXfs order in _STYLES)
_S_PLAIN, _S_BOLD, _S_WRAP, _S_DATE, _S_DATETIME, _S_BOLD_WRAP = 0, 1, 2, 3, 4, 5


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
    base = _BAD_SHEET.sub(" ", _SURROGATES.sub("", name or "")).strip().strip("'")[:31] or "Sheet"
    if base.casefold() == "history":
        base = "History_"                # Excel reserves "History"
    out, i = base, 2
    while out.casefold() in used:
        suffix = f" ({i})"
        out = base[:31 - len(suffix)] + suffix
        i += 1
    used.add(out.casefold())
    return out


def _serial(value: date) -> float:
    if isinstance(value, datetime):
        delta = value.replace(tzinfo=None) - datetime(1899, 12, 30)
        return delta.days + delta.seconds / 86400
    return float((value - _EPOCH).days)


def _cell(ref: str, value, *, bold: bool, width: int) -> tuple[str, str]:
    """(cell XML, text used for the automatic width). None never reaches here."""
    if isinstance(value, bool):
        style = f' s="{_S_BOLD}"' if bold else ""
        return f'<c r="{ref}" t="b"{style}><v>{1 if value else 0}</v></c>', "FALSE"
    if isinstance(value, (int, float)) and math.isfinite(value):
        style = f' s="{_S_BOLD}"' if bold else ""
        text = repr(value) if isinstance(value, float) else str(value)
        return f'<c r="{ref}"{style}><v>{text}</v></c>', text
    if isinstance(value, datetime):
        return f'<c r="{ref}" s="{_S_DATETIME}"><v>{_serial(value)!r}</v></c>', "2000-01-01 00:00"
    if isinstance(value, date):
        return f'<c r="{ref}" s="{_S_DATE}"><v>{int(_serial(value))}</v></c>', "2000-01-01"
    text = _clean(str(value))
    wrap = "\n" in text or len(text) > max(width, 1)
    style = _S_BOLD_WRAP if bold and wrap else _S_BOLD if bold else _S_WRAP if wrap else _S_PLAIN
    s = f' s="{style}"' if style else ""
    return f'<c r="{ref}" t="inlineStr"{s}><is><t xml:space="preserve">{escape(text)}</t></is></c>', text


def _sheet(rows: list[list], *, widths: list[int] | None, freeze: bool, bold: set[int],
           no_wrap: set[int] = frozenset()) -> str:
    auto: dict[int, int] = {}
    body = []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, value in enumerate(row):
            if value is None:
                continue
            fixed = widths[c] if widths and c < len(widths) and widths[c] else 60
            xml, text = _cell(f"{_col(c)}{r}", value, bold=(r == 1 or (r - 1) in bold),
                              width=10**9 if c in no_wrap and r > 1 else fixed)
            cells.append(xml)
            if not widths:
                auto[c] = max(auto.get(c, 0), min(60, max((len(x) for x in text.split("\n")), default=0)))
        body.append(f'<row r="{r}">{"".join(cells)}</row>')
    ncols = max((len(r) for r in rows), default=1) or 1
    if widths:
        col_widths = [widths[c] if c < len(widths) and widths[c] else 12 for c in range(ncols)]
    else:
        col_widths = [max(8, auto.get(c, 8) + 2) for c in range(ncols)]
    cols = "".join(f'<col min="{c + 1}" max="{c + 1}" width="{w}" customWidth="1"/>' for c, w in enumerate(col_widths))
    view = ('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" '
            'state="frozen"/></sheetView></sheetViews>') if freeze and len(rows) > 1 else ""
    filt = f'<autoFilter ref="A1:{_col(ncols - 1)}{len(rows)}"/>' if len(rows) > 1 else ""
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'{view}<cols>{cols}</cols><sheetData>{"".join(body)}</sheetData>{filt}</worksheet>')


_STYLES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           # dates as "Jun 17, 2024": the same in every country, never "6/17/24" read as 17 June elsewhere
           '<numFmts count="2"><numFmt numFmtId="164" formatCode="mmm d, yyyy"/>'
           '<numFmt numFmtId="165" formatCode="mmm d, yyyy h:mm"/></numFmts>'
           '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
           '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
           '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
           '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
           '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
           # every cell sits at the top left of its box, so a row with one long (wrapped) value still reads straight
           '<cellXfs count="6"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
           '<alignment horizontal="left" vertical="top"/></xf>'
           '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
           '<alignment horizontal="left" vertical="top"/></xf>'
           '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
           '<alignment horizontal="left" vertical="top" wrapText="1"/></xf>'
           '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1">'
           '<alignment horizontal="left" vertical="top"/></xf>'
           '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1">'
           '<alignment horizontal="left" vertical="top"/></xf>'
           '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
           '<alignment horizontal="left" vertical="top" wrapText="1"/></xf></cellXfs>'
           '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def _cap_rows(rows: list[list]) -> list[list]:
    if len(rows) - 1 <= MAX_DATA_ROWS:
        return rows
    kept = rows[:MAX_DATA_ROWS]          # the header plus MAX_DATA_ROWS - 1 data rows, then the note
    left = len(rows) - len(kept)
    return kept + [[f"… {left:,} more rows are not shown: Excel holds at most {MAX_DATA_ROWS + 1:,} rows."]]


def workbook(sheets: list[tuple[str, list[list]]], *, widths: dict[str, list[int]] | None = None,
             freeze_header: bool = True, bold_rows: dict[str, set[int]] | None = None,
             no_wrap: dict[str, set[int]] | None = None) -> bytes:
    """An .xlsx file with one sheet per (name, rows); the first row of each sheet is its bold header.

    widths: column widths per sheet name (in characters); otherwise they follow the content.
    bold_rows: extra bold rows per sheet name, as indexes into that sheet's rows (0 is the header).
    no_wrap: columns per sheet name whose long values stay on one line (the whole value shows in the cell's box
    when clicked), so they do not make every row tall."""
    used: set[str] = set()
    names = [_sheet_name(n, used) for n, _ in sheets]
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
                             for i in range(1, len(sheets) + 1))
                   + "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                   "</Relationships>")
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{escape(n, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>'
                             for i, n in enumerate(names, 1))
                   + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                             for i in range(1, len(sheets) + 1))
                   + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                   "</Relationships>")
        z.writestr("xl/styles.xml", _STYLES)
        for i, ((given, rows), name) in enumerate(zip(sheets, names, strict=True), 1):
            rows = _cap_rows(rows or [[""]])
            sheet_widths = (widths or {}).get(given) or (widths or {}).get(name)
            bold = (bold_rows or {}).get(given) or (bold_rows or {}).get(name) or set()
            flat = (no_wrap or {}).get(given) or (no_wrap or {}).get(name) or set()
            z.writestr(f"xl/worksheets/sheet{i}.xml",
                       _sheet(rows, widths=sheet_widths, freeze=freeze_header, bold=set(bold), no_wrap=set(flat)))
    return buf.getvalue()
