"""The words of a PDF page with their places, and the lines drawn on it.

A PDF says where each piece of text is drawn, in any order, and nothing about rows and columns. pypdf's plain text follows the
drawing order; its layout text is a picture of the page in characters, leaves out what stands in a form (one page in four of a real
office mailbox had one) and turned pages, and writes a word drawn four times for boldness four times. This reader keeps every
character's place on the page as it is seen (the page's own turn included), so a table's cells can be told by where they stand and
by the lines between them (pdftables.py).

pypdf reads the file and its fonts; the font class is not part of its public interface, so its version is held in pyproject.toml and
a page this cannot read raises Unplaced: the page then has its plain text and no tables, and that is said."""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

MAX_CHARS = 60_000          # of one page: more is a drawing made of letters, or a page meant to be slow
MAX_RULES = 20_000
MAX_OPERATIONS = 400_000    # drawing operations of one page, forms included
MAX_DEPTH = 6               # forms inside forms
THIN = 2.5                  # points: a filled bar no thicker than this is a line
SAME_LINE = 0.35            # of the letters' size: pieces no further apart in height stand on one line
TWICE = 0.12                # of the letters' size: the same letter drawn again this near is one letter (boldness)
UNKNOWN = "\ufffd"          # a letter the file does not say: never left out without a word (an "8.00" was read as ".00")
SPACE = 0.17                # of the letters' size: a gap this wide between letters is a space


class Unplaced(Exception):
    """The page's text cannot be placed (its code is the reason)."""


@dataclass(slots=True)
class Char:
    x0: float
    x1: float
    y: float
    size: float
    text: str
    op: int                 # which drawing operation showed it
    spaced: bool = False    # a space was written before it


@dataclass(slots=True)
class Piece:
    """Words that stand together on one line."""
    x0: float
    x1: float
    text: str
    words: list[tuple[float, float, str]] = field(default_factory=list)     # each word with its place


@dataclass(slots=True)
class Line:
    y: float                # the line's foot, from the bottom of the page
    size: float             # its letters' height
    chars: list[Char] = field(default_factory=list)


@dataclass(slots=True)
class Page:
    width: float
    height: float
    lines: list[Line]                                   # from the top
    across: list[tuple[float, float, float]]            # drawn lines: (y, from x, to x)
    down: list[tuple[float, float, float]]              # (x, from y, to y)
    turned: int = 0                                     # letters not upright on the page: left out here
    unknown: int = 0                                    # letters shown as UNKNOWN


_ONE = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _times(m: tuple, n: tuple) -> tuple:
    return (m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3], m[2] * n[0] + m[3] * n[2], m[2] * n[1] + m[3] * n[3],
            m[4] * n[0] + m[5] * n[2] + n[4], m[4] * n[1] + m[5] * n[3] + n[5])


def _numbers(operands, n: int) -> tuple | None:
    try:
        got = tuple(float(x) for x in operands[-n:])
    except (TypeError, ValueError):
        return None
    return got if len(got) == n else None


def _upright(page) -> tuple[tuple, float, float]:
    """What turns the page's own places into those of the page as it is seen, with its width and height then."""
    box = page.cropbox if page.get("/CropBox") is not None else page.mediabox
    x0, y0, x1, y1 = (float(v) for v in (box.left, box.bottom, box.right, box.top))
    w, h = x1 - x0, y1 - y0
    try:
        turn = int(page.rotation or 0) % 360
    except (TypeError, ValueError):
        turn = 0
    if turn == 90:
        return (0.0, -1.0, 1.0, 0.0, -y0, x1), h, w
    if turn == 180:
        return (-1.0, 0.0, 0.0, -1.0, x1, y1), w, h
    if turn == 270:
        return (0.0, 1.0, -1.0, 0.0, y1, -x0), h, w
    return (1.0, 0.0, 0.0, 1.0, -x0, -y0), w, h


