"""Plain text out of attachments (PDF, Word, Excel, PowerPoint, text, CSV, HTML, RTF), for "Ask".

Attachments were written by other people, so every reader here only reads: nothing is run, opened in another
program or written to disk, and each one stops at a size, page or character limit. Office files are read with
simple patterns rather than an XML parser, so nothing in a file can make the reader expand or fetch anything,
and every part of a zip is decompressed in small chunks against a fixed budget (a "zip bomb" stops early)."""

from __future__ import annotations

import codecs
import csv
import html
import io
import logging
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from .htmlsafe import html_to_text
from .textutil import clean_text

logging.getLogger("pypdf").setLevel(logging.ERROR)

MAX_FILE = 40 * 1024 * 1024       # larger attachments are not read
MAX_PART = 60 * 1024 * 1024       # decompressed bytes read from one .docx, .xlsx or .pptx, all parts together
MAX_ENTRIES = 2000                # a zip with more entries than this is not an ordinary Office file
MAX_PDF_PAGES = 60
MAX_SHEET_ROWS = 5000
MAX_COLUMNS = 256
SCANNED_PAGE_CHARS = 20
_CHUNK = 64 * 1024

READABLE = {
    "pdf": "PDF", "docx": "Word", "docm": "Word", "dotx": "Word", "xlsx": "Excel", "xlsm": "Excel",
    "pptx": "PowerPoint", "txt": "text", "csv": "CSV", "tsv": "text", "log": "text", "md": "text",
    "json": "text", "xml": "text", "vcf": "contact card", "ics": "calendar file", "htm": "web page",
    "html": "web page", "rtf": "Word (RTF)",
}

MESSAGES = {
    "empty": "This file has no text in it.",
    "scanned": "This file has no text in it (it may be a scanned picture).",
    "locked": "This file is protected with a password.",
    "aes_unreadable": "This file is encrypted in a way that cannot be read here.",
    "unsupported": "This kind of file cannot be read as text.",
    "too_large": "The attachment is too large to read here.",
    "failed": "This file could not be read (it may be damaged or protected).",
}
OK_STATUSES = ("ok", "truncated")


class Unreadable(Exception):
    """Why an attachment could not be turned into text. `code` is one of MESSAGES; str(e) is a plain sentence
    for the person asking."""

    def __init__(self, code: str, message: str = ""):
        self.code = code if code in MESSAGES else "failed"
        super().__init__(message or MESSAGES[self.code])


@dataclass(slots=True)
class DocResult:
    status: str             # ok|truncated|empty|scanned|locked|aes_unreadable|unsupported|too_large|failed
    text: str
    pages_read: int
    hidden_text: bool
    note: str = ""          # a short code, never document text
    pages_total: int = 0    # a PDF's number of pages (0: not a PDF, or not known)


class _Reading:
    """What a reader found besides the text."""
    __slots__ = ("pages_read", "hidden", "more", "note", "pages_total")

    def __init__(self) -> None:
        self.pages_read = 0
        self.pages_total = 0
        self.hidden = False
        self.more = False       # stopped early: pages, rows or characters remain unread
        self.note = ""


def extract(path: Path, ext: str, *, limit: int, pdf_pages: int) -> DocResult:
    """The attachment's text, at most `limit` characters and at most `pdf_pages` PDF pages. Never raises:
    a file that cannot be read comes back with its status."""
    ext = (ext or "").lower().lstrip(".")
    if ext not in READABLE:
        return DocResult("unsupported", "", 0, False, "type")
    try:
        size = Path(path).stat().st_size
    except OSError:
        return DocResult("failed", "", 0, False, "missing")
    if size > MAX_FILE:
        return DocResult("too_large", "", 0, False, "file_size")
    info = _Reading()
    try:
        text = _read(Path(path), ext, max(1, limit), max(1, pdf_pages), info)
    except Unreadable as exc:
        return DocResult(exc.code, "", info.pages_read, info.hidden, info.note)
    except MemoryError:
        return DocResult("too_large", "", info.pages_read, info.hidden, "memory")
    except Exception:
        return DocResult("failed", "", info.pages_read, info.hidden, info.note or "damaged")
    text = clean_text(_tidy(text))
    if len(text) > limit:
        text = text[:limit]
        info.more = True
    if not text:
        if ext == "pdf" and info.pages_read:
            return DocResult("scanned", "", info.pages_read, info.hidden, info.note)
        return DocResult("empty", "", info.pages_read, info.hidden, info.note)
    if ext == "pdf" and info.note == "scanned":
        return DocResult("scanned", text, info.pages_read, info.hidden, info.note)
    return DocResult("truncated" if info.more else "ok", text, info.pages_read, info.hidden, info.note,
                     info.pages_total)


