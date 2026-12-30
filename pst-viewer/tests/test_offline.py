"""The desktop app on a person's own computer: a laptop that sleeps, a browser that puts tabs to sleep, a disk that fills up, a
drive that is pulled out, a damaged file, no internet. Found by using the real download with its internet cut. Made-up data only."""
from __future__ import annotations

import errno
import io
import json
import socket
import struct
import time
import zlib
from pathlib import Path

import pytest

from pstviewer import askagent, askjob, blockcheck, config, extract, llm, presence, search, sessions, store, triage, worker, workfolder
from pstviewer.aitypes import ProviderUnavailable
from pstviewer.ratelimit import Ledger, Limiter
from fake_ai import FakeClock, ScriptedProvider
from test_ask_sessions import env  # noqa: F401  (a fixture)
from test_security import H, site  # noqa: F401  (site is a fixture)
from test_speed7 import _req

HOUR = 3600.0


# ------------------------------------------------------------------------------------------------ a small made-up file
class File:
    """The blocks and the two tables of a PST with its checksums, as [MS-PST] describes them (nothing else of it)."""

    def __init__(self) -> None:
        self.out, self.bbt, self.nbt, self.next, self.at = bytearray(0x1000), [], [], 4, {}

    @staticmethod
    def crc(b: bytes) -> int:
        return zlib.crc32(b, 0xFFFFFFFF) ^ 0xFFFFFFFF

    def block(self, data: bytes, inner: bool = False) -> int:
        bid = self.next | (2 if inner else 0)
        self.next += 4
        place, whole = len(self.out), (len(data) + 16 + 63) // 64 * 64
        x = place ^ bid
        self.out += data + bytes(whole - 16 - len(data)) + struct.pack("<HHIQ", len(data), (x >> 16 ^ x) & 0xFFFF, self.crc(data), bid)
        self.bbt.append((bid, place, len(data)))
        self.at[bid] = place
        return bid

    def several(self, datas: list[bytes]) -> int:
        kids = [self.block(d) for d in datas]
        return self.block(struct.pack("<BBHI", 1, 1, len(kids), sum(map(len, datas))) + b"".join(struct.pack("<Q", k) for k in kids), True)

    def parts(self, rows: list[tuple[int, int, int]]) -> int:
        return self.block(struct.pack("<BBHI", 2, 0, len(rows), 0) + b"".join(struct.pack("<QQQ", *r) for r in rows), True)

    def _page(self, rows: list[bytes], kind: int) -> int:
        size = len(rows[0])
        body = b"".join(rows).ljust(488, b"\0") + bytes([len(rows), 488 // size, size, 0]) + bytes(4)
        self.out += bytes(-len(self.out) % 512)
        place = len(self.out)
        self.out += body + struct.pack("<BBHIQ", kind, kind, 0, self.crc(body), 1)
        return place

    def done(self) -> bytearray:
        nbt = self._page([struct.pack("<QQQII", n, d, s, 0, 0) for n, d, s in sorted(self.nbt)], 0x81)
        bbt = self._page([struct.pack("<QQHHI", b, p, n, 2, 0) for b, p, n in sorted(self.bbt)], 0x80)
        self.out[:4], self.out[10:12] = b"!BDN", struct.pack("<H", 23)
        struct.pack_into("<Q", self.out, 224, nbt)
        struct.pack_into("<Q", self.out, 240, bbt)
        self.pages = nbt, bbt
        return self.out


MAIL, OTHER, FILE_A, FILE_B = 0x200004, 0x200024, 0x8025, 0x8045


@pytest.fixture
def made():
    """An email with its text, a long text in three blocks, two attached files; and another email."""
    f = File()
    f.text = f.block(b"Dear Rhea, the start date is Monday. " * 20)
    f.long = f.several([b"a" * 8000, b"b" * 8000, b"c" * 100])
    f.pdf, f.scan = f.several([b"x" * 8000, b"y" * 500]), f.block(b"z" * 3000)
    below_a, below_b = f.parts([(0x3F, f.pdf, 0)]), f.parts([(0x3F, f.scan, 0)])
    f.nbt.append((MAIL, f.text, f.parts([(0x1F, f.long, 0), (FILE_A, f.block(b"about a"), below_a), (FILE_B, f.block(b"about b"), below_b)])))
    f.nbt.append((OTHER, f.block(b"Another email"), 0))
    f.done()
    return f


def _check(data) -> blockcheck.Blocks:
    return blockcheck.Blocks(io.BytesIO(bytes(data)))


def test_a_sound_email_has_nothing_damaged(made):
    b = _check(made.out)
    assert b.damaged(MAIL) == set() and b.damaged(OTHER) == set() and b.checked > 10 and b.wrong == 0
    assert b.damaged(0x999984) is None          # the file has no such item


@pytest.mark.parametrize("harm", ["a bit", "wiped"])
def test_damage_is_told_of_the_part_it_is_in(made, harm):
    """1 MB wiped inside a file gave an attached file of 0 bytes, and a changed byte a wrong one, without a word."""
    def harmed(bid):
        data, p = bytearray(made.out), made.at[bid]
        if harm == "a bit":
            data[p + 5] ^= 1
        else:
            data[p:p + 64] = bytes(64)
        return _check(data)
    kids = [b for b in sorted(made.at) if not b & 2]
    assert harmed(made.text).damaged(MAIL) == {0}
    assert harmed(made.long).damaged(MAIL) == {0}               # the block that names the parts of a long text
    assert harmed(made.long - 2 - 4).damaged(MAIL) == {0}       # the last of those parts
    assert harmed(made.scan).damaged(MAIL) == {FILE_B}
    assert harmed(made.pdf).damaged(MAIL) == {FILE_A} and harmed(made.pdf - 2 - 4).damaged(MAIL) == {FILE_A}
    assert harmed(made.text).damaged(OTHER) == set()
    assert len(kids) > 6


def test_a_block_that_is_not_there_is_damage(made):
    data = bytearray(made.out)
    data[made.at[made.text] + 768:made.at[made.text] + 832] = bytes(64)          # the end of the block, where its own number stands
    assert _check(data).damaged(MAIL) == {0}
    b = _check(made.out)
    b.f = io.BytesIO(bytes(made.out[:made.at[made.scan] + 100]))                  # the file ends inside it (its tables were read)
    assert blockcheck.Blocks._block(b, made.scan) is None


def test_damaged_tables_and_circles_never_stop_the_reading(made):
    data = bytearray(made.out)
    data[made.pages[1] + 3] ^= 1
    with pytest.raises(blockcheck.CannotTell):
        _check(data)
    b = _check(made.out)
    b.kept.clear()
    b.f = io.BytesIO(bytes(data))
    assert b.damaged(MAIL) == {0}                                # the table of blocks was damaged since: nothing is certain
    f = File()
    loop = f.block(struct.pack("<BBHI", 1, 1, 1, 0) + struct.pack("<Q", 6), True)
    assert loop == 6
    f.nbt.append((MAIL, loop, 0))
    assert _check(f.done()).damaged(MAIL) == {0}                 # it names itself: ends


def test_other_formats_are_said_to_be_not_checked(made):
    for version in (14, 36):
        data = bytearray(made.out)
        data[10:12] = struct.pack("<H", version)
        with pytest.raises(blockcheck.CannotTell):
            _check(data)


# ------------------------------------------------------------------------------------------------ what the reader says of it
def _reader(tmp_path, blocks=None) -> extract.Extractor:
    ex = extract.Extractor(tmp_path / "mail.pst", tmp_path / "work")
    ex.blocks = blocks
    return ex


def _rec(**more) -> dict:
    return {"node_id": MAIL, "details": {}, "attachments": [], **more}


class _Bad:
    def __init__(self, parts):
        self.parts = parts

    def damaged(self, node):
        return self.parts


def test_a_damaged_email_and_file_say_so(tmp_path):
    ex = _reader(tmp_path, _Bad({FILE_B}))
    rec = _rec(attachments=[{"filename": "a.pdf", "node": FILE_A, "note": None}, {"filename": "b.png", "node": FILE_B, "note": None}])
    ex._mark_damage(rec)
    assert rec["damaged"] == 1 and "note" not in rec["details"] and ex.damaged == 1
    assert rec["attachments"][0]["note"] is None and rec["attachments"][1]["note"] == extract.FILE_DAMAGED
    ex = _reader(tmp_path, _Bad({0}))
    rec = _rec(details={"note": "The recipient list of this item is damaged."})
    ex._mark_damage(rec)
    assert rec["damaged"] == 1 and rec["details"]["note"].endswith(extract.ITEM_DAMAGED) and rec["details"]["note"].startswith("The recipient")
    for sound in (set(), None):
        ex = _reader(tmp_path, _Bad(sound))
        rec = _rec(attachments=[{"filename": "a.pdf", "node": FILE_A, "note": None}])
        ex._mark_damage(rec)
        assert "damaged" not in rec and rec["details"] == {} and ex.damaged == 0
    ex = _reader(tmp_path)                  # a format that is not checked: what the reading itself showed still counts
    rec = _rec(attachments=[{"filename": "a.eml", "embedded": {"damaged": 1}}])
    ex._mark_damage(rec)
    assert rec["damaged"] == 1


class _Entry:
    def __init__(self, data: bytes, kind: int):
        self.data, self.value_type = data, kind


class _Attachment:
    """What libpff gives for an attached file: `size` bytes of its content, though the mailbox states `stated`."""
    number_of_record_sets, identifier = 1, FILE_A

    def __init__(self, stated: int, size: int):
        name = "Timesheet_October.pdf".encode("utf-16-le")
        self.entries = [_Entry(struct.pack("<i", 1), 3), _Entry(struct.pack("<i", stated), 3), _Entry(name, 31)]
        for e, prop in zip(self.entries, (0x3705, 0x0E20, 0x3707)):
            e.entry_type = prop
        self.size, self.pos = size, 0

    def get_record_set(self, _i):
        return self

    def seek_offset(self, at, _whence):
        self.pos = at

    def read_buffer(self, n):
        n = min(n, self.size - self.pos)
        self.pos += n
        return b"x" * n


@pytest.mark.parametrize("stated, size, told", [(2_129_973, 0, "Only 0 of about 2,12"), (900_000, 300_000, "Only 300,000 of about "),
                                                (5_300, 5_000, None), (180, 0, None)])
def test_an_attached_file_that_came_out_short_says_so(tmp_path, stated, size, told):
    """libpff gave 0 bytes for a file of 2.1 MB and no error: it looked like an empty file. In 19,925 files of two real mailboxes
    the stated size was at most 200 bytes more than content and details together."""
    ex = _reader(tmp_path)
    ex.file_codepage = None
    att = ex._attachment(_Attachment(stated, size), 0, 0)
    assert att["size"] == size
    if told is None:
        assert att["note"] is None and "damaged" not in att
    else:
        assert att["note"].startswith(told) and att["damaged"] and askagent._short_copy(att["note"])
    assert askagent._short_copy(extract.FILE_DAMAGED) and not askagent._short_copy("A changed occurrence of this recurring event.")


class _Folder:
    def __init__(self, items, after=None):
        self.number_of_sub_messages, self.items, self.after = len(items), items, after

    def get_sub_message(self, i):
        if self.after is not None and i >= self.after:
            raise OSError("pypff: unable to read")
        return self.items[i]


def test_a_drive_that_is_pulled_out_is_not_a_damaged_file(tmp_path, monkeypatch):
    """The rest of the mailbox came out as "could not be read", item by item, and the file as "ready"."""
    source = tmp_path / "mail.pst"
    source.write_bytes(b"!BDN" + bytes(2000))
    ex = _reader(tmp_path)
    ex.db = store.create(tmp_path / "mail.db")
    ex.db.execute("INSERT INTO folders(id,name,path,depth,kind,position) VALUES(1,'Inbox','Inbox',1,'mail',0)")
    monkeypatch.setattr(ex, "_build", lambda item, depth: None)
    ex._read_folder(1, _Folder(range(4), after=2))              # the file is there: two items of it are damaged
    assert ex.unreadable == 2
    source.unlink()
    with pytest.raises(extract.UserFacingError, match="Connect it again"):
        ex._read_folder(1, _Folder(range(4), after=2))
    source.write_bytes(b"")                                     # an empty file in its place is no better
    assert not ex._source_there()


def test_damaged_items_can_be_listed_and_the_ai_is_told(tmp_path):
    db = store.create(tmp_path / "mail.db")
    db.execute("INSERT INTO folders(id,name,path,depth,kind,position) VALUES(1,'Inbox','Inbox',1,'mail',0)")
    for i, bad in ((1, 0), (2, 1), (3, 0)):
        db.execute("INSERT INTO items(id,folder_id,item_type,subject,date,damaged) VALUES(?,1,'mail',?,'2026-01-05T10:00:00Z',?)", (i, f"Mail {i}", bad))
    got = search.list_items(db, {"damaged": "1"})
    assert [r["id"] for r in got["items"]] == [2] and search.list_items(db, {})["total"] == 3
    mb = askagent.Mailbox.__new__(askagent.Mailbox)
    mb.conn, mb.app, mb.opened, mb.texts = db, [], [], []
    mb._showed([1, 3])
    assert mb.app == []
    mb._showed([2, 3])
    assert len(mb.app) == 1 and "#2" in mb.app[0] and "#3" not in mb.app[0] and "missing or wrong" in mb.app[0]


def test_a_file_that_was_not_copied_to_the_end_says_so(tmp_path):
    p = tmp_path / "mail.pst"
    head = bytearray(4096)
    head[:4], head[8:10], head[10:12] = b"!BDN", b"SM", struct.pack("<H", 23)
    struct.pack_into("<Q", head, 184, 8 * 1024 * 1024)
    p.write_bytes(head + bytes(1024 * 1024))
    assert triage.cut_short(triage.inspect(p)).startswith("Only 1.0 of 8.0 MB of this file are here")
    with pytest.raises(extract.UserFacingError, match="Copy it again"):
        extract.Extractor(p, tmp_path / "work").run()
    for stated in (0, 100, len(head) + 1024 * 1024, 1 << 60):           # whole, or a header that says nothing sensible
        struct.pack_into("<Q", head, 184, stated)
        p.write_bytes(head + bytes(1024 * 1024))
        assert triage.cut_short(triage.inspect(p)) == ""


# ------------------------------------------------------------------------------------------------ sleep, silent tabs, long days
@pytest.fixture
def desktop(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "MODE", "local")
    monkeypatch.setattr(config, "MAX_HOURS", 0)
    fresh = presence.Pages()
    monkeypatch.setattr(presence, "pages", fresh)
    monkeypatch.setattr(sessions, "pages", fresh)
    env.pages = fresh
    return env


def test_time_asleep_does_not_count(env):  # noqa: F811
    """A laptop closed for longer than the idle time: the file open on it was deleted the moment it woke up."""
    m, now = env.manager, time.time()
    s, r = env.session(created=now - 11 * HOUR), env.session()
    s.last_seen = now - 5 * HOUR
    r.state, r.started, r.progress_at = "processing", now - 5 * HOUR, now - 5 * HOUR
    r.exports["e1"] = {"proc": None, "format": "html", "created": now - 5 * HOUR}
    m._beat = now - 5 * HOUR + 60                   # the last turn of the loops was a minute after the person's last look
    m._awake()
    m._sweep()
    assert s.id in m.sessions and s.expires_at() == pytest.approx(now + config.IDLE_MINUTES * 60 - 60, abs=5)
    assert s.hard_end() == pytest.approx(s.created + (config.MAX_HOURS + 5) * HOUR, abs=90)
    for t in (r.started, r.progress_at, r.exports["e1"]["created"]):
        assert t == pytest.approx(now - 60, abs=5)
    m._beat = time.time() - 5                       # an ordinary turn moves nothing
    before = s.last_seen
    m._awake()
    assert s.last_seen == before


def test_waking_up_never_puts_a_look_into_the_future(env):  # noqa: F811
    m = env.manager
    s = env.session()
    s.last_seen = time.time()                       # the page asked for something before the loops had their first turn
    m._beat = time.time() - 9 * HOUR
    m._awake()
    assert s.last_seen <= time.time()


def test_a_tab_put_to_sleep_by_the_browser_keeps_its_file(desktop):
    s = desktop.session(created=time.time() - 40 * HOUR)
    s.last_seen = time.time() - 6 * HOUR
    assert s.expires_at() < time.time()             # nobody has it open: gone, as before
    desktop.pages.heard("page-one-1")
    assert desktop.pages.open() and s.expires_at() > time.time()
    desktop.manager._sweep()
    assert s.id in desktop.manager.sessions         # also after more than 12 hours: no hard limit on one's own computer
    desktop.pages.closed("page-one-1")
    assert not desktop.pages.open() and s.expires_at() < time.time()


def test_a_page_silent_for_longer_than_a_day_counts_as_gone(desktop, monkeypatch):
    desktop.pages.heard("page-one-1")
    desktop.pages._heard["page-one-1"] = time.time() - (config.SILENT_HOURS + 1) * HOUR
    assert not desktop.pages.open()
    desktop.pages.slept(5 * HOUR)
    assert desktop.pages.open()                     # five of those hours the computer was asleep
    for bad in (None, "", "short", "x" * 70, "with space in it"):
        desktop.pages.heard(bad)
    assert list(desktop.pages._heard) == ["page-one-1"]
    for i in range(presence.MOST + 50):
        desktop.pages.heard(f"page-{i:06d}")
    assert len(desktop.pages._heard) == presence.MOST


def test_a_page_of_the_desktop_app_says_goodbye(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(presence.pages, "_heard", {})
    c = site(mode="local", host="localhost", addr=("127.0.0.1", 50000), MAX_HOURS=0)
    c.get("/api/sessions", headers={"X-PSTV-Page": "page-one-1"})
    assert not presence.pages.open()                            # only the browser that was started by the app counts
    c.get(f"/start?t={workfolder.make_ticket(config.LAUNCH_KEY)}")
    c.get("/api/sessions", headers={"X-PSTV-Page": "page-one-1"})
    c.get("/api/sessions", headers={"X-PSTV-Page": "page-two-2"})
    assert c.post("/api/bye", headers={"X-PSTV-Page": "page-one-1"}).status_code == 403     # not from another site
    assert c.post("/api/bye", headers={**H, "X-PSTV-Page": "page-one-1"}).json() == {"ok": True}
    assert presence.pages.open()                                # the other tab is still open
    c.post("/api/bye", headers={**H, "X-PSTV-Page": "page-two-2"})
    assert not presence.pages.open()
    assert c.get("/api/config").json()["max_hours"] == 0


def test_the_website_keeps_its_own_times(env):  # noqa: F811
    presence.pages.heard("page-one-1")
    s = env.session(created=time.time() - 2 * HOUR)
    s.last_seen = time.time() - (config.IDLE_MINUTES + 1) * 60
    assert not presence.pages.open() and s.expires_at() < time.time()
    assert s.hard_end() == pytest.approx(s.created + config.MAX_HOURS * HOUR)
    presence.pages.closed("page-one-1")


def test_times_without_a_limit_can_be_sent_to_the_page(desktop):
    s = desktop.session()
    s.state = "processing"
    assert json.loads(json.dumps(s.expires_at())) > time.time() + 365 * 24 * HOUR
    desktop.manager._check_time_left(s, time.time())            # no "too little time is left to answer"


# ------------------------------------------------------------------------------------------------ space
def test_a_disk_that_does_not_say_is_not_full(desktop, monkeypatch):
    m = desktop.manager
    monkeypatch.setattr(sessions.shutil, "disk_usage", lambda _p: (_ for _ in ()).throw(OSError("gone")))
    assert m._free() is None and m.free_bytes() == 0 and not m._disk_low()


def test_a_file_read_where_it_lies_needs_less_than_its_size(desktop, tmp_path, monkeypatch):
    """A file of 110 GB was refused unless 132 GB were free; two real mailboxes took 0.36 and 0.52 of their size."""
    m = desktop.manager
    monkeypatch.setattr(m, "free_bytes", lambda: 90 * config.GB)
    p = tmp_path / "big.pst"
    head = bytearray(4096)
    head[:4], head[8:10], head[10:12] = b"!BDN", b"SM", struct.pack("<H", 23)
    p.write_bytes(head)
    seen = {}

    def inspect(path):
        return {"size": 110 * config.GB, "ok": True, "version": seen["version"], "kind": "PST"}
    monkeypatch.setattr(triage, "inspect", inspect)
    monkeypatch.setattr(config, "LOCAL_FILES", True)
    seen["version"] = 23
    s = m.open_in_place("owner-a", str(p))
    assert s.state == "queued" and not s.packed and s.space_factor == config.SPACE_FACTOR_IN_PLACE < 1
    m.sessions.clear()
    m.queue.clear()
    seen["version"] = 36                            # stored packed: what is read from it can be larger than the file
    with pytest.raises(sessions.SessionError, match="not enough free space on this computer"):
        m.open_in_place("owner-a", str(p))


@pytest.mark.parametrize("mode, disk", [("local", worker.DISK_FULL_HERE), ("server", worker.DISK_FULL)])
def test_reading_stops_before_the_disk_is_full(env, monkeypatch, mode, disk):  # noqa: F811
    monkeypatch.setattr(config, "MODE", mode)
    m, s = env.manager, env.session()
    s.state, s.started = "processing", time.time()
    for free in (int(config.DISK_RESERVE_GB * config.GB), None):        # None: the disk does not say, as a drive that is away for a moment
        monkeypatch.setattr(m, "_free", lambda free=free: free)
        m._watch(s, time.time())
        assert s.state == "processing"
    monkeypatch.setattr(m, "_free", lambda: int(config.DISK_RESERVE_GB * config.GB / 2) - 1)
    m._watch(s, time.time())
    assert s.state == "failed" and s.message == disk


def _ended(env, status, code):  # noqa: F811
    from test_ask_sessions import _FakeProc
    s = env.session()
    for f in ("status.json",):
        (s.dir / f).unlink(missing_ok=True)
    if status is not None:
        (s.dir / "status.json").write_text(json.dumps(status))
    s.state, s.proc = "processing", _FakeProc("read")
    s.proc.end(code)
    env.manager._finished(s)
    return s.message


def test_on_ones_own_computer_nobody_is_sent_to_it(desktop, monkeypatch):
    """The disk was full to the last byte: "Reading stopped unexpectedly. The file may be damaged.\""""
    full = {"status": "failed", "reason": "disk", "message": worker.DISK_FULL}
    assert _ended(desktop, full, 0) == worker.DISK_FULL_HERE
    assert _ended(desktop, None, worker.EXIT_DISK) == worker.DISK_FULL_HERE
    assert _ended(desktop, {"status": "failed", "reason": "memory", "message": worker.NO_MEMORY}, 0) == worker.NO_MEMORY_HERE
    assert _ended(desktop, {"status": "failed", "message": extract.SOURCE_GONE}, 0) == extract.SOURCE_GONE
    monkeypatch.setattr(config, "MODE", "server")
    assert _ended(desktop, full, 0) == worker.DISK_FULL and _ended(desktop, None, worker.EXIT_DISK) == worker.DISK_FULL
    for words in (worker.DISK_FULL_HERE, worker.DISK_FULL_EXPORT_HERE, worker.NO_MEMORY_HERE):
        assert "server" not in words and " IT" not in words


@pytest.mark.parametrize("raised, reason, says", [
    (MemoryError("pypff_file_get_root_folder: unable to create folder object."), None, "damaged"),
    (MemoryError(), "memory", "memory"), (OSError(errno.ENOSPC, "No space left on device"), "disk", "disk")])
def test_the_reader_says_the_true_reason(tmp_path, monkeypatch, raised, reason, says):
    """libpff raises MemoryError for a damaged file: the app said that the file needed more memory."""
    monkeypatch.setattr(worker, "_limit_resources", lambda gb: None)

    def run(self):
        raise raised
    monkeypatch.setattr(extract.Extractor, "run", run)
    worker.ingest_main(str(tmp_path), 0, str(tmp_path / "mail.pst"))
    st = json.loads((tmp_path / "status.json").read_text())
    assert st["status"] == "failed" and st.get("reason") == reason and says in st["message"]


def test_a_disk_too_full_to_say_so_ends_the_reader_with_a_code(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "_limit_resources", lambda gb: None)
    monkeypatch.setattr(worker, "write_json", lambda *a, **k: False)

    def run(self):
        raise OSError(errno.ENOSPC, "No space left on device")

    def leave(code):
        raise SystemExit(code)
    monkeypatch.setattr(extract.Extractor, "run", run)
    monkeypatch.setattr(worker.os, "_exit", leave)
    with pytest.raises(SystemExit) as e:
        worker.ingest_main(str(tmp_path), 0, str(tmp_path / "mail.pst"))
    assert e.value.code == worker.EXIT_DISK


# ------------------------------------------------------------------------------------------------ no internet
def test_no_internet_is_told_apart_from_a_busy_service():
    for e in (socket.gaierror(8, "nodename nor servname provided"), OSError(errno.ENETUNREACH, ""), PermissionError(errno.EPERM, "")):
        assert llm._no_connection(e)
    for e in (TimeoutError(), ConnectionRefusedError(errno.ECONNREFUSED, ""), ConnectionResetError(errno.ECONNRESET, ""), None, "x"):
        assert not llm._no_connection(e)


def test_a_question_without_internet_says_so_and_pauses_soon(tmp_path):
    """It said for a minute and a half that the AI service was busy."""
    clock = FakeClock()
    lim = Limiter(Ledger(tmp_path / "l.json", "m"), tpm=8000, rpd=1000, tpd=200_000, clock=clock, sleep=clock.sleep)

    def gone(req):
        raise llm._unavailable("gaierror", True)
    waits, t = [], clock()
    with pytest.raises(ProviderUnavailable) as e:
        llm.call(ScriptedProvider([gone] * 9), lim, _req(400, 200), should_stop=lambda: False, on_wait=lambda s, why: waits.append((s, why)))
    assert e.value.offline and waits == [(2, "offline"), (10, "offline")] and clock() - t < 15
    for words in (askjob.WAIT_OFFLINE, askjob.LABEL_PAUSED_OFFLINE, askjob.NOW_OFFLINE):
        assert "internet" in words and "busy" not in words


def test_the_desktop_app_has_no_hard_limit_unless_one_is_set():
    src = (Path(sessions.__file__).parent / "__main__.py").read_text(encoding="utf-8")
    assert 'if config.MODE == "local" and not os.environ.get("PSTV_MAX_HOURS"):\n        config.MAX_HOURS = 0' in src
