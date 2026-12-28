"""The two trees of a PST of any size, with made-up content: enough for readalong.Plan (not for pypff). Written sparse, so 20 GB of file take
only the space of its trees."""
import random
import struct
from pathlib import Path


def make(path: Path, *, messages: int, blocks_each: int = 3, block: int = 8192, folders: int = 5, seed: int = 1, tail: int = 0, inner: bool = True, scatter: float = 1.0) -> dict:
    """{message nid: [places of its blocks]}. Every message has a body of blocks_each blocks behind an XBLOCK, scattered over
    that share of the file. The messages of a folder were written one after the other."""
    rnd, step = random.Random(seed), block + 64
    count = messages * (blocks_each + inner) + folders
    slots = [0] * count
    for at, i in enumerate(sorted(range(count), key=lambda i: i + rnd.random() * count * scatter)):
        slots[i] = at
    base, bbt, nbt, parts, k = 0x4000, [], [], {}, 0

    def new(size: int, is_inner: bool) -> tuple[int, int]:
        nonlocal k
        bid, at = (k + 1) * 4 + (2 if is_inner else 0), base + slots[k] * step
        k += 1
        bbt.append((bid, at, size))
        return bid, at
    with open(path, "wb") as f:
        fids = [0x122] + [((i + 0x400) << 5) | 2 for i in range(1, folders)]
        for i, nid in enumerate(fids):
            nbt.append((nid, new(200, False)[0], 0, 0x122 if i else 0x122))
        for m in range(messages):
            body = [new(block - 16, False) for _ in range(blocks_each)]
            nid = ((m + 0x10000) << 5) | 4
            bid = body[0][0]
            if inner:
                bid, at = new(8 + 8 * blocks_each, True)
                f.seek(at)
                f.write(struct.pack("<BBHI", 1, 1, blocks_each, 0) + b"".join(struct.pack("<Q", b) for b, _ in body))
            nbt.append((nid, bid, 0, fids[m * folders // messages]))
            parts[nid] = [a for _, a in body]
        at = -(-(base + count * step) // 512) * 512

        def tree(rows: list[bytes], keys: list[int], size: int, kind: int) -> int:
            nonlocal at
            level = 0
            while True:
                per, pages = 488 // size, []
                for i in range(0, max(1, len(rows)), per):
                    part = rows[i:i + per]
                    f.seek(at)
                    f.write(b"".join(part).ljust(488, b"\0") + bytes([len(part), per, size, level]) + bytes(4) + bytes([kind, kind]) + bytes(14))
                    pages.append((keys[i] if keys else 0, at))
                    at += 512
                if len(pages) == 1:
                    return pages[0][1]
                rows, keys, size, level = [struct.pack("<QQQ", key, 0, a) for key, a in pages], [key for key, _ in pages], 24, level + 1
        nbt.sort()
        bbt.sort()
        n = tree([struct.pack("<QQQII", a, b, c, d, 0) for a, b, c, d in nbt], [x[0] for x in nbt], 32, 0x81)
        b = tree([struct.pack("<QQHHI", a, p, s, 2, 0) for a, p, s in bbt], [x[0] for x in bbt], 24, 0x80)
        head = bytearray(564)
        head[:4], head[8:10] = b"!BDN", b"SM"
        struct.pack_into("<H", head, 10, 23)
        struct.pack_into("<Q", head, 224, n)
        struct.pack_into("<Q", head, 240, b)
        f.seek(0)
        f.write(head)
        f.truncate(at + tail)
    return parts
