"""The memory never makes a reader wait behind a writer (stage 2b fix M1): opening a file that is set up only reads
it, the brief's cache and the chat's lazy search index never wait for the write lock, a lock held while opening is
MemoryBusy (never a raw sqlite3 error), and the clean-up of a deleted ask that meets a busy file is recorded and
finished at the next open instead of being dropped. Every value is made up."""

from __future__ import annotations

import shutil
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from pstviewer import chatmemory as CM
from pstviewer import memory as M
from pstviewer import workspace as W
from pstviewer.askstore import AskStore
from pstviewer.memory import Batch, Memory, SessionMemory

CHAT = "askAAAA01"
FAST = 3.0          # seconds: a read that waited for a writer would take BUSY_MS (30 s)


@pytest.fixture()
def session(tmp_path):
    (tmp_path / "asks").mkdir()
    return tmp_path


def _ask(session: Path, aid: str, chat: str) -> Path:
    d = session / "asks" / aid
    st = AskStore(d, create=True)
    st.put("request", "a question")
    st.put("chat", chat)
    st.close()
    return d


def _fill(session: Path) -> None:
    """A chat with turns, a step, a result set, facts from its result and from an email."""
    with W.Workspace.open(session, CHAT) as ws:
        with ws.create("totals", ["client", "amount"], title="totals", made_by={"tool": "sql", "args": {}}) as w:
            w.add(["Northwind", 2175], src="e:1")
    with Memory(session) as m:
        b = Batch("fill:1", chat=CHAT)
        who = b.entity("company", "Northwind", aliases=["northwind.test"])
        b.fact(who, "total", 2175, evidence=[{"result": "totals", "row": 1, "quote": "2175"}])
        b.fact(who, "city", "Seattle", evidence=["e:1"])
        m.submit(b)
        cm = m.chat(CHAT, create=True)
        cm.add_turn("askAAAA01", "user", "Northwind totals by client")
        cm.add_turn("askAAAA02", "user", "old question to delete")
        cm.record_step("askAAAA02", 1, "sql", {"query": "select 1"}, "old result")


def _timed(fn):
    t = time.monotonic()
    out = fn()
    return out, time.monotonic() - t


def test_reads_do_not_wait_while_a_result_set_is_being_written(session):
    _ask(session, "askAAAA01", CHAT)
    _ask(session, "askAAAA02", CHAT)
    _fill(session)
    ws = W.Workspace.open(session, CHAT)
    w = ws.create("big", ["a"], title="big", made_by={"tool": "sql", "args": {}})     # holds BEGIN IMMEDIATE
    w.add([1], src="e:1")
    try:
        with Memory(session) as m:
            brief, t = _timed(lambda: m.brief(CHAT, "Northwind totals", 600))
            assert t < FAST and "result:totals" in brief.ids and "Northwind" in brief.text
            hits, t = _timed(lambda: m.recall("Northwind totals", CHAT))
            assert t < FAST and {"turn:1", "result:totals"} & {h.id for h in hits}
            recs, t = _timed(lambda: m.fetch(["turn:1", "step:1", "result:totals", "fact:1"], CHAT))
            assert t < FAST and all("ref" in r for r in recs)
        got, t = _timed(lambda: M.source_hashes(session, ["result:totals", "turn:1"], chat=CHAT))
        assert t < FAST and all(got.values())
        # an older ask of the same chat is deleted meanwhile: the clean-up waits a little, then is recorded
        shutil.rmtree(session / "asks" / "askAAAA02")
        out, t = _timed(lambda: M.ask_removed(session, CHAT, "askAAAA02", busy_ms=200))
        assert t < FAST and out == {"ask": "pending", "chat": "kept"}
        assert [p.name for p in CM.pending_dir(session).iterdir()] == [f"ask~{CHAT}~askAAAA02"]
        with CM.ChatMemory(session, CHAT, create=False) as cm:          # still busy: opening does not wait
            assert [t.ask for t in cm.turns()] == ["askAAAA01", "askAAAA02"]
    finally:
        w.close()
        ws.close()
    # the next open of the chat's memory finishes it: the deleted ask's verbatim turn and step are gone
    with CM.ChatMemory(session, CHAT, create=False) as cm:
        assert [t.ask for t in cm.turns()] == ["askAAAA01"] and cm.steps("askAAAA02") == []
    assert list(CM.pending_dir(session).iterdir()) == []


