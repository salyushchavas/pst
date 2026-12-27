"""Plain text out of attachments (PDF, Word (docx and the older .doc), Excel (xlsx, xlsb, xls), OpenDocument
(text, sheets, presentations), PowerPoint, text, CSV, HTML, RTF, attached emails (.eml, .msg), zip archives and,
when a `tesseract` program is installed, pictures and scanned pages), for "Ask".

Attachments were written by other people, so every reader here only reads: nothing is run, opened in another
program (OCR excepted: tesseract reads the picture's bytes from a pipe) or fetched, and each one stops at a size,
page or character limit. Office files are read with simple patterns rather than an XML parser, so nothing in a file
can make the reader expand or fetch anything, and every part of a zip is decompressed in small chunks against a
fixed budget (a "zip bomb" stops early). Excel 97-2003 files (.xls) are read through xlrd (pure Python, it only
reads), Word 97-2003 files through worddoc.py and Outlook .msg files through mailfile.py, inside the same limits.

What a file is comes from its bytes as well as its name: a picture saved as .txt, a web page saved as .pdf or a
Word file saved as .doc are read as what they are (the note says "as_<kind>"). A file inside another (a zip's
members, an email's attachments) is read the same way, at most MAX_DEPTH files deep and MAX_MEMBERS files in all;
what cannot be read inside is named in the text and counted in the note ("parts_unread:N"). A file that cannot be
read at all comes back with a status saying why, never quietly."""

from __future__ import annotations

import codecs
import contextlib
import csv
import html
import io
import logging
import os
import re
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath

from . import pdfpage, pdfrows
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
MAX_DEPTH = 3                     # files inside files: a zip in an email in a zip, and no deeper
MAX_MEMBERS = 500                 # files read inside one attachment, at every depth together
OCR_IMAGE_SECONDS = 30.0          # one picture or one scanned page
OCR_MAX_PAGES = 60                # scanned PDF pages sent to OCR from one file
TIDY_FACTOR = 4                   # a reader's text past this many times the limit is cut before it is tidied
_CHUNK = 64 * 1024

IMAGE_EXTS = ("png", "jpg", "jpeg", "jpe", "jfif", "gif", "bmp", "tif", "tiff", "webp", "heic", "heif")
READABLE = {
    "pdf": "PDF", "docx": "Word", "docm": "Word", "dotx": "Word", "xlsx": "Excel", "xlsm": "Excel",
    "xltx": "Excel", "xltm": "Excel", "xls": "Excel", "xlt": "Excel", "xlsb": "Excel", "ods": "OpenDocument",
    "ots": "OpenDocument", "fods": "OpenDocument",
    "pptx": "PowerPoint", "txt": "text", "csv": "CSV", "tsv": "text", "log": "text", "md": "text",
    "json": "text", "xml": "text", "vcf": "contact card", "ics": "calendar file", "htm": "web page",
    "html": "web page", "mht": "web page", "mhtml": "web page", "rtf": "Word (RTF)",
    "doc": "Word 97-2003", "dot": "Word 97-2003", "odt": "OpenDocument", "ott": "OpenDocument",
    "odp": "OpenDocument", "eml": "email", "msg": "Outlook email", "zip": "zip archive",
    **{e: "picture" for e in IMAGE_EXTS},
}
# spreadsheets whose text is made from sheets.read_rows (one reader per format, shared with the index's rows)
_SHEET_TEXT = ("xls", "xlt", "xlsb", "ods", "ots", "fods")
_OOXML_SHEETS = ("xlsx", "xlsm", "xltx", "xltm")

MESSAGES = {
    "empty": "This file has no text in it.",
    "scanned": "This file has no text in it (it may be a scanned picture).",
    "image": "This file is a picture; no text could be read from it (no OCR is available here).",
    "locked": "This file is protected with a password.",
    "aes_unreadable": "This file is encrypted in a way that cannot be read here.",
    "unsupported": "This kind of file cannot be read as text.",
    "too_large": "The attachment is too large to read here.",
    "too_slow": "This file took too long to read.",
    "failed": "This file could not be read (it may be damaged or protected).",
}
OK_STATUSES = ("ok", "truncated")
# Short phrases for a file inside another that could not be read ("[File: x.png (not read: a picture, ...)]").
_PART_REASON = {
    "scanned": "a scanned picture, no text found", "image": "a picture, no text read from it",
    "locked": "protected with a password", "aes_unreadable": "encrypted", "too_slow": "took too long",
    "unsupported": "a kind of file that cannot be read here", "too_large": "too large", "failed": "damaged",
}


class Unreadable(Exception):
    """Why an attachment could not be turned into text. `code` is one of MESSAGES; str(e) is a plain sentence
    for the person asking."""

    def __init__(self, code: str, message: str = ""):
        self.code = code if code in MESSAGES else "failed"
        super().__init__(message or MESSAGES[self.code])


@dataclass(slots=True)
class DocResult:
    status: str             # ok|truncated|empty|scanned|image|locked|aes_unreadable|unsupported|too_large|failed
    text: str
    pages_read: int
    hidden_text: bool
    note: str = ""          # a short code, never document text
    pages_total: int = 0    # a PDF's number of pages (0: not a PDF, or not known)
    also: str = ""          # a spreadsheet: the hidden sheets and the rows that are not in its text, in words ("" when none are)

    def whole(self) -> str:
        """The text, and under it what the file holds besides it."""
        return f"{self.text}\n\n{self.also}".strip() if self.also else self.text


class _Reading:
    """What a reader found besides the text."""
    __slots__ = ("pages_read", "hidden", "more", "note", "pages_total", "parts_unread", "parts_read", "also")

    def __init__(self) -> None:
        self.pages_read = 0
        self.pages_total = 0
        self.hidden = False
        self.more = False       # stopped early: pages, rows or characters remain unread
        self.note = ""
        self.parts_unread = 0   # files inside this one (zip members, an email's attachments) not read
        self.parts_read = 0
        self.also = ""          # what a spreadsheet holds that is not in its text


class _Src:
    """An attachment's bytes: a file on disk, or bytes held in memory (a file inside a zip or an email)."""
    __slots__ = ("path", "data", "size")

    def __init__(self, path: Path | None = None, data: bytes | None = None):
        self.path = path
        self.data = data
        self.size = len(data) if data is not None else Path(path).stat().st_size

    def head(self, n: int = 8192) -> bytes:
        if self.data is not None:
            return self.data[:n]
        with open(self.path, "rb") as fh:
            return fh.read(n)

    def read_bytes(self) -> bytes:
        return self.data if self.data is not None else Path(self.path).read_bytes()

    def opened(self):
        return io.BytesIO(self.data) if self.data is not None else open(self.path, "rb")

    def zip_target(self):
        return io.BytesIO(self.data) if self.data is not None else self.path

    @contextlib.contextmanager
    def on_disk(self, ext: str):
        """A path holding the bytes, for the readers that open files by name (sheets.py). A file inside another
        is written to a private temporary folder (PSTV_DOC_TMP when the document reader pool set one, which the
        pool removes when it closes) and deleted as soon as it has been read."""
        if self.data is None:
            yield self.path
            return
        base = os.environ.get("PSTV_DOC_TMP") or None
        folder = tempfile.mkdtemp(prefix="pstv-part-", dir=base if base and os.path.isdir(base) else None)
        try:
            path = Path(folder) / f"part.{ext or 'bin'}"
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
                fh.write(self.data)
            yield path
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class _Ctx:
    """What one top-level extraction shares with the files read inside it: depth, how many files were read,
    the decompression budget, the characters still wanted and the OCR program and time left."""
    __slots__ = ("depth", "members", "budget", "chars_left", "ocr_exe", "ocr_deadline")

    def __init__(self, limit: int, ocr_seconds: float):
        self.depth = 0
        self.members = [0]
        self.budget = [MAX_PART]
        self.chars_left = [limit]
        self.ocr_exe = None
        self.ocr_deadline = 0.0
        if ocr_seconds > 0:
            from . import ocr
            self.ocr_exe = ocr.binary()
            self.ocr_deadline = time.monotonic() + ocr_seconds

    def inner(self) -> "_Ctx":
        c = object.__new__(_Ctx)
        c.depth, c.members, c.budget, c.chars_left = self.depth + 1, self.members, self.budget, self.chars_left
        c.ocr_exe, c.ocr_deadline = self.ocr_exe, self.ocr_deadline
        return c


