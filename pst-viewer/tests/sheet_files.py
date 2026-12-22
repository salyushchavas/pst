"""Made-up spreadsheet files in the formats sheets.py reads besides .xlsx, written byte by byte from the published
formats so the tests need no office program: .xls (a compound file [MS-CFB] holding a BIFF8 Workbook stream
[MS-XLS]), .xlsb (a zip of BIFF12 record streams [MS-XLSB]) and .ods / .fods (OpenDocument). Each writer knows
only what the tests need.

Cells, in every writer: str -> text, int/float -> number, date -> a date-formatted number (a date cell in
OpenDocument), datetime -> the same with a time, bool -> boolean, None -> no cell. Row lists may hold None for a
row that is not there (a gap in the row numbers)."""
from __future__ import annotations

import struct
import zipfile
from datetime import date, datetime
from io import BytesIO
from xml.sax.saxutils import escape, quoteattr

# ----------------------------------------------------------------------------------------------- serial numbers


def serial(d: date, date1904: bool = False) -> float:
    """Excel's day number for d (1900 system: day 1 is 1900-01-01 counting the 29 February that never was)."""
    base = date(1904, 1, 1) if date1904 else date(1899, 12, 30)
    day = d.date() if isinstance(d, datetime) else d
    n = float((day - base).days)
    if isinstance(d, datetime):
        n += (d.hour * 3600 + d.minute * 60 + d.second) / 86400
    return n


# ----------------------------------------------------------------------------------------------- compound file

