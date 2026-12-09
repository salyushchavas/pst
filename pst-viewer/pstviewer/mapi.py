"""MAPI property access on top of pypff record sets.

pypff exposes raw property entries but does not resolve named properties
(categories, meeting location, contact e-mail ...). We decode the name-to-ID
map ourselves, following [MS-PST] 2.4.7.
"""

from __future__ import annotations

import codecs
import re
import struct
import uuid
from calendar import monthrange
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

    def binaries(self, prop_id) -> list[bytes]:
        """Multi-value binary property (PtypMultipleBinary): count, offsets, then the values."""
        data = self.raw(prop_id)
        if not data or len(data) < 4 or self.vtype(prop_id) != PT_MV_BINARY:
            return []
        return split_multi_binary(data)

    def body_text(self, prop_id, *fallback_codecs: str | None) -> str:
        """A long text property (such as the plain text body), decoded with the message code page.
        Unlike str() it keeps everything after an embedded NUL character."""
        e = self._entry(prop_id)
        if e is None:
            return ""
        try:
            data = e.data
        except Exception:
            return ""
        if not data:
            return ""
        if e.value_type == PT_UNICODE:
            if len(data) % 2:
                data = data[:-1]
            return data.decode("utf-16-le", errors="replace").replace("\x00", "")
        if e.value_type == PT_STRING8:
            return decode_bytes(data.rstrip(b"\x00"), self.codepage, *fallback_codecs, "cp1252").replace("\x00", "")
        return ""


PT_MV_BINARY = 0x1102


def split_multi_binary(data: bytes) -> list[bytes]:
    try:
        (count,) = struct.unpack_from("<I", data, 0)
        if count == 0 or 4 + count * 4 > len(data):
            return []
        offsets = list(struct.unpack_from(f"<{count}I", data, 4))
    except struct.error:
        return []
    out = []
    for i, start in enumerate(offsets):
        end = offsets[i + 1] if i + 1 < count else len(data)
        if start > len(data) or end < start:
            out.append(b"")
            continue
        out.append(data[start:end])
    return out


# ---------------------------------------------------------------------- address book entry IDs
ONE_OFF_PROVIDER = bytes.fromhex("812b1fa4bea310199d6e00dd010f5402")
WRAPPED_PROVIDER = bytes.fromhex("c091add3519dcf11a4a900aa0047faa4")


def parse_one_off(entry: bytes) -> tuple[str, str, str] | None:
    """One-off EntryID [MS-OXCDATA 2.2.5.1] -> (display name, address type, address)."""
    if len(entry) < 24 or entry[4:20] != ONE_OFF_PROVIDER:
        return None
    unicode = bool(entry[23] & 0x80)
    body = entry[24:]
    if unicode:
        if len(body) % 2:
            body = body[:-1]
        parts = body.decode("utf-16-le", errors="replace").split("\x00")
    else:
        parts = decode_bytes(body, "cp1252").split("\x00")
    parts += ["", "", ""]
    return parts[0].strip(), parts[1].strip(), parts[2].strip()


def wrapped_entry_nid(entry: bytes) -> int | None:
    """WrappedEntryId of a distribution list member [MS-OXOCNTC 2.2.1.2.6] that points to a
    contact or list in the same PST: return its node id (None for other kinds)."""
    if len(entry) < 21 or entry[4:20] != WRAPPED_PROVIDER:
        return None
    inner = entry[21:]
    if len(inner) == 24:            # PST message EntryID: flags, store record key, node id
        return int.from_bytes(inner[20:24], "little")
    return None


def wrapped_inner_one_off(entry: bytes) -> tuple[str, str, str] | None:
    if len(entry) < 21 or entry[4:20] != WRAPPED_PROVIDER:
        return None
    return parse_one_off(entry[21:])


# ---------------------------------------------------------------------- time zones
_MINUTES_EPOCH = datetime(1601, 1, 1)
_DESC_OFFSET = re.compile(r"\((?:UTC|GMT)\s*(?:([+-])\s*(\d{1,2})(?::?(\d{2}))?)?\)", re.I)