def test_session_memory_reads_and_chat_deletion_while_its_file_is_locked(session):
    _ask(session, "askAAAA01", CHAT)
    _fill(session)
    hold = sqlite3.connect(str(M.memory_path(session)), isolation_level=None, check_same_thread=False)
    hold.execute("BEGIN IMMEDIATE")
    hold.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('probe', 'x')")
    try:
        with Memory(session) as m:
            hits, t = _timed(lambda: m.recall("Northwind city"))
            assert t < FAST and "fact:2" in {h.id for h in hits}
            # the brief's dataset cache cannot be written now: skipped, never waited for
            brief, t = _timed(lambda: m.brief(CHAT, "Northwind", 600))
            assert t < FAST and "fact:2" in brief.ids
            recs, t = _timed(lambda: m.fetch(["fact:1", "entity:1"], CHAT))
            assert t < FAST and recs[0]["value"] == 2175
        # the chat's last ask is deleted: its own facts cannot be dropped now, so that is recorded
        shutil.rmtree(session / "asks" / "askAAAA01")
        assert W.remove_chat_if_unused(session, CHAT)
        out, t = _timed(lambda: M.ask_removed(session, CHAT, "askAAAA01", busy_ms=200))
        assert t < FAST and out == {"ask": "none", "chat": "pending"}
        assert [p.name for p in CM.pending_dir(session).iterdir()] == [f"chat~{CHAT}"]
        with Memory(session) as m:                                       # opening while locked: no wait
            _, t = _timed(lambda: m.recall("Northwind"))
            assert t < FAST and m.store.fact(1) is not None
    finally:
        hold.execute("ROLLBACK")
        hold.close()
    with Memory(session) as m:                                           # the next open finishes it
        assert m.store.fact(1) is None                                   # known only from the chat's result
        assert m.store.fact(2).value == "Seattle"                        # rests on an email: stays
    assert list(CM.pending_dir(session).iterdir()) == []


def test_ask_removed_with_free_files_leaves_nothing_pending(session):
    _ask(session, "askAAAA01", CHAT)
    _ask(session, "askAAAA02", CHAT)
    _fill(session)
    shutil.rmtree(session / "asks" / "askAAAA02")
    assert M.ask_removed(session, CHAT, "askAAAA02") == {"ask": "done", "chat": "kept"}
    assert list(CM.pending_dir(session).iterdir()) == []
    with CM.ChatMemory(session, CHAT, create=False) as cm:
        assert [t.ask for t in cm.turns()] == ["askAAAA01"]


def test_opening_a_set_up_file_takes_no_write_lock(session):
    _fill(session)
    hold = sqlite3.connect(str(M.memory_path(session)), isolation_level=None)
    hold.execute("BEGIN IMMEDIATE")
    try:
        (store, t) = _timed(lambda: SessionMemory(session, create=False))
        with store:
            assert t < FAST and store.counts()["facts"] == 2
    finally:
        hold.execute("ROLLBACK")
        hold.close()
    ws_hold = sqlite3.connect(str(W.chat_dir(session, CHAT) / W.WORKSPACE_FILE), isolation_level=None)
    ws_hold.execute("BEGIN IMMEDIATE")
    try:
        (cm, t) = _timed(lambda: CM.ChatMemory(session, CHAT, create=False))
        with cm:
            assert t < FAST and len(cm.turns()) == 2
    finally:
        ws_hold.execute("ROLLBACK")
        ws_hold.close()


def test_a_lock_held_while_a_file_is_set_up_is_memory_busy(session, monkeypatch):
    monkeypatch.setattr(CM, "BUSY_MS", 300)
    M.memory_dir(session).mkdir()
    raw = sqlite3.connect(str(M.memory_path(session)), isolation_level=None)
    raw.execute("PRAGMA journal_mode=WAL")
    raw.execute("CREATE TABLE early(x)")                 # a file that is not set up yet
    raw.execute("BEGIN IMMEDIATE")
    try:
        t = time.monotonic()
        with pytest.raises(M.MemoryBusy):
            SessionMemory(session)
        assert time.monotonic() - t < FAST
    finally:
        raw.execute("ROLLBACK")
        raw.close()
    with SessionMemory(session) as s:                    # free again: set up as usual
        assert s.counts()["facts"] == 0


