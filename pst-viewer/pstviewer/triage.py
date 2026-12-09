"""Read the PST/OST file header before any parser runs (see MS-PST 2.2.2.6 HEADER)."""

from __future__ import annotations

import os
import struct

MAGIC = b"!BDN"

CRYPT_NAMES = {
    0x00: "none",
    0x01: "compressible",   # fixed byte substitution, no key
    0x02: "high",           # fixed cyclic scrambling, no key
    0x10: "wip",            # Windows Information Protection: real encryption
}


def looks_like_pst(first_bytes: bytes) -> bool:
    return first_bytes[:4] == MAGIC


def inspect(path: str | os.PathLike) -> dict:
    """Return a description of the file and whether it can be opened."""
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        hdr = fh.read(4096)

    info: dict = {"size": size, "ok": False}
    if len(hdr) < 532 or not looks_like_pst(hdr):
        info["reason"] = "not_pst"
        info["message"] = "This is not an Outlook data file (.pst or .ost)."
        return info

    client = hdr[8:10]
    wver = struct.unpack_from("<H", hdr, 10)[0]
    info["kind"] = {b"SM": "PST", b"SO": "OST"}.get(client, "unknown")
    info["version"] = wver

    if wver in (14, 15):
        info["format"] = "ANSI (Outlook 97-2002)"
        crypt = hdr[461]
    elif wver == 23:
        info["format"] = "Unicode (Outlook 2003 and later)"
        crypt = hdr[513]
    elif wver == 36:
        info["format"] = "Unicode, 4K pages (Outlook 2013 and later)"
        crypt = hdr[513]
    elif wver == 37:
        info["format"] = "Unicode (written by Outlook with Windows Information Protection)"
        crypt = hdr[513]
    else:
        info["format"] = f"unknown version {wver}"
        info["reason"] = "unknown_version"
        info["message"] = "This Outlook file version is not recognised."
        return info

    info["encryption"] = CRYPT_NAMES.get(crypt, f"unknown ({crypt:#04x})")

    if wver == 37 or crypt == 0x10:
        info["reason"] = "wip"
        info["message"] = (
            "This file is protected with Windows Information Protection (real encryption). "
            "It can only be opened with Outlook on a computer that still has the original "
            "protection keys. Please ask IT for help."
        )
        return info
    if crypt not in (0x00, 0x01, 0x02):
        info["reason"] = "unknown_encryption"
        info["message"] = "This file uses an encryption type that is not recognised."
        return info

    if wver in (14, 15) and size >= 2_000_000_000:
        info["warning"] = (
            "This old-format file is close to its 2 GB limit, so its end may be damaged. "
            "Some emails might be missing."
        )
    info["ok"] = True
    return info