def minutes_to_datetime(minutes: int) -> datetime | None:
    """Minutes since 1601-01-01 (as used in recurrence blobs) -> naive datetime."""
    try:
        dt = _MINUTES_EPOCH + timedelta(minutes=int(minutes))
    except (OverflowError, ValueError):
        return None
    return dt if 1601 < dt.year < 4500 else None


def _transition(st: tuple, year: int) -> datetime | None:
    """SYSTEMTIME of a daylight-saving change (month, day of week, week of month) in a given year."""
    w_year, month, dow, day, hour, minute, second, _ms = st
    if not month or not 1 <= month <= 12:
        return None
    try:
        if w_year:  # an absolute date
            return datetime(year, month, max(1, min(day, monthrange(year, month)[1])),
                            min(hour, 23), min(minute, 59), min(second, 59))
        first = datetime(year, month, 1)
        target = (dow - 1) % 7  # Windows: 0 = Sunday; Python: 0 = Monday
        d = 1 + (target - first.weekday()) % 7 + (max(1, min(day, 5)) - 1) * 7
        last = monthrange(year, month)[1]
        while d > last:
            d -= 7
        return datetime(year, month, d, min(hour, 23), min(minute, 59), min(second, 59))
    except ValueError:
        return None


class TimeZone:
    """A Windows time zone as stored with appointments (TZDEFINITION or TZSTRUCT)."""

    def __init__(self, rules: list[dict], name: str = ""):
        self.rules = sorted(rules, key=lambda r: r.get("year", 0)) or [
            {"year": 0, "bias": 0, "std_bias": 0, "dst_bias": 0, "std": [0] * 8, "dst": [0] * 8}]
        self.name = name

    # -- parsing ----------------------------------------------------------
    @classmethod
    def from_definition(cls, data: bytes | None) -> "TimeZone | None":
        """PidLidAppointmentTimeZoneDefinition* [MS-OXOCAL 2.2.1.41]."""
        if not data or len(data) < 10:
            return None
        try:
            major, _minor, cb_header, _res, cch = struct.unpack_from("<BBHHH", data, 0)
            if major != 2:
                return None
            name = data[8:8 + 2 * cch].decode("utf-16-le", "replace").strip("\x00 ")
            (n_rules,) = struct.unpack_from("<H", data, 8 + 2 * cch)
            off = 4 + cb_header
            rules = []
            for _ in range(min(n_rules, 1024)):
                if off + 66 > len(data):
                    break
                _rmaj, _rmin, _rres, flags, year = struct.unpack_from("<BBHHH", data, off)
                bias, std_bias, dst_bias = struct.unpack_from("<iii", data, off + 22)
                std = list(struct.unpack_from("<8H", data, off + 34))
                dst = list(struct.unpack_from("<8H", data, off + 50))
                rules.append({"year": year, "bias": bias, "std_bias": std_bias, "dst_bias": dst_bias,
                              "std": std, "dst": dst, "flags": flags})
                off += 66
        except struct.error:
            return None
        return cls(rules, name) if rules else None

    @classmethod
    def from_struct(cls, data: bytes | None, name: str = "") -> "TimeZone | None":
        """PidLidTimeZoneStruct [MS-OXOCAL 2.2.1.39]."""
        if not data or len(data) < 48:
            return None
        try:
            bias, std_bias, dst_bias = struct.unpack_from("<iii", data, 0)
            std = list(struct.unpack_from("<8H", data, 14))
            dst = list(struct.unpack_from("<8H", data, 32))
        except struct.error:
            return None
        if not -24 * 60 < bias < 24 * 60:
            return None
        return cls([{"year": 0, "bias": bias, "std_bias": std_bias, "dst_bias": dst_bias, "std": std, "dst": dst}], name)

    @classmethod
    def from_description(cls, text: str | None) -> "TimeZone | None":
        """"(UTC-07:00) Mountain Time (US & Canada)" -> a fixed offset (no daylight saving)."""
        m = _DESC_OFFSET.search(text or "")
        if not m:
            return None
        minutes = 0
        if m.group(1):
            minutes = int(m.group(2)) * 60 + int(m.group(3) or 0)
            if m.group(1) == "-":
                minutes = -minutes
        return cls([{"year": 0, "bias": -minutes, "std_bias": 0, "dst_bias": 0, "std": [0] * 8, "dst": [0] * 8}],
                   (text or "").strip())

    @classmethod
    def from_dict(cls, d: dict | None) -> "TimeZone | None":
        if not d or not d.get("rules"):
            return None
        return cls(d["rules"], d.get("name", ""))

    def to_dict(self) -> dict:
        return {"name": self.name, "rules": self.rules}

    # -- conversion -------------------------------------------------------
    def rule_for(self, year: int) -> dict:
        chosen = self.rules[0]
        for r in self.rules:
            if r.get("year", 0) <= year:
                chosen = r
        return chosen

    def has_dst(self, year: int) -> bool:
        r = self.rule_for(year)
        return bool(r["std"][1] and r["dst"][1])

    def utc_offset(self, utc: datetime) -> int:
        """Minutes to add to a UTC time to get local time."""
        utc = utc.replace(tzinfo=None)
        r = self.rule_for(utc.year)
        std_off = -(r["bias"] + r["std_bias"])
        dst_off = -(r["bias"] + r["dst_bias"])
        if not (r["std"][1] and r["dst"][1]):
            return std_off
        year = (utc + timedelta(minutes=std_off)).year
        r = self.rule_for(year)
        std_off = -(r["bias"] + r["std_bias"])
        dst_off = -(r["bias"] + r["dst_bias"])
        dst_start = _transition(tuple(r["dst"]), year)
        std_start = _transition(tuple(r["std"]), year)
        if dst_start is None or std_start is None:
            return std_off
        dst_start_utc = dst_start - timedelta(minutes=std_off)
        std_start_utc = std_start - timedelta(minutes=dst_off)
        if dst_start_utc < std_start_utc:
            in_dst = dst_start_utc <= utc < std_start_utc
        else:
            in_dst = not (std_start_utc <= utc < dst_start_utc)
        return dst_off if in_dst else std_off

    def to_local(self, utc: datetime) -> datetime:
        utc = utc.replace(tzinfo=None)
        return utc + timedelta(minutes=self.utc_offset(utc))

    def to_utc(self, local: datetime) -> datetime:
        local = local.replace(tzinfo=None)
        r = self.rule_for(local.year)
        guess = local + timedelta(minutes=r["bias"] + r["std_bias"])
        return local - timedelta(minutes=self.utc_offset(guess))


