"""Text of a legacy Word document (.doc, Word 97 to 2003): the characters of its piece table, read from the
WordDocument and table streams of the compound file (cfb.py). Formatting, pictures and field codes are left out;
table cells are joined by " | " and each table row is one line, like doctext's other readers.

Only reads: the piece table is checked against the stream sizes, the number of pieces and characters is capped,
and a file saved with a password (or by Word 95 and older, which has no piece table) is reported, not guessed."""

from __future__ import annotations

import re
import struct

from .cfb import CFBError, CompoundFile

MAX_PIECES = 200_000
MAX_CHARS = 20_000_000
# nFib of a Word 97 file is 0x00C1 (Word 97 betas and some other programs wrote 0x00C0 to 0x00C2); Word 6.0 wrote
# 101 (0x65) and Word 95 104 or 105 (0x68, 0x69): those keep their text in another layout, read by no code here.
WORD97_NFIB = 0x00C0


class DocError(ValueError):
    """code: locked (saved with a password), unsupported (Word 95 or older), failed (damaged)."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_FIELD_MARKS = re.compile(r"[\x13\x14\x15]")    # a field's begin, separator (code ends, result starts) and end


def text(doc: CompoundFile, limit: int) -> str:
    """The document's text, at most about `limit` characters. Raises DocError."""
    word = doc.stream("WordDocument")
    if not word or len(word) < 0x0C:
        raise DocError("failed")
    ident, nfib = struct.unpack_from("<HH", word, 0)
    if ident != 0xA5EC:
        raise DocError("failed")
    flags = struct.unpack_from("<H", word, 0x0A)[0]
    if flags & 0x0100:          # fEncrypted
        raise DocError("locked")
    if nfib < WORD97_NFIB:      # Word 6.0 (nFib 101) and Word 95 (104-105): another layout, no table stream
        raise DocError("unsupported")
    if len(word) < 0x1A2 + 8:
        raise DocError("failed")
    table = doc.stream("1Table" if flags & 0x0200 else "0Table")
    if not table:
        if nfib < 0xC1 and not doc.stream("0Table") and not doc.stream("1Table"):
            raise DocError("unsupported")   # a Word 97 beta file in the older layout
        raise DocError("failed")
    fc_clx, lcb_clx = struct.unpack_from("<II", word, 0x1A2)
    if lcb_clx == 0 or fc_clx + lcb_clx > len(table):
        raise DocError("failed")
    pieces = _pieces(table[fc_clx:fc_clx + lcb_clx])
    out: list[str] = []
    total = 0
    cap = min(MAX_CHARS, max(1, limit) * 2)
    for cp0, cp1, fc, compressed in pieces:
        n = cp1 - cp0
        if n <= 0:
            continue
        n = min(n, cap - total)
        if compressed:
            raw = word[fc:fc + n]
            out.append(raw.decode("cp1252", "replace"))
        else:
            raw = word[fc:fc + 2 * n]
            out.append(raw.decode("utf-16-le", "replace"))
        total += n
        if total >= cap:
            break
    return _clean("".join(out))


def _pieces(clx: bytes) -> list[tuple[int, int, int, bool]]:
    """(first character position, end position, byte offset in WordDocument, 8-bit text) of each piece."""
    i = 0
    while i < len(clx) and clx[i] == 0x01:       # Prc: property modifiers, skipped
        if i + 3 > len(clx):
            raise DocError("failed")
        i += 3 + struct.unpack_from("<H", clx, i + 1)[0]
    if i + 5 > len(clx) or clx[i] != 0x02:
        raise DocError("failed")
    lcb = struct.unpack_from("<I", clx, i + 1)[0]
    plc = clx[i + 5:i + 5 + lcb]
    if lcb < 4 or len(plc) < lcb or (lcb - 4) % 12:
        raise DocError("failed")
    n = (lcb - 4) // 12
    if n > MAX_PIECES:
        raise DocError("failed")
    cps = struct.unpack_from(f"<{n + 1}i", plc, 0)
    out = []
    for k in range(n):
        fc = struct.unpack_from("<I", plc, 4 * (n + 1) + 8 * k + 2)[0]
        compressed = bool(fc & 0x40000000)
        offset = (fc & 0x3FFFFFFF) // 2 if compressed else fc & 0x3FFFFFFF
        out.append((cps[k], cps[k + 1], offset, compressed))
    return out


def _drop_field_codes(s: str) -> str:
    """The text without its fields' codes (HYPERLINK "url", PAGE, REF x...), keeping each field's shown result.
    Fields nest (a field inside another's code or result), so the marks are matched with a stack: a field's code
    runs from its begin mark to its own separator, or to its own end when it shows no result. A field whose
    marks are cut off loses only its marks."""
    if "\x13" not in s:
        return s.replace("\x14", "").replace("\x15", "")
    drop: list[tuple[int, int]] = []
    open_: list[list[int]] = []                 # [begin, separator or -1] of each open field
    for m in _FIELD_MARKS.finditer(s):
        mark, at = m.group(), m.start()
        if mark == "\x13":
            open_.append([at, -1])
        elif not open_:
            continue
        elif mark == "\x14":
            if open_[-1][1] < 0:
                open_[-1][1] = at
        else:
            begin, sep = open_.pop()
            drop.append((begin, sep if sep >= 0 else at))
    drop.extend((begin, sep) for begin, sep in open_ if sep >= 0)
    if not drop:
        return _FIELD_MARKS.sub("", s)
    drop.sort()
    out, pos = [], 0
    for begin, end in drop:
        if begin >= pos:
            out.append(s[pos:begin])
            pos = end
        else:
            pos = max(pos, end)
    out.append(s[pos:])
    return _FIELD_MARKS.sub("", "".join(out))


def _clean(s: str) -> str:
    s = _drop_field_codes(s)
    s = s.replace("\x07\x07", "\x07\n")                     # a cell mark then the row's end mark
    s = s.replace("\x07", " | ")
    s = s.replace("\r", "\n").replace("\x0b", "\n").replace("\x0c", "\n").replace("\x1e", "-")
    s = re.sub(r"[\x00-\x08\x0e-\x1f]", "", s)              # pictures, footnote marks, soft hyphens
    s = re.sub(r"(?: \| )+\n", "\n", s)
    return s


def read(data: bytes, limit: int) -> str:
    """The text of a .doc file's bytes. Raises DocError."""
    try:
        doc = CompoundFile(data)
    except CFBError:
        raise DocError("failed") from None
    try:
        return text(doc, limit)
    except (CFBError, struct.error, IndexError):
        raise DocError("failed") from None


__all__ = ["DocError", "read", "text"]