def test_an_older_memory_file_is_brought_up_to_date(session):
    with SessionMemory(session) as s:
        s.add_fact(("person", "Kavya Raghunathan"), "rate", 10, unit=" USD ", evidence=["e:1"])
    raw = sqlite3.connect(str(M.memory_path(session)), isolation_level=None)
    raw.execute("DROP INDEX entities_chat")
    raw.execute("ALTER TABLE entities DROP COLUMN chat")
    raw.execute("ALTER TABLE facts DROP COLUMN unit_key")
    raw.execute("UPDATE meta SET value='1' WHERE key='version'")
    raw.close()
    with SessionMemory(session) as s:
        assert s.conn.execute("SELECT value FROM meta WHERE key='version'").fetchone()[0] == str(M.MEMORY_VERSION)
        assert s.conn.execute("SELECT unit_key FROM facts").fetchone()[0] == "usd"
        assert s.conn.execute("SELECT chat FROM entities").fetchone()[0] == ""        # shared: never dropped
        w = s.add_fact(("person", "Kavya Raghunathan"), "rate", 10, unit="EUR", evidence=["e:2"])
        assert w.conflicts == [1]


def test_concurrent_readers_and_a_writer_on_one_chat(session):
    """Readers keep answering while one thread writes a long result set and another writes turns."""
    _ask(session, "askAAAA01", CHAT)
    _fill(session)
    stop = threading.Event()
    slowest = [0.0]
    errors: list[str] = []

    def reader():
        with Memory(session) as m:
            while not stop.is_set():
                t = time.monotonic()
                try:
                    m.brief(CHAT, "Northwind totals", 400)
                    m.recall("Northwind", CHAT)
                except Exception as exc:            # noqa: BLE001 - the test reports any failure
                    errors.append(type(exc).__name__)
                slowest[0] = max(slowest[0], time.monotonic() - t)

    threads = [threading.Thread(target=reader) for _ in range(3)]
    for th in threads:
        th.start()
    try:
        with W.Workspace.open(session, CHAT) as ws:
            with ws.create("long", ["n"], title="long", made_by={"tool": "sql", "args": {}}) as w:
                end = time.monotonic() + 1.5
                n = 0
                while time.monotonic() < end:
                    n += 1
                    w.add([n], src="e:1")
    finally:
        stop.set()
        for th in threads:
            th.join()
    assert not errors and slowest[0] < FAST


# ---------------------------------------------------------------------------------------------- verifier round 2 (M1)
def _stage2_chat(session: Path) -> None:
    """A chat whose workspace.db was made by the workspace alone (no memory tables yet), one session fact, and two
    asks of the chat."""
    _ask(session, "askAAAA01", CHAT)
    _ask(session, "askAAAA02", CHAT)
    with W.Workspace.open(session, CHAT) as ws:
        with ws.create("totals", ["client", "amount"], title="totals", made_by={"tool": "sql", "args": {}}) as w:
            w.add(["Northwind", 2175], src="e:1")
    with SessionMemory(session) as s:
        s.add_fact(("company", "Northwind"), "city", "Seattle", evidence=["e:1"])
    names = {r[0] for r in sqlite3.connect(str(W.chat_dir(session, CHAT) / W.WORKSPACE_FILE)).execute(
        "SELECT name FROM sqlite_master")}
    assert "results" in names and not any(n.startswith("mem_") for n in names)


def test_first_memory_open_of_a_workspace_made_by_stage2_never_waits_for_a_result_write(session):
    _stage2_chat(session)
    ws = W.Workspace.open(session, CHAT)
    w = ws.create("big", ["a"], title="big", made_by={"tool": "sql", "args": {}})     # holds BEGIN IMMEDIATE
    w.add([1], src="e:1")
    try:
        with Memory(session) as m:
            brief, t = _timed(lambda: m.brief(CHAT, "Northwind totals", 600))
            assert t < FAST and {"result:totals", "fact:1"} <= set(brief.ids)
            hits, t = _timed(lambda: m.recall("Northwind totals", CHAT))
            assert t < FAST and {"result:totals", "fact:1"} <= {h.id for h in hits}
            recs, t = _timed(lambda: m.fetch(["result:totals", "turn:1", "fact:1"], CHAT))
            assert t < FAST and [r.get("error") for r in recs] == [None, "not found", None]
            cm = m.chat(CHAT)
            assert cm.read_only and cm.turns() == [] and cm.steps("askAAAA01") == [] and cm.calcs() == []
            out, t = _timed(lambda: m.forget(["turn:1"], CHAT))
            assert t < FAST and out["unknown"] == ["turn:1"]
        got, t = _timed(lambda: M.source_hashes(session, ["result:totals", "turn:1"], chat=CHAT))
        assert t < FAST and got["result:totals"] and got["turn:1"] is None
        shutil.rmtree(session / "asks" / "askAAAA02")
        out, t = _timed(lambda: M.ask_removed(session, CHAT, "askAAAA02"))
        assert t < FAST and out == {"ask": "done", "chat": "kept"}           # nothing of it was in memory
        assert list(CM.pending_dir(session).iterdir()) == []
        # the file itself was not touched while it was being written
        names = {r[0] for r in ws.conn.execute("SELECT name FROM sqlite_master")}
        assert not any(n.startswith("mem_") for n in names)
        held = CM.ChatMemory(session, CHAT, create=False)
    finally:
        w.close()
        ws.close()
    # the first write on that read-only view sets the file up and is kept
    with held:
        t = held.add_turn("askAAAA01", "user", "Northwind totals by client")
        assert not held.read_only and held.turn(t.id).text == "Northwind totals by client"
    with CM.ChatMemory(session, CHAT, create=False) as cm:
        assert not cm.read_only and [x.ask for x in cm.turns()] == ["askAAAA01"]
        assert {r["name"] for r in cm.catalog()} == {"totals", "big"}