def parse_iso(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def date_only(iso: str | None, tz: "TimeZone | None" = None) -> str | None:
    """A UTC time that stands for a calendar day (all-day events, task dates, birthdays) ->
    UTC midnight of the intended day, "YYYY-MM-DDT00:00:00Z".

    The time is first moved into the item's own time zone (when known), then rounded to the
    nearest midnight, so a value that was already stored as a plain date keeps its day."""
    dt = parse_iso(iso)
    if dt is None:
        return iso
    if tz is not None:
        dt = tz.to_local(dt)
    day = (dt + timedelta(hours=12)).date()
    return f"{day.isoformat()}T00:00:00Z"


# ---------------------------------------------------------------------- recurrence
FREQ_DAILY, FREQ_WEEKLY, FREQ_MONTHLY, FREQ_YEARLY = 0x200A, 0x200B, 0x200C, 0x200D
END_BY_DATE, END_AFTER_N, END_NEVER, END_NEVER2 = 0x2021, 0x2022, 0x2023, 0xFFFFFFFF
_DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
_ICS_DAYS = ["SU", "MO", "TU", "WE", "TH", "FR", "SA"]
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"]
_NTH = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "last"}
# Calendars whose day and month numbers are not Gregorian ones [MS-OXOCAL 2.2.1.44.1].
_LUNAR_CALENDARS = {6: "Hijri", 8: "Hebrew lunar", 14: "Japanese lunar", 15: "Chinese lunar",
                    16: "Saka", 17: "Chinese lunar", 18: "Chinese lunar", 19: "Korean lunar",
                    20: "Rokuyou", 21: "Korean lunar", 23: "Um al Qura"}
