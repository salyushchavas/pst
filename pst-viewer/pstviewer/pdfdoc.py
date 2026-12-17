"""A small PDF writer for Ask's downloads: a title, a few lines about the answer, optional paragraphs, and a table
that continues over as many pages as it needs (its header repeated on each). Plain Python, no extra package.

The text uses PDF's built-in Helvetica in the Windows-1252 character set, which every PDF reader has, so nothing is
embedded. Characters outside that set (for example names in Devanagari) are shown as "?"; the Excel and CSV
downloads keep every character."""
from __future__ import annotations

import time
import zlib
from dataclasses import dataclass, field

# Letter, landscape: the office prints on US Letter, and tables need the width. A table too wide for it goes on
# wider paper before its text gets smaller: Legal, then Tabloid (both landscape; printers fit them to the sheet).
PAGE_W, PAGE_H = 792.0, 612.0
PAGE_SIZES = ((792.0, 612.0), (1008.0, 612.0), (1224.0, 792.0))
MIN_SIZE = 6.5            # table text is never set smaller than this
SHORT_CELL = 18           # a value this short is never wrapped: "(908) 555-0157", "Jun 17, 2024", "Not stated"
LONG_PIECE = 120.0        # a long value's widest unbreakable piece is given at most this much width
NOT_STATED = "Not stated"
_BREAK_AFTER = "@./-_"    # where a word too long for its column may break: "ravi.kumar@" | "freemail.test"
MARGIN = 36.0
BODY_SIZE = 8.5
HEAD_SIZE = 8.5
TITLE_SIZE = 14.0
META_SIZE = 9.0
TEXT_SIZE = 10.0
LEADING = 1.25
CELL_PAD = 4.0
MAX_CELL_LINES = 6
MAX_PAGES = 2000          # a table bigger than this is cut, and the last page says so

# Character widths of Helvetica and Helvetica-Bold (Adobe's AFM metrics, 1/1000 em) for ASCII 32 to 126;
# other characters use the width of their nearest ASCII look-alike or 556.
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
_FOLD = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
                       "…": "...", " ": " ", "\t": " ", "\r": " "})


def _char_width(font: str, ch: str) -> int:
    o = ord(ch)
    if 32 <= o <= 126:
        return _W[font][o - 32]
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
    s = s.translate(_FOLD).replace("\n", " ")
    return "".join(c if c.isprintable() else " " for c in s)


def _encode(text: str) -> bytes:
    raw = text.encode("cp1252", errors="replace")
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


def wrap(text: str, width: float, font: str = "F1", size: float = BODY_SIZE, max_lines: int = 0) -> list[str]:
    """Lines of at most `width` points. A word wider than that breaks after @ . / - _ where it can ("ravi.kumar@"
    over "freemail.test"), and only a piece still too wide is cut between letters. With max_lines, the last line
    ends in "..."."""
    words = _clean(text).split()
    lines: list[str] = []
    cur = ""
    for w in words:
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
        for piece in _pieces(w):
            if text_width(cur + piece, font, size) <= width:
                cur += piece
                continue
            if cur:
                lines.append(cur)
            while text_width(piece, font, size) > width and len(piece) > 1:     # a piece wider than the column
                cut = len(piece)
                while cut > 1 and text_width(piece[:cut], font, size) > width:
                    cut -= 1
                lines.append(piece[:cut])
                piece = piece[cut:]
            cur = piece
    if cur:
        lines.append(cur)
    if max_lines and len(lines) > max_lines:
        last = lines[max_lines - 1]
        while last and text_width(last + "...", font, size) > width:
            last = last[:-1]
        lines = lines[:max_lines - 1] + [last.rstrip() + "..."]
    return lines or [""]


@dataclass
class _Page:
    ops: list[str] = field(default_factory=list)

    def text(self, x: float, y: float, s: str, font: str = "F1", size: float = BODY_SIZE, gray: float = 0.0) -> None:
        self.ops.append(f"BT /{font} {size:.2f} Tf {gray:.2f} g {x:.2f} {y:.2f} Td (")
        self.ops.append(_encode(s).decode("latin-1"))
        self.ops.append(") Tj ET\n")

    def rect(self, x: float, y: float, w: float, h: float, gray: float) -> None:
        self.ops.append(f"{gray:.3f} g {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f\n")

    def line(self, x1: float, y1: float, x2: float, y2: float, gray: float = 0.8, width: float = 0.5) -> None:
        self.ops.append(f"{gray:.3f} G {width:.2f} w {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S\n")

    def data(self) -> bytes:
        return "".join(self.ops).encode("latin-1")


