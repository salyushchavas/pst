"""Read a mailbox while it is still being uploaded.

A PST is a tree whose pages and blocks lie all over the file, so a file sent from its first byte to its last can only be read when it is
complete. But whoever sends it can send any part first. The upload stays one stream of bytes with one offset, only in another order: first
the header, then the pages of the two trees (level by level), then the blocks that only point to other blocks, then folder after folder what
the reader needs, then the rest. Every byte is sent once. (MS-PST 2.2.2: header, BTPAGE, XBLOCK, SLBLOCK.)

Plan      the server's side: the order, decided piece by piece as far as what has arrived allows.
Arrived   the reader's side: the file as pypff wants it; a read of a part that is not there yet waits for it, and asks for it.

Nothing here decides what an email says: a wrong order only makes the reader wait, never read something else. A file this cannot plan
(another format, a damaged tree) is sent from first to last and read when it is complete, as before."""
from __future__ import annotations

import os
import struct
import time
from array import array
from bisect import bisect_left, bisect_right
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

UNIT = 4096                     # what is there and what is not is kept per unit of this size
GROUP = 16                      # units sent together once emails are sent: small pieces of a file lie next to what is needed soon
HEAD = 64 * 1024
READERS = 16
PAGES = 2000                    # of a tree, read in one go
LONGEST = 1.0                   # seconds one call of more() may think; a very large mailbox is worked out over several pieces
MOST_PAGES = 400_000            # of one tree: 512 bytes each, so 200 MB of index; a tree with more is damaged or made to harm
_REF = struct.Struct("<QQQ")    # key, block id, place
_BLOCK = struct.Struct("<QQHHI")
_NODE = struct.Struct("<QQQII")


class Odd(Exception):
    """The file is not one that can be planned: it goes from first to last."""


def can_plan(head: bytes) -> bool:
    """A Unicode PST or OST with pages of 512 bytes (Outlook 2003 and later); the other kinds are read after the upload."""
    return len(head) >= 564 and head[:4] == b"!BDN" and struct.unpack_from("<H", head, 10)[0] == 23


