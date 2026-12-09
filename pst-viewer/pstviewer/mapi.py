"""MAPI property access on top of pypff record sets.

pypff exposes raw property entries but does not resolve named properties
(categories, meeting location, contact e-mail ...). We decode the name-to-ID
map ourselves, following [MS-PST] 2.4.7.
"""

from __future__ import annotations

import codecs
import struct
import uuid
from datetime import datetime, timedelta, timezone

# Property value types
PT_SHORT = 0x0002
PT_LONG = 0x0003
PT_DOUBLE = 0x0005
PT_BOOLEAN = 0x000B
PT_I8 = 0x0014
PT_STRING8 = 0x001E
PT_UNICODE = 0x001F
PT_SYSTIME = 0x0040
PT_BINARY = 0x0102
PT_MV_STRING8 = 0x101E
PT_MV_UNICODE = 0x101F

# Property sets (GUIDs)
PS_MAPI = "00020328-0000-0000-c000-000000000046"
PS_PUBLIC_STRINGS = "00020329-0000-0000-c000-000000000046"
PSETID_APPOINTMENT = "00062002-0000-0000-c000-000000000046"
PSETID_TASK = "00062003-0000-0000-c000-000000000046"
PSETID_ADDRESS = "00062004-0000-0000-c000-000000000046"
PSETID_COMMON = "00062008-0000-0000-c000-000000000046"
PSETID_NOTE = "0006200e-0000-0000-c000-000000000046"

# Windows code page number -> Python codec name
_CODEPAGES = {
    65001: "utf-8", 1200: "utf-16-le", 1201: "utf-16-be", 20127: "ascii", 28591: "latin-1",
    28592: "iso8859-2", 28593: "iso8859-3", 28594: "iso8859-4", 28595: "iso8859-5",
    28596: "iso8859-6", 28597: "iso8859-7", 28598: "iso8859-8", 28599: "iso8859-9",
    28603: "iso8859-13", 28605: "iso8859-15", 20866: "koi8-r", 21866: "koi8-u",
    50220: "iso2022-jp", 50221: "iso2022-jp", 50222: "iso2022-jp", 51932: "euc-jp",
    932: "cp932", 936: "gbk", 949: "cp949", 950: "big5", 54936: "gb18030", 52936: "hz",
    51949: "euc-kr", 65000: "utf-7", 874: "cp874", 10000: "mac-roman",
}


def codec_for(codepage) -> str | None:
    """Python codec name for a Windows code page number (or None)."""
    if codepage is None:
        return None
    if isinstance(codepage, (bytes, str)):
        name = codepage.decode() if isinstance(codepage, bytes) else codepage
        try:
            return codecs.lookup(name).name
        except LookupError:
            return None
    try:
        cp = int(codepage)
    except (TypeError, ValueError):
        return None
    name = _CODEPAGES.get(cp) or f"cp{cp}"
    try:
        return codecs.lookup(name).name
    except LookupError:
        return None


def decode_bytes(data: bytes, *codecs_to_try: str | None) -> str:
    for c in codecs_to_try:
        if not c:
            continue
        try:
            return data.decode(c)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("cp1252", errors="replace")


_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)