def column_widths(columns: list[str], rows: list[list[str]], total: float, size: float = BODY_SIZE,
                  head: float = HEAD_SIZE, *, squeeze: bool = True) -> list[float] | None:
    """Widths that share `total` by how much each column holds. No column is narrower than its heading's longest
    word, its short values ("Jun 17, 2024", "Not stated") or its long values' widest unbreakable piece (capped), so
    nothing is cut in the middle of a word. When those alone are wider than `total`: None, or with `squeeze`
    every width shrunk to fit (words are then cut)."""
    if not columns:
        return []
    want, least = [], []
    for i, c in enumerate(columns):
        sample = [_clean(r[i]) if i < len(r) else "" for r in rows[:300]]
        longest = max([text_width(x, "F1", size) for x in sample] + [text_width(_clean(c), "F2", head)])
        need = [text_width(w, "F2", head) for w in _clean(c).split()] + [24.0]
        for x in sample:
            if len(x) <= SHORT_CELL:
                need.append(text_width(x, "F1", size))
            else:
                need.extend(min(LONG_PIECE, max(text_width(piece, "F1", size) for piece in _pieces(w)))
                            for w in x.split())
        want.append(min(longest, 260.0) + 2 * CELL_PAD)
        least.append(max(need) + 2 * CELL_PAD + 1.0)     # + 1: rounding must never push a value onto two lines
    if sum(least) > total:
        if not squeeze:
            return None
        return [w * total / sum(least) for w in least]
    if sum(want) <= total:
        extra = (total - sum(want)) / len(want)
        return [w + extra for w in want]
    # every column gets its least, and the room left goes to the columns that want more than that
    more = [w - l for w, l in zip(want, least, strict=True)]
    room = total - sum(least)
    return [l + room * m / sum(more) for l, m in zip(least, more, strict=True)]


def _fit(columns: list[str], rows: list[list[str]]) -> tuple[float, float, float, list[float]]:
    """(page width, page height, text size, column widths) for a table: the smallest paper on which every column
    fits at the usual size, else Tabloid with smaller text (not below MIN_SIZE)."""
    for pw, ph in PAGE_SIZES:
        widths = column_widths(columns, rows, pw - 2 * MARGIN, squeeze=False)
        if widths is not None:
            return pw, ph, BODY_SIZE, widths
    pw, ph = PAGE_SIZES[-1]
    size = BODY_SIZE
    while size > MIN_SIZE:
        size = max(MIN_SIZE, size - 0.5)
        widths = column_widths(columns, rows, pw - 2 * MARGIN, size, size, squeeze=False)
        if widths is not None:
            return pw, ph, size, widths
    return pw, ph, MIN_SIZE, column_widths(columns, rows, pw - 2 * MARGIN, MIN_SIZE, MIN_SIZE) or []


