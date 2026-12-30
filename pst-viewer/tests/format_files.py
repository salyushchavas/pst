"""Made-up files for the stage 8 format tests: compound files with storages and a mini stream, legacy Word .doc,
Outlook .msg, .eml, zips, OpenDocument text, a scanned PDF and a fake tesseract. All data is invented."""

from __future__ import annotations

import io
import os
import stat
import struct
import zipfile
import zlib
from email.message import EmailMessage
from pathlib import Path

_FREE, _END, _FATSECT, _NONE = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF
SIG = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MINI_CUTOFF = 4096


def compound(tree: dict) -> bytes:
    """A version 3 compound file. tree: {name: bytes (a stream) or dict (a storage)}. Streams under 4096 bytes go to
    the mini stream, like Office writes them; each storage's children are chained through their right sibling."""
    entries: list[dict] = [{"name": "Root Entry", "kind": 5, "children": []}]

    def add(parent: int, node: dict) -> None:
        for name, value in node.items():
            idx = len(entries)
            if isinstance(value, dict):
                entries.append({"name": name, "kind": 1, "children": []})
                entries[parent]["children"].append(idx)
                add(idx, value)
            else:
                entries.append({"name": name, "kind": 2, "data": bytes(value), "children": []})
                entries[parent]["children"].append(idx)

    add(0, tree)
    mini = bytearray()
    minifat: list[int] = []
    big: list[tuple[int, bytes]] = []
    for i, e in enumerate(entries):
        if e["kind"] != 2:
            continue
        d = e["data"]
        if len(d) < MINI_CUTOFF:
            if not d:
                e["start"] = _END
                continue
            n = -(-len(d) // 64)
            e["start"] = len(minifat)
            minifat += [len(minifat) + k + 1 for k in range(n - 1)] + [_END]
            mini += d + b"\0" * (n * 64 - len(d))
        else:
            big.append((i, d))
    # sectors after the FAT: directory, mini FAT, mini stream, big streams
    sec = 512
    dir_secs = -(-len(entries) * 128 // sec)
    minifat_raw = struct.pack(f"<{len(minifat)}I", *minifat) if minifat else b""
    minifat_secs = -(-len(minifat_raw) // sec)
    mini_secs = -(-len(mini) // sec)
    big_secs = [(-(-len(d) // sec)) for _, d in big]
    data_secs = dir_secs + minifat_secs + mini_secs + sum(big_secs)
    n_fat = 1
    while 128 * n_fat < n_fat + data_secs:
        n_fat += 1
    fat = [_FATSECT] * n_fat
    pos = n_fat

    def chain(k: int) -> int:
        nonlocal pos
        start = pos
        fat.extend([pos + j + 1 for j in range(k - 1)] + [_END])
        pos += k
        return start

    dir_start = chain(dir_secs)
    minifat_start = chain(minifat_secs) if minifat_secs else _END
    mini_start = chain(mini_secs) if mini_secs else _END
    for (i, d), k in zip(big, big_secs):
        entries[i]["start"] = chain(k)
    fat += [_FREE] * (128 * n_fat - len(fat))

    def link(idx: int) -> None:
        kids = entries[idx]["children"]
        entries[idx]["child"] = kids[0] if kids else _NONE
        for a, b in zip(kids, kids[1:] + [None]):
            entries[a]["right"] = b if b is not None else _NONE

    for i in range(len(entries)):
        link(i)
    raw = b""
    for i, e in enumerate(entries):
        name = e["name"].encode("utf-16-le") + b"\0\0"
        if e["kind"] == 5:
            start, size = mini_start, len(mini)
        elif e["kind"] == 2:
            start, size = e.get("start", _END), len(e["data"])
        else:
            start, size = 0, 0
        raw += (name.ljust(64, b"\0") + struct.pack("<HBB", len(name), e["kind"], 1)
                + struct.pack("<III", _NONE, e.get("right", _NONE), e.get("child", _NONE)) + b"\0" * 36
                + struct.pack("<IQ", start, size))
    raw += (b"\0" * 68 + struct.pack("<III", _NONE, _NONE, _NONE) + b"\0" * 48) * (dir_secs * 4 - len(entries))
    header = (SIG + b"\0" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6
              + struct.pack("<IIIIIIIII", 0, n_fat, dir_start, 0, MINI_CUTOFF, minifat_start, minifat_secs, _END, 0)
              + struct.pack("<109I", *(list(range(n_fat)) + [_FREE] * (109 - n_fat))))
    pad = lambda b: b + b"\0" * (-len(b) % sec)       # noqa: E731
    body = (struct.pack(f"<{len(fat)}I", *fat) + raw + pad(minifat_raw) + pad(bytes(mini))
            + b"".join(pad(d) for _, d in big))
    return header + body


# ------------------------------------------------------------------------------------------------ legacy Word

def make_doc(pieces: list[tuple[str, bool]], *, encrypted: bool = False, nfib: int = 0x00C1) -> bytes:
    """A Word 97-2003 .doc: the text in pieces (text, 8-bit). Word marks: \\r paragraph, \\x07 cell end
    (\\x07\\x07 row end), \\x13 code \\x14 result \\x15 for a field."""
    text_at = 0x800
    body = b""
    plc_cps = [0]
    pcds = b""
    for text, eight_bit in pieces:
        data = text.encode("cp1252") if eight_bit else text.encode("utf-16-le")
        offset = text_at + len(body)
        fc = (offset * 2) | 0x40000000 if eight_bit else offset
        pcds += struct.pack("<HIH", 0, fc, 0)
        plc_cps.append(plc_cps[-1] + len(text))
        body += data
    plc = struct.pack(f"<{len(plc_cps)}i", *plc_cps) + pcds
    clx = b"\x01" + struct.pack("<H", 2) + b"\0\0" + b"\x02" + struct.pack("<I", len(plc)) + plc
    table = b"\0" * 16 + clx
    fib = bytearray(text_at)
    struct.pack_into("<HH", fib, 0, 0xA5EC, nfib)
    struct.pack_into("<H", fib, 0x0A, 0x0200 | (0x0100 if encrypted else 0))
    struct.pack_into("<II", fib, 0x1A2, 16, len(clx))
    word = bytes(fib) + body
    return compound({"WordDocument": word, "1Table": table, "\x05SummaryInformation": b"\0" * 64})


# ------------------------------------------------------------------------------------------------ Outlook .msg

def _u(s: str) -> bytes:
    return s.encode("utf-16-le")


def _props(header: int, values: dict[int, int]) -> bytes:
    return b"\0" * header + b"".join(struct.pack("<IIQ", tag, 6, v) for tag, v in values.items())


def msg_storage(subject: str, sender: str, address: str, to: str, body: str, attachments: list[dict],
                header: int = 32) -> dict:
    """The streams of one message (header 32 for a .msg file, 24 for an attached message). attachments: dicts
    with name and data (a file) or msg (an attached message's storage)."""
    node: dict = {
        "__properties_version1.0": _props(header, {0x00390040: 133_500_000_000_000_000}),
        "__substg1.0_0037001F": _u(subject), "__substg1.0_0C1A001F": _u(sender),
        "__substg1.0_5D01001F": _u(address), "__substg1.0_0E04001F": _u(to), "__substg1.0_1000001F": _u(body),
    }
    for n, a in enumerate(attachments):
        att: dict = {"__substg1.0_3707001F": _u(a["name"])}
        if "msg" in a:
            att["__properties_version1.0"] = _props(8, {0x37050003: 5})
            att["__substg1.0_3701000D"] = a["msg"]
        else:
            att["__properties_version1.0"] = _props(8, {0x37050003: 1})
            att["__substg1.0_37010102"] = a["data"]
        node[f"__attach_version1.0_#{n:08X}"] = att
    return node


def make_msg(**kw) -> bytes:
    return compound(msg_storage(**kw))


# ------------------------------------------------------------------------------------------------ .eml

def make_eml(subject: str, body: str, attachments: list[tuple[str, bytes, str]],
             inner: EmailMessage | None = None) -> bytes:
    m = EmailMessage()
    m["From"] = "Kavya Raghunathan <kavya@northwind.example>"
    m["To"] = "Ravi Kumar <ravi@contoso.example>"
    m["Subject"] = subject
    m["Date"] = "Mon, 03 Jun 2024 09:30:00 +0000"
    m.set_content(body)
    for name, data, mime in attachments:
        maintype, subtype = mime.split("/")
        m.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    if inner is not None:
        m.add_attachment(inner, filename="forwarded.eml")
    return m.as_bytes()


# ------------------------------------------------------------------------------------------------ zips, ODF

def make_zip(members: dict[str, bytes], *, compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compress) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def make_docx(body_xml: str, media: dict[str, bytes] | None = None) -> bytes:
    doc = ('<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           f"<w:body>{body_xml}</w:body></w:document>")
    members = {"[Content_Types].xml": "<Types/>", "word/document.xml": doc}
    for name, data in (media or {}).items():
        members[f"word/media/{name}"] = data
    return make_zip({k: v.encode() if isinstance(v, str) else v for k, v in members.items()})


_ODF_NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
           'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
           'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
           'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"')


def make_odf(body: str, mime: str = "application/vnd.oasis.opendocument.text") -> bytes:
    content = f'<?xml version="1.0"?><office:document-content {_ODF_NS}><office:body>{body}</office:body>' \
              "</office:document-content>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), mime)
        z.writestr("content.xml", content)
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ pictures, PDF

def png_bytes(w: int = 40, h: int = 40) -> bytes:
    """A real (gray) PNG, big enough to be sent to OCR."""
    raw = b"".join(b"\0" + bytes((x * 7 + y * 3) % 256 for x in range(w)) for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def scanned_pdf(pages: int = 1, w: int = 64, h: int = 64) -> bytes:
    """A PDF whose pages are only a gray picture each (raw pixels, FlateDecode), with no text layer."""
    objs: list[bytes] = []
    kids = []
    pixels = zlib.compress(bytes((x + y) % 256 for y in range(h) for x in range(w)))
    for p in range(pages):
        img_id, content_id, page_id = 3 + 3 * p, 4 + 3 * p, 5 + 3 * p
        kids.append(page_id)
        objs.append((f"{img_id} 0 obj\n<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace "
                     f"/DeviceGray /BitsPerComponent 8 /Filter /FlateDecode /Length {len(pixels)} >>\nstream\n")
                    .encode() + pixels + b"\nendstream\nendobj\n")
        draw = f"q {w} 0 0 {h} 0 0 cm /Im0 Do Q".encode()
        objs.append(f"{content_id} 0 obj\n<< /Length {len(draw)} >>\nstream\n".encode() + draw
                    + b"\nendstream\nendobj\n")
        objs.append((f"{page_id} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}] /Contents "
                     f"{content_id} 0 R /Resources << /XObject << /Im0 {img_id} 0 R >> >> >>\nendobj\n").encode())
    head = [b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
            (f"2 0 obj\n<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {pages} >>\nendobj\n")
            .encode()]
    allobjs = head + objs
    out = b"%PDF-1.4\n"
    offsets = []
    for o in allobjs:
        offsets.append(len(out))
        out += o
    xref = len(out)
    out += f"xref\n0 {len(allobjs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer\n<< /Size {len(allobjs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def mixed_pdf(pages: list, w: int = 600, h: int = 800, shown: float = 1.0) -> bytes:
    """A PDF whose pages are text (a str, drawn in Helvetica), a scanned picture only (None: w x h gray pixels,
    large enough to count as a scan), text typed over such a picture ((text,)) or blank (""). shown: how large the picture is drawn.
    Made-up text only."""
    objs: dict[int, bytes] = {3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}
    kids = []
    pixels = zlib.compress(bytes(w * h))
    nxt = 4
    for text in pages:
        page_id, content_id, img_id = nxt, nxt + 1, nxt + 2
        nxt += 3
        kids.append(page_id)
        over = text[0] if isinstance(text, tuple) else ""
        if text is None or over:
            objs[img_id] = (f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceGray "
                            f"/BitsPerComponent 8 /Filter /FlateDecode /Length {len(pixels)} >>\nstream\n").encode() \
                + pixels + b"\nendstream"
            draw = f"q {w * shown:g} 0 0 {h * shown:g} 0 0 cm /Im0 Do Q".encode()
            if over:
                draw += f" BT /F1 12 Tf 72 740 Td ({over}) Tj ET".encode()
            res = f"<< /XObject << /Im0 {img_id} 0 R >> /Font << /F1 3 0 R >> >>"
        else:
            draw = f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET".encode() if text else b""
            res = "<< /Font << /F1 3 0 R >> >>"
        objs[content_id] = f"<< /Length {len(draw)} >>\nstream\n".encode() + draw + b"\nendstream"
        objs[page_id] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R "
                         f"/Resources {res} >>").encode()
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[2] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    out = b"%PDF-1.4\n"
    offsets = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += f"{num} 0 obj\n".encode() + objs[num] + b"\nendobj\n"
    size = max(objs) + 1
    xref = len(out)
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    out += b"".join((f"{offsets[n]:010d} 00000 n \n" if n in offsets else "0000000000 65535 f \n").encode()
                    for n in range(1, size))
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def fake_tesseract(folder: Path, script: str) -> Path:
    """A fake `tesseract` program (a shell script) in folder; script is its body. It reads the picture on stdin
    like the real one is called (tesseract stdin stdout)."""
    if os.name == "nt":
        import pytest
        pytest.skip("a shell script stands in for tesseract")
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / "tesseract"
    exe.write_text("#!/bin/sh\n" + script + "\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


def path_with(folder: Path) -> str:
    return f"{folder}{os.pathsep}/usr/bin{os.pathsep}/bin"
