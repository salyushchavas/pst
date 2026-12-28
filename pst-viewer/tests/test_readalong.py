"""A mailbox read while it is uploaded (readalong.py, docsahead.py). What must hold whatever happens: every byte arrives where it belongs, the
reader never sees a byte that is not there, and what is read is the same as after an ordinary upload. Made-up files only."""
from __future__ import annotations

import json
import os
import random
import shutil
import struct
import threading
import time
import zlib

import pytest

import fake_ai
import fakepst
from pstviewer import config, docsahead, indexdb, preindex, readalong, sessions
from pstviewer.readalong import UNIT, Arrived, Marks, Plan
from test_ask_sessions import _FakeProc, env  # noqa: F401  (env is a fixture)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="uploads are read from first to last on Windows")


def send(source, folder, *, step=300_000, seed=3, until=None, wants=()):
    """Everything of source sent into folder/source.pst in the plan's order, in pieces of changing size. The plan."""
    data, rnd = source.read_bytes(), random.Random(seed)
    folder.mkdir(exist_ok=True)
    target = folder / "source.pst"
    target.touch()
    os.truncate(target, len(data))
    plan, got = Plan(target, len(data)), 0
    marks = Marks(folder, plan)
    wants = list(wants)
    with open(target, "r+b") as f:
        while got < len(data):
            if (w := readalong.wanted(folder)) is not None:
                plan.wanted.append(w)
            if wants and plan.ready:
                plan.wanted.append(wants.pop())
            plan.more(got, step)
            size = min(rnd.randint(1, step), plan.planned - got)
            assert size > 0, "the upload would stand still"
            for at, n in plan.pieces(got, size):
                f.seek(at)
                f.write(data[at:at + n])
            f.flush()
            got += size
            marks.upto(got)
            if until and until(plan, got):
                return plan, got
    return plan, got


def test_every_byte_is_sent_once_and_the_file_is_the_same(tmp_path):
    for i, (n, tail) in enumerate([(40, 0), (400, 777), (3, 5_000_001)]):
        src = tmp_path / f"{i}.pst"
        fakepst.make(src, messages=n, tail=tail)
        plan, got = send(src, tmp_path / str(i), step=[70_000, 900_000, 4_096][i], wants=[(0, 10), (src.stat().st_size - 9, 9), (-5, 3), (10**12, 9)])
        assert plan.planned == got == src.stat().st_size and plan.ready
        ext = sorted(zip(plan.places, plan.sizes))
        assert ext[0][0] == 0 and all(a + b == c for (a, b), (c, _) in zip(ext, ext[1:])), "a part sent twice or not at all"
        assert (tmp_path / str(i) / "source.pst").read_bytes() == src.read_bytes()


def test_a_very_large_mailbox_never_holds_up_a_request(tmp_path, monkeypatch):
    """What takes long to work out is worked out over many pieces, and the upload goes on with other parts meanwhile."""
    src = tmp_path / "a.pst"
    fakepst.make(src, messages=3000, scatter=0.02)
    monkeypatch.setattr(readalong, "LONGEST", -1)           # every call has thought long enough at once
    plan, got = send(src, tmp_path / "s", step=400_000)
    assert got == src.stat().st_size and (tmp_path / "s" / "source.pst").read_bytes() == src.read_bytes()
    monkeypatch.setattr(readalong, "LONGEST", 1.0)
    monkeypatch.setattr(readalong, "PAGES", 3)
    clock = iter(range(10**9))
    monkeypatch.setattr(readalong.time, "monotonic", lambda: next(clock) * 0.4)      # two steps a call
    plan, got = send(src, tmp_path / "t", step=100_000)
    assert plan.ready and (tmp_path / "t" / "source.pst").read_bytes() == src.read_bytes()