def text_of(path: Path, ext: str, limit: int) -> str:
    """The attachment's text, at most `limit` characters. Raises Unreadable with the reason."""
    result = extract(path, ext, limit=limit, pdf_pages=MAX_PDF_PAGES)
    if result.status not in OK_STATUSES:
        raise Unreadable(result.status)
    return result.text


def _read(path: Path, ext: str, limit: int, pdf_pages: int, info: _Reading) -> str:
    if ext == "pdf":
        return _pdf(path, limit, pdf_pages, info)
    if ext in ("docx", "docm", "dotx", "xlsx", "xlsm", "pptx"):
        with open(path, "rb") as fh:
            if fh.read(8) == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
                # an Office file saved with a password is an OLE container, not a zip
                info.note = "password"
                raise Unreadable("locked")
        with _SafeZip(path) as z:
            if ext in ("docx", "docm", "dotx"):
                return _docx(z, limit, info)
            if ext in ("xlsx", "xlsm"):
                return _xlsx(z, limit, info)
            return _pptx(z, limit, info)
    data = path.read_bytes()
    if ext in ("htm", "html"):
        return html_to_text(_decode(data))
    if ext == "rtf":
        from striprtf.striprtf import rtf_to_text
        return rtf_to_text(_decode(data), errors="ignore")
    if ext in ("csv", "tsv"):
        return _csv(_decode(data), limit, info, "\t" if ext == "tsv" else None)
    return _decode(data)