def extract(path: Path, ext: str, *, limit: int, pdf_pages: int, ocr_seconds: float = 0.0) -> DocResult:
    """The attachment's text, at most `limit` characters and at most `pdf_pages` PDF pages. ocr_seconds > 0:
    pictures and scanned pages are read with tesseract (when installed) within that many seconds in all. Never
    raises: a file that cannot be read comes back with its status."""
    ext = (ext or "").lower().lstrip(".")
    try:
        src = _Src(path=Path(path))
    except OSError:
        return DocResult("failed", "", 0, False, "missing")
    limit = max(1, limit)
    return _extract(src, ext, limit, max(1, pdf_pages), _Ctx(limit, ocr_seconds))


def extract_bytes(data: bytes, name: str, *, limit: int, pdf_pages: int = MAX_PDF_PAGES,
                  ocr_seconds: float = 0.0) -> DocResult:
    """extract() for a file held in memory (its name gives the extension)."""
    limit = max(1, limit)
    return _extract(_Src(data=data), _ext_of(name), limit, max(1, pdf_pages), _Ctx(limit, ocr_seconds))


def may_use_ocr(path: Path, ext: str) -> bool:
    """False for a file whose reader never sends a picture to OCR (text, web pages, RTF, spreadsheets, Word 97),
    judged from its name and its first bytes the way extract() judges it; True for pictures, PDFs and files that
    may hold pictures (Word, OpenDocument, zip, emails), and when unsure. Only the first bytes are read: the file
    itself is opened by a worker, never here."""
    declared = _DECLARED.get((ext or "").lower().lstrip("."))
    try:
        with open(path, "rb") as fh:
            head = fh.read(8192)
    except OSError:
        return False
    found = magic(head)
    if found in _IMAGE_MAGIC or found == "pdf":
        return True
    if found in ("zip", "ole"):
        return declared not in ("sheet", "doc")
    if found == "email":
        return declared not in ("text", "csv", "tsv")
    return False


def _ext_of(name: str) -> str:
    return PurePosixPath((name or "").replace("\\", "/")).suffix.lower().lstrip(".")


def _extract(src: _Src, ext: str, limit: int, pdf_pages: int, ctx: _Ctx) -> DocResult:
    if src.size > MAX_FILE:
        return DocResult("too_large", "", 0, False, "file_size")
    info = _Reading()
    kind = None
    try:
        kind, sub = _kind(src, ext, info)
        if kind is None:
            return DocResult("unsupported", "", 0, False, info.note or "type")
        text = _read(src, kind, sub, limit, pdf_pages, info, ctx)
    except Unreadable as exc:
        return DocResult(exc.code, "", info.pages_read, info.hidden, info.note)
    except MemoryError:
        return DocResult("too_large", "", info.pages_read, info.hidden, "memory")
    except Exception:
        return DocResult("failed", "", info.pages_read, info.hidden, info.note or "damaged")
    if len(text) > TIDY_FACTOR * limit + 65536:
        # far more than will be kept (a 30 MB text file inside an email): tidying it all would take seconds
        text = text[:TIDY_FACTOR * limit + 65536]
        info.more = True
    text = clean_text(_tidy(text))
    if len(text) > limit:
        text = text[:limit]
        info.more = True
    if info.parts_unread and (not info.note or info.note.startswith("as_") or info.note == "ocr"):
        info.note = f"parts_unread:{info.parts_unread}"     # what the unread report (readability.py) counts
    if not text:
        if kind == "pdf" and info.pages_read:
            return DocResult("scanned", "", info.pages_read, info.hidden, info.note)
        return DocResult("empty", "", info.pages_read, info.hidden, info.note, also=info.also)
    if kind == "pdf" and info.note == "scanned":
        return DocResult("scanned", text, info.pages_read, info.hidden, info.note)
    return DocResult("truncated" if info.more else "ok", text, info.pages_read, info.hidden, info.note,
                     info.pages_total, info.also)


def text_of(path: Path, ext: str, limit: int) -> str:
    """The attachment's text, at most `limit` characters. Raises Unreadable with the reason."""
    result = extract(path, ext, limit=limit, pdf_pages=MAX_PDF_PAGES)
    if result.status not in OK_STATUSES:
        raise Unreadable(result.status)
    return result.text


# ---------------------------------------------------------------------------------------------------------
# What a file is: its name, checked against its first bytes