_FREE, _END, _FATSECT, _NOSTREAM = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def ole(streams: dict[str, bytes]) -> bytes:
    """A version 3 compound file (512-byte sectors) with these streams in its root storage. Each stream is padded
    to at least 4096 bytes so none goes to the mini stream (nothing here writes one)."""
    sec = 512
    datas = []
    for name, data in streams.items():
        size = max(4096, -(-len(data) // sec) * sec)
        datas.append((name, data + b"\0" * (size - len(data))))
    dir_secs = -(-(1 + len(datas)) * 128 // sec)
    data_secs = sum(len(d) // sec for _, d in datas)
    n_fat = 1
    while 128 * n_fat < n_fat + data_secs + dir_secs:
        n_fat += 1
    assert n_fat <= 109
    fat = [_FATSECT] * n_fat
    starts = []
    pos = n_fat
    for _, d in datas:
        k = len(d) // sec
        starts.append(pos)
        fat += [pos + i + 1 for i in range(k - 1)] + [_END]
        pos += k
    dir_start = pos
    fat += [dir_start + i + 1 for i in range(dir_secs - 1)] + [_END]
    fat += [_FREE] * (128 * n_fat - len(fat))

    def entry(name: str, kind: int, child: int, right: int, start: int, size: int) -> bytes:
        raw = name.encode("utf-16-le") + b"\0\0"
        return (raw.ljust(64, b"\0") + struct.pack("<HBB", len(raw), kind, 1)
                + struct.pack("<III", _NOSTREAM, right, child) + b"\0" * 16 + b"\0" * 4 + b"\0" * 16
                + struct.pack("<IQ", start, size))

    entries = [entry("Root Entry", 5, 1 if datas else _NOSTREAM, _NOSTREAM, _END, 0)]
    for i, ((name, d), start) in enumerate(zip(datas, starts), 1):
        entries.append(entry(name, 2, _NOSTREAM, i + 1 if i < len(datas) else _NOSTREAM, start, len(d)))
    unused = b"\0" * 68 + struct.pack("<III", _NOSTREAM, _NOSTREAM, _NOSTREAM) + b"\0" * 48
    directory = b"".join(entries) + unused * (dir_secs * 4 - len(entries))
    header = (OLE_MAGIC + b"\0" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6
              + struct.pack("<IIIIIIIII", 0, n_fat, dir_start, 0, 4096, _END, 0, _END, 0)
              + struct.pack("<109I", *(list(range(n_fat)) + [_FREE] * (109 - n_fat))))
    assert len(header) == 512
    return header + struct.pack(f"<{len(fat)}I", *fat) + b"".join(d for _, d in datas) + directory


# ----------------------------------------------------------------------------------------------- .xls (BIFF8)

def _rec(op: int, data: bytes = b"") -> bytes:
    return struct.pack("<HH", op, len(data)) + data


def _bof(kind: int) -> bytes:
    return _rec(0x0809, struct.pack("<HHHHII", 0x0600, kind, 0x0DBB, 0x07CC, 0, 0x06))


def _xl_str(s: str, lenlen: int = 2) -> bytes:
    """An uncompressed (UTF-16) XLUnicodeString; lenlen 1 for a sheet name."""
    return struct.pack("<B" if lenlen == 1 else "<H", len(s)) + b"\x01" + s.encode("utf-16-le")


def _xf(fmt: int) -> bytes:
    return _rec(0x00E0, struct.pack("<HHHBBBBIiH", 0, fmt, 0, 0x20, 0, 0, 0, 0, 0, 0))


XF_GENERAL, XF_DATE, XF_DATETIME, XF_CUSTOM_DATE = 0, 1, 2, 3


def make_xls(tabs: list[dict], *, date1904: bool = False, encrypted: bool = False, stream: str = "Workbook") -> bytes:
    """An Excel 97-2003 workbook. Each tab: {"name", "rows": [[cell...] | None], "state": None|"hidden"}. Extra
    cells: {"label": text} (an inline string cell), {"error": code} (#DIV/0! is 7), {"custom": date} (a date with
    the file's own format "dd/mm/yyyy"). `encrypted` adds a FILEPASS record, as a password-protected file has."""
    strings: dict[str, int] = {}

    def cell(r: int, c: int, v) -> bytes:
        if v is None:
            return b""
        if isinstance(v, bool):
            return _rec(0x0205, struct.pack("<HHHBB", r, c, XF_GENERAL, int(v), 0))
        if isinstance(v, datetime):
            return _rec(0x0203, struct.pack("<HHHd", r, c, XF_DATETIME, serial(v, date1904)))
        if isinstance(v, date):
            return _rec(0x0203, struct.pack("<HHHd", r, c, XF_DATE, serial(v, date1904)))
        if isinstance(v, int) and -(1 << 29) <= v < (1 << 29):
            return _rec(0x027E, struct.pack("<HHHI", r, c, XF_GENERAL, ((v << 2) | 2) & 0xFFFFFFFF))
        if isinstance(v, (int, float)):
            return _rec(0x0203, struct.pack("<HHHd", r, c, XF_GENERAL, float(v)))
        if isinstance(v, dict) and "label" in v:
            return _rec(0x0204, struct.pack("<HHH", r, c, XF_GENERAL) + _xl_str(v["label"]))
        if isinstance(v, dict) and "error" in v:
            return _rec(0x0205, struct.pack("<HHHBB", r, c, XF_GENERAL, v["error"], 1))
        if isinstance(v, dict) and "custom" in v:
            return _rec(0x0203, struct.pack("<HHHd", r, c, XF_CUSTOM_DATE, serial(v["custom"], date1904)))
        k = strings.setdefault(v, len(strings))
        return _rec(0x00FD, struct.pack("<HHHI", r, c, XF_GENERAL, k))

    sheet_streams = []
    for tab in tabs:
        body = b"".join(cell(r, c, v) for r, row in enumerate(tab["rows"]) if row is not None
                        for c, v in enumerate(row))
        n_rows = len(tab["rows"])
        n_cols = max([len(r) for r in tab["rows"] if r] + [1])
        sheet_streams.append(_bof(0x0010) + _rec(0x0200, struct.pack("<IIHHH", 0, n_rows, 0, n_cols, 0)) + body
                             + _rec(0x000A))

    def globals_part(offsets: list[int]) -> bytes:
        out = _bof(0x0005)
        if encrypted:
            out += _rec(0x002F, struct.pack("<H", 1) + b"\0" * 52)
        out += _rec(0x0042, struct.pack("<H", 1200)) + _rec(0x0022, struct.pack("<H", int(date1904)))
        out += _rec(0x041E, struct.pack("<H", 164) + _xl_str("dd/mm/yyyy"))
        out += _xf(0) + _xf(14) + _xf(22) + _xf(164)
        for tab, off in zip(tabs, offsets):
            vis = {"hidden": 1, "veryHidden": 2}.get(tab.get("state") or "", 0)
            out += _rec(0x0085, struct.pack("<IBB", off, vis, 0) + _xl_str(tab["name"], lenlen=1))
        sst = b"".join(_xl_str(s) for s in strings)
        out += _rec(0x00FC, struct.pack("<II", len(strings), len(strings)) + sst)
        return out + _rec(0x000A)

    size = len(globals_part([0] * len(tabs)))
    offsets, pos = [], size
    for s in sheet_streams:
        offsets.append(pos)
        pos += len(s)
    data = globals_part(offsets) + b"".join(sheet_streams)
    return ole({stream: data})


# ----------------------------------------------------------------------------------------------- .xlsb (BIFF12)

def _brt(rid: int, data: bytes = b"") -> bytes:
    """One record: its type as two bytes when above 0x7F (written as readers number it: low byte first, its high
    bit set), then its size in 7-bit groups."""
    head = bytes([rid]) if rid < 0x80 else bytes([rid & 0xFF, rid >> 8])
    n, size = len(data), b""
    while True:
        b = n & 0x7F
        n >>= 7
        size += bytes([b | (0x80 if n else 0)])
        if not n:
            break
    return head + size + data


def _wide(s: str | None) -> bytes:
    if s is None:
        return struct.pack("<I", 0xFFFFFFFF)
    raw = s.encode("utf-16-le")
    return struct.pack("<I", len(raw) // 2) + raw


def _rk(v: int) -> int:
    return ((v << 2) | 2) & 0xFFFFFFFF


def make_xlsb(tabs: list[dict], *, date1904: bool = False) -> bytes:
    """An Excel binary workbook. Tabs as for make_xls; extra cells {"inline": text} (a string kept in the cell, not
    the shared table), {"error": 7}, {"custom": date} (style with the custom format "dd/mm/yyyy"), {"rk100": 1234}
    (12.34 written as an RK number divided by 100), {"formula": number} (a formula's cached number)."""
    strings: dict[str, int] = {}

    def cell(c: int, v) -> bytes:
        def head(style: int) -> bytes:
            return struct.pack("<II", c, style)
        if v is None:
            return b""
        if isinstance(v, bool):
            return _brt(0x04, head(0) + bytes([int(v)]))
        if isinstance(v, datetime):
            return _brt(0x05, head(2) + struct.pack("<d", serial(v, date1904)))
        if isinstance(v, date):
            return _brt(0x05, head(1) + struct.pack("<d", serial(v, date1904)))
        if isinstance(v, int) and -(1 << 29) <= v < (1 << 29):
            return _brt(0x02, head(0) + struct.pack("<I", _rk(v)))
        if isinstance(v, (int, float)):
            return _brt(0x05, head(0) + struct.pack("<d", float(v)))
        if isinstance(v, dict) and ("inline" in v or "label" in v):
            return _brt(0x06, head(0) + _wide(v.get("inline", v.get("label"))))
        if isinstance(v, dict) and "error" in v:
            return _brt(0x03, head(0) + bytes([v["error"]]))
        if isinstance(v, dict) and "custom" in v:
            return _brt(0x05, head(3) + struct.pack("<d", serial(v["custom"], date1904)))
        if isinstance(v, dict) and "rk100" in v:
            return _brt(0x02, head(0) + struct.pack("<I", _rk(v["rk100"]) | 1))
        if isinstance(v, dict) and "formula" in v:
            return _brt(0x09, head(0) + struct.pack("<d", float(v["formula"])) + b"\0\0" + struct.pack("<I", 0))
        k = strings.setdefault(v, len(strings))
        return _brt(0x07, head(0) + struct.pack("<I", k))

    parts: dict[str, bytes] = {}
    for i, tab in enumerate(tabs, 1):
        body = b""
        for r, row in enumerate(tab["rows"]):
            if row is None:
                continue
            body += _brt(0x00, struct.pack("<IIH", r, 0, 300) + b"\0" * 6)
            body += b"".join(cell(c, v) for c, v in enumerate(row))
        width = max([len(r) for r in tab["rows"] if r] + [1])
        dim = _brt(0x0194, struct.pack("<IIII", 0, max(len(tab["rows"]) - 1, 0), 0, width - 1))
        parts[f"xl/worksheets/sheet{i}.bin"] = _brt(0x0181) + dim + _brt(0x0191) + body + _brt(0x0192) + _brt(0x0182)
    book = _brt(0x0183) + _brt(0x0199, struct.pack("<II", int(date1904), 0) + _wide(None)) + _brt(0x018F)
    for i, tab in enumerate(tabs, 1):
        state = {"hidden": 1, "veryHidden": 2}.get(tab.get("state") or "", 0)
        book += _brt(0x019C, struct.pack("<II", state, i) + _wide(f"rId{i}") + _wide(tab["name"]))
    book += _brt(0x0190) + _brt(0x0184)
    parts["xl/workbook.bin"] = book
    sst = _brt(0x019F, struct.pack("<II", len(strings), len(strings)))
    sst += b"".join(_brt(0x13, b"\0" + _wide(s)) for s in strings) + _brt(0x01A0)
    parts["xl/sharedStrings.bin"] = sst
    xf = [struct.pack("<HHHHHBBHH", 0xFFFF, fmt, 0, 0, 0, 0, 0, 0, 0) for fmt in (0, 14, 22, 164)]
    style_xf = struct.pack("<HHHHHBBHH", 0xFFFF, 14, 0, 0, 0, 0, 0, 0, 0)     # a cell style's: not a cell's
    parts["xl/styles.bin"] = (_brt(0x0296) + _brt(0x04E7, struct.pack("<I", 1))
                              + _brt(0x2C, struct.pack("<H", 164) + _wide("dd/mm/yyyy")) + _brt(0x04E8)
                              + _brt(0x04F2, struct.pack("<I", 1)) + _brt(0x2F, style_xf) + _brt(0x04F3)
                              + _brt(0x04E9, struct.pack("<I", len(xf))) + b"".join(_brt(0x2F, x) for x in xf)
                              + _brt(0x04EA) + _brt(0x0297))
    rels = "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                   f'relationships/worksheet" Target="worksheets/sheet{i}.bin"/>' for i in range(1, len(tabs) + 1))
    parts["xl/_rels/workbook.bin.rels"] = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://'
                                           f'schemas.openxmlformats.org/package/2006/relationships">{rels}'
                                           '</Relationships>').encode()
    parts["[Content_Types].xml"] = (b'<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/'
                                    b'2006/content-types"/>')
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)
    return buf.getvalue()


# ----------------------------------------------------------------------------------------------- OpenDocument

_ODS_NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
           'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
           'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
           'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
           'xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2" office:version="1.2"')


def ods_cell(v, repeat: int = 1) -> str:
    """One <table:table-cell>. Extra cells: {"xml": raw inner XML}, {"time": (h, m)}, {"pct": 0.25},
    {"formula": "of:=SUM([.B2:.B3])", "value": 5}, {"note": text, "text": text} (a cell with a comment)."""
    rep = f' table:number-columns-repeated="{repeat}"' if repeat > 1 else ""
    if v is None:
        return f"<table:table-cell{rep}/>"
    if isinstance(v, bool):
        return (f'<table:table-cell{rep} office:value-type="boolean" office:boolean-value="{str(v).lower()}">'
                f"<text:p>{str(v).upper()}</text:p></table:table-cell>")
    if isinstance(v, datetime):
        iso = v.strftime("%Y-%m-%dT%H:%M:%S")
        return (f'<table:table-cell{rep} office:value-type="date" office:date-value="{iso}">'
                f"<text:p>{v:%d/%m/%Y %H:%M}</text:p></table:table-cell>")
    if isinstance(v, date):
        return (f'<table:table-cell{rep} office:value-type="date" office:date-value="{v.isoformat()}">'
                f"<text:p>{v:%d/%m/%Y}</text:p></table:table-cell>")
    if isinstance(v, (int, float)):
        return (f'<table:table-cell{rep} office:value-type="float" office:value="{v}">'
                f"<text:p>{v:,}</text:p></table:table-cell>")
    if isinstance(v, dict):
        if "xml" in v:
            return f"<table:table-cell{rep}>{v['xml']}</table:table-cell>"
        if "time" in v:
            h, m = v["time"]
            return (f'<table:table-cell{rep} office:value-type="time" office:time-value="PT{h:02d}H{m:02d}M00S">'
                    f"<text:p>{h:02d}:{m:02d}</text:p></table:table-cell>")
        if "pct" in v:
            return (f'<table:table-cell{rep} office:value-type="percentage" office:value="{v["pct"]}">'
                    f"<text:p>{v['pct'] * 100:g}%</text:p></table:table-cell>")
        if "formula" in v:
            return (f'<table:table-cell{rep} table:formula={quoteattr(v["formula"])} office:value-type="float" '
                    f'office:value="{v["value"]}"><text:p>{v["value"]}</text:p></table:table-cell>')
        if "note" in v:
            return (f'<table:table-cell{rep} office:value-type="string"><office:annotation><text:p>'
                    f'{escape(v["note"])}</text:p></office:annotation><text:p>{escape(v["text"])}</text:p>'
                    "</table:table-cell>")
    return (f'<table:table-cell{rep} office:value-type="string"><text:p>{escape(str(v))}</text:p>'
            "</table:table-cell>")


def ods_row(cells: list, repeat: int = 1) -> str:
    rep = f' table:number-rows-repeated="{repeat}"' if repeat > 1 else ""
    return f"<table:table-row{rep}>{''.join(ods_cell(v) for v in cells)}</table:table-row>"


def ods_content(tabs: list[dict]) -> str:
    """content.xml. Each tab: {"name", "rows": [[cell...] | None] or "xml": raw rows, "state": None|"hidden"}. A
    None row is an empty row."""
    body = []
    for tab in tabs:
        style = ' table:style-name="hide"' if tab.get("state") == "hidden" else ' table:style-name="show"'
        rows = tab.get("xml")
        if rows is None:
            rows = "".join(ods_row(r) if r is not None else "<table:table-row><table:table-cell/></table:table-row>"
                           for r in tab["rows"])
        body.append(f'<table:table table:name={quoteattr(tab["name"])}{style}>'
                    f'<table:table-column table:number-columns-repeated="1024"/>{rows}</table:table>')
    return (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {_ODS_NS}><office:automatic-styles>'
            '<style:style style:name="show" style:family="table"><style:table-properties table:display="true"/>'
            '</style:style><style:style style:name="hide" style:family="table"><style:table-properties '
            'table:display="false"/></style:style></office:automatic-styles><office:body><office:spreadsheet>'
            + "".join(body) + "</office:spreadsheet></office:body></office:document-content>")


def make_ods(tabs: list[dict], *, encrypted: bool = False) -> bytes:
    """An .ods zip. `encrypted`: the manifest says content.xml is encrypted (as a password-protected file's does)."""
    enc = ('<manifest:encryption-data manifest:checksum-type="SHA1/1K" manifest:checksum="x"/>' if encrypted else "")
    manifest = ('<?xml version="1.0" encoding="UTF-8"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:'
                'opendocument:xmlns:manifest:1.0"><manifest:file-entry manifest:full-path="/" manifest:media-type='
                '"application/vnd.oasis.opendocument.spreadsheet"/><manifest:file-entry manifest:full-path='
                f'"content.xml" manifest:media-type="text/xml">{enc}</manifest:file-entry></manifest:manifest>')
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.spreadsheet")
        z.writestr("META-INF/manifest.xml", manifest, zipfile.ZIP_DEFLATED)
        z.writestr("content.xml", ods_content(tabs), zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def make_fods(tabs: list[dict]) -> bytes:
    """A flat OpenDocument spreadsheet: the document as one XML file."""
    xml = ods_content(tabs).replace("office:document-content", "office:document")
    return xml.replace(f"<office:document {_ODS_NS}>",
                       f'<office:document {_ODS_NS} office:mimetype="application/vnd.oasis.opendocument.'
                       'spreadsheet">', 1).encode()