class Plan:
    """The order of the upload: parts of the file (place, length), whole units, in the order they are sent; grown by more().
    Kept in arrays: a mailbox of 20 GB has millions of blocks."""

    def __init__(self, path: Path, length: int):
        self.path, self.length = path, length
        self.units = -(-length // UNIT)
        self.taken = bytearray(self.units)          # 1: in extents
        self.places, self.sizes = array("Q"), array("Q")
        self.starts = array("Q")                    # where each part begins in the upload
        self.planned = 0
        self.wanted: list[tuple[int, int]] = []     # what the reader waits for: goes first
        self.along = True                           # False: from here on simply from first to last
        self.ready = False                          # what says where everything lies has arrived: a reader can start
        self._steps = self._order()
        self._until = 0                             # nothing more can be decided before this much has arrived
        self._rest = 0
        self._take(0, HEAD)

    # ---------------------------------------------------------------- handing out
    def _add(self, unit: int, count: int) -> None:
        at, n = unit * UNIT, min(count * UNIT, self.length - unit * UNIT)
        if self.places and self.places[-1] + self.sizes[-1] == at:
            self.sizes[-1] += n
        else:
            self.starts.append(self.planned)
            self.places.append(at)
            self.sizes.append(n)
        self.planned += n

    def _take(self, at: int, size: int, group: int = 1) -> int:
        """Put the units of a part of the file into the upload, those not in it yet. How many bytes that were."""
        if size <= 0 or at < 0 or at >= self.length:
            return 0
        before = self.planned
        u = at // UNIT // group * group
        end = min(self.units, ((min(at + size, self.length) - 1) // UNIT // group + 1) * group)
        while u < end:
            u = self.taken.find(0, u, end)
            if u < 0:
                break
            stop = self.taken.find(1, u, end)
            stop = end if stop < 0 else stop
            self.taken[u:stop] = b"\1" * (stop - u)
            self._add(u, stop - u)
            u = stop
        return self.planned - before

    def _need(self, at: int, size: int) -> None:
        if not (0 <= at < self.length) or size < 0 or at + size > self.length:
            raise Odd("outside the file")
        self._take(at, size)

    def _onward(self, size: int) -> bool:
        """The next bytes of the file not in the order yet, as they lie there. False: there are none."""
        u = self.taken.find(0, self._rest)
        if u < 0:
            return False
        self._rest = u
        self._take(u * UNIT, max(UNIT, size))
        return True

    def more(self, received: int, ahead: int) -> None:
        """Plan on until `ahead` bytes more than what has been received are in order, or nothing more can be decided before it is here."""
        t0 = time.monotonic()
        while self.planned < self.length and self.planned - received < ahead:
            while self.wanted:
                self._take(*self.wanted.pop(0), GROUP)
            if self.planned - received >= ahead:
                return
            if self.along:
                if received < self._until:
                    return
                if time.monotonic() - t0 > LONGEST:
                    self._onward(ahead)             # all of it is needed some time: the upload never stands still for the order
                    return
                try:
                    if next(self._steps):
                        self._until = self.planned
                except StopIteration:
                    self.along = False
                except (Odd, struct.error, IndexError, OSError):
                    self.along = False              # what is planned stays planned; the rest follows from first to last
            elif not self._onward(ahead):
                return

    def pieces(self, start: int, size: int) -> list[tuple[int, int]]:
        """The parts of the file that are bytes start..start+size of the upload."""
        out, i = [], bisect_right(self.starts, start) - 1
        while size > 0 and 0 <= i < len(self.places):
            at, n = self.places[i], self.sizes[i]
            skip = start - self.starts[i]
            take = min(n - skip, size)
            if take > 0:
                out.append((at + skip, take))
                start, size = start + take, size - take
            i += 1
        return out

    # ---------------------------------------------------------------- the order
    def _order(self):
        """Yields True when what is planned has to arrive before more can be decided, False when there may be more at once."""
        yield True
        with open(self.path, "rb") as f:
            head = f.read(564)
            if not can_plan(head):
                raise Odd("another format")
            nbt, bbt = struct.unpack_from("<Q", head, 224)[0], struct.unpack_from("<Q", head, 240)[0]
            nodes = [array("Q"), array("Q"), array("Q"), array("L")]    # node, its block, the block of its parts, the folder it is in
            bids, places, sizes = array("Q"), array("Q"), array("H")    # every block of the file, by its id
            level = [(nbt, 0x81), (bbt, 0x80)]
            seen: set[int] = set()
            while level:
                for at, _kind in level:
                    self._need(at, 512)
                yield True
                below = []
                for i in range(0, len(level), PAGES):
                    for at, kind in level[i:i + PAGES]:
                        if at in seen or len(seen) > 2 * MOST_PAGES:
                            raise Odd("a tree that goes in a circle")
                        seen.add(at)
                        page = _read_at(f, at, 512)
                        n, size, depth = page[488], page[490], page[491]
                        if page[496] != kind or n * size > 488:
                            raise Odd("not a page")
                        if depth:
                            below += [(_REF.unpack_from(page, j * size)[2], kind) for j in range(n)]
                        elif kind == 0x81:
                            for j in range(n):
                                for column, x in zip(nodes, _NODE.unpack_from(page, j * size)):
                                    column.append(x)
                        else:
                            for j in range(n):
                                bid, place, cb, _refs, _pad = _BLOCK.unpack_from(page, j * size)
                                if bids and bid & ~1 <= bids[-1]:
                                    raise Odd("a tree out of order")
                                bids.append(bid & ~1)
                                places.append(place)
                                sizes.append(cb)
                    yield False
                level = below
            del seen
            inner = array("Q", sorted((i for i, bid in enumerate(bids) if bid & 2), key=places.__getitem__))
            for i in inner:
                self._need(places[i], sizes[i])
            yield True
            # a mailbox of 5 GB can have 150,000 of these, each a small read somewhere else on the disk: many at a time
            points: dict[int, bytes] = {}
            with ThreadPoolExecutor(READERS) as ex:
                for k in range(0, len(inner), READERS * 100):
                    some = inner[k:k + READERS * 100]
                    for part in ex.map(lambda part: [(bids[i], _points_to(_read_at(f, places[i], sizes[i]))) for i in part],
                                       [some[j:j + 100] for j in range(0, len(some), 100)]):
                        points.update(part)
                    yield False

        def parts(bid: int):
            """The blocks a block leads to, itself among them."""
            stack, known = [bid & ~1], set()
            while stack:
                b = stack.pop()
                i = bisect_left(bids, b)
                if not b or b in known or i == len(bids) or bids[i] != b:
                    continue
                known.add(b)
                if b & 2:
                    stack += [x & ~1 for x in reversed(array("Q", points.get(b, b"")))]
                else:
                    yield places[i], sizes[i]

        def node(i: int, group: int) -> None:
            for column in nodes[1:3]:
                for place, cb in parts(column[i]):
                    self._take(place, cb + 16, group)
        messages: dict[int, array] = defaultdict(lambda: array("L"))
        folders: dict[int, list[int]] = defaultdict(list)
        for i, nid in enumerate(nodes[0]):
            nid, parent = nid & 0xFFFFFFFF, nodes[3][i]
            if nid & 0x1F == 4:
                messages[parent].append(i)
            else:
                if nid & 0x1F == 2 and nid != parent:
                    folders[parent].append(nid)
                node(i, 1)                  # folders, their lists, the names of properties: small, and needed first
                if not i % PAGES:
                    yield False
        self.ready = True
        yield False
        stack, order = [0x122], []
        seen = set()
        while stack:
            nid = stack.pop()
            if nid in seen:
                continue
            seen.add(nid)
            order.append(nid)
            stack += reversed(folders.get(nid, []))
        for nid in [*order, *[p for p in messages if p not in seen]]:
            for i in messages.get(nid, ()):
                node(i, GROUP)
                yield False


def _read_at(f, place: int, size: int) -> bytes:
    return os.pread(f.fileno(), size, place)


def _points_to(b: bytes) -> bytes:
    """The ids of the blocks a block points to, eight bytes each (this runs on little-endian machines only, as a PST is written)."""
    kind, level, n = b[0], b[1], struct.unpack_from("<H", b, 2)[0]
    if kind == 1 and level in (1, 2):
        out = b[8:8 + 8 * n]
    elif kind == 2 and level == 0:
        out = b"".join(b[16 + 24 * i:32 + 24 * i] for i in range(n))
    elif kind == 2 and level == 1:
        out = b"".join(b[16 + 16 * i:24 + 16 * i] for i in range(n))
    else:
        raise Odd("a block of another kind")
    if len(out) != n * (16 if kind == 2 and level == 0 else 8):
        raise Odd("a block cut short")
    return out


# ---------------------------------------------------------------------------------------------------- the reader's side
_MARK = struct.Struct("<QQ")
ARRIVED, WANTED = "arrived", "wanted"           # files beside the upload: what is there (added to), what is waited for (replaced)


class Marks:
    """Written by the server after the bytes themselves: which whole units of the file have arrived."""

    def __init__(self, folder: Path, plan: Plan):
        self.path, self.plan, self.done, self.open = folder / ARRIVED, plan, 0, (0, 0)
        self.path.touch(mode=0o600)

    def upto(self, received: int) -> None:
        out = bytearray()
        for at, n in self.plan.pieces(self.done, received - self.done):
            start = self.open[0] if self.open[1] == at else at      # the first part of a unit came with the piece before
            end = at + n
            whole = end if end == self.plan.length else end // UNIT * UNIT
            if whole > start:
                out += _MARK.pack(start, whole - start)
            self.open = (max(start, whole), end)
        self.done = max(self.done, received)
        if out:
            with open(self.path, "ab") as f:
                f.write(out)


class Arrived:
    """A file that is still coming in, for pypff.open_file_object. A read never returns bytes that have not arrived: it waits."""

    def __init__(self, folder: Path, length: int, source: Path | None = None, *, wait: float = 0.05, on_wait=None):
        self.folder, self.length, self.wait, self.on_wait = folder, length, wait, on_wait
        self.f = open(source or folder / "source.pst", "rb", buffering=0)       # noqa: SIM115 - closed by close()
        self.marks = open(folder / ARRIVED, "rb", buffering=0)                  # noqa: SIM115
        self.have = bytearray(-(-length // UNIT))
        self.whole = False
        self.pos, self.left, self.waited = 0, b"", 0.0

    def _look(self) -> None:
        data = self.left + (self.marks.read() or b"")
        n = len(data) // _MARK.size * _MARK.size
        for at, size in _MARK.iter_unpack(data[:n]):
            a, b = at // UNIT, -(-(at + size) // UNIT)
            self.have[a:b] = b"\1" * (b - a)
        self.left = data[n:]
        if n and self.have.find(0) < 0:
            self.whole = True

    def _until_there(self, at: int, size: int) -> None:
        a, b = at // UNIT, -(-(at + size) // UNIT)
        if self.whole or self.have.find(0, a, b) < 0:
            return
        self._look()
        asked, t0 = False, time.monotonic()
        while self.have.find(0, a, b) >= 0:
            if not asked:
                part = self.folder / (WANTED + ".part")
                part.write_text(f"{at} {size}")
                os.replace(part, self.folder / WANTED)
                asked = True
            if self.on_wait is not None:
                self.on_wait()
            time.sleep(self.wait)
            self._look()
        self.waited += time.monotonic() - t0

    # what pypff uses of a file
    def read(self, size: int = -1) -> bytes:
        size = max(0, min(self.length - self.pos, size if size is not None and size >= 0 else self.length))
        if not size:
            return b""
        self._until_there(self.pos, size)
        self.f.seek(self.pos)
        out = b""
        while len(out) < size:
            b = self.f.read(size - len(out))
            if not b:
                break
            out += b
        self.pos += len(out)
        return out

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = max(0, offset + (0 if whence == 0 else self.pos if whence == 1 else self.length))
        return self.pos

    def tell(self) -> int:
        return self.pos

    def get_size(self) -> int:
        return self.length

    def again(self) -> Arrived:
        """The same file once more, with a place of its own to read at."""
        return Arrived(self.folder, self.length, Path(self.f.name), wait=self.wait, on_wait=self.on_wait)

    def close(self) -> None:
        self.f.close()
        self.marks.close()


def wanted(folder: Path) -> tuple[int, int] | None:
    """The part of the file the reader waits for, if it asked since this was last called."""
    p = folder / WANTED
    try:
        at, size = p.read_text().split()
        p.unlink()
        return int(at), int(size)
    except (OSError, ValueError):
        return None