def test_a_reader_never_sees_tables_of_an_older_chat_version_and_cleanup_waits_only_briefly(session):
    _ask(session, "askAAAA01", CHAT)
    _ask(session, "askAAAA02", CHAT)
    _fill(session)
    path = W.chat_dir(session, CHAT) / W.WORKSPACE_FILE
    raw = sqlite3.connect(str(path), isolation_level=None)
    raw.execute("UPDATE meta SET value='0' WHERE key='memory_version'")    # as after a CHAT_MEMORY_VERSION bump
    raw.close()
    ws = W.Workspace.open(session, CHAT)
    w = ws.create("big", ["a"], title="big", made_by={"tool": "sql", "args": {}})
    w.add([1], src="e:1")
    try:
        with Memory(session) as m:
            brief, t = _timed(lambda: m.brief(CHAT, "Northwind totals", 600))
            assert t < FAST and "result:totals" in brief.ids
            assert m.chat(CHAT).read_only and m.chat(CHAT).turns() == []     # older tables are not read
        shutil.rmtree(session / "asks" / "askAAAA02")
        out, t = _timed(lambda: M.ask_removed(session, CHAT, "askAAAA02", busy_ms=200))
        assert t < FAST and out == {"ask": "pending", "chat": "kept"}
    finally:
        w.close()
        ws.close()
    with CM.ChatMemory(session, CHAT, create=False) as cm:            # free: set up, then the clean-up runs
        assert not cm.read_only
        assert cm.conn.execute("SELECT value FROM meta WHERE key='memory_version'").fetchone()[0] == \
            str(CM.CHAT_MEMORY_VERSION)
        assert [x.ask for x in cm.turns()] == ["askAAAA01"] and cm.steps("askAAAA02") == []
    assert list(CM.pending_dir(session).iterdir()) == []


def test_a_session_memory_file_not_yet_set_up_is_read_without_waiting(session):
    _ask(session, "askAAAA01", CHAT)
    _fill(session)
    path = M.memory_path(session)
    raw = sqlite3.connect(str(path), isolation_level=None)
    raw.execute("DROP TABLE evidence_over")                  # a table this version added: missing in the file
    raw.close()
    hold = sqlite3.connect(str(path), isolation_level=None)
    hold.execute("BEGIN IMMEDIATE")
    try:
        with Memory(session) as m:
            hits, t = _timed(lambda: m.recall("Northwind city", CHAT))
            assert t < FAST and "fact:2" in {h.id for h in hits}
            assert m.store.read_only                         # same version: only the missing table is shadowed
            recs, t = _timed(lambda: m.fetch(["fact:2"], CHAT))
            assert t < FAST and recs[0]["value"] == "Seattle"
        hold.execute("UPDATE meta SET value='1' WHERE key='version'")      # an older version ...
        hold.execute("COMMIT")
        hold.execute("BEGIN IMMEDIATE")                                       # ... still locked
        with Memory(session) as m:
            hits, t = _timed(lambda: m.recall("Northwind city", CHAT))
            assert t < FAST and not {"fact:1", "fact:2"} & {h.id for h in hits}   # older tables are not read
            brief, t = _timed(lambda: m.brief(CHAT, "Northwind", 600))
            assert t < FAST and "result:totals" in brief.ids
    finally:
        hold.execute("ROLLBACK")
        hold.close()
    with Memory(session) as m:                               # free: set up at once, all there
        assert not m.store.read_only and m.store.counts()["facts"] == 2
        assert m.store.add_fact(("company", "Northwind"), "size", 10, evidence=["e:2"]).new
