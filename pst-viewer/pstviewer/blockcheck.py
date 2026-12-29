"""Is what an email is made of still whole in the file?

Outlook writes a checksum with every block of a mailbox. libpff reads a block without comparing it, so an email from a damaged
disk or a bad copy comes out with wrong or missing words and nobody is told. Here the blocks of one item are read once more,
right after libpff read them (so they come from the system's memory, not from the disk), and compared.

Only the Unicode format with 512-byte pages (version 23, Outlook 2003 and later) is checked; the caller says so for the others.
See [MS-PST] 2.2.2.7 (pages), 2.2.2.8 (blocks), 5.3 (the checksum)."""

from __future__ import annotations

import struct
import zlib
from bisect import bisect_right
from collections import OrderedDict

ITEM_DAMAGED = "This item is damaged inside the mailbox file: part of its text or details may be missing or wrong."
FILE_DAMAGED = "This file is damaged inside the mailbox: part of it may be missing or wrong."

PAGE, TRAILER = 512, 16
PAGES_KEPT = 4096
MOST_BLOCKS = 400_000           # of one item (about 3 GB): a loop in a damaged file ends here
ATTACHMENT = 0x05               # the kind of node an attached file is (its lowest five bits)

_ENTRY = struct.Struct("<QQQ")
_TRAILER = struct.Struct("<HHIQ")


class CannotTell(Exception):
    """The file's own tables cannot be followed here."""


def _checksum(data: bytes) -> int:
    return zlib.crc32(data, 0xFFFFFFFF) ^ 0xFFFFFFFF


class Blocks:
    """The blocks of the file f (read and seek), found through its two tables."""

    def __init__(self, f):
        self.f = f
        head = self._at(0, 564)
        if len(head) < 564 or head[:4] != b"!BDN" or struct.unpack_from("<H", head, 10)[0] != 23:
            raise CannotTell("another format")
        self.nodes, self.places = struct.unpack_from("<Q", head, 224)[0], struct.unpack_from("<Q", head, 240)[0]
        self.kept: OrderedDict[int, tuple] = OrderedDict()
        self.checked = 0        # blocks compared with their checksum...
        self.wrong = 0          # ...and those that are there but do not match it
        self._page(self.nodes)      # a program that writes no checksums writes none here either: then nothing can be told
        self._page(self.places)

    def _at(self, place: int, size: int) -> bytes:
        self.f.seek(place)
        out = self.f.read(size) or b""
        while 0 < len(out) < size:
            more = self.f.read(size - len(out))
            if not more:
                break
            out += more
        return out

    def _page(self, place: int) -> tuple:
        got = self.kept.get(place)
        if got is not None:
            self.kept.move_to_end(place)
            return got
        p = self._at(place, PAGE)
        if len(p) < PAGE:
            raise CannotTell("a page outside the file")
        n, size, level = p[488], p[490], p[491]
        if size < 24 or n * size > 488 or level > 8 or _checksum(p[:496]) != struct.unpack_from("<I", p, 500)[0]:
            raise CannotTell("a damaged page")
        rows = [_ENTRY.unpack_from(p, i * size) for i in range(n)]
        got = ([r[0] for r in rows], rows, level)
        self.kept[place] = got
        if len(self.kept) > PAGES_KEPT:
            self.kept.popitem(last=False)
        return got

    def _find(self, root: int, key: int) -> tuple | None:
        place, last = root, 9
        while True:
            keys, rows, level = self._page(place)
            if level >= last:
                raise CannotTell("pages in a circle")
            i = bisect_right(keys, key) - 1
            if i < 0:
                return None
            if level == 0:
                return rows[i] if keys[i] == key else None
            place, last = rows[i][2], level

    def _block(self, bid: int) -> bytes | None:
        """What a block holds, as it is stored; None when it is not there or not what was written."""
        bid &= ~1
        try:
            at = self._find(self.places, bid)
        except CannotTell:          # the table that says where it lies is damaged there
            return None
        if at is None:
            return None
        place, size = at[1], at[2] & 0xFFFF
        whole = (size + TRAILER + 63) // 64 * 64
        b = self._at(place, whole)
        self.checked += 1
        if len(b) < whole:
            return None
        held, _sig, crc, own = _TRAILER.unpack_from(b, whole - TRAILER)
        if held != size or own & ~1 != bid:
            return None
        if _checksum(b[:size]) != crc:
            self.wrong += 1
            return None
        return b[:size]

    def damaged(self, node: int) -> set[int] | None:
        """The parts of an item (its node) that are damaged: 0 for its own text and details, else the node of the attached file.
        None: the file has no such node."""
        bad: set[int] = set()
        self.left = MOST_BLOCKS
        try:
            found = self._find(self.nodes, node)
            if found is None:
                return None
            self._data(found[1], 0, bad)
            self._parts(found[2], 0, bad, 0)
        except (CannotTell, struct.error, IndexError, RecursionError):
            bad.add(0)
        return bad

    def _data(self, bid: int, part: int, bad: set[int], last: int = 3) -> None:
        if not bid:
            return
        self.left -= 1
        if self.left < 0:
            raise CannotTell("no end")
        b = self._block(bid)
        if b is None:
            bad.add(part)
        elif bid & 2:               # it only names further blocks
            if len(b) < 8 or b[0] != 1 or not 0 < b[1] < last:
                raise CannotTell("a block of another kind")
            for (child,) in struct.iter_unpack("<Q", b[8:8 + 8 * struct.unpack_from("<H", b, 2)[0]]):
                self._data(child, part, bad, b[1])

    def _parts(self, bid: int, part: int, bad: set[int], deep: int) -> None:
        if not bid:
            return
        self.left -= 1
        if self.left < 0 or deep > 40:
            raise CannotTell("no end")
        b = self._block(bid)
        if b is None:
            bad.add(part)
            return
        if len(b) < 8 or b[0] != 2 or b[1] > 1:
            raise CannotTell("a block of another kind")
        n = struct.unpack_from("<H", b, 2)[0]
        if b[1] == 1:
            for _node, child in struct.iter_unpack("<QQ", b[8:8 + 16 * n]):
                self._parts(child, part, bad, deep + 1)
            return
        for node, data, below in _ENTRY.iter_unpack(b[8:8 + 24 * n]):
            node &= 0xFFFFFFFF
            of = part or (node if node & 0x1F == ATTACHMENT else 0)
            self._data(data, of, bad)
            self._parts(below, of, bad, deep + 1)
