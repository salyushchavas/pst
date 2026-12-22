"""A small read-only reader of OLE compound files ("Compound File Binary": legacy Word .doc, Outlook .msg, the
container of an Office file saved with a password).

Attachments were written by other people, so the reader trusts nothing in the file: every sector number is checked
against the file's size, every chain is followed at most as many steps as the file has sectors (a loop stops), the
directory is walked without recursion and at most MAX_ENTRIES entries deep, and a stream is never larger than the
file itself. Nothing is decompressed, run or written anywhere. The standard library only (olefile is not shipped in
the desktop bundles)."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MAX_ENTRIES = 100_000          # directory entries (a real .msg with many attachments has a few thousand)
MAX_STREAM = 64 * 1024 * 1024  # bytes of one stream handed back

_FREE, _END, _FAT, _DIFAT = -1, -2, -3, -4


class CFBError(ValueError):
    """The file is not a compound file, or its structure is damaged."""


@dataclass(slots=True)
class Entry:
    did: int
    name: str
    kind: int               # 1 storage, 2 stream, 5 root
    start: int
    size: int
    left: int
    right: int
    child: int
    children: list[int] = field(default_factory=list)


def is_cfb(head: bytes) -> bool:
    return head[:8] == SIGNATURE


class CompoundFile:
    """The directory and streams of one compound file held in memory."""

    def __init__(self, data: bytes):
        if len(data) < 512 or data[:8] != SIGNATURE:
            raise CFBError("not a compound file")
        self.data = data
        shift = struct.unpack_from("<H", data, 30)[0]
        mini_shift = struct.unpack_from("<H", data, 32)[0]
        if shift not in (9, 12) or mini_shift != 6:
            raise CFBError("unexpected sector size")
        self.sec = 1 << shift
        self.mini_sec = 1 << mini_shift
        self.n_secs = max(0, (len(data) - self.sec) // self.sec + (1 if (len(data) - self.sec) % self.sec else 0))
        (n_fat, dir_start, _tx, self.mini_cutoff, minifat_start, n_minifat, difat_start,
         n_difat) = struct.unpack_from("<iiiIiiii", data, 44)
        if not 0 < self.mini_cutoff <= 1 << 20:
            self.mini_cutoff = 4096
        self.fat = self._read_fat(data, n_fat, difat_start, n_difat)
        self.entries = self._read_dir(dir_start)
        root = self.entries[0]
        self.mini_stream = self._chain_bytes(root.start, root.size, self.fat, self.sec, self._sector) \
            if root.start >= 0 and root.size > 0 else b""
        self.minifat = self._ints(self._chain_bytes(minifat_start, n_minifat * self.sec, self.fat, self.sec,
                                                    self._sector)) if minifat_start >= 0 and n_minifat > 0 else []

    # ----------------------------------------------------------------------------------------- structure
    def _sector(self, sid: int) -> bytes:
        if not 0 <= sid < self.n_secs:
            raise CFBError("sector out of range")
        off = (sid + 1) * self.sec
        return self.data[off:off + self.sec]

    def _mini_sector(self, sid: int) -> bytes:
        off = sid * self.mini_sec
        if not 0 <= off < len(self.mini_stream):
            raise CFBError("mini sector out of range")
        return self.mini_stream[off:off + self.mini_sec]

    @staticmethod
    def _ints(raw: bytes) -> list[int]:
        n = len(raw) // 4
        return list(struct.unpack(f"<{n}i", raw[:n * 4]))

    def _read_fat(self, data: bytes, n_fat: int, difat_start: int, n_difat: int) -> list[int]:
        if n_fat < 0 or n_fat > self.n_secs + 1:
            raise CFBError("bad allocation table size")
        sids = [s for s in self._ints(data[76:512]) if s >= 0]
        sid, steps = difat_start, 0
        while sid >= 0 and steps <= max(n_difat, 0) and steps <= self.n_secs:
            raw = self._ints(self._sector(sid))
            sids.extend(s for s in raw[:-1] if s >= 0)
            sid = raw[-1]
            steps += 1
        # one entry per sector: more allocation-table sectors than the file needs are not read (a hostile header
        # cannot make the table larger than the file)
        need = self.n_secs // (self.sec // 4) + 1
        fat: list[int] = []
        for s in sids[:min(n_fat or len(sids), need)]:
            fat.extend(self._ints(self._sector(s)))
        return fat

    @staticmethod
    def _walk(start: int, table: list[int], max_steps: int) -> list[int]:
        """The sector numbers of a chain, at most max_steps of them; a chain that comes back to a sector stops
        there (a damaged or hostile file cannot loop)."""
        out: list[int] = []
        seen: set[int] = set()
        sid = start
        while sid >= 0 and len(out) < max_steps:
            if sid in seen:
                raise CFBError("sector chain loops")
            seen.add(sid)
            out.append(sid)
            sid = table[sid] if sid < len(table) else _END
        return out

    def _chain_bytes(self, start: int, size: int, table: list[int], sec: int, read) -> bytes:
        """A chain's bytes: `size` of them, or the whole chain when size is 0 (the directory, whose size the
        header does not give). Never more than MAX_STREAM or the file's own size."""
        cap = min(MAX_STREAM, len(self.data))
        size = min(max(0, size), cap)
        steps = (size + sec - 1) // sec if size else cap // sec + 1
        raw = b"".join(read(s) for s in self._walk(start, table, steps))
        return raw[:size] if size else raw

    def _read_dir(self, start: int) -> list[Entry]:
        raw = self._chain_bytes(start, 0, self.fat, self.sec, self._sector)
        entries: list[Entry] = []
        for off in range(0, min(len(raw), MAX_ENTRIES * 128), 128):
            d = raw[off:off + 128]
            if len(d) < 128:
                break
            n = struct.unpack_from("<H", d, 64)[0]
            name = d[:max(0, min(n, 64) - 2)].decode("utf-16-le", "replace")
            kind = d[66]
            left, right, child = struct.unpack_from("<iii", d, 68)
            start_sid = struct.unpack_from("<i", d, 116)[0]
            size = struct.unpack_from("<Q", d, 120)[0]
            if self.sec == 512:
                size &= 0xFFFFFFFF
            entries.append(Entry(len(entries), name, kind, start_sid, size, left, right, child))
        if not entries or entries[0].kind != 5:
            raise CFBError("no root entry")
        self._link(entries)
        return entries

    @staticmethod
    def _link(entries: list[Entry]) -> None:
        """Each storage's children, from the red-black tree of its child entry, walked with a stack (no recursion)
        and each entry taken once (a cycle in a damaged file stops)."""
        seen: set[int] = set()
        for e in entries:
            if e.kind not in (1, 5) or not 0 <= e.child < len(entries):
                continue
            stack = [e.child]
            while stack:
                did = stack.pop()
                if not 0 <= did < len(entries) or did in seen:
                    continue
                seen.add(did)
                c = entries[did]
                e.children.append(did)
                stack.extend((c.left, c.right))
            e.children.sort(key=lambda d: entries[d].name.lower())

    # ------------------------------------------------------------------------------------------- public
    def child(self, parent: Entry, name: str) -> Entry | None:
        low = name.lower()
        return next((self.entries[d] for d in parent.children if self.entries[d].name.lower() == low), None)

    def find(self, path: str, base: Entry | None = None) -> Entry | None:
        """The entry at a "/"-separated path from `base` (the root by default), or None."""
        e = base or self.entries[0]
        for part in [p for p in path.split("/") if p]:
            if e.kind not in (1, 5):
                return None
            e = self.child(e, part)
            if e is None:
                return None
        return e

    def children(self, e: Entry) -> list[Entry]:
        return [self.entries[d] for d in e.children]

    def read(self, e: Entry | None) -> bytes | None:
        """A stream's bytes (None for a missing entry or a storage)."""
        if e is None or e.kind != 2:
            return None
        if e.size < self.mini_cutoff:
            return self._chain_bytes(e.start, e.size, self.minifat, self.mini_sec, self._mini_sector) \
                if e.size else b""
        return self._chain_bytes(e.start, e.size, self.fat, self.sec, self._sector)

    def stream(self, path: str, base: Entry | None = None) -> bytes | None:
        return self.read(self.find(path, base))

    def names(self) -> set[str]:
        """The names directly under the root, lower case."""
        return {self.entries[d].name.lower() for d in self.entries[0].children}


__all__ = ["CFBError", "CompoundFile", "Entry", "SIGNATURE", "is_cfb"]