def build(title: str, meta: list[str] | None = None, columns: list[str] | None = None,
          rows: list[list[str]] | None = None, paragraphs: list[str] | None = None,
          appendix: list[str] | None = None, appendix_title: str = "Sources",
          after: list[str] | None = None) -> bytes:
    """The PDF as bytes. `rows` are lists of cell texts in the order of `columns`; `appendix`: lines listed after
    the table under `appendix_title` (the source emails); `after`: paragraphs after the table (the words an answer
    wrote under its table). A paragraph with a kind (askexport.Block) is shown as one: "h" a heading in bold, "li"
    a list item indented as deep as it is, "quote" indented in grey."""
    meta, columns, rows, paragraphs = meta or [], columns or [], rows or [], paragraphs or []
    pages: list[_Page] = []
    page_w, page_h, size, widths = _fit(columns, rows) if columns else (PAGE_W, PAGE_H, BODY_SIZE, [])
    width = page_w - 2 * MARGIN
    bottom = MARGIN + 18                       # room for the page number

    def new_page() -> tuple[_Page, float]:
        p = _Page()
        pages.append(p)
        return p, page_h - MARGIN

    page, y = new_page()
    for ln in wrap(title, width, "F2", TITLE_SIZE, 3):
        y -= TITLE_SIZE * LEADING
        page.text(MARGIN, y, ln, "F2", TITLE_SIZE)
    y -= 4
    for m in meta:
        for ln in wrap(m, width, "F1", META_SIZE):
            y -= META_SIZE * LEADING
            page.text(MARGIN, y, ln, "F1", META_SIZE, 0.35)
    y -= 10

    def draw(paras: list[str]) -> None:
        nonlocal page, y
        for para in paras:
            kind, depth = getattr(para, "kind", "p"), int(getattr(para, "depth", 0) or 0)
            font, gray = ("F2", 0.0) if kind == "h" else ("F1", 0.35 if kind == "quote" else 0.0)
            x = MARGIN + (16 * depth if kind == "li" else 14 if kind == "quote" else 0)
            if kind == "li" and not getattr(para, "marker", "x"):
                x += 10                         # an item's next line, under its words
            y -= 4 if kind == "h" else 0
            for ln in wrap(para, width - (x - MARGIN), font, TEXT_SIZE):
                if y - TEXT_SIZE * LEADING < bottom:
                    page, y = new_page()
                y -= TEXT_SIZE * LEADING
                page.text(x, y, ln, font, TEXT_SIZE, gray)
            y -= 2 if kind == "li" else 6

    draw(paragraphs)

    cut = False
    if columns:
        head = [wrap(c, w - 2 * CELL_PAD, "F2", size, 3) for c, w in zip(columns, widths, strict=True)]
        head_h = max(len(x) for x in head) * size * LEADING + 2 * CELL_PAD

        def draw_head(p: _Page, top: float) -> float:
            p.rect(MARGIN, top - head_h, width, head_h, 0.93)
            x = MARGIN
            for lines, w in zip(head, widths, strict=True):
                for k, ln in enumerate(lines):
                    p.text(x + CELL_PAD, top - CELL_PAD - (k + 1) * size * LEADING + 2, ln, "F2", size, 0.2)
                x += w
            return top - head_h

        if y - head_h - 20 < bottom:
            page, y = new_page()
        y = draw_head(page, y)
        for r in rows:
            texts = [r[i] if i < len(r) else "" for i in range(len(widths))]
            cells = [wrap(t, w - 2 * CELL_PAD, "F1", size, MAX_CELL_LINES) for t, w in zip(texts, widths, strict=True)]
            h = max(len(c) for c in cells) * size * LEADING + 2 * CELL_PAD
            if y - h < bottom:
                if len(pages) >= MAX_PAGES:
                    cut = True
                    break
                page, y = new_page()
                y = draw_head(page, y)
            x = MARGIN
            for lines, w, t in zip(cells, widths, texts, strict=True):
                gray = 0.55 if _clean(t) == NOT_STATED else 0.0     # the values found stand out from the gaps
                for k, ln in enumerate(lines):
                    page.text(x + CELL_PAD, y - CELL_PAD - (k + 1) * size * LEADING + 2, ln, "F1", size, gray)
                x += w
            y -= h
            page.line(MARGIN, y, MARGIN + width, y)
        if not rows:
            page.text(MARGIN, y - 16, "No rows.", "F1", TEXT_SIZE, 0.35)
            y -= 16
    if after and not cut:
        y -= 12
        draw(after)
    if appendix and not cut:
        y -= 18
        if y - 2 * TITLE_SIZE * LEADING < bottom:
            page, y = new_page()
        y -= TITLE_SIZE * LEADING
        page.text(MARGIN, y, appendix_title, "F2", TITLE_SIZE)
        y -= 4
        for item in appendix:
            for ln in wrap(item, width, "F1", BODY_SIZE):
                if y - BODY_SIZE * LEADING < bottom:
                    if len(pages) >= MAX_PAGES:
                        cut = True
                        break
                    page, y = new_page()
                y -= BODY_SIZE * LEADING
                page.text(MARGIN, y, ln, "F1", BODY_SIZE)
            if cut:
                break
            y -= 2
    total = len(pages)
    for n, p in enumerate(pages, 1):
        foot = f"Page {n} of {total}" + ("  (the rest did not fit; download Excel for every row)" if cut and n == total else "")
        p.text(MARGIN, MARGIN, foot, "F1", 8, 0.45)
    return _assemble(pages, title, page_w, page_h)


def _assemble(pages: list[_Page], title: str, page_w: float = PAGE_W, page_h: float = PAGE_H) -> bytes:
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    catalog = add(b"")                         # filled in below, once the page tree's number is known
    tree = add(b"")
    f1 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    f2 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    kids = []
    for p in pages:
        stream = zlib.compress(p.data())
        content = add(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(add((f"<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 {page_w:.0f} {page_h:.0f}] "
                         f"/Resources << /Font << /F1 {f1} 0 R /F2 {f2} 0 R >> >> /Contents {content} 0 R >>").encode()))
    objs[catalog - 1] = f"<< /Type /Catalog /Pages {tree} 0 R >>".encode()
    objs[tree - 1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    stamp = time.strftime("D:%Y%m%d%H%M%SZ", time.gmtime())
    info = add(b"<< /Title (" + _encode(_clean(title)[:200]) + b") /Producer (PST Viewer) /CreationDate (" +
               stamp.encode() + b") >>")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)
