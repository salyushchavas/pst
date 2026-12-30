"""Emails that a part was taken away from: Outlook lowers the number of parts and leaves the room behind, and libpff refused the whole email."""

import io
import struct

import pytest

from pstviewer import pstfile
from pstviewer.blockcheck import checksum

HEAD = {15: 4, 23: 8, 36: 8}
LEAF, BRANCH = {15: "<III", 23: "<QQQ", 36: "<QQQ"}, {15: "<II", 23: "<QQ", 36: "<QQ"}


def _block(version: int, entries: list[tuple], told: int, level: int = 0, bid: int = 0x9D6, kind: int = 2) -> bytes:
    """A block as it stands in the file; told: the number of entries it says it has."""
    form = (BRANCH if level else LEAF)[version]
    data = struct.pack("<BBH", kind, level, told).ljust(HEAD[version], b"\0") + b"".join(struct.pack(form, *e) for e in entries)
    step = 512 if version == 36 else 64
    trailer = {15: lambda c: struct.pack("<HHII", len(data), 7, bid, c), 23: lambda c: struct.pack("<HHIQ", len(data), 7, c, bid),
               36: lambda c: struct.pack("<HHIQHHI", len(data), 7, c, bid, 0, len(data), 0)}[version](checksum(data))
    whole = -(-(len(data) + len(trailer)) // step) * step
    return data.ljust(whole - len(trailer), b"\0") + trailer


PARTS = [(0x671, 0xA0C, 0), (0x692, 0xA10, 0), (0x8025, 0xA14, 0xA1A)]


@pytest.mark.parametrize("version", [15, 23, 36])
@pytest.mark.parametrize("left", [(0, 0, 0), (0x8045, 0xBAD, 0xBAE)])
def test_the_room_of_a_part_taken_away_is_counted_and_emptied(version, left):
    got = pstfile.as_counted(_block(version, [*PARTS, left], told=3), version)
    assert pstfile.as_counted(got, version) == got
    size = len(PARTS + [left]) * struct.calcsize(LEAF[version])
    entries = list(struct.iter_unpack(LEAF[version], got[HEAD[version]:HEAD[version] + size]))
    assert struct.unpack_from("<H", got, 2)[0] == 4 and entries == [*PARTS, (0, 0, 0)]      # what stood there is not taken for a part
    assert got[HEAD[version] + size:] == _block(version, [*PARTS, left], told=3)[HEAD[version] + size:]


@pytest.mark.parametrize("version", [15, 23, 36])
def test_a_list_of_lists_and_one_with_nothing_left(version):
    lists = [(0x671, 0xA0C), (0x8025, 0xA14)]
    got = pstfile.as_counted(_block(version, [*lists, (0, 0)], told=2, level=1), version)
    assert struct.unpack_from("<H", got, 2)[0] == 3
    got = pstfile.as_counted(_block(version, [PARTS[0]], told=0), version)                  # every part was taken away
    assert struct.unpack_from("<H", got, 2)[0] == 1 and not any(got[HEAD[version]:HEAD[version] + 8])


@pytest.mark.parametrize("version", [15, 23, 36])
def test_every_other_block_stays_as_it_is(version):
    same = lambda b, v=version: pstfile.as_counted(b, v) == b      # noqa: E731
    assert same(_block(version, PARTS, told=3))                    # number and room agree
    assert same(_block(version, PARTS, told=5))                    # more parts than there is room for: damaged, and told so
    assert same(_block(version, PARTS, told=2, bid=0x9D4))         # a text that begins with the same letters
    assert same(_block(version, PARTS, told=2, kind=1)) and same(b"") and same(b"\2\0" + bytes(30))
    harmed = bytearray(_block(version, PARTS, told=3))
    harmed[2] = 2
    assert same(bytes(harmed))                                     # the number itself is damage: the checksum does not fit
    assert same(_block(version, PARTS, told=2), 99)


class _Slow(io.BytesIO):
    def read(self, size=-1):        # a drive in the network gives less than was asked for
        return super().read(min(size, 50) if size >= 0 else size)


def test_a_file_is_read_in_place_and_never_written():
    short, whole = _block(23, [*PARTS, (0, 0, 0)], told=3), _block(23, PARTS, told=3)
    data = b"!BDN" + bytes(6) + struct.pack("<H", 23) + bytes(52) + short + whole + b"\2 the end"
    raw = _Slow(data)
    f = pstfile.Outlook(raw, len(data))
    assert f.version == 23 and f.get_size() == len(data) and f.tell() == 0
    assert f.seek(64) == 64 and f.read(len(short)) == pstfile.as_counted(short, 23) != short and f.tell() == 64 + len(short)
    assert f.read(len(whole)) == whole and f.read(500) == b"\2 the end" and f.read(5) == b"" and f.read() == b""
    assert f.seek(-4, 2) == len(data) - 4 and f.read(100) == b" end" and f.seek(-2, 1) == len(data) - 2 and f.read(None) == b"nd"
    assert raw.getvalue() == data
    assert pstfile.Outlook(io.BytesIO(b""), 0).read(10) == b""