def filetime_to_iso(ticks: int) -> str | None:
    """Windows FILETIME (100 ns since 1601) -> ISO 8601 UTC string, or None if unset/out of range."""
    if ticks <= 0 or ticks >= 0x7FFF_FFFF_FFFF_FFFF:
        return None
    try:
        dt = _EPOCH + timedelta(microseconds=ticks // 10)
    except OverflowError:
        return None
    if dt.year < 1900 or dt.year > 2200:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class NamedMap:
    """Maps (property set GUID, numeric id or name) -> property id 0x8000+ for one file."""

    def __init__(self, pff_file):
        self.by_key: dict[tuple[str, object], int] = {}
        try:
            item = pff_file.name_to_id_map
            if item is None or item.number_of_record_sets == 0:
                return
            rs = item.get_record_set(0)

            def raw(prop_type: int) -> bytes:
                e = rs.get_entry_by_type(prop_type)
                return (e.data or b"") if e is not None else b""

            guids, entries, strings = raw(0x0002), raw(0x0003), raw(0x0004)
            builtin = {1: PS_MAPI, 2: PS_PUBLIC_STRINGS}
            for off in range(0, len(entries) - 7, 8):
                dw_id, w_guid, prop_idx = struct.unpack_from("<IHH", entries, off)
                is_string = w_guid & 1
                guid_index = w_guid >> 1
                if guid_index >= 3:
                    g = guids[(guid_index - 3) * 16:(guid_index - 2) * 16]
                    if len(g) != 16:
                        continue
                    guid = str(uuid.UUID(bytes_le=g))
                else:
                    guid = builtin.get(guid_index)
                    if guid is None:
                        continue
                if is_string:
                    if dw_id + 4 > len(strings):
                        continue
                    (length,) = struct.unpack_from("<I", strings, dw_id)
                    key: object = strings[dw_id + 4:dw_id + 4 + length].decode("utf-16-le", "replace")
                else:
                    key = dw_id
                self.by_key[(guid, key)] = 0x8000 + prop_idx
        except Exception:  # a damaged map must not stop the whole file
            self.by_key = {}

    def pid(self, guid: str, key) -> int | None:
        return self.by_key.get((guid, key))


class Props:
    """Read MAPI properties of one pypff object (message, attachment, folder, recipient row)."""

    __slots__ = ("entries", "named", "codepage")

    def __init__(self, record_set, named: NamedMap | None = None, codepage: str | None = None):
        self.entries: dict[int, object] = {}
        self.named = named
        if record_set is not None:
            for e in record_set.entries:
                try:
                    self.entries.setdefault(e.entry_type, e)
                except Exception:
                    continue
        self.codepage = codepage
        cp = self.int(0x3FFD)  # PidTagMessageCodepage
        if cp:
            self.codepage = codec_for(cp) or codepage

    @classmethod
    def of(cls, obj, named=None, codepage=None, index: int = 0) -> "Props":
        try:
            rs = obj.get_record_set(index) if obj.number_of_record_sets > index else None
        except Exception:
            rs = None
        return cls(rs, named, codepage)

    # -- raw access -------------------------------------------------------
    def _entry(self, prop_id):
        return self.entries.get(prop_id) if prop_id is not None else None

    def has(self, prop_id) -> bool:
        return self._entry(prop_id) is not None

    def raw(self, prop_id) -> bytes | None:
        e = self._entry(prop_id)
        if e is None:
            return None
        try:
            return e.data
        except Exception:
            return None

    def vtype(self, prop_id) -> int | None:
        e = self._entry(prop_id)
        return e.value_type if e is not None else None

    # -- typed access -----------------------------------------------------
    def str(self, prop_id) -> str:
        e = self._entry(prop_id)
        if e is None:
            return ""
        try:
            data = e.data
        except Exception:
            return ""
        if not data:
            return ""
        vt = e.value_type
        if vt == PT_UNICODE:
            s = data.decode("utf-16-le", errors="replace")
        elif vt == PT_STRING8:
            s = decode_bytes(data, self.codepage, "cp1252")
        else:
            return ""
        return s.split("\x00", 1)[0] if "\x00" in s else s

    def int(self, prop_id) -> int | None:
        data = self.raw(prop_id)
        if not data:
            return None
        vt = self.vtype(prop_id)
        try:
            if vt == PT_SHORT:
                return struct.unpack_from("<h", data)[0]
            if vt == PT_LONG:
                return struct.unpack_from("<i", data)[0]
            if vt == PT_I8:
                return struct.unpack_from("<q", data)[0]
            if vt == PT_BOOLEAN:
                return 1 if data[0] else 0
        except struct.error:
            return None
        return None

    def float(self, prop_id) -> float | None:
        data = self.raw(prop_id)
        if data and self.vtype(prop_id) == PT_DOUBLE and len(data) >= 8:
            return struct.unpack_from("<d", data)[0]
        return None

    def bool(self, prop_id) -> bool:
        return bool(self.int(prop_id))

    def time(self, prop_id) -> str | None:
        data = self.raw(prop_id)
        if not data or len(data) < 8 or self.vtype(prop_id) != PT_SYSTIME:
            return None
        return filetime_to_iso(struct.unpack_from("<q", data)[0])

    def strings(self, prop_id) -> list[str]:
        """Multi-value string property."""
        data = self.raw(prop_id)
        vt = self.vtype(prop_id)
        if not data or len(data) < 4 or vt not in (PT_MV_UNICODE, PT_MV_STRING8):
            return []
        (count,) = struct.unpack_from("<I", data, 0)
        if count == 0 or 4 + count * 4 > len(data):
            return []
        offsets = list(struct.unpack_from(f"<{count}I", data, 4))
        out = []
        for i, start in enumerate(offsets):
            end = offsets[i + 1] if i + 1 < count else len(data)
            chunk = data[start:end]
            if vt == PT_MV_UNICODE:
                s = chunk.decode("utf-16-le", errors="replace")
            else:
                s = decode_bytes(chunk, self.codepage, "cp1252")
            s = s.replace("\x00", "").strip()
            if s:
                out.append(s)
        return out

    # -- named properties -------------------------------------------------
    def npid(self, guid: str, key) -> int | None:
        return self.named.pid(guid, key) if self.named else None

    def nstr(self, guid, key) -> str:
        return self.str(self.npid(guid, key))

    def ntime(self, guid, key) -> str | None:
        return self.time(self.npid(guid, key))

    def nint(self, guid, key) -> int | None:
        return self.int(self.npid(guid, key))

    def nfloat(self, guid, key) -> float | None:
        return self.float(self.npid(guid, key))

    def nstrings(self, guid, key) -> list[str]:
        return self.strings(self.npid(guid, key))