def _letters_of(font_object) -> dict[int, str] | None:
    """Which letter each glyph number of a font is, for a font whose text is glyph numbers (Identity-H) from the table inside the font file that
    is in the PDF ({} when it has none); None for every other font: its codes are told by pypdf."""
    if font_object.get("/Subtype") != "/Type0" or font_object.get("/Encoding") not in ("/Identity-H", "/Identity-V"):
        return None
    try:
        inner = font_object["/DescendantFonts"].get_object()[0].get_object()
        if hasattr(inner.get("/CIDToGIDMap", ""), "get_data"):
            return {}
        return _cmap(inner["/FontDescriptor"].get_object()["/FontFile2"].get_object().get_data())
    except Exception:       # noqa: BLE001 - no font file, or a damaged one
        return {}


def _cmap(data: bytes) -> dict[int, str]:
    """Glyph number -> letter, from a TrueType font's cmap table (formats 4 and 12)."""
    tables = {data[12 + 16 * i:16 + 16 * i]: struct.unpack(">II", data[20 + 16 * i:28 + 16 * i]) for i in range(struct.unpack(">H", data[4:6])[0])}
    at = tables[b"cmap"][0]
    out: dict[int, str] = {}
    for i in range(struct.unpack(">H", data[at + 2:at + 4])[0]):
        platform, kind, off = struct.unpack(">HHI", data[at + 4 + 8 * i:at + 12 + 8 * i])
        if platform == 3 and kind not in (1, 10):
            continue                                    # a symbol font's own codes are no letters
        t = at + off
        form = struct.unpack(">H", data[t:t + 2])[0]
        if form == 4:
            n = struct.unpack(">H", data[t + 6:t + 8])[0] // 2
            ends, starts, deltas, offs = (struct.unpack(f">{n}H", data[t + 14 + pad + 2 * n * k:t + 14 + pad + 2 * n * (k + 1)])
                                          for k, pad in ((0, 0), (1, 2), (2, 2), (3, 2)))
            for k in range(n):
                for c in range(starts[k], min(ends[k], 0xFFFE) + 1):
                    if offs[k]:
                        g = t + 16 + 6 * n + 2 * k + offs[k] + 2 * (c - starts[k])
                        glyph = struct.unpack(">H", data[g:g + 2])[0]
                        glyph = (glyph + deltas[k]) & 0xFFFF if glyph else 0
                    else:
                        glyph = (c + deltas[k]) & 0xFFFF
                    if glyph:
                        out.setdefault(glyph, chr(c))
        elif form == 12:
            for k in range(min(struct.unpack(">I", data[t + 12:t + 16])[0], 10_000)):
                a, b, g = struct.unpack(">III", data[t + 16 + 12 * k:t + 28 + 12 * k])
                for c in range(a, min(b, a + 0xFFFF, 0x10FFFF) + 1):
                    out.setdefault(g + c - a, chr(c))
    return out