def test_what_the_reader_needs_comes_first(tmp_path):
    src = tmp_path / "a.pst"
    parts = fakepst.make(src, messages=2000, scatter=0.02)
    plan, got = send(src, tmp_path / "s", until=lambda p, got: p.ready and got > 0.4 * p.length)
    here = {u for a, n in plan.pieces(0, got) for u in range(-(-a // UNIT), (a + n) // UNIT)}
    whole = {nid: all(u in here for at in ats for u in range(at // UNIT, (at + 8175) // UNIT + 1)) for nid, ats in parts.items()}
    first = list(parts)[:400]           # the emails of the first of five folders
    assert all(whole[nid] for nid in first) and sum(whole.values()) < 0.5 * len(whole), "two fifths of the file hold the first folder whole"


@pytest.mark.parametrize("harm", ["other format", "page", "circle", "far", "short", "entries"])
def test_a_file_that_cannot_be_planned_is_sent_from_first_to_last(tmp_path, harm):
    src = tmp_path / "a.pst"
    fakepst.make(src, messages=300)
    b = bytearray(src.read_bytes())
    nbt = struct.unpack_from("<Q", b, 224)[0]
    if harm == "other format":
        struct.pack_into("<H", b, 10, 14)
    elif harm == "page":
        b[nbt + 496] = 7
    elif harm == "circle":
        struct.pack_into("<Q", b, nbt + 16, nbt)
    elif harm == "far":
        struct.pack_into("<Q", b, 240, 1 << 60)
    elif harm == "short":
        b = b[:300]
    else:
        b[nbt + 488] = 255
    src.write_bytes(b)
    plan, got = send(src, tmp_path / "s")
    assert got == len(b) and not plan.ready and (tmp_path / "s" / "source.pst").read_bytes() == bytes(b)


def test_random_damage_never_stops_or_changes_an_upload(tmp_path):
    src = tmp_path / "a.pst"
    fakepst.make(src, messages=60)
    good, rnd = src.read_bytes(), random.Random(9)
    for i in range(60):
        b = bytearray(good)
        for _ in range(rnd.randint(1, 40)):
            b[rnd.choice([rnd.randrange(len(b)), rnd.randrange(564), len(b) - 1 - rnd.randrange(6000)])] = rnd.randrange(256)
        src.write_bytes(b)
        _plan, got = send(src, tmp_path / f"s{i}", step=60_000, seed=i)
        assert got == len(b) and (tmp_path / f"s{i}" / "source.pst").read_bytes() == bytes(b)


def test_the_reader_waits_for_a_part_and_never_gets_bytes_that_are_not_there(tmp_path):
    src = tmp_path / "a.pst"
    fakepst.make(src, messages=500, tail=123)
    data, folder = src.read_bytes(), tmp_path / "s"
    folder.mkdir()
    (folder / "source.pst").touch()
    os.truncate(folder / "source.pst", len(data))
    (folder / readalong.ARRIVED).touch()
    t = threading.Thread(target=lambda: (time.sleep(0.2), slow()))
    plans = []

    def slow():
        plan, got = Plan(folder / "source.pst", len(data)), 0
        marks = Marks(folder, plan)
        plans.append(plan)
        with open(folder / "source.pst", "r+b") as f:
            while got < len(data):
                if (w := readalong.wanted(folder)) is not None:
                    plan.wanted.append(w)
                plan.more(got, 100_000)
                size = min(99_991, plan.planned - got)
                for at, n in plan.pieces(got, size):
                    f.seek(at)
                    f.write(data[at:at + n])
                f.flush()
                got += size
                marks.upto(got)
                time.sleep(0.002)
    f, rnd, waits = Arrived(folder, len(data), wait=0.001), random.Random(4), []
    f.on_wait = lambda: waits.append(1)
    t.start()
    for _ in range(300):
        at, n = rnd.randrange(len(data)), rnd.randint(1, 30_000)
        f.seek(at)
        assert f.read(n) == data[at:at + n] and f.tell() == min(at + n, len(data))
    t.join()
    f.seek(-10, 2)
    assert waits and f.read() == data[-10:] and f.read(5) == b"" and f.get_size() == len(data)
    f.close()


def test_a_part_the_reader_waits_for_goes_next(tmp_path):
    src = tmp_path / "a.pst"
    fakepst.make(src, messages=3000)
    plan, got = send(src, tmp_path / "s", step=100_000, until=lambda p, got: p.ready and p._until <= got)
    last = plan.taken.rfind(0)
    plan.wanted.append((last * UNIT, 100))
    plan.more(got, plan.planned - got + 1)
    assert any(at <= last * UNIT < at + n for at, n in zip(plan.places[-2:], plan.sizes[-2:]))


# ------------------------------------------------------------------------------------------------ through the website
@pytest.fixture
def web(env, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient

    from pstviewer import app
    monkeypatch.setattr(app, "manager", env.manager)
    monkeypatch.setattr(config, "CHUNK_MB", 1)
    monkeypatch.setattr(config, "DISK_RESERVE_GB", 0)
    c = TestClient(app.app, base_url="http://localhost")
    c.get("/api/config")
    c.env = env
    return c


H = {"X-PSTV": "1", "Tus-Resumable": "1.0.0", "X-PSTV-Order": "1"}


def _begin(c, data):
    r = c.post("/api/uploads", headers={**H, "Upload-Length": str(len(data)), "Upload-Metadata": "filename YS5wc3Q="})
    assert r.status_code == 201, r.text
    return r.json()


def _piece(data, d, size=None):
    b = b"".join(data[at:at + n] for at, n in d["next"])
    return b[:min(size or d["piece"], d["piece"])]


def _patch(c, sid, at, body, **more):
    return c.patch(f"/api/uploads/{sid}", content=body, headers={**H, "Upload-Offset": str(at), "Content-Type": "application/offset+octet-stream", **more})


def test_an_upload_in_the_readers_order_through_the_website(web, tmp_path):
    src = tmp_path / "a.pst"
    fakepst.make(src, messages=700)
    data = src.read_bytes()
    d = _begin(web, data)
    sid, s = d["id"], web.env.manager.sessions[d["id"]]
    n = 0
    while d["offset"] < len(data):
        n += 1
        body = _piece(data, d, 300_000 + n)
        if n == 3:          # a piece damaged on the way: not kept, and the reader is not told it is there
            marks = (s.dir / "arrived").read_bytes()
            r = _patch(web, sid, d["offset"], zlib.compress(body)[:-9] + b"rubbishxx", **{"Content-Encoding": "gzip"})
            assert r.status_code == 400 and int(r.headers["upload-offset"]) == d["offset"] and (s.dir / "arrived").read_bytes() == marks
        if n == 4:          # the page was closed and opened again
            assert web.get(f"/api/uploads/{sid}/next").json() == d
            # an older page, which sends from first to last, would put its bytes in the wrong places
            r = web.patch(f"/api/uploads/{sid}", content=b"x", headers={k: v for k, v in H.items() if k != "X-PSTV-Order"} | {
                "Upload-Offset": str(d["offset"]), "Content-Type": "application/offset+octet-stream"})
            assert r.status_code == 409
        if n % 2:
            z = zlib.compressobj(wbits=31)
            r = _patch(web, sid, d["offset"], z.compress(body) + z.flush(), **{"Content-Encoding": "gzip"})
        else:
            r = _patch(web, sid, d["offset"], body)
        assert r.status_code == 200, r.text
        if r.json()["offset"] >= len(data):
            break
        assert r.json()["offset"] == d["offset"] + len(body)
        d = r.json()
    assert s.source.read_bytes() == data and s.state == "queued"
    assert web.get(f"/api/uploads/{sid}/next").status_code == 409


def test_a_page_that_knows_no_order_uploads_as_before(web, tmp_path):
    src = tmp_path / "a.pst"
    fakepst.make(src, messages=20)
    data, plain = src.read_bytes(), {k: v for k, v in H.items() if k != "X-PSTV-Order"}
    r = web.post("/api/uploads", headers={**plain, "Upload-Length": str(len(data)), "Upload-Metadata": "filename YS5wc3Q="})
    assert set(r.json()) == {"id"}
    sid = r.json()["id"]
    r = web.patch(f"/api/uploads/{sid}", content=data, headers={**plain, "Upload-Offset": "0", "Content-Type": "application/offset+octet-stream"})
    assert r.status_code == 204 and web.env.manager.sessions[sid].source.read_bytes() == data


# ------------------------------------------------------------------------------------------------ the server's part
def _upload(env, tmp_path):  # noqa: F811
    m, src = env.manager, tmp_path / "a.pst"
    fakepst.make(src, messages=50)
    s = m.create("owner-a", "a.pst", src.stat().st_size, ordered=True)
    while not s.plan.ready:
        s.plan.more(s.offset, 1 << 20)
        with open(s.source, "r+b") as f, open(src, "rb") as g:
            for at, n in s.plan.pieces(s.offset, s.plan.planned - s.offset):
                g.seek(at)
                f.seek(at)
                f.write(g.read(n))
        s.offset = s.plan.planned
    return m, s


def _ready(s) -> None:
    (s.dir / "status.json").write_text(json.dumps({"status": "ready", "stats": {"items": 3}}))


def test_the_reader_starts_during_the_upload_and_the_file_is_ready_when_it_ends(env, tmp_path, monkeypatch):  # noqa: F811
    env.manager.ahead_launcher = lambda *a: _FakeProc("ahead")
    m, s = _upload(env, tmp_path)
    assert s.proc is None
    m._tick()
    assert s.along and s.state == "uploading" and s.proc is not None and s.ahead is not None
    ahead = s.ahead
    _ready(s)
    s.proc.end(0)
    m._tick()
    assert s.read_whole and s.state == "uploading" and s.source.exists(), "the upload still writes its file"
    m.upload_complete(s)
    assert s.state == "ready" and s.index_wanted and not s.source.exists()
    m._tick()
    assert s.preindex is not None and s.ahead is None and not ahead.is_alive(), "one of the two reads the attached files, never both"


def test_the_reader_goes_on_when_the_upload_ends_first(env, tmp_path):  # noqa: F811
    m, s = _upload(env, tmp_path)
    m._tick()
    reader = s.proc
    m.upload_complete(s)
    assert s.state == "processing" and s.proc is reader and s.id not in m.queue
    _ready(s)
    reader.end(0)
    m._tick()
    assert s.state == "ready"


def test_emails_can_be_looked_at_while_the_file_is_still_coming(env, tmp_path, synth_small):  # noqa: F811
    from pstviewer import app
    m, s = _upload(env, tmp_path)
    shutil.copy(synth_small.dir / "mail.db", s.db_path)
    with pytest.raises(sessions.SessionError), app._db(s):
        pass                                            # no reader yet: nothing to look at
    m._tick()
    with app._db(s) as conn:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    (s.dir / "progress.json").write_text(json.dumps({"phase": "reading", "done": 5, "total": 9}))
    assert app._status(s)["progress"]["done"] == 5 and app._status(s)["state"] == "uploading"


@pytest.mark.parametrize("when", ["during the upload", "after it"])
def test_a_reader_that_fails_on_an_arriving_file_costs_only_time(env, tmp_path, when):  # noqa: F811
    m, s = _upload(env, tmp_path)
    m._tick()
    (s.dir / "mail.db").write_text("half")
    if when == "after it":
        m.upload_complete(s)
    s.proc.end(1)
    m._tick()
    assert not (s.dir / "mail.db").exists() or s.proc is not None
    if when == "during the upload":
        assert s.state == "uploading" and s.proc is None
        m._tick()
        assert s.proc is None, "not tried again before the file is whole"
        m.upload_complete(s)
        m._tick()
    assert s.state == "processing" and s.source.exists() and s.along_failed
    s.proc.end(1)
    m._tick()
    assert s.state == "failed", "the ordinary reading failed too: now it is the file"


def test_only_so_many_uploads_are_read_at_once_and_none_when_turned_off(env, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "READ_ALONG", 1)
    _m, a = _upload(env, tmp_path)
    m, b = _upload(env, tmp_path)
    m._tick()
    assert (a.proc is None) != (b.proc is None)
    monkeypatch.setattr(config, "READ_ALONG", 0)
    assert m.create("owner-a", "c.pst", 1000, ordered=True).plan is None


# ------------------------------------------------------------------------------------------------ the attached files
def _index(d) -> dict:
    c = indexdb.open_mail(d)
    try:
        return {t: [tuple(r) for r in c.execute(f"SELECT * FROM ix.{t} ORDER BY 1, 2")]
                for t in ("att_text", "doc_files", "doc_tables", "doc_rows", "candidates", "item_skills", "sheet_rows") if c.execute("SELECT 1 FROM ix.sqlite_master WHERE name = ?", (t,)).fetchone()}
    finally:
        c.close()


def test_the_index_is_the_same_with_files_read_ahead_and_they_are_not_read_twice(synth_small, tmp_path, monkeypatch):
    dirs = [tmp_path / "plain", tmp_path / "ahead"]
    for d in dirs:
        shutil.copytree(synth_small.dir, d, ignore=shutil.ignore_patterns("asks", "index"))
    opts = {"workers": 2, "ocr_seconds": 0.0, "doc_seconds": 60.0, "doc_memory_gb": 2.0}
    assert fake_ai.run_preindex(dirs[0], opts) == 0
    (dirs[1] / "status.json").write_text('{"status": "reading"}')
    threading.Timer(1.0, lambda: (dirs[1] / "status.json").write_text('{"status": "ready"}')).start()
    n = docsahead.run(dirs[1], preindex.PreindexOptions(**opts), look=0.1)
    assert n == len(_index(dirs[0])["att_text"]) > 0
    read = []
    real = preindex.docworker.DocPool.extract
    monkeypatch.setattr(preindex.docworker.DocPool, "extract", lambda self, *a, **k: read.append(a) or real(self, *a, **k))
    preindex.build(dirs[1], preindex.PreindexOptions(**opts), lambda *a: None)
    (indexdb.index_dir(dirs[1]) / "status.json").write_text('{"state": "ready"}')
    assert not read and _index(dirs[1]) == _index(dirs[0])
    # read in another way, or cut short: read again
    preindex.build(dirs[1], preindex.PreindexOptions(**opts, pdf_pages=3), lambda *a: None)
    assert len(read) >= n
