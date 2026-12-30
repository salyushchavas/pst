"""The mailbox file as libpff is given it.

The block that lists the parts of an email says how many there are. When a part is taken away again (an attached file that was
removed), Outlook lowers that number and leaves the room of the part behind. Outlook goes by the number, as [MS-PST] 2.2.2.8.3.3
has it. libpff wants the number and the room to agree and refuses the whole email otherwise ("mismatch in total size of the
entries data"): in 24 old public mailboxes 1,119 of 63,205 emails, which Outlook shows, were told as unreadable.

Such a block is handed on with the room that is left over counted in and emptied: an entry of zeros names nothing. The file itself
is never written to. Only a block whose checksum is right is treated so: then the number is what Outlook wrote, not damage."""

from __future__ import annotations

import struct

from .blockcheck import checksum

# version of the file: (what blocks are filled up to, trailer: its size, how it is read, where bid and checksum are in it,
#                       bytes before the entries, size of an entry that names a part, of one that names a further list)
_OLD = (64, 12, struct.Struct("<HHII"), 2, 3, 4, 12, 8)             # Outlook 97 to 2002
_NEW = (64, 16, struct.Struct("<HHIQ"), 3, 2, 8, 24, 16)            # 2003 and later
_4K = (512, 24, struct.Struct("<HHIQHHI"), 3, 2, 8, 24, 16)         # .ost of 2013 and later
_LAYOUT = {14: _OLD, 15: _OLD, 23: _NEW, 36: _4K}


def as_counted(data: bytes, version: int) -> bytes:
    """A block as it was read; when it lists fewer parts than it has room for, the same with that room counted and emptied."""
    layout = _LAYOUT.get(version)
    if layout is None or len(data) < 64 or data[0] != 2 or data[1] > 1:
        return data
    step, trailer, form, bid, crc, head, leaf, branch = layout
    end = len(data) - trailer
    if len(data) % step:
        return data
    told = form.unpack_from(data, end)
    size, entry = told[0], branch if data[1] else leaf
    n = struct.unpack_from("<H", data, 2)[0]
    used = head + n * entry
    if not told[bid] & 2 or not used < size <= end or (size - head) % entry or checksum(data[:size]) != told[crc]:
        return data
    return data[:2] + struct.pack("<H", (size - head) // entry) + data[4:used] + bytes(size - used) + data[size:]


class Outlook:
    """What pypff.open_file_object asks of a file. f: the file (read and seek), of which nothing else moves the place."""

    def __init__(self, f, length: int):
        self.f, self.length, self.pos = f, length, 0
        f.seek(0)
        head = f.read(12) or b""
        self.version = struct.unpack_from("<H", head, 10)[0] if len(head) == 12 else 0

    def read(self, size: int = -1) -> bytes:
        size = max(0, min(self.length - self.pos, size if size is not None and size >= 0 else self.length))
        if not size:
            return b""
        self.f.seek(self.pos)
        out = self.f.read(size) or b""
        while 0 < len(out) < size:
            more = self.f.read(size - len(out))
            if not more:
                break
            out += more
        self.pos += len(out)
        return as_counted(out, self.version) if out[:1] == b"\2" else out

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = max(0, offset + (0 if whence == 0 else self.pos if whence == 1 else self.length))
        return self.pos

    def tell(self) -> int:
        return self.pos

    def get_size(self) -> int:
        return self.length