class _Walker:
    """Follows a page's drawing operations."""

    def __init__(self, pdf):
        from pypdf.generic._font import Font
        self.Font, self.pdf = Font, pdf
        self.chars: list[Char] = []
        self.across: list[tuple[float, float, float]] = []
        self.down: list[tuple[float, float, float]] = []
        self.turned = self.ops = self.unread = 0
        self.blank = False                                      # a space was shown since the last letter
        self.fonts: dict[int, object] = {}
        self.own: dict[int, dict[int, str] | None] = {}         # by font: the letters of glyph numbers (_letters_of)

    def font(self, resources, name):
        try:
            obj = resources["/Font"].get_object()[name]
            obj = obj.get_object()
        except (KeyError, TypeError, AttributeError):
            return None
        key = id(obj)
        if key not in self.fonts:
            self.fonts[key] = self.Font.from_font_resource(obj)
            self.own[id(self.fonts[key])] = _letters_of(obj)
        return self.fonts[key]

    def said(self, operands, resources) -> str | None:
        """The text a marked piece of the page says it stands for (/ActualText), as a browser's PDF writes for figures its font has no
        letters for."""
        try:
            marks = operands[1]
            if isinstance(marks, str):
                marks = resources["/Properties"].get_object()[marks]
            text = marks.get_object().get("/ActualText")
        except (KeyError, TypeError, AttributeError, IndexError):
            return None
        if isinstance(text, bytes):
            text = text.decode("utf-16", "replace") if text[:2] in (b"\xfe\xff", b"\xff\xfe") else text.decode("latin-1")
        return str(text) if text is not None else None

    def walk(self, stream, resources, ctm: tuple, depth: int = 0) -> None:
        from pypdf.generic import ContentStream
        font, size, tc, tw, tz, tl, rise = None, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0
        tm = tlm = _ONE
        kept: list[tuple] = []
        path: list[tuple[float, float, float, float]] = []      # the edges of what is being drawn
        marks: list[tuple[str | None, int]] = []                # open marked pieces: the text each stands for, and the first letter in it
        at = start = (0.0, 0.0)

        def show(data) -> None:
            nonlocal tm
            if font is None or not size:
                return
            if not font.interpretable:
                self.unread += 1
                return
            own = self.own.get(id(font))
            codes = font.decode(bytes(data)) if isinstance(data, (bytes, bytearray)) else str(data)
            m = _times(tm, ctm)
            straight = m[0] > 0 and abs(m[1]) <= 0.02 * abs(m[0])
            height = abs(size) * (m[2] ** 2 + m[3] ** 2) ** 0.5
            x, y, scale = m[4] + rise * m[2], m[5] + rise * m[3], m[0]
            went, blank = 0.0, font.space_char
            for code in codes:
                w = ((font.space_width if code == blank else font.get_text_width(code)) / 1000.0 * size + tc + (tw if code == blank else 0.0)) * tz
                text = "".join(font.get_unicode_characters(code))
                if own is None:                         # one byte a letter: a line end or a tab in it shows nothing
                    text = text if text >= " " else UNKNOWN if any(t for t, _f in marks) else " "       # what it shows is said beside it
                elif code not in font.character_map or text < " ":
                    # a glyph number the file gives no letter for: taken as a letter's code it reads as another letter
                    text = own.get(ord(code), " " if ord(code) == 3 else UNKNOWN)
                if text.strip() and height > 0.5:
                    if not straight:
                        self.turned += 1
                    elif len(self.chars) < MAX_CHARS:
                        left = x + went * scale
                        self.chars.append(Char(left, max(left, left + (w - tc * tz) * scale), y, height, text, self.ops, self.blank))
                        self.blank = False
                    else:
                        raise Unplaced("many_letters")
                elif text:
                    self.blank = True
                went += w
            tm = _times((1.0, 0.0, 0.0, 1.0, went, 0.0), tm)

        def edge(a: tuple[float, float], b: tuple[float, float]) -> None:
            path.append((a[0] * ctm[0] + a[1] * ctm[2] + ctm[4], a[0] * ctm[1] + a[1] * ctm[3] + ctm[5],
                         b[0] * ctm[0] + b[1] * ctm[2] + ctm[4], b[0] * ctm[1] + b[1] * ctm[3] + ctm[5]))

        def draw(stroked: bool, boxes: list[tuple[float, float, float, float]]) -> None:
            if len(self.across) + len(self.down) > MAX_RULES:
                return
            if stroked:
                for x0, y0, x1, y1 in path:
                    if abs(y0 - y1) <= 1 and abs(x0 - x1) > THIN:
                        self.across.append((y0, min(x0, x1), max(x0, x1)))
                    elif abs(x0 - x1) <= 1 and abs(y0 - y1) > THIN:
                        self.down.append((x0, min(y0, y1), max(y0, y1)))
                return
            for x0, y0, x1, y1 in boxes:           # a line drawn as a thin filled bar
                if y1 - y0 <= THIN < x1 - x0:
                    self.across.append(((y0 + y1) / 2, x0, x1))
                elif x1 - x0 <= THIN < y1 - y0:
                    self.down.append(((x0 + x1) / 2, y0, y1))

        def boxes() -> list[tuple[float, float, float, float]]:
            """The boxes of the path, four edges each."""
            out = []
            for k in range(0, len(path) - 3, 4):
                xs = [v for e in path[k:k + 4] for v in (e[0], e[2])]
                ys = [v for e in path[k:k + 4] for v in (e[1], e[3])]
                out.append((min(xs), min(ys), max(xs), max(ys)))
            return out

        for operands, op in ContentStream(stream, self.pdf, "bytes").operations:
            self.ops += 1
            if self.ops > MAX_OPERATIONS:
                raise Unplaced("many_operations")
            if op == b"q":
                kept.append((ctm, font, size, tc, tw, tz, tl, rise))
            elif op == b"Q":
                if kept:
                    ctm, font, size, tc, tw, tz, tl, rise = kept.pop()
            elif op == b"cm":
                m = _numbers(operands, 6)
                ctm = _times(m, ctm) if m else ctm
            elif op == b"BT":
                tm = tlm = _ONE
            elif op == b"Tf":
                font = self.font(resources, operands[0]) if operands else None
                got = _numbers(operands, 1)
                size = got[0] if got else size
            elif op in (b"Tc", b"Tw", b"Tz", b"TL", b"Ts"):
                got = _numbers(operands, 1)
                if got:
                    v = got[0]
                    tc, tw, tz, tl, rise = (v if op == b"Tc" else tc, v if op == b"Tw" else tw, v / 100 if op == b"Tz" else tz,
                                            v if op == b"TL" else tl, v if op == b"Ts" else rise)
            elif op in (b"Td", b"TD"):
                got = _numbers(operands, 2)
                if got:
                    tl = -got[1] if op == b"TD" else tl
                    tm = tlm = _times((1.0, 0.0, 0.0, 1.0, *got), tlm)
            elif op == b"Tm":
                tm = tlm = _numbers(operands, 6) or tlm
            elif op == b"T*":
                tm = tlm = _times((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
            elif op == b"Tj":
                if operands:
                    show(operands[0])
            elif op in (b"'", b'"'):
                if op == b'"' and (got := _numbers(operands[:2], 2)):
                    tw, tc = got
                tm = tlm = _times((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
                if operands:
                    show(operands[-1])
            elif op == b"TJ":
                for part in operands[0] if operands and isinstance(operands[0], list) else ():
                    if isinstance(part, (int, float)):
                        tm = _times((1.0, 0.0, 0.0, 1.0, -float(part) / 1000 * size * tz, 0.0), tm)
                    else:
                        show(part)
            elif op in (b"BDC", b"BMC"):
                marks.append((self.said(operands, resources) if op == b"BDC" else None, len(self.chars)))
            elif op == b"EMC":
                if marks:
                    text, first = marks.pop()
                    if text is not None and not any(t is not None for t, _f in marks):
                        self._stand_for(text, first)
            elif op == b"Do":
                self._form(operands, resources, ctm, depth)
            elif op == b"re":
                got = _numbers(operands, 4)
                if got:
                    x, y, w, h = got
                    a, b, c, d = (x, y), (x + w, y), (x + w, y + h), (x, y + h)
                    edge(a, b), edge(b, c), edge(c, d), edge(d, a)
                    at = start = a
            elif op == b"m":
                at = start = _numbers(operands, 2) or at
            elif op == b"l":
                to = _numbers(operands, 2) or at
                edge(at, to)
                at = to
            elif op in (b"c", b"v", b"y"):
                at = _numbers(operands, 2) or at            # no curve is a table's line
            elif op == b"h":
                edge(at, start)
                at = start
            elif op in (b"S", b"s", b"B", b"B*", b"b", b"b*"):
                draw(True, [])
                path = []
            elif op in (b"f", b"F", b"f*"):
                draw(False, boxes())
                path = []
            elif op == b"n":
                path = []

    def _stand_for(self, text: str, first: int) -> None:
        """The letters shown since `first` stand for this text: one each when they are as many, else all of it over their whole width."""
        shown, text = self.chars[first:], "".join(ch for ch in text if ch not in "\u00ad\u200b\ufeff")
        letters = text.replace(" ", "")
        if not shown or not letters:
            return
        if len(shown) == len(letters):
            for c, t in zip(shown, letters):
                c.text = t
            return
        if any(abs(c.y - shown[0].y) > SAME_LINE * shown[0].size for c in shown):
            return                                      # words over several lines: each letter stays where it stands
        shown[0].text, shown[0].x1 = text.strip(), max(c.x1 for c in shown)
        del self.chars[first + 1:]

    def _form(self, operands, resources, ctm: tuple, depth: int) -> None:
        if depth >= MAX_DEPTH or not operands:
            return
        try:
            form = resources["/XObject"].get_object()[operands[0]].get_object()
        except (KeyError, TypeError, AttributeError):
            return
        if form.get("/Subtype") != "/Form":
            return
        own = form.get("/Matrix")
        m = _numbers(list(own.get_object()), 6) if own is not None else None
        inner = form.get("/Resources")
        self.walk(form, inner.get_object() if inner is not None else resources, _times(m, ctm) if m else ctm, depth + 1)


def _lines(chars: list[Char]) -> list[Line]:
    """The letters in lines from the top, each from the left, a letter drawn twice at one place once."""
    out: list[Line] = []
    for c in sorted(chars, key=lambda c: (-c.y, c.x0)):
        line = next((x for x in reversed(out[-4:]) if abs(x.y - c.y) <= SAME_LINE * min(x.size, c.size)), None)
        if line is None:
            line = Line(c.y, c.size)
            out.append(line)
        line.chars.append(c)
        line.size = max(line.size, c.size)
    for line in out:
        line.chars.sort(key=lambda c: c.x0)
        kept: list[Char] = []
        for c in line.chars:
            if not any(k.text == c.text and k.op != c.op and abs(k.x0 - c.x0) <= TWICE * c.size for k in kept[-6:]):
                kept.append(c)
        if any(c.text == "_" for c in kept):        # a form's blank line under what was filled in on it
            words = [c for c in kept if c.text != "_"]
            kept = [c for c in kept if c.text != "_" or not any(w.x0 - 1 < c.x1 and c.x0 < w.x1 + 1 for w in words)]
        line.chars = kept
    return sorted(out, key=lambda x: -x.y)


def read(page) -> Page:
    """The page's lines and rules. Raises Unplaced when its text cannot be placed."""
    try:
        base, width, height = _upright(page)
        walker = _Walker(page.pdf)
        contents = page.get("/Contents")
        contents = contents.get_object() if contents is not None else None
        resources = page.get("/Resources")
        parent = page
        while resources is None and (parent := parent.get("/Parent")) is not None:
            parent = parent.get_object()
            resources = parent.get("/Resources")
        if contents is not None:
            walker.walk(contents, resources.get_object() if resources is not None else {}, base)
    except (Unplaced, MemoryError):
        raise
    except Exception as exc:        # noqa: BLE001 - a damaged page, or a pypdf whose insides moved
        raise Unplaced(type(exc).__name__[:30]) from None
    if walker.unread and not walker.chars:
        raise Unplaced("font")
    return Page(width, height, _lines(walker.chars), walker.across, walker.down, walker.turned, sum(c.text == UNKNOWN for c in walker.chars))


def text_of(page: Page) -> str:
    """The page's words line by line from the top, pieces that stand apart with a wide space between them."""
    return "\n".join("   ".join(p.text for p in pieces(line, line.size)) for line in page.lines)


def pieces(line: Line, gap: float, cuts: list[float] = ()) -> list[Piece]:
    """The line's words, together where they stand together: a new piece begins after a space of `gap` points or more, and at a drawn
    line (its places in cuts)."""
    out: list[Piece] = []
    last: Char | None = None
    for c in line.chars:
        free = c.x0 - last.x1 if last is not None else 0.0
        if last is None or free >= gap or any(last.x0 + (last.x1 - last.x0) / 2 < x <= c.x0 + (c.x1 - c.x0) / 2 for x in cuts):
            out.append(Piece(c.x0, c.x1, c.text, [(c.x0, c.x1, c.text)]))
        else:
            p = out[-1]
            x0, x1, w = p.words[-1]
            if free > SPACE * c.size or c.spaced and free > -0.1 * c.size:
                p.text += " " + c.text
                p.words.append((c.x0, c.x1, c.text))
            else:
                p.text += c.text
                p.words[-1] = (x0, max(x1, c.x1), w + c.text)
            p.x1 = max(p.x1, c.x1)
        last = c if last is None or c.x1 >= last.x1 or free >= gap else last
    return out


__all__ = ["Char", "Line", "Page", "Piece", "UNKNOWN", "Unplaced", "pieces", "read", "text_of"]