ARO_SUBJECT, ARO_MEETINGTYPE, ARO_REMINDERDELTA, ARO_REMINDER = 0x0001, 0x0002, 0x0004, 0x0008
ARO_LOCATION, ARO_BUSYSTATUS, ARO_ATTACHMENT, ARO_SUBTYPE, ARO_APPTCOLOR = 0x0010, 0x0020, 0x0040, 0x0080, 0x0100


def fmt_day(d: datetime | None) -> str:
    return f"{d.day} {_MONTHS[d.month - 1]} {d.year}" if d else ""


def _join(words: list[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


class Recurrence:
    """PidLidAppointmentRecur / PidLidTaskRecurrence [MS-OXOCAL 2.2.1.44]."""

    def __init__(self):
        self.freq = self.pattern = self.calendar = self.period = 0
        self.days = 0
        self.day_of_month = 0
        self.nth = 0
        self.end_type = END_NEVER
        self.count = 0
        self.first_dow = 0
        self.deleted: list[int] = []
        self.modified: list[int] = []
        self.start_date = self.end_date = 0
        self.start_offset: int | None = None
        self.end_offset: int | None = None
        self.exceptions: list[dict] = []

    @classmethod
    def parse(cls, data: bytes | None, codepage: str | None = None, appointment: bool = True) -> "Recurrence | None":
        if not data or len(data) < 22:
            return None
        r = cls()
        try:
            _rv, _wv, r.freq, r.pattern, r.calendar = struct.unpack_from("<HHHHH", data, 0)
            if r.freq not in (FREQ_DAILY, FREQ_WEEKLY, FREQ_MONTHLY, FREQ_YEARLY):
                return None
            _first, r.period, _sliding = struct.unpack_from("<III", data, 10)
            o = 22
            if r.pattern == 0:
                pass
            elif r.pattern == 1:
                (r.days,) = struct.unpack_from("<I", data, o)
                o += 4
            elif r.pattern in (2, 4, 0xA, 0xC):
                (r.day_of_month,) = struct.unpack_from("<I", data, o)
                o += 4
            elif r.pattern in (3, 0xB):
                r.days, r.nth = struct.unpack_from("<II", data, o)
                o += 8
            else:
                return None
            r.end_type, r.count, r.first_dow, n_del = struct.unpack_from("<IIII", data, o)
            o += 16
            if n_del * 4 > len(data) - o:
                return None
            r.deleted = list(struct.unpack_from(f"<{n_del}I", data, o))
            o += 4 * n_del
            (n_mod,) = struct.unpack_from("<I", data, o)
            o += 4
            if n_mod * 4 > len(data) - o:
                return None
            r.modified = list(struct.unpack_from(f"<{n_mod}I", data, o))
            o += 4 * n_mod
            r.start_date, r.end_date = struct.unpack_from("<II", data, o)
            o += 8
        except struct.error:
            return None
        if appointment:
            try:
                r._parse_appointment(data, o, codepage)
            except (struct.error, IndexError, ValueError):
                pass  # the pattern itself is fine; changed occurrences are extra detail
        return r

    def _parse_appointment(self, data: bytes, o: int, codepage: str | None) -> None:
        _rv2, wv2, self.start_offset, self.end_offset = struct.unpack_from("<IIII", data, o)
        o += 16
        (n_ex,) = struct.unpack_from("<H", data, o)
        o += 2
        excs = []
        for _ in range(n_ex):
            start, end, orig, flags = struct.unpack_from("<IIIH", data, o)
            o += 14
            ex = {"start": start, "end": end, "original": orig, "flags": flags}
            if flags & ARO_SUBJECT:
                _l1, l2 = struct.unpack_from("<HH", data, o)
                o += 4
                ex["subject"] = decode_bytes(data[o:o + l2], codepage, "cp1252")
                o += l2
            for flag in (ARO_MEETINGTYPE, ARO_REMINDERDELTA, ARO_REMINDER):
                if flags & flag:
                    o += 4
            if flags & ARO_LOCATION:
                _l1, l2 = struct.unpack_from("<HH", data, o)
                o += 4
                ex["location"] = decode_bytes(data[o:o + l2], codepage, "cp1252")
                o += l2
            if flags & ARO_BUSYSTATUS:
                o += 4
            if flags & ARO_ATTACHMENT:
                o += 4
            if flags & ARO_SUBTYPE:
                (ex["all_day"],) = struct.unpack_from("<I", data, o)
                o += 4
            if flags & ARO_APPTCOLOR:
                o += 4
            excs.append(ex)
        self.exceptions = excs
        # ReservedBlock1, then the ExtendedException array with Unicode subjects and locations
        (res1,) = struct.unpack_from("<I", data, o)
        o += 4 + res1
        for ex in excs:
            if wv2 >= 0x3009:
                (ch,) = struct.unpack_from("<I", data, o)
                o += 4 + ch
            (ee1,) = struct.unpack_from("<I", data, o)
            o += 4 + ee1
            if ex["flags"] & (ARO_SUBJECT | ARO_LOCATION):
                o += 12
                if ex["flags"] & ARO_SUBJECT:
                    (n,) = struct.unpack_from("<H", data, o)
                    o += 2
                    ex["subject"] = data[o:o + 2 * n].decode("utf-16-le", "replace")
                    o += 2 * n
                if ex["flags"] & ARO_LOCATION:
                    (n,) = struct.unpack_from("<H", data, o)
                    o += 2
                    ex["location"] = data[o:o + 2 * n].decode("utf-16-le", "replace")
                    o += 2 * n
                (ee2,) = struct.unpack_from("<I", data, o)
                o += 4 + ee2

    # -- helpers ----------------------------------------------------------
    @property
    def lunar(self) -> str | None:
        return _LUNAR_CALENDARS.get(self.calendar) or ({0xA: "Hijri", 0xB: "Hijri", 0xC: "Hijri"}.get(self.pattern))

    def first_day(self) -> datetime | None:
        return minutes_to_datetime(self.start_date)

    def last_day(self) -> datetime | None:
        if self.end_type != END_BY_DATE:
            return None
        return minutes_to_datetime(self.end_date)

    def _day_list(self) -> list[int]:
        order = [(self.first_dow + k) % 7 for k in range(7)] if 0 <= self.first_dow < 7 else list(range(7))
        return [d for d in order if self.days & (1 << d)]

    def _day_group(self) -> str:
        if self.days == 0x7F:
            return "day"
        if self.days == 0x3E:
            return "weekday"
        if self.days == 0x41:
            return "weekend day"
        return _join([_DAY_NAMES[d] for d in self._day_list()])

    # -- readable text ----------------------------------------------------
    def describe(self) -> str:
        start = self.first_day()
        if self.lunar:
            every = {FREQ_DAILY: "day", FREQ_WEEKLY: "week", FREQ_MONTHLY: "month", FREQ_YEARLY: "year"}[self.freq]
            text = f"Every {every} by the {self.lunar} calendar"
        elif self.freq == FREQ_DAILY and self.pattern == 1:
            text = "Every weekday" if self.days == 0x3E else f"Every week on {self._day_group()}"
        elif self.freq == FREQ_DAILY:
            n = max(1, round(self.period / 1440)) if self.period else 1
            text = "Every day" if n == 1 else f"Every {n} days"
        elif self.freq == FREQ_WEEKLY:
            n = max(1, self.period)
            text = ("Every week" if n == 1 else f"Every {n} weeks") + (f" on {self._day_group()}" if self.days else "")
        else:
            months = max(1, self.period)
            if self.freq == FREQ_YEARLY:
                years = max(1, months // 12)
                head = "Every year" if years == 1 else f"Every {years} years"
                month = _MONTHS[start.month - 1] if start else ""
                if self.pattern in (3, 0xB):
                    text = f"{head} on the {_NTH.get(self.nth, 'last')} {self._day_group()} of {month}"
                elif self.pattern == 4:
                    text = f"{head} on the last day of {month}"
                else:
                    text = f"{head} on {self.day_of_month} {month}"
            else:
                head = "Every month" if months == 1 else f"Every {months} months"
                if self.pattern in (3, 0xB):
                    text = f"{head} on the {_NTH.get(self.nth, 'last')} {self._day_group()}"
                elif self.pattern == 4:
                    text = f"{head} on the last day"
                else:
                    text = f"{head} on day {self.day_of_month}"
        if self.end_type == END_BY_DATE and self.last_day():
            text += f", until {fmt_day(self.last_day())}"
        elif self.end_type == END_AFTER_N and self.count:
            text += ", once" if self.count == 1 else f", {self.count} times"
        return text

    # -- iCalendar --------------------------------------------------------
    def rrule(self, until: str | None = None) -> str | None:
        """RRULE value (RFC 5545), or None when it cannot be expressed (non-Gregorian calendars)."""
        if self.lunar:
            return None
        start = self.first_day()
        parts: list[str] = []
        byday = ",".join(_ICS_DAYS[d] for d in self._day_list())
        if self.freq == FREQ_DAILY and self.pattern == 1:
            parts = ["FREQ=WEEKLY", f"BYDAY={byday or 'MO,TU,WE,TH,FR'}"]
        elif self.freq == FREQ_DAILY:
            n = max(1, round(self.period / 1440)) if self.period else 1
            parts = ["FREQ=DAILY"] + ([f"INTERVAL={n}"] if n > 1 else [])
        elif self.freq == FREQ_WEEKLY:
            n = max(1, self.period)
            parts = ["FREQ=WEEKLY"] + ([f"INTERVAL={n}"] if n > 1 else []) + ([f"BYDAY={byday}"] if byday else [])
            if 0 <= self.first_dow < 7:
                parts.append(f"WKST={_ICS_DAYS[self.first_dow]}")
        else:
            if self.freq == FREQ_YEARLY:
                n = max(1, max(1, self.period) // 12)
                parts = ["FREQ=YEARLY"] + ([f"INTERVAL={n}"] if n > 1 else [])
                if start:
                    parts.append(f"BYMONTH={start.month}")
            else:
                n = max(1, self.period)
                parts = ["FREQ=MONTHLY"] + ([f"INTERVAL={n}"] if n > 1 else [])
            if self.pattern in (3, 0xB):
                parts += [f"BYDAY={byday or 'MO'}", f"BYSETPOS={-1 if self.nth >= 5 else max(1, self.nth)}"]
            elif self.pattern == 4 or self.day_of_month >= 31:
                parts.append("BYMONTHDAY=-1")
            elif self.day_of_month >= 29:
                # Outlook moves "day 30" to the last day of shorter months
                parts += ["BYMONTHDAY=" + ",".join(str(d) for d in range(28, self.day_of_month + 1)), "BYSETPOS=-1"]
            else:
                parts.append(f"BYMONTHDAY={max(1, self.day_of_month)}")
        if self.end_type == END_AFTER_N and self.count:
            parts.append(f"COUNT={self.count}")
        elif self.end_type == END_BY_DATE and until:
            parts.append(f"UNTIL={until}")
        return ";".join(parts)

    def cancelled_days(self) -> list[datetime]:
        """Original dates of occurrences that were deleted (not the ones that were only moved or changed)."""
        changed = {minutes_to_datetime(ex["original"]).date() for ex in self.exceptions
                   if minutes_to_datetime(ex["original"])}
        out = []
        for m in self.deleted:
            d = minutes_to_datetime(m)
            if d and d.date() not in changed:
                out.append(d)
        return out