_DECLARED = {
    "pdf": "pdf", "docx": "docx", "docm": "docx", "dotx": "docx", "pptx": "pptx",
    "odt": "odt", "ott": "odt", "odp": "odp", "doc": "doc", "dot": "doc", "msg": "msg", "eml": "eml",
    "mht": "eml", "mhtml": "eml", "zip": "zip", "htm": "html", "html": "html", "rtf": "rtf", "csv": "csv", "tsv": "tsv",
    **{e: "text" for e in ("txt", "log", "md", "json", "xml", "vcf", "ics")},
    **{e: "sheet" for e in (*_OOXML_SHEETS, *_SHEET_TEXT)},
    **{e: "image" for e in IMAGE_EXTS},
}
_IMAGE_MAGIC = ("png", "jpeg", "gif", "bmp", "tiff", "webp", "heic")
# the first bytes each kind of file may start with (a sheet's own reader, sheets.sniff, sorts out the rest)
_ACCEPT = {
    "pdf": {"pdf"}, "docx": {"zip", "ole"}, "pptx": {"zip", "ole"}, "odt": {"zip"}, "odp": {"zip"},
    "sheet": {"zip", "ole", "text", "xml", "html", "binary"}, "doc": {"ole"}, "msg": {"ole"},
    "eml": {"email"}, "zip": {"zip"}, "html": {"html", "text", "xml"}, "rtf": {"rtf"},
    "csv": {"text", "email"}, "tsv": {"text", "email"}, "text": {"text", "html", "xml", "email"}, "image": set(_IMAGE_MAGIC),
}
# header lines an email (or a web page saved as one file, .mht: MIME-Version then Content-Type) starts with
_EMAIL_HEAD = re.compile(r"(?:received|return-path|from|to|subject|date|message-id|mime-version|delivered-to|"
                         r"content-type|content-transfer-encoding|content-location|x-[\w-]+):[ \t]", re.I)
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def magic(head: bytes) -> str:
    """What the first bytes of a file say it is: pdf, zip, ole, rtf, png, jpeg, gif, bmp, tiff, webp, heic, gzip,
    tnef, 7z, rar, program, html, xml, email, text or binary."""
    if head[:8] == OLE_MAGIC:
        return "ole"
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return "zip"
    if head[:5] == b"%PDF-":
        return "pdf"
    if head[:5] == b"{\\rtf":
        return "rtf"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:2] == b"BM" and len(head) >= 14 and head[6:10] == b"\0\0\0\0":
        return "bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"heis", b"hevc", b"avif"):
        return "heic"
    if head[:2] == b"\x1f\x8b":
        return "gzip"
    if head[:4] == b"\x78\x9f\x3e\x22":
        return "tnef"
    if head[:6] == b"7z\xbc\xaf\x27\x1c":
        return "7z"
    if head[:4] == b"Rar!":
        return "rar"
    if head[:2] == b"MZ" or head[:4] in (b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        return "program"
    if b"%PDF-" in head[:1024]:     # a PDF after some junk; _kind trusts this only for a file not named otherwise
        return "pdf"
    return _text_magic(head)


def utf16_order(head: bytes) -> str | None:
    """"utf-16-le" or "utf-16-be" for UTF-16 text saved without a byte-order mark (mostly Latin letters: every
    other byte is NUL and the rest are printable), else None."""
    head = head[:4096]
    head = head[:len(head) - len(head) % 2]
    pairs = len(head) // 2
    if pairs < 2:
        return None
    for order, zero, char in (("utf-16-le", 1, 0), ("utf-16-be", 0, 1)):
        nul = head[zero::2].count(0)
        printable = sum(1 for b in head[char::2] if 32 <= b < 127 or b in (9, 10, 13) or b >= 160)
        if nul >= 0.9 * pairs and printable >= 0.9 * pairs:
            return order
    return None


def _plain_text(head: bytes) -> bool:
    """True for bytes that are clearly text: no NUL, valid UTF-8 (or a UTF BOM), or almost all printable."""
    if head[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE) or head[:3] == codecs.BOM_UTF8:
        return True
    if utf16_order(head):
        return True
    if b"\0" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as exc:
        if exc.start >= len(head) - 3:      # a character cut at the end of the sample
            return True
    printable = sum(1 for b in head if 32 <= b < 127 or b in (9, 10, 13))
    return printable >= 0.95 * len(head)


def _text_magic(head: bytes) -> str:
    if not head:
        return "text"
    if head[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        text = head.decode("utf-16", "replace")
    elif order := utf16_order(head):
        text = head[:len(head) - len(head) % 2].decode(order, "replace")
    else:
        if head.count(b"\0") > max(2, len(head) // 100):     # a stray NUL in a text file is tolerated
            return "binary"
        text = head.decode("utf-8", "replace") if head[:3] != codecs.BOM_UTF8 else head[3:].decode("utf-8", "replace")
    controls = sum(1 for ch in text if ord(ch) < 32 and ch not in "\r\n\t\f\x1b")
    if controls > max(2, len(text) // 50):
        return "binary"
    low = text.lstrip().lower()
    if low.startswith(("<!doctype html", "<html")) or (
            low.startswith("<") and re.search(r"<(?:html|body|head)\b", low[:2048])):
        return "html"
    if low.startswith("<?xml"):
        return "xml"
    lines = text.lstrip().splitlines()[:3]
    if len(lines) >= 2 and _EMAIL_HEAD.match(lines[0]) and (_EMAIL_HEAD.match(lines[1]) or lines[1][:1] in " \t"):
        return "email"
    return "text"


def _kind(src: _Src, ext: str, info: _Reading) -> tuple[str | None, object]:
    """(the reader to use, a detail it needs), or (None, None) for a file no reader here can open (info.note
    says what it is)."""
    declared = _DECLARED.get(ext)
    head = src.head()
    found = magic(head)
    if found == "pdf" and head[:5] != b"%PDF-" and declared not in (None, "pdf"):
        found = _text_magic(head)       # a text file that mentions "%PDF-" is not a PDF
    if declared == "sheet" and found in _ACCEPT["sheet"]:
        return "sheet", ext
    if declared in ("docx", "pptx") and found == "ole":
        return _office_ole(src, declared, info)
    if declared is not None and found in _ACCEPT[declared] and found not in ("zip", "ole"):
        return declared, ext
    if found == "zip":
        kind, sub = _zip_kind(src)
        if declared in ("docx", "pptx", "odt", "odp", "zip") and kind == "zip":
            return declared, ext            # its own reader says what is missing
    elif found == "ole":
        kind, sub = _ole_kind(src, info)
    elif found == "pdf":
        kind, sub = "pdf", "pdf"
    elif found == "rtf":
        kind, sub = "rtf", "rtf"
    elif found in _IMAGE_MAGIC:
        kind, sub = "image", found
    elif found == "html":
        kind, sub = "html", "html"
    elif found == "email":
        kind, sub = "eml", "eml"
    elif found in ("text", "xml") and (declared is not None or _plain_text(src.head())):
        kind, sub = ("csv", ext) if declared in ("csv", "tsv") else ("text", "txt")
    elif found in ("text", "xml"):
        info.note = "binary"            # a file of unknown kind that is not clearly text
        return None, None
    else:
        info.note = found               # gzip, tnef, 7z, rar, binary: no reader here
        return None, None
    if kind is not None and kind != declared:
        info.note = info.note or f"as_{kind}"[:40]
    return kind, sub


def _zip_kind(src: _Src) -> tuple[str, str]:
    try:
        with zipfile.ZipFile(src.zip_target()) as z:
            infos = z.infolist()
            if len(infos) > MAX_ENTRIES:
                return "zip", "zip"
            names = {i.filename for i in infos}
            if "word/document.xml" in names:
                return "docx", "docx"
            if "xl/workbook.xml" in names:
                return "sheet", "xlsx"
            if "xl/workbook.bin" in names:
                return "sheet", "xlsb"
            if "ppt/presentation.xml" in names:
                return "pptx", "pptx"
            if "mimetype" in names and z.getinfo("mimetype").file_size < 200:
                mime = z.read("mimetype").decode("ascii", "replace")
                if mime.endswith("opendocument.text") or mime.endswith("opendocument.text-template"):
                    return "odt", "odt"
                if "opendocument.spreadsheet" in mime:
                    return "sheet", "ods"
                if "opendocument.presentation" in mime:
                    return "odp", "odp"
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError, RuntimeError):
        pass
    return "zip", "zip"


def _ole_doc(src: _Src):
    from . import cfb
    try:
        return cfb.CompoundFile(src.read_bytes())
    except cfb.CFBError:
        return None


def _ole_kind(src: _Src, info: _Reading) -> tuple[str | None, object]:
    """A compound file by what it holds: Word, Excel, an Outlook message, or a file saved with a password."""
    doc = _ole_doc(src)
    if doc is None:
        info.note = "damaged"
        raise Unreadable("failed")
    names = doc.names()
    if names & {"encryptedpackage", "encryptioninfo"}:
        info.note = "password"
        raise Unreadable("locked")
    if "worddocument" in names:
        return "doc", doc
    if names & {"workbook", "book"}:
        return "sheet", "xls"
    from . import mailfile
    if mailfile.is_msg(doc):
        return "msg", doc
    info.note = "ppt" if "powerpoint document" in names else "ole"
    return None, None


def _office_ole(src: _Src, declared: str, info: _Reading) -> tuple[str | None, object]:
    """A .docx or .pptx that is a compound file: saved with a password (the usual case), or an older Word file
    under a newer name."""
    doc = _ole_doc(src)
    names = doc.names() if doc is not None else set()
    if "worddocument" in names and not names & {"encryptedpackage", "encryptioninfo"}:
        info.note = "as_doc"
        return "doc", doc
    info.note = "password"
    raise Unreadable("locked")


def _read(src: _Src, kind: str, sub, limit: int, pdf_pages: int, info: _Reading, ctx: _Ctx) -> str:
    if kind == "pdf":
        return _pdf(src, limit, pdf_pages, info, ctx)
    if kind == "sheet":
        # a spreadsheet is read as what its bytes are (an .xls saved under an .xlsx name, an OpenDocument or a
        # csv export named .xlsx), the same way sheets.read reads it for the index, so the two never disagree
        from . import sheets
        ext = sub if isinstance(sub, str) and sub else "xlsx"
        with src.on_disk(ext) as path:
            try:
                found = sheets.sniff(path, ext)
            except Unreadable as exc:
                info.note = "password" if exc.code == "locked" else info.note
                raise
            if found != "xlsx":
                return _sheet_text(path, ext, limit, info)
        with _SafeZip(src.zip_target(), ctx.budget) as z:
            return _xlsx(z, limit, info)
    if kind in ("docx", "pptx", "odt", "odp"):
        with _SafeZip(src.zip_target(), ctx.budget) as z:
            if kind == "docx":
                return _docx(z, limit, info, ctx)
            if kind == "pptx":
                return _pptx(z, limit, info)
            return _odf(z, limit, info)
    if kind == "doc":
        return _word97(src, sub, limit, info)
    if kind in ("msg", "eml"):
        return _mail(src, kind, sub, limit, pdf_pages, info, ctx)
    if kind == "zip":
        return _archive(src, limit, pdf_pages, info, ctx)
    if kind == "image":
        return _image(src.read_bytes(), info, ctx)
    data = src.read_bytes()
    if kind == "html":
        return html_to_text(_decode(data))
    if kind == "rtf":
        from striprtf.striprtf import rtf_to_text
        return rtf_to_text(_decode(data), errors="ignore")
    if kind in ("csv", "tsv"):
        return _csv(_decode(data), limit, info, "\t" if sub == "tsv" else None)
    return _decode(data)


def _decode(data: bytes) -> str:
    for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(bom):
            return data.decode(enc, "replace")
    order = utf16_order(data)
    if order:
        return data[:len(data) - len(data) % 2].decode(order, "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


_SPACES = re.compile(r"[ \t\f\v ]+")
_BLANKS = re.compile(r"\n\s*\n\s*\n+")


_EMPTY_CELL = re.compile(r"\| (?=\|)")


def split_row(line: str) -> list[str]:
    """The cells of one spreadsheet-row line of this module's text (cells joined by " | ", an empty cell kept as
    an empty string). _tidy strips each line, so a row whose first cells are empty starts with "| " ("| Bob |
    555" is ["", "Bob", "555"]): splitting such a line on " | " alone would move every value one column left."""
    line = line.strip()
    if not line:
        return []
    if line.startswith("|"):
        line = " " + line
    if line.endswith("|"):
        line += " "
    return [c.strip() for c in line.split(" | ")]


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

def _pdf(src: _Src, limit: int, pdf_pages: int, info: _Reading, ctx: _Ctx) -> str:
    try:
        from pypdf import PdfReader
        from pypdf.errors import DependencyError, FileNotDecryptedError
    except ImportError:
        info.note = "no_reader"
        raise Unreadable("unsupported") from None
    with src.opened() as fh:
        try:
            reader = PdfReader(fh)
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
        small: list[int] = []           # pages with (almost) no text layer: scanned pictures
        over: list[int] = []            # pages with a line or two of text over a scanned picture (a letterhead typed on a scan)
        for i in range(min(total_pages, pdf_pages)):
            try:
                drawn = pdfrows.Heights()
                t = reader.pages[i].extract_text(visitor_text=drawn) or ""
            except (DependencyError, FileNotDecryptedError):
                info.note = "aes"
                raise Unreadable("aes_unreadable") from None
            info.pages_read = i + 1
            if len(t.strip()) < SCANNED_PAGE_CHARS:
                small.append(i)
            else:
                if len(t.strip()) < OVER_SCAN_CHARS and _has_scan(reader.pages[i]) and _picture_share(reader.pages[i]) > OVER_SCAN_SHARE:
                    over.append(i)
                placed = _letters_beside(reader.pages[i], t)
                if placed:
                    t = placed
                elif drawn.may_have_lost_rows():
                    t = "\n\n".join(x for x in (t, _page_rows(reader.pages[i], t)) if x)
            parts.append(t)
            total += len(t)
            if total >= limit:
                break
        if (small or over) and ctx.ocr_exe:
            typed = {i: parts[i] for i in over}
            done = _ocr_pages(reader, sorted([*small, *over]), parts, info, ctx)
            for i in done & typed.keys():
                parts[i] = f"{typed[i]}\n\n{parts[i]}"          # what is typed and what the picture says
            if done:
                info.note = "ocr"
                small, over = [i for i in small if i not in done], [i for i in over if i not in done]
        if info.pages_read and len(small) == info.pages_read:
            info.note = "scanned"
        elif small or over:
            # some pages read have text and some are only a scanned picture that OCR did not read (none here, or
            # it failed or ran out of time): counted, so the unread report shows the file as partly scanned. A
            # page with little text and no large picture (a blank or title page) is not a scan.
            scans = sum(1 for i in small if _has_scan(reader.pages[i])) + len(over)
            if scans:
                info.note = f"scanned_pages:{scans}"
    if info.pages_read < total_pages:
        info.more = True
    return "\n\n".join(parts)


def _letters_beside(page, plain: str) -> str:
    """The page's text by place (pdfpage.py) where its plain text lacks letters: a page may give a drawn shape's letter only beside it
    (/ActualText), or in the font file it carries. Without this a timesheet's "8.00" is read as ".00". "" where the plain text is whole."""
    try:
        if _NO_LETTER.search(plain) is None:
            content = page.get_contents()
            if content is None or b"ActualText" not in content.get_data():
                return ""
        text = pdfpage.text_of(pdfpage.read(page))
    except MemoryError:
        raise
    except Exception:       # noqa: BLE001 - words that cannot be placed: the plain text stays
        return ""
    return text if sum(map(str.isalnum, text)) >= sum(map(str.isalnum, plain)) or _NO_LETTER.search(plain) else ""


_NO_LETTER = re.compile("[\x00-\x08\x0e-\x1f]")


def _page_rows(page, plain: str) -> str:
    """The rows of the page's tables where its plain text has lost them (pdfrows.py); "" otherwise, also when the page cannot be laid out."""
    try:
        return pdfrows.rows(plain, page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or "")
    except MemoryError:
        raise
    except Exception:       # noqa: BLE001 - the plain text is there: a page that cannot be laid out loses nothing it had
        return ""


SCAN_MIN_PIXELS = 200_000           # a picture this large (about 450 x 450 or more) on a page with no text is a scan


def _has_scan(page, depth: int = 0) -> bool:
    """True when the PDF page draws a picture large enough to be a scanned page (in itself or in a form it
    uses). Only the pictures' sizes are read, never their data."""
    try:
        resources = page.get("/Resources")
        xobjects = resources.get_object().get("/XObject") if resources is not None else None
        xobjects = xobjects.get_object() if xobjects is not None else {}
        for key in list(xobjects)[:50]:
            obj = xobjects[key].get_object()
            subtype = obj.get("/Subtype")
            if subtype == "/Form" and depth < 2 and _has_scan(obj, depth + 1):
                return True
            if subtype == "/Image" and int(obj.get("/Width", 0)) * int(obj.get("/Height", 0)) >= SCAN_MIN_PIXELS:
                return True
    except Exception:
        return False
    return False


OVER_SCAN_CHARS = 400               # a page with more text of its own is a typed page with a picture on it
OVER_SCAN_SHARE = 0.3               # of the page, covered by its largest picture


def _picture_share(page) -> float:
    """How much of a PDF page its largest picture covers (0 to 1), from the places the pictures are drawn at. Without it a page with a
    letterhead typed over a scanned invoice was read as one short line, and nothing said that the rest was not read."""
    from pypdf.generic import ContentStream

    def times(m: tuple, n: tuple) -> tuple:
        return (m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3], m[2] * n[0] + m[3] * n[2], m[2] * n[1] + m[3] * n[3])
    best, at, kept = 0.0, (1.0, 0.0, 0.0, 1.0), []
    try:
        area = float(page.mediabox.width) * float(page.mediabox.height)
        pictures = page["/Resources"].get_object()["/XObject"].get_object()
        for operands, op in ContentStream(page["/Contents"].get_object(), page.pdf).operations:
            if op == b"q":
                kept.append(at)
            elif op == b"Q":
                at = kept.pop() if kept else at
            elif op == b"cm":
                at = times(tuple(float(x) for x in operands[:4]), at)
            elif op == b"Do" and operands and operands[0] in pictures and pictures[operands[0]].get_object().get("/Subtype") == "/Image":
                best = max(best, abs(at[0] * at[3] - at[1] * at[2]) / area)
    except Exception:       # noqa: BLE001 - a page drawn in a way not known here is taken as it was before
        return best
    return best


# OCR of pictures and scanned pages (ocr.py; only when a tesseract program is installed)

def _ocr_text(data: bytes, ctx: _Ctx) -> str:
    """One picture's OCR text. Raises ocr.OcrError."""
    from . import ocr
    left = min(OCR_IMAGE_SECONDS, ctx.ocr_deadline - time.monotonic())
    if left <= 0:
        raise ocr.OcrError("too_slow")
    return ocr.image_text(data, left, ctx.ocr_exe)


def _image(data: bytes, info: _Reading, ctx: _Ctx) -> str:
    """A picture's text by OCR; without OCR (or when it fails) the picture is status "image", its note saying
    why (no_ocr, ocr_off, ocr_too_slow, ocr_too_large, ocr_failed)."""
    from . import ocr
    if not ctx.ocr_exe:
        info.note = ocr.reason_unavailable()
        raise Unreadable("image")
    try:
        text = _ocr_text(data, ctx)
    except ocr.OcrError as exc:
        info.note = f"ocr_{exc.code}"
        raise Unreadable("image") from None
    info.note = "ocr"
    return text


def _ocr_pages(reader, pages: list[int], parts: list[str], info: _Reading, ctx: _Ctx) -> set[int]:
    """OCR of the pictures on the given PDF pages; a page's OCR text replaces its (empty) text in parts. The
    pages that gave text."""
    from . import ocr
    done: set[int] = set()
    for i in pages[:OCR_MAX_PAGES]:
        texts = []
        for data in _page_images(reader.pages[i]):
            try:
                texts.append(_ocr_text(data, ctx))
            except ocr.OcrError as exc:
                if exc.code == "too_slow":
                    info.more = True
                    return done
        text = "\n".join(t.strip() for t in texts if t.strip())
        if text:
            parts[i] = text
            done.add(i)
    return done


_PIXEL_FILTERS = (None, "/FlateDecode", "/LZWDecode", "/RunLengthDecode", "/ASCII85Decode", "/ASCIIHexDecode",
                  "/Fl", "/LZW", "/RL", "/A85", "/AHx")


def _page_images(page, depth: int = 0) -> list[bytes]:
    """The pictures drawn on a PDF page, as files tesseract reads: JPEG and JPEG 2000 as they are, fax images as
    TIFF (pypdf wraps them), raw gray or RGB pixels as PNM. Other kinds (JBIG2, indexed colours) are left out."""
    from . import ocr
    out: list[bytes] = []
    try:
        resources = page.get("/Resources")
        xobjects = resources.get_object().get("/XObject") if resources is not None else None
        xobjects = xobjects.get_object() if xobjects is not None else {}
    except Exception:
        return out
    for key in list(xobjects)[:50]:
        try:
            obj = xobjects[key].get_object()
            subtype = obj.get("/Subtype")
            if subtype == "/Form" and depth < 2:
                out.extend(_page_images(obj, depth + 1))
                continue
            if subtype != "/Image":
                continue
            w, h = int(obj.get("/Width", 0)), int(obj.get("/Height", 0))
            if w < 16 or h < 16 or w * h > ocr.MAX_PIXELS:
                continue
            filters = obj.get("/Filter")
            filters = [str(f) for f in filters] if isinstance(filters, list) else [str(filters)] if filters else []
            last = filters[-1] if filters else None
            if last in ("/DCTDecode", "/DCT", "/JPXDecode", "/CCITTFaxDecode", "/CCF"):
                data = obj.get_data()
            elif last in _PIXEL_FILTERS:
                data = _pnm(obj, obj.get_data(), w, h)
            else:
                continue
            if data and len(data) >= ocr.MIN_IMAGE_BYTES:
                out.append(data)
        except Exception:
            continue
    return out


def _pnm(obj, raw: bytes, w: int, h: int) -> bytes | None:
    """Raw PDF pixels as a PNM file (gray P5, colour P6, black and white P4), or None for other layouts."""
    bpc = int(obj.get("/BitsPerComponent", 8))
    cs = obj.get("/ColorSpace")
    try:
        cs = cs.get_object() if cs is not None else None
    except Exception:
        cs = None
    if isinstance(cs, list) and cs and str(cs[0]) == "/ICCBased":
        try:
            n = int(cs[1].get_object().get("/N", 3))
        except Exception:
            n = 3
    elif str(cs) in ("/DeviceGray", "/CalGray", "/G") or (isinstance(cs, list) and cs and str(cs[0]) in ("/DeviceGray", "/CalGray")):
        n = 1
    elif str(cs) in ("/DeviceRGB", "/CalRGB", "/RGB") or (isinstance(cs, list) and cs and str(cs[0]) in ("/DeviceRGB", "/CalRGB")):
        n = 3
    elif cs is None and bpc == 1:
        n = 1
    else:
        return None
    if bpc == 8 and n in (1, 3):
        need = w * h * n
        if len(raw) < need:
            return None
        return f"P{5 if n == 1 else 6}\n{w} {h}\n255\n".encode() + raw[:need]
    if bpc == 1 and n == 1:
        row = (w + 7) // 8
        if len(raw) < row * h:
            return None
        decode = obj.get("/Decode")
        inverted = bool(decode) and float(decode[0]) == 1.0
        body = raw[:row * h] if inverted else bytes(255 - b for b in raw[:row * h])   # PDF 0 = black; PBM 1 = black
        return f"P4\n{w} {h}\n".encode() + body
    return None


# ---------------------------------------------------------------------------------------------------------
# Zip-based Office files

class _SafeZip:
    """A zip opened for reading parts in small chunks, with one decompressed-bytes budget for the whole file (or,
    for a file inside another, for the outermost file: `budget` is shared)."""

    def __init__(self, path, budget: list[int] | None = None):
        self.z = zipfile.ZipFile(path)
        if len(self.z.infolist()) > MAX_ENTRIES:
            self.z.close()
            raise Unreadable("too_large", "This file has too many parts to read here.")
        self.names = set(self.z.namelist())
        self._budget = budget if budget is not None else [MAX_PART]

    @property
    def budget(self) -> int:
        return self._budget[0]

    def __enter__(self) -> "_SafeZip":
        return self

    def __exit__(self, *exc) -> None:
        self.z.close()

    def data(self, info: zipfile.ZipInfo) -> bytes:
        """One entry's bytes, decompressed in chunks against the budget (the size in the zip header is not
        trusted: actual decompressed bytes are counted)."""
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Unreadable("unsupported", "This file uses a kind of compression that cannot be read here.")
        if info.flag_bits & 0x1:
            raise Unreadable("locked")
        chunks: list[bytes] = []
        with self.z.open(info) as fh:
            while True:
                chunk = fh.read(_CHUNK)
                if not chunk:
                    break
                self._budget[0] -= len(chunk)
                if self._budget[0] < 0:
                    raise Unreadable("too_large", "Part of this file is too large to read here.")
                chunks.append(chunk)
        return b"".join(chunks)

    def part(self, name: str) -> str | None:
        """The decoded text of one part, or None when the part is missing."""
        if name not in self.names:
            return None
        return self.data(self.z.getinfo(name)).decode("utf-8", "replace")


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


def _docx(z: _SafeZip, limit: int, info: _Reading, ctx: _Ctx | None = None) -> str:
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
    text = "\n".join(parts)
    if not text.strip() and ctx is not None:
        return _pictures_only(z, "word/media/", info, ctx)
    return text


def _pictures_only(z: _SafeZip, folder: str, info: _Reading, ctx: _Ctx) -> str:
    """A document with no text but pictures (a scanned page pasted into Word): the pictures' OCR text, or status
    "scanned" with the reason (no_ocr, ocr_off) when they cannot be read."""
    from . import ocr
    media = sorted(n for n in z.names if n.startswith(folder) and _ext_of(n) in IMAGE_EXTS)
    if not media:
        return ""
    if not ctx.ocr_exe:
        info.note = ocr.reason_unavailable()
        raise Unreadable("scanned")
    texts = []
    failed: list[str] = []          # why each picture OCR could not read (too_slow, failed, too_large)
    for name in media[:OCR_MAX_PAGES]:
        try:
            texts.append(_ocr_text(z.data(z.z.getinfo(name)), ctx))
        except ocr.OcrError as exc:
            failed.append(exc.code)
    failed += ["too_many"] * max(0, len(media) - OCR_MAX_PAGES)
    text = "\n\n".join(t for t in texts if t.strip())
    if failed and not text:
        # nothing came back because OCR could not read the pictures: a scanned file, with OCR's reason (like
        # _image), not a file with no text in it
        code = next(c for c in ("too_slow", "too_large", "failed", "too_many") if c in failed)
        info.note = f"ocr_{code}"
        raise Unreadable("scanned")
    info.parts_unread += len(failed)    # some pictures read, these not
    info.note = "ocr"
    return text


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
_ROW = re.compile(r"<row\b([^>]*?)(?:/>|>(.*?)</row>)", re.S)
_FORMULA = re.compile(r"<f\b[^>]*?(?:/>|>([^<]*)</f>)")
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
    ids = []
    for m in re.finditer(r"<xf\b([^>]*)", xfs.group(1) if xfs else ""):
        fid = re.search(r'numFmtId="(\d+)"', m.group(1))
        ids.append(int(fid.group(1)) if fid else 0)
    return date_flags(ids, custom)


# Excel's built-in number formats that change what a number shows (others are General or dates)
BUILTIN_FORMATS = {1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 37: "#,##0 ;(#,##0)",
                   38: "#,##0 ;[Red](#,##0)", 39: "#,##0.00;(#,##0.00)", 40: "#,##0.00;[Red](#,##0.00)",
                   5: '"$"#,##0_);("$"#,##0)', 6: '"$"#,##0_);[Red]("$"#,##0)', 7: '"$"#,##0.00_);("$"#,##0.00)',
                   8: '"$"#,##0.00_);[Red]("$"#,##0.00)'}


def style_codes(z: "_SafeZip") -> list[str | None]:
    """Per cellXfs index: its number format code, or None (General, or a date: those are read as dates)."""
    styles = z.part("xl/styles.xml") or ""
    custom = {int(i): _unescape(code) for i, code in re.findall(r'<numFmt\b[^>]*?numFmtId="(\d+)"[^>]*?formatCode="([^"]*)"', styles)}
    custom.update({int(i): _unescape(code) for code, i in re.findall(r'<numFmt\b[^>]*?formatCode="([^"]*)"[^>]*?numFmtId="(\d+)"', styles)})
    xfs = re.search(r"<cellXfs\b[^>]*>(.*?)</cellXfs>", styles, re.S)
    ids = []
    for m in re.finditer(r"<xf\b([^>]*)", xfs.group(1) if xfs else ""):
        fid = re.search(r'numFmtId="(\d+)"', m.group(1))
        ids.append(int(fid.group(1)) if fid else 0)
    return format_codes(ids, custom)


def format_codes(fmt_ids: list[int], custom: dict[int, str]) -> list[str | None]:
    """Per cell style: the number format code that is neither General nor a date, else None."""
    out: list[str | None] = []
    for n in fmt_ids:
        code = custom.get(n, BUILTIN_FORMATS.get(n))
        if code is None or n in _DATE_IDS or _is_date_code(code) or code.strip().lower() == "general":
            out.append(None)
        else:
            out.append(code)
    return out


def date_flags(fmt_ids: list[int], custom: dict[int, str]) -> tuple[list[bool], list[bool]]:
    """Per cell style, from its number-format id: (is a date format, also shows a time). custom: the file's own
    format codes by id. Shared by the xlsx readers and the binary .xlsb reader (sheets.py), whose styles name
    their formats the same way."""
    is_date: list[bool] = []
    has_time: list[bool] = []
    for n in fmt_ids:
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
    hidden: list[tuple[str, str]] = []
    for m in re.finditer(r"<sheet\b([^>]*)/?>", wb):
        attrs = m.group(1)
        name = re.search(r'name="([^"]*)"', attrs)
        rid = re.search(r'r:id="([^"]*)"', attrs)
        secret = bool(re.search(r'state="(?:hidden|veryHidden)"', attrs))
        info.hidden = info.hidden or secret
        if name and rid and rid.group(1) in targets:
            target = targets[rid.group(1)].lstrip("/")
            (hidden if secret else sheets).append(("xl/" + target if not target.startswith("xl/") else target, _unescape(name.group(1))))
    if not sheets and not re.search(r"<sheet\b", wb):
        sheets = [(n, n.rsplit("/", 1)[-1]) for n in sorted(z.names) if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)]

    page = _SheetPage(limit, info)
    for sheet, sheet_name in sheets:
        try:
            xml = z.part(sheet)
        except Unreadable:
            if not page.out:
                raise
            page.unopened(_cell(sheet_name))        # too large to open beside the others: what was read stays
            continue
        if not xml:
            continue
        page.sheet(_cell(sheet_name))
        dim = re.search(r'<dimension\s+ref="([A-Za-z]+)\d*', xml)
        first_col = _col_index(dim.group(1)) if dim else 0
        merged = _Merged([(int(r1), int(r2), _col_index(c1)) for c1, r1, c2, r2 in _MERGED.findall(xml)])
        last = 0
        for row in _ROW.finditer(xml):
            r = _ATTR["r"].search(row.group(1) or "")
            last = int(r.group(1)) if r and r.group(1).isdigit() else last + 1
            if page.full:
                if _HOLDS.search(row.group(2) or ""):
                    page.unread(last)
                continue
            cells = _xlsx_row(row.group(2) or "", shared, is_date, has_time, epoch, first_col)
            if cells:
                merged.fill(last, cells)
                page.row(last, " | ".join(cells.get(c, "") for c in range(first_col, max(cells) + 1)))
    for sheet, sheet_name in hidden:
        try:
            xml = z.part(sheet) or ""
        except Unreadable:
            xml = ""                        # too large to open beside the others: named without its number of rows
        page.hidden(_cell(sheet_name), sum(1 for row in _ROW.finditer(xml) if _HOLDS.search(row.group(2) or "")))
    return page.text()


_HOLDS = re.compile(r"<v>[^<]|<is>|<f\b")
_MERGED = re.compile(r'<mergeCell\s+ref="([A-Za-z]{1,3})(\d+):([A-Za-z]{1,3})(\d+)"')
# what stands in a cell whose formula has no result in the file (written by a program that does not count): told apart from a
# blank cell, and no number
NO_RESULT = "(formula, no saved result)"
SAME_CELL = "(same cell as above)"
IN_TABLES = "These rows are only in the spreadsheet tables."


def no_result(formula: str) -> str:
    formula = " ".join(formula.split())
    return f"={formula if len(formula) <= 60 else formula[:57] + '...'} {NO_RESULT}"


def merged_value(value: str) -> str:
    """The value of a merged cell as each further row it covers shows it: words as they are; a number with a remark, so that
    one amount over three rows is seen in each and added up once."""
    from . import values
    return value if values.to_number(value) is None or value.endswith(SAME_CELL) else f"{value} {SAME_CELL}"


class _Merged:
    """The merged cells of one sheet, whose value belongs to every row they cover: (first row, last row, column from 0)."""

    def __init__(self, ranges: list[tuple[int, int, int]]):
        self.at: dict[int, list[tuple[int, int]]] = {}
        for r1, r2, col in ranges:
            if r2 > r1:
                self.at.setdefault(r1, []).append((r2, col))
        self.open: dict[int, tuple[int, str]] = {}      # column -> (last row, its value)

    def fill(self, row_no: int, cells: dict[int, str]) -> None:
        """Puts the values into a row's blank cells. The rows come from top to bottom; an empty one is never made."""
        for col, (last, value) in list(self.open.items()):
            if row_no > last:
                del self.open[col]
            elif not cells.get(col):
                cells[col] = merged_value(value)
        for last, col in self.at.get(row_no, ()):
            if cells.get(col):
                self.open[col] = (last, cells[col])


class _SheetPage:
    """A workbook's text within its limit: a "[Sheet: name]" line and the rows of each visible sheet, at most MAX_SHEET_ROWS a
    sheet, an empty line where rows are left blank (one table ends, the next starts); at the end, what is not in it: the hidden
    sheets, and the rows past the limit. Without that line nobody can know there is more."""

    def __init__(self, limit: int, info: _Reading, max_rows: int | None = None):
        self.limit, self.info, self.max_rows = limit, info, max_rows or MAX_SHEET_ROWS
        self.out: list[tuple[str, int, int]] = []       # (line, its sheet, its row number; 0 for a sheet's own line)
        self.total = 0
        self.names: list[str] = []
        self.left: dict[int, list[int]] = {}            # sheet -> [first row not shown, last one, how many]
        self.secret: list[tuple[str, int]] = []
        self.closed: list[str] = []
        self.done = self.last = 0
        self.full = False                               # rows of this sheet still come, and none more is taken

    def sheet(self, name: str, line: bool = True) -> None:
        self.names.append(name)
        self.done = self.last = 0
        self.full = self.total >= self.limit
        if line and not self.full:
            self._put(f"[Sheet: {name}]", 0)

    def _put(self, line: str, row_no: int) -> None:
        self.out.append((line, len(self.names) - 1, row_no))
        self.total += len(line) + 1

    def row(self, row_no: int, line: str) -> None:
        if self.full or self.done >= self.max_rows or self.total >= self.limit:
            self.full = True
            self.unread(row_no)
            return
        if self.last and row_no > self.last + 1:
            self._put("", 0)
        self.last = row_no
        self.done += 1
        self._put(line, row_no)

    def unread(self, row_no: int) -> None:
        got = self.left.setdefault(len(self.names) - 1, [row_no, row_no, 0])
        got[0], got[1] = min(got[0], row_no), max(got[1], row_no)
        got[2] += 1

    def unopened(self, name: str) -> None:
        self.info.more = True
        self.closed.append(name)

    def hidden(self, name: str, rows: int) -> None:
        self.info.hidden = True
        self.secret.append((name, rows))

    def _also(self) -> str:
        said = [f'hidden sheet "{name[:60]}"' + (f" ({_rows(n)})" if n else "") for name, n in self.secret]
        said += [f'sheet "{name[:60]}"' for name in self.closed]
        shown = {k for _line, k, row_no in self.out if row_no}
        for k, (first, last, n) in sorted(self.left.items()):
            name = f'sheet "{self.names[k][:60]}"' if self.names[k] else ""
            if k not in shown and name:
                said.append(f"{name} ({_rows(n)})")
            else:
                said.append((f"rows {first:,} to {last:,}" if last > first else f"row {first:,}") + (f" of {name}" if name else ""))
        parts = []
        if said:
            more = f"; and {len(said) - 8} more" if len(said) > 8 else ""
            parts.append(f"[Also in this file: {'; '.join(said[:8])}{more}. {IN_TABLES}]")
        blind = sum(line.count(NO_RESULT) for line, _k, _n in self.out)
        if blind:
            parts.append(f"[{blind:,} {'cell holds' if blind == 1 else 'cells hold'} a formula with no saved result: open the file in "
                         "a spreadsheet program to see it.]")
        return "\n".join(parts)

    def text(self) -> str:
        """The text; what is not in it goes to info.also."""
        while self.total > self.limit + 1 and len(self.out) > 2:       # whole rows only: a row cut in two reads as a whole one
            line, k, row_no = self.out.pop()
            self.total -= len(line) + 1
            if row_no:
                got = self.left.setdefault(k, [row_no, row_no, 0])
                got[0], got[1], got[2] = row_no, max(got[1], row_no), got[2] + 1
        self.info.more = self.info.more or bool(self.left)
        self.info.also = self._also()
        return "\n".join(line for line, _k, _n in self.out)


def _rows(n: int) -> str:
    return f"{n:,} row" + ("" if n == 1 else "s")


def _xlsx_row(xml: str, shared: list[str], is_date: list[bool], has_time: list[bool], epoch: date,
              first_col: int) -> dict[int, str]:
    """{column from A: text} of one row's filled cells."""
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
            if not raw and kind != "str" and (f := _FORMULA.search(inner)):
                value = no_result(_unescape(f.group(1) or ""))
        value = _cell(value)
        if value:
            cells[col] = value
    return cells


# xls, xlsb, ods: the rows sheets.py reads, as text in the layout _xlsx writes

def _sheet_text(path: Path, ext: str, limit: int, info: _Reading) -> str:
    """Each visible sheet as a "[Sheet: name]" line and its non-empty rows (cells joined by " | ", columns left
    empty in every row of the sheet taken off), at most MAX_SHEET_ROWS rows a sheet and `limit` characters, like
    an .xlsx. Hidden sheets are left out of the text (their rows are in the index's sheet tables)."""
    from . import sheets            # sheets imports this module
    page = _SheetPage(limit, info)

    def on_sheet(raw: "sheets.RawSheet") -> None:
        if raw.hidden:
            page.hidden(_cell(raw.name), len(raw.rows))
            return
        page.sheet(_cell(raw.name), line=bool(raw.name or raw.index))
        if raw.status not in ("ok", "empty") or raw.note:
            info.more = True        # the sheet was cut at a safety limit
        lead = min((next(i for i, c in enumerate(cells) if c) for _, cells in raw.rows), default=0)
        merged = _Merged([(r1, r2, c1) for r1, r2, c1, _c2 in raw.merged])
        for n, row in raw.rows:
            if page.full:
                page.unread(n)
                continue
            cells = {i: c for i, c in enumerate(row[:lead + MAX_COLUMNS]) if c}
            merged.fill(n, cells)
            page.row(n, " | ".join(_cell(cells.get(i, "")) for i in range(lead, max(cells, default=lead) + 1)))

    book = sheets.read_rows(path, ext, on_sheet)
    if book.status in sheets.FILE_FAILURES:
        if book.status == "locked":
            info.note = "password"
        raise Unreadable(book.status)
    return page.text()


# CSV

def _csv(text: str, limit: int, info: _Reading, delimiter: str | None) -> str:
    sample = text[:4096]
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    page = _SheetPage(limit, info, MAX_SHEET_ROWS * 4)
    page.sheet("", line=False)
    try:
        for n, row in enumerate(csv.reader(io.StringIO(text), delimiter=delimiter), 1):
            if page.full:
                if any(c.strip() for c in row):
                    page.unread(n)
                continue
            cells = [_cell(c) for c in row[:MAX_COLUMNS]]
            while cells and not cells[-1]:
                cells.pop()
            if cells:
                page.row(n, " | ".join(cells))
    except csv.Error:
        return text
    return page.text()


# ---------------------------------------------------------------------------------------------------------
# OpenDocument text and presentations (.odt, .odp): content.xml, read with patterns like the Office readers

_ODF_TOKENS = re.compile(
    r"<text:(s|tab|line-break)\b[^>]*/>"
    r"|<(/?)(text:p|text:h|table:table-row|table:table-cell|table:covered-table-cell)\b[^>]*?(/?)>"
    r"|<(/?)(draw:page|presentation:notes)(?=[\s/>])[^>]*?(/?)>"     # not draw:page-thumbnail
    r"|<[^>]*>"
    r"|([^<]+)", re.S)
_ODF_NOTES = re.compile(r"<text:note-citation\b.*?</text:note-citation>", re.S)


def _odf(z: _SafeZip, limit: int, info: _Reading) -> str:
    """Paragraphs on their own lines, each table row on one line with its cells joined by " | ", each slide of a
    presentation under a "[Slide n]" line, its speaker notes (if any) after it under a "[Notes]" line."""
    xml = z.part("content.xml")
    if xml is None:
        raise Unreadable("failed")
    xml = _ODF_NOTES.sub("", xml)
    out: list[str] = []
    rows: list[list[str]] = []          # open table rows (nested tables stack up)
    total = 0
    slide = 0
    notes = 0                           # 1 inside a slide's speaker notes before their first text, 2 after it

    def emit(s: str) -> None:
        nonlocal total, notes
        if notes == 1 and s.strip():
            notes = 2
            emit("\n[Notes]\n")
        total += len(s)
        if rows and rows[-1]:
            rows[-1][-1] += s
        else:
            out.append(s)

    for m in _ODF_TOKENS.finditer(xml):
        space, closing, tag, selfclose, text = m.group(1), m.group(2), m.group(3), m.group(4), m.group(8)
        page_closing, page_tag, page_selfclose = m.group(5), m.group(6), m.group(7)
        inside = bool(rows and rows[-1])
        if text is not None:
            emit(_unescape(text))
        elif space:
            emit("\n" if space == "line-break" and not inside else " ")
        elif tag in ("text:p", "text:h"):
            if closing or selfclose:
                emit(" " if inside else "\n")
        elif tag == "table:table-row":
            if not closing and not selfclose:
                rows.append([])
            elif closing and rows:
                cells = [_cell(c) for c in rows.pop()]
                while cells and not cells[-1]:
                    cells.pop()
                line = " | ".join(cells)
                if line:
                    emit(f" {line} " if rows and rows[-1] else line + "\n")
        elif tag in ("table:table-cell", "table:covered-table-cell"):
            if rows and not closing:
                rows[-1].append("")
        elif page_tag == "draw:page":
            if not page_closing:
                slide += 1
                notes = 0
                emit(f"\n[Slide {slide}]\n")
        elif page_tag == "presentation:notes":
            if page_closing or page_selfclose:
                notes = 0
            else:
                notes = 1
        if total >= limit:
            info.more = True
            break
    return "".join(out)


# ---------------------------------------------------------------------------------------------------------
# Word 97-2003 (.doc), attached emails (.eml, .msg) and zip archives

def _word97(src: _Src, doc, limit: int, info: _Reading) -> str:
    from . import cfb, worddoc
    if doc is None:
        doc = _ole_doc(src)
        if doc is None:
            info.note = "damaged"
            raise Unreadable("failed")
    try:
        return worddoc.text(doc, limit)
    except worddoc.DocError as exc:
        info.note = {"locked": "password", "unsupported": "word95"}.get(exc.code, "damaged")
        raise Unreadable(exc.code) from None
    except (cfb.CFBError, IndexError, ValueError):
        info.note = "damaged"
        raise Unreadable("failed") from None


def _part_reader(limit: int, pdf_pages: int, info: _Reading, ctx: _Ctx):
    """read(data, name) -> (text, reason) for a file inside this one: read like any attachment, one level
    deeper, sharing this file's limits. reason is "" when its text was read (or it simply has none), else a
    short phrase; every file not read is counted in info.parts_unread."""
    inner = ctx.inner()

    def read(data: bytes, name: str) -> tuple[str, str]:
        if inner.depth > MAX_DEPTH:
            info.parts_unread += 1
            return "", "inside too many other files"
        ctx.members[0] += 1
        if ctx.members[0] > MAX_MEMBERS:
            info.parts_unread += 1
            return "", "too many files inside"
        if ctx.chars_left[0] <= 0:
            info.more = True
            return "", "the text limit was reached"
        result = _extract(_Src(data=data), _ext_of(name), max(1, ctx.chars_left[0]), pdf_pages, inner)
        if result.note.startswith("parts_unread:"):     # files not read deeper down count here too
            info.parts_unread += int(result.note.split(":", 1)[1] or 0)
        if result.status in OK_STATUSES:
            info.parts_read += 1
            info.more = info.more or result.status == "truncated"
            ctx.chars_left[0] -= len(result.text)
            return result.whole().replace(IN_TABLES, "These rows were not read."), ""
        if result.status == "empty":
            info.parts_read += 1
            return "", "no text in it"
        info.parts_unread += 1
        return "", _PART_REASON.get(result.status, "damaged")

    return read


def _mail(src: _Src, kind: str, doc, limit: int, pdf_pages: int, info: _Reading, ctx: _Ctx) -> str:
    from . import mailfile

    def unread(n: int) -> None:
        info.parts_unread += n

    read = _part_reader(limit, pdf_pages, info, ctx)
    try:
        if kind == "eml":
            return mailfile.eml_text(src.read_bytes(), read, unread)
        if doc is None:
            doc = _ole_doc(src)
            if doc is None or not mailfile.is_msg(doc):
                info.note = "damaged"
                raise Unreadable("failed")
        return mailfile.msg_text(doc, read, unread)
    except mailfile.MailError as exc:
        info.note = info.note or "damaged"
        raise Unreadable(exc.code) from None


def _unsafe_member(info: zipfile.ZipInfo) -> bool:
    """A zip entry whose name climbs out of the archive or is absolute, or a symbolic link. Nothing is ever
    written to disk here, but such an entry is refused (and named) rather than read."""
    name = info.filename.replace("\\", "/")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or ".." in name.split("/") or "\x00" in name:
        return True
    return (info.external_attr >> 16) & 0o170000 == 0o120000


def _archive(src: _Src, limit: int, pdf_pages: int, info: _Reading, ctx: _Ctx) -> str:
    """Each file in a zip under a "[File: name]" line with its text (zips inside are opened too, within
    MAX_DEPTH); a file that is not read is named with the reason."""
    read = _part_reader(limit, pdf_pages, info, ctx)
    out: list[str] = []
    with _SafeZip(src.zip_target(), ctx.budget) as z:
        entries = [e for e in z.z.infolist() if not e.is_dir()]
        for e in entries:
            name = _cell(e.filename)[:300]
            reason = ""
            text = ""
            if _unsafe_member(e):
                reason = "an unsafe file name"
                info.parts_unread += 1
            elif e.flag_bits & 0x1:
                reason = "protected with a password"
                info.parts_unread += 1
            elif e.file_size > MAX_FILE:
                reason = "too large"
                info.parts_unread += 1
            else:
                try:
                    data = z.data(e)
                except Unreadable as exc:
                    info.parts_unread += 1
                    if exc.code == "too_large":
                        # the archive's decompression budget is spent (a zip bomb stops here)
                        out.append(f"[File: {name} (not read: too large)]")
                        left = len(entries) - entries.index(e) - 1
                        if left:
                            info.parts_unread += left
                            out.append(f"[{left} more files not read: the archive is too large to read here]")
                        break
                    reason = _PART_REASON.get(exc.code, "damaged")
                else:
                    text, reason = read(data, e.filename)
            if reason:
                out.append(f"[File: {name} (not read: {reason})]")
            else:
                out.append(f"[File: {name}]\n{text}".rstrip())
    # even when nothing inside could be read, the text names every file and why (note: parts_unread:N)
    return "\n\n".join(out)