def _decode(data: bytes) -> str:
    for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(bom):
            return data.decode(enc, "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


_SPACES = re.compile(r"[ \t\f\v ]+")
_BLANKS = re.compile(r"\n\s*\n\s*\n+")


_EMPTY_CELL = re.compile(r"\| (?=\|)")


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = (_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    # an empty table cell stays "A |  | C", so a row still splits into its columns at " | "
    text = "\n".join(_EMPTY_CELL.sub("|  ", line) if "| |" in line else line for line in lines)
    return _BLANKS.sub("\n\n", text).strip()


def _cell(value: str) -> str:
    """One table cell on one line, with no " | " inside it (that separates cells)."""
    return " ".join(value.split()).replace(" | ", " / ").replace("|", "/")


# ---------------------------------------------------------------------------------------------------------
# PDF

def _pdf(path: Path, limit: int, pdf_pages: int, info: _Reading) -> str:
    try:
        from pypdf import PdfReader
        from pypdf.errors import DependencyError, FileNotDecryptedError
    except ImportError:
        info.note = "no_reader"
        raise Unreadable("unsupported") from None
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    info.note = "password"
                    raise Unreadable("locked")
            except (DependencyError, NotImplementedError):
                info.note = "aes"
                raise Unreadable("aes_unreadable") from None
        total_pages = len(reader.pages)
        info.pages_total = total_pages
    except Unreadable:
        raise
    except (DependencyError, FileNotDecryptedError):
        info.note = "aes"
        raise Unreadable("aes_unreadable") from None
    parts: list[str] = []
    total = 0
    every_page_small = True
    for i in range(min(total_pages, pdf_pages)):
        try:
            t = reader.pages[i].extract_text() or ""
        except (DependencyError, FileNotDecryptedError):
            info.note = "aes"
            raise Unreadable("aes_unreadable") from None
        info.pages_read = i + 1
        if len(t.strip()) >= SCANNED_PAGE_CHARS:
            every_page_small = False
        parts.append(t)
        total += len(t)
        if total >= limit:
            break
    if info.pages_read < total_pages:
        info.more = True
    if info.pages_read and every_page_small:
        info.note = "scanned"
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------------------------------------
# Zip-based Office files

class _SafeZip:
    """A zip opened for reading parts in small chunks, with one decompressed-bytes budget for the whole file."""

    def __init__(self, path: Path):
        self.z = zipfile.ZipFile(path)
        if len(self.z.infolist()) > MAX_ENTRIES:
            self.z.close()
            raise Unreadable("too_large", "This file has too many parts to read here.")
        self.names = set(self.z.namelist())
        self.budget = MAX_PART

    def __enter__(self) -> "_SafeZip":
        return self

    def __exit__(self, *exc) -> None:
        self.z.close()

    def part(self, name: str) -> str | None:
        """The decoded text of one part, or None when the part is missing."""
        if name not in self.names:
            return None
        info = self.z.getinfo(name)
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Unreadable("unsupported", "This file uses a kind of compression that cannot be read here.")
        if info.flag_bits & 0x1:
            raise Unreadable("locked")
        chunks: list[bytes] = []
        # the size in the zip header is not trusted: actual decompressed bytes are counted
        with self.z.open(info) as fh:
            while True:
                chunk = fh.read(_CHUNK)
                if not chunk:
                    break
                self.budget -= len(chunk)
                if self.budget < 0:
                    raise Unreadable("too_large", "Part of this file is too large to read here.")
                chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", "replace")


def _unescape(s: str) -> str:
    return html.unescape(s)


# Word

_FALLBACK = re.compile(r"<mc:Fallback\b.*?</mc:Fallback>", re.S)
_RUN = re.compile(r"<w:r(?:\s[^>]*)?>.*?</w:r>", re.S)
_RPR = re.compile(r"<w:rPr\b.*?</w:rPr>", re.S)
_VANISH = re.compile(r'<w:vanish(?:\s+w:val="(?!false|0)[^"]*")?\s*/>')
_WHITE = re.compile(r'<w:color\s+[^>]*w:val="(?:FFFFFF|ffffff)"')
_DOCX_TOKENS = re.compile(
    r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>"
    r"|<(/?)w:(tc|tr|p)(?=[\s>/])[^>]*?(/?)>"
    r"|<w:(tab|br|cr)(?:\s[^>]*)?/>")


def _drop_hidden_runs(xml: str, info: _Reading) -> str:
    def repl(m: re.Match) -> str:
        rpr = _RPR.search(m.group(0))
        if rpr and (_VANISH.search(rpr.group(0)) or _WHITE.search(rpr.group(0))):
            info.hidden = True
            return ""
        return m.group(0)
    return _RUN.sub(repl, xml)


def _docx_text(xml: str, info: _Reading) -> str:
    """Paragraphs on their own lines; each table row on one line with its cells joined by " | "."""
    xml = _drop_hidden_runs(_FALLBACK.sub("", xml), info)
    out: list[str] = []
    rows: list[list[str]] = []      # open table rows (nested tables stack up), each a list of cell texts
    in_cell: list[bool] = []        # per open row: is one of its cells open

    def emit(s: str) -> None:
        if rows and in_cell[-1]:
            rows[-1][-1] += s
        else:
            out.append(s)

    for m in _DOCX_TOKENS.finditer(xml):
        text, closing, tag, selfclose, empty_tag = m.groups()
        inside = bool(rows and in_cell[-1])
        if text is not None:
            emit(_unescape(text))
        elif empty_tag:
            emit(" " if inside else ("\t" if empty_tag == "tab" else "\n"))
        elif tag == "p":
            if closing or selfclose:
                emit(" " if inside else "\n")
        elif tag == "tr":
            if not closing and not selfclose:
                rows.append([])
                in_cell.append(False)
            elif closing and rows:
                cells = [_cell(c) for c in rows.pop()]
                in_cell.pop()
                while cells and not cells[-1]:
                    cells.pop()
                line = " | ".join(cells)
                if rows and in_cell[-1]:
                    rows[-1][-1] += f" {line} "      # a table inside a table cell
                elif line:
                    out.append(line + "\n")
        elif tag == "tc" and rows:
            if not closing and not selfclose:
                rows[-1].append("")
                in_cell[-1] = True
            elif closing:
                in_cell[-1] = False
    return "".join(out)


def _docx(z: _SafeZip, limit: int, info: _Reading) -> str:
    names = ["word/document.xml"] + sorted(n for n in z.names if re.fullmatch(r"word/(header|footer)\d*\.xml", n))
    parts: list[str] = []
    total = 0
    for name in names:
        xml = z.part(name)
        if xml:
            t = _docx_text(xml, info)
            parts.append(t)
            total += len(t)
        if total >= limit:
            info.more = True
            break
    return "\n".join(parts)


# PowerPoint

_SLIDE_HIDDEN = re.compile(r'<p:sld\b[^>]*\bshow="(?:0|false)"')


def _pptx_text(xml: str) -> str:
    xml = _FALLBACK.sub("", xml)
    xml = re.sub(r"</a:p>", "\n", xml)
    xml = re.sub(r"<a:br\s*/>|<a:br\s[^>]*/>", "\n", xml)
    runs = re.findall(r"<a:t(?:\s[^>]*)?>([^<]*)</a:t>|(\n)", xml)
    return _unescape("".join(a or b for a, b in runs))


def _pptx(z: _SafeZip, limit: int, info: _Reading) -> str:
    slides = sorted((n for n in z.names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
    parts: list[str] = []
    total = 0
    for i, name in enumerate(slides, 1):
        xml = z.part(name)
        if not xml:
            continue
        if _SLIDE_HIDDEN.search(xml[:2000]):
            info.hidden = True
            continue
        t = f"[Slide {i}]\n" + _pptx_text(xml)
        parts.append(t)
        total += len(t)
        if total >= limit:
            info.more = i < len(slides)
            break
    return "\n\n".join(parts)


# Excel

_CELL = re.compile(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", re.S)
_ROW = re.compile(r"<row\b[^>]*?(?:/>|>(.*?)</row>)", re.S)
_ATTR = {k: re.compile(rf'\b{k}="([^"]*)"') for k in ("r", "t", "s")}
_REF = re.compile(r"^([A-Za-z]{1,3})(\d*)$")
_DATE_IDS = set(range(14, 23)) | {45, 46, 47}
_EPOCH_1900 = date(1899, 12, 30)
_EPOCH_1904 = date(1904, 1, 1)


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _is_date_code(code: str) -> bool:
    code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", code).lower()
    return bool(re.search(r"[ymd]", code))


def _date_styles(z: _SafeZip) -> tuple[list[bool], list[bool]]:
    """Per cellXfs index: (is a date format, also shows a time)."""
    styles = z.part("xl/styles.xml") or ""
    custom = {int(i): _unescape(code) for i, code in re.findall(r'<numFmt\b[^>]*?numFmtId="(\d+)"[^>]*?formatCode="([^"]*)"', styles)}
    custom.update({int(i): _unescape(code) for code, i in re.findall(r'<numFmt\b[^>]*?formatCode="([^"]*)"[^>]*?numFmtId="(\d+)"', styles)})
    xfs = re.search(r"<cellXfs\b[^>]*>(.*?)</cellXfs>", styles, re.S)
    is_date: list[bool] = []
    has_time: list[bool] = []
    for m in re.finditer(r"<xf\b([^>]*)", xfs.group(1) if xfs else ""):
        fid = re.search(r'numFmtId="(\d+)"', m.group(1))
        n = int(fid.group(1)) if fid else 0
        code = custom.get(n)
        dated = n in _DATE_IDS or (code is not None and _is_date_code(code))
        is_date.append(dated)
        timed = n in (18, 19, 20, 21, 22, 45, 46, 47) or bool(code and re.search(r"h|s", re.sub(r'"[^"]*"', "", code.lower())))
        has_time.append(dated and timed)
    return is_date, has_time


def _serial_to_iso(value: str, epoch: date, with_time: bool) -> str:
    try:
        serial = float(value)
    except ValueError:
        return value
    if serial < 0 or serial > 2958465:
        return value
    days = int(serial)
    frac = serial - days
    if epoch == _EPOCH_1900 and days < 60:
        days += 1   # Excel counts 29 February 1900, which never existed
    if days == 0 and frac:
        secs = round(frac * 86400)
        return f"{secs // 3600:02d}:{secs % 3600 // 60:02d}"
    d = epoch + timedelta(days=days)
    if with_time and frac:
        t = datetime(d.year, d.month, d.day) + timedelta(seconds=round(frac * 86400))
        return t.strftime("%Y-%m-%d %H:%M")
    return d.isoformat()


def _xlsx(z: _SafeZip, limit: int, info: _Reading) -> str:
    shared: list[str] = []
    sst = z.part("xl/sharedStrings.xml")
    if sst:
        sst = re.sub(r"<rPh\b.*?</rPh>", "", sst, flags=re.S)
        for si in re.findall(r"<si>(.*?)</si>", sst, re.S):
            shared.append(_unescape("".join(re.findall(r"<t(?:\s[^>]*)?>([^<]*)</t>", si))))
    wb = z.part("xl/workbook.xml") or ""
    epoch = _EPOCH_1904 if re.search(r'date1904="(?:1|true)"', wb) else _EPOCH_1900
    is_date, has_time = _date_styles(z)
    rels = z.part("xl/_rels/workbook.xml.rels") or ""
    targets = dict(re.findall(r'<Relationship\b[^>]*?Id="([^"]+)"[^>]*?Target="([^"]+)"', rels))
    targets.update({k: v for v, k in re.findall(r'<Relationship\b[^>]*?Target="([^"]+)"[^>]*?Id="([^"]+)"', rels)})
    sheets: list[tuple[str, str]] = []
    for m in re.finditer(r"<sheet\b([^>]*)/?>", wb):
        attrs = m.group(1)
        name = re.search(r'name="([^"]*)"', attrs)
        rid = re.search(r'r:id="([^"]*)"', attrs)
        if re.search(r'state="(?:hidden|veryHidden)"', attrs):
            info.hidden = True
            continue
        if name and rid and rid.group(1) in targets:
            target = targets[rid.group(1)].lstrip("/")
            sheets.append(("xl/" + target if not target.startswith("xl/") else target, _unescape(name.group(1))))
    if not sheets and not re.search(r"<sheet\b", wb):
        sheets = [(n, n.rsplit("/", 1)[-1]) for n in sorted(z.names) if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)]

    out: list[str] = []
    total = 0
    for sheet, sheet_name in sheets:
        if total >= limit:
            info.more = True
            break
        xml = z.part(sheet)
        if not xml:
            continue
        out.append(f"[Sheet: {_cell(sheet_name)}]")
        dim = re.search(r'<dimension\s+ref="([A-Za-z]+)\d*', xml)
        first_col = _col_index(dim.group(1)) if dim else 0
        rows_done = 0
        for row in _ROW.finditer(xml):
            if total >= limit or rows_done >= MAX_SHEET_ROWS:
                info.more = True
                break
            line = _xlsx_row(row.group(1) or "", shared, is_date, has_time, epoch, first_col)
            if line:
                out.append(line)
                total += len(line) + 1
                rows_done += 1
    return "\n".join(out)


def _xlsx_row(xml: str, shared: list[str], is_date: list[bool], has_time: list[bool], epoch: date,
              first_col: int) -> str:
    cells: dict[int, str] = {}
    next_col = first_col
    for attrs, inner in _CELL.findall(xml):
        ref = _ATTR["r"].search(attrs)
        col = next_col
        if ref:
            m = _REF.match(ref.group(1))
            if m:
                col = _col_index(m.group(1))
        next_col = col + 1
        if col < first_col or col - first_col >= MAX_COLUMNS:
            continue
        kind_m = _ATTR["t"].search(attrs)
        kind = kind_m.group(1) if kind_m else "n"
        inner = inner or ""
        if kind == "inlineStr":
            value = _unescape("".join(re.findall(r"<t(?:\s[^>]*)?>([^<]*)</t>", inner)))
        else:
            v = re.search(r"<v>([^<]*)</v>", inner)
            raw = v.group(1) if v else ""
            if kind == "s":
                value = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
            elif kind == "b":
                value = "TRUE" if raw == "1" else "FALSE" if raw == "0" else raw
            elif kind in ("str", "e"):
                value = _unescape(raw)
            else:
                value = raw
                style = _ATTR["s"].search(attrs)
                si = int(style.group(1)) if style and style.group(1).isdigit() else 0
                if raw and si < len(is_date) and is_date[si]:
                    value = _serial_to_iso(raw, epoch, has_time[si])
        value = _cell(value)
        if value:
            cells[col] = value
    if not cells:
        return ""
    last = max(cells)
    return " | ".join(cells.get(c, "") for c in range(first_col, last + 1))


# CSV

def _csv(text: str, limit: int, info: _Reading, delimiter: str | None) -> str:
    sample = text[:4096]
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    out: list[str] = []
    total = 0
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        for n, row in enumerate(reader):
            if total >= limit or n >= MAX_SHEET_ROWS * 4:
                info.more = True
                break
            cells = [_cell(c) for c in row[:MAX_COLUMNS]]
            while cells and not cells[-1]:
                cells.pop()
            if not cells:
                continue
            line = " | ".join(cells)
            out.append(line)
            total += len(line) + 1
    except csv.Error:
        return text
    return "\n".join(out)
