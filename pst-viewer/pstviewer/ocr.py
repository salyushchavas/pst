"""Optional OCR: the text of a picture, when a `tesseract` program is installed (the Docker image may add it; the
desktop app does not ship one). Without it, pictures and scanned pages are recorded as "image, no OCR available",
never skipped quietly.

The picture's bytes go to tesseract on stdin and its text comes back on stdout: nothing is written to disk. Each
run has a time limit and the picture a size limit; tesseract gets a minimal environment (no API keys) and one
thread. PSTV_OCR=0 turns OCR off even when tesseract is there."""

from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess

MAX_IMAGE_BYTES = 25 * 1024 * 1024     # a bigger picture is not sent to OCR
MAX_PIXELS = 60_000_000                 # nor one with more pixels (a 10,000 x 6,000 scan)
MAX_TEXT = 1_000_000                    # characters kept from one picture
MIN_IMAGE_BYTES = 200                   # a few hundred bytes is a spacer or a bullet, not a page


class OcrError(Exception):
    """code: too_large (picture over the limits), too_slow (time limit), failed (tesseract failed)."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def enabled() -> bool:
    """False when PSTV_OCR turns OCR off."""
    return os.environ.get("PSTV_OCR", "1").strip().lower() not in ("0", "off", "false", "no")


def binary() -> str | None:
    """The tesseract program to run, or None (none on PATH, or OCR turned off)."""
    if not enabled():
        return None
    return shutil.which("tesseract")


def reason_unavailable() -> str:
    """The note recorded for a picture that was not OCR'd: ocr_off (turned off) or no_ocr (no tesseract)."""
    return "ocr_off" if not enabled() else "no_ocr"


def _env() -> dict[str, str]:
    keep = ("PATH", "TESSDATA_PREFIX", "LANG", "LC_ALL", "HOME", "SYSTEMROOT", "TMPDIR")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["OMP_THREAD_LIMIT"] = "1"
    return env


_PNM = re.compile(rb"P[1-6](?:\s+|#[^\n]*\n)+(\d+)(?:\s+|#[^\n]*\n)+(\d+)")


def dimensions(data: bytes) -> tuple[int, int] | None:
    """(width, height) a picture's header states (PNG, JPEG, GIF, BMP, TIFF, WebP, PNM), read without decoding
    it; None when the header cannot be read here. For a TIFF of several pages, the biggest page."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            return struct.unpack(">II", data[16:24])
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", data[6:10])
        if data[:2] == b"BM":
            if struct.unpack("<I", data[14:18])[0] == 12:
                return struct.unpack("<HH", data[18:22])
            w, h = struct.unpack("<ii", data[18:26])
            return abs(w), abs(h)
        if data[:3] == b"\xff\xd8\xff":
            return _jpeg_size(data)
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = data[12:16]
            if kind == b"VP8 ":
                w, h = struct.unpack("<HH", data[26:30])
                return w & 0x3FFF, h & 0x3FFF
            if kind == b"VP8L":
                bits = struct.unpack("<I", data[21:25])[0]
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if kind == b"VP8X":
                return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
            return None
        if data[:4] in (b"II*\x00", b"MM\x00*"):
            return _tiff_size(data)
        m = _PNM.match(data[:512])
        if m:
            return int(m.group(1)), int(m.group(2))
    except (struct.error, ValueError):
        return None
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:                  # fill byte
            i += 1
            continue
        if marker in (0x01, *range(0xD0, 0xDA)):
            i += 2
            continue
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        i += 2 + length
    return None


def _tiff_size(data: bytes) -> tuple[int, int] | None:
    end = "<" if data[:2] == b"II" else ">"
    offset = struct.unpack(end + "I", data[4:8])[0]
    best: tuple[int, int] | None = None
    seen: set[int] = set()
    while offset and offset not in seen and len(seen) < 1000 and offset + 2 <= len(data):
        seen.add(offset)
        count = struct.unpack(end + "H", data[offset:offset + 2])[0]
        size = {}
        for k in range(count):
            at = offset + 2 + 12 * k
            if at + 12 > len(data):
                break
            tag, kind = struct.unpack(end + "HH", data[at:at + 4])
            if tag in (256, 257):
                size[tag] = (struct.unpack(end + "H", data[at + 8:at + 10])[0] if kind == 3
                             else struct.unpack(end + "I", data[at + 8:at + 12])[0])
        if 256 in size and 257 in size and (best is None or size[256] * size[257] > best[0] * best[1]):
            best = (size[256], size[257])
        at = offset + 2 + 12 * count
        offset = struct.unpack(end + "I", data[at:at + 4])[0] if at + 4 <= len(data) else 0
    return best


def image_text(data: bytes, seconds: float, exe: str | None = None) -> str:
    """The text tesseract reads in one picture (PNG, JPEG, GIF, TIFF, BMP, PNM, WebP...). Raises OcrError."""
    exe = exe or binary()
    if not exe:
        raise OcrError("failed")
    if len(data) > MAX_IMAGE_BYTES:
        raise OcrError("too_large")
    size = dimensions(data)
    if size is not None and size[0] * size[1] > MAX_PIXELS:   # a small file can state a huge picture
        raise OcrError("too_large")
    if seconds <= 0:
        raise OcrError("too_slow")
    try:
        done = subprocess.run([exe, "stdin", "stdout"], input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=seconds, env=_env(), check=False)
    except subprocess.TimeoutExpired:
        raise OcrError("too_slow") from None
    except OSError:
        raise OcrError("failed") from None
    if done.returncode != 0:
        raise OcrError("failed")
    return done.stdout[:MAX_TEXT * 4].decode("utf-8", "replace")[:MAX_TEXT]


__all__ = ["MAX_IMAGE_BYTES", "MAX_PIXELS", "MIN_IMAGE_BYTES", "OcrError", "binary", "dimensions", "enabled",
           "image_text", "reason_unavailable"]
