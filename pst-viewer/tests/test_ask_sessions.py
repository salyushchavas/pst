"""The Manager's side of Ask (spec 4.5.1): the pre-index slot, one AI child at a time, what happens when a child
ends (one test per row of the table in 4.5.1 d), taking turns, stopping, killing and expiry.

A private Manager is driven by calling _tick() by hand; children are _FakeProc objects whose end the test
decides (it writes the ask's state.json as the child would). No real process is ever started."""
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from pstviewer import askjob, askstore, config, indexdb, sessions, workfolder
from pstviewer.sessions import AskLaunch, Manager, Session, SessionError

FAKE_KEY = "gsk_test_" + "1" * 40


class _FakeProc:
    """A ProcLike whose life the test controls. `stubborn` ignores terminate (only kill ends it)."""

    def __init__(self, name: str = "", *, stubborn: bool = False, pid: int = 0):
        self.name, self.stubborn = name, stubborn
        self.pid: int | None = pid or None
        self.exitcode: int | None = None
        self.alive = False
        self.started = self.terminated = self.killed = False

    def start(self) -> None:
        self.started = self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    def join(self, timeout: float | None = None) -> None:
        pass

    def terminate(self) -> None:
        self.terminated = True
        if not self.stubborn:
            self.end(-15)

    def kill(self) -> None:
        self.killed = True
        self.end(-9)

    def end(self, code: int) -> None:
        self.alive, self.exitcode = False, code


class _Ctx:
    """Stands in for sessions._ctx: ingest readers become _FakeProc too."""

    def __init__(self):
        self.made: list[_FakeProc] = []

    def Process(self, target=None, args=(), name="", daemon=True):  # noqa: N802 - mirrors multiprocessing
        p = _FakeProc(name)
        self.made.append(p)
        return p


@pytest.fixture()
def env(tmp_path, monkeypatch, synth_small, indexed_small):
    """A Manager with fake launchers. env.session(indexed=True) registers a ready synthetic session."""
    monkeypatch.setattr(config, "_GROQ_KEY", FAKE_KEY)
    monkeypatch.setattr(config, "ASK_CODE", "")
    monkeypatch.setattr(config, "MODE", "server")
    ctx = _Ctx()
    monkeypatch.setattr(sessions, "_ctx", ctx)
    m = Manager()
    m.attach(workfolder.start_run(workfolder.ensure_app_dir(tmp_path / "work")))

    class Env:
        manager = m
        launched: list[tuple[AskLaunch, _FakeProc]] = []
        indexes: list[tuple[Path, _FakeProc]] = []
        ingest = ctx

        @staticmethod
        def session(indexed: bool = True, owner: str = "owner-a", created: float | None = None) -> Session:
            src = indexed_small if indexed else synth_small
            sid = f"s{len(m.sessions):02d}" + "x" * 21
            dest = m.root / sid
            shutil.copytree(src.dir, dest, ignore=shutil.ignore_patterns("asks"))
            s = Session(id=sid, owner=owner, filename="synthetic.pst", length=1000, dir=dest, state="ready")
            if created is not None:
                s.created = created
            with m.lock:
                m.sessions[sid] = s
            return s

    def ask_launcher(job: AskLaunch) -> _FakeProc:
        p = _FakeProc("ask")
        Env.launched.append((job, p))
        return p

    def preindex_launcher(session_dir, opts, debug) -> _FakeProc:
        p = _FakeProc("index")
        Env.indexes.append((Path(session_dir), p))
        return p

    m.ask_launcher = ask_launcher
    m.preindex_launcher = preindex_launcher
    Env.launched, Env.indexes = [], []
    yield Env
    with m.lock:
        m.sessions.clear()
        m.ai_queue.clear()
    m.run.close()


def child_ends(env, code: int, **state) -> tuple[AskLaunch, _FakeProc]:
    """The running ask child writes `state` and exits with `code`; then the scheduler ticks."""
    job, p = env.launched[-1]
    if state:
        askstore.AskStore.write_state(job.ask_dir, **state)
    p.end(code)
    env.manager._tick()
    return job, p


def entries(m: Manager) -> list[str]:
    return [e.aid for e in m.ai_queue]


def state_of(s: Session, aid: str) -> dict:
    return askstore.AskStore.read_state(s.dir / "asks" / aid)


# ---------------------------------------------------------------------------------------------- the pre-index
def test_preindex_starts_only_after_want_index(env):
    s = env.session(indexed=False)
    env.manager._tick()
    assert not env.indexes                                  # nobody opened Ask yet
    assert env.manager.want_index(s.id)["state"] == "missing"
    env.manager._tick()
    assert len(env.indexes) == 1 and env.indexes[0][0] == s.dir and env.indexes[0][1].started
    env.manager._tick()
    assert len(env.indexes) == 1                            # once


def _reader_done(env, s) -> None:
    """The file's reader ends well: status.json says ready."""
    s.state, s.proc = "processing", _FakeProc("ingest")
    s.proc.end(0)
    (s.dir / "status.json").write_text('{"status": "ready", "stats": {"items": 1}}')
    env.manager._finished(s)
    assert s.state == "ready"


def test_preindex_starts_as_soon_as_the_file_is_read(env, monkeypatch):
    s = env.session(indexed=False)
    _reader_done(env, s)
    env.manager._tick()
    assert [d for d, _p in env.indexes] == [s.dir]           # nobody opened Ask
    # turned off, an access code, or no AI key: only when Ask is opened, as before
    monkeypatch.setattr(config, "ASK_CODE", "a-code")
    coded = env.session(indexed=False)
    _reader_done(env, coded)
    assert not coded.index_wanted
    monkeypatch.setattr(config, "ASK_CODE", "")
    monkeypatch.setattr(config, "PREINDEX_EARLY", False)
    late = env.session(indexed=False)
    _reader_done(env, late)
    assert not late.index_wanted
    monkeypatch.setattr(config, "PREINDEX_EARLY", True)
    monkeypatch.setattr(config, "_GROQ_KEY", "")
    nokey = env.session(indexed=False)
    _reader_done(env, nokey)
    assert not nokey.index_wanted


def test_a_mailbox_with_a_question_waiting_is_prepared_first(env):
    old = env.session(indexed=False, created=time.time() - 60)
    old.index_wanted = True
    new = env.session(indexed=False, created=time.time())
    env.manager.start_ask(new.id, new.owner, "Java placements in 2024")
    env.manager._tick()
    assert [d for d, _p in env.indexes] == [new.dir]


def test_preindex_never_ahead_of_a_queued_reader_and_gives_way(env, monkeypatch):
    monkeypatch.setattr(config, "MAX_PARALLEL_JOBS", 1)
    m = env.manager
    s = env.session(indexed=False)
    reader = Session(id="r" * 24, owner="o", filename="b.pst", length=10, dir=m.root / ("r" * 24), state="queued")
    reader.dir.mkdir()
    with m.lock:
        m.sessions[reader.id] = reader
        m.queue.append(reader.id)
    m.want_index(s.id)
    # The reader takes the only slot; the pre-index waits.
    m._tick()
    assert reader.state == "processing" and env.ingest.made and not env.indexes
    env.ingest.made[0].alive = True
    m._tick()
    assert not env.indexes
    # Reader done (fails: no status) -> the slot is free -> the pre-index starts.
    env.ingest.made[0].end(1)
    m._tick()
    assert len(env.indexes) == 1
    # A new file arrives while the pre-index holds the slot: the pre-index is never stopped (all it had done would
    # be lost and built again from scratch); the file is still read (a file always has one reading slot).
    other = Session(id="q" * 24, owner="o", filename="c.pst", length=10, dir=m.root / ("q" * 24), state="queued")
    other.dir.mkdir()
    with m.lock:
        m.sessions[other.id] = other
        m.queue.append(other.id)
    m._tick()
    assert not env.indexes[0][1].terminated and not s.index_reset and s.preindex is env.indexes[0][1]
    assert other.state == "processing"
    m._tick()
    assert s.preindex is env.indexes[0][1] and s.index_attempts == 0 and s.index_wanted
    assert len(env.indexes) == 1                             # the same pre-index goes on: never started again


def test_index_failing_twice_fails_waiting_asks(env):
    m = env.manager
    s = env.session(indexed=False)
    aid, state = m.start_ask(s.id, s.owner, "Java placements in 2024")
    assert state == "queued_index"
    assert state_of(s, aid)["state"] == "queued_index"
    for attempt in (1, 2):
        m._tick()
        assert len(env.indexes) == attempt
        idx = indexdb.index_dir(s.dir)
        idx.mkdir(exist_ok=True)
        (idx / "status.json").write_text(json.dumps({"state": "failed", "error": "disk"}))
        env.indexes[-1][1].end(1)
        m._tick()
        assert s.index_attempts == attempt
    st = state_of(s, aid)
    assert st["state"] == "failed" and st["error"] == "index" and "disk is full" in st["label"] and "(disk)" not in st["label"]
    m._tick()
    assert len(env.indexes) == 2                             # not tried a third time
    aid2, state2 = m.start_ask(s.id, s.owner, "Java placements in 2024")
    assert state2 == "failed"


def test_index_ready_releases_waiting_asks(env, indexed_small):
    m = env.manager
    s = env.session(indexed=False)
    aid, state = m.start_ask(s.id, s.owner, "Java placements in 2024")
    assert state == "queued_index" and entries(m) == []
    m._tick()
    # The child builds the index (here: copied from the indexed synthetic session) and exits 0.
    shutil.rmtree(indexdb.index_dir(s.dir), ignore_errors=True)
    shutil.copytree(indexdb.index_dir(indexed_small.dir), indexdb.index_dir(s.dir))
    env.indexes[-1][1].end(0)
    m._tick()
    assert s.index_ready and s.index_attempts == 0
    assert env.launched and env.launched[-1][0].ask_dir.name == aid     # released and started on the same tick


def test_an_index_built_by_an_older_version_is_built_again(env):
    """Index version 3 added the spreadsheet tables. An index whose status says "ready" but was built by version 2
    is not ready for questions: it is pre-indexed again (before, nothing rebuilt it and its questions waited)."""
    m = env.manager
    s = env.session(indexed=True)
    con = sqlite3.connect(indexdb.db_path(s.dir))
    con.execute("UPDATE meta SET value='2' WHERE key='version'")
    con.commit()
    con.close()
    assert m.want_index(s.id)["state"] == "missing"
    aid, state = m.start_ask(s.id, s.owner, "Java placements in 2024")
    assert state == "queued_index"
    m._tick()
    assert [d for d, _ in env.indexes] == [s.dir]


def test_preindex_exit_without_an_index_counts_as_a_failure(env):
    """A pre-index child that dies before it creates index/ (for example at start-up) is tried twice, never
    more: the attempts count must stop it even though index/status.json could not be written."""
    m = env.manager
    s = env.session(indexed=False)
    m.want_index(s.id)
    m._tick()
    env.indexes[-1][1].end(0)
    m._tick()
    assert s.index_attempts == 1 and len(env.indexes) == 2   # tried once more
    env.indexes[-1][1].end(1)
    m._tick()
    assert s.index_attempts == 2
    m._tick()
    assert len(env.indexes) == 2, "the pre-index was started a third time"


def test_preindex_watch_stops_a_stalled_or_slow_child_and_counts_it(env):
    """A pre-index that stops making progress (or runs past the time limit) is stopped, killed if it ignores
    the stop, and counted as a failed try, so it cannot hold its slot and its questions forever."""
    m = env.manager
    s = env.session(indexed=False)
    aid, _ = m.start_ask(s.id, s.owner, "Java placements in 2024")

    def watch_tick():
        m._last_watch = 0.0
        m._tick()

    watch_tick()
    child = env.indexes[-1][1]
    child.stubborn = True
    idx = indexdb.index_dir(s.dir)
    idx.mkdir(exist_ok=True)
    (idx / "status.json").write_text(json.dumps({"state": "building", "stage": "emails", "done": 5, "total": 9}))
    watch_tick()                                             # progress noted
    assert not child.terminated
    s.index_progress_at -= config.STALL_MINUTES * 60 + 1
    watch_tick()
    assert child.terminated and child.alive and not child.killed
    s.index_stopping -= sessions.PREINDEX_KILL_AFTER_S + 1
    watch_tick()
    assert child.killed
    watch_tick()                                             # collected: a failed try; the second one starts
    assert s.index_attempts == 1 and indexdb.status(s.dir)["error"] == "no progress"
    assert len(env.indexes) == 2 and state_of(s, aid)["state"] == "queued_index"
    s.index_started -= config.job_seconds(s.length) + 1
    watch_tick()
    assert env.indexes[-1][1].terminated
    watch_tick()
    assert s.index_attempts == 2 and s.preindex is None
    st = state_of(s, aid)
    assert st["state"] == "failed" and st["error"] == "index" and "took too long" in st["label"]


# ---------------------------------------------------------------------------------------------- one AI child
def test_one_ask_child_at_a_time(env):
    m = env.manager
    a = env.session(owner="owner-a")
    b = env.session(owner="owner-b")
    aid_a, st_a = m.start_ask(a.id, a.owner, "Java placements in 2024")
    aid_b, st_b = m.start_ask(b.id, b.owner, "Guidewire placements")
    assert st_a == st_b == "queued"
    m._tick()
    assert len(env.launched) == 1 and env.launched[0][0].ask_dir.name == aid_a
    job = env.launched[0][0]
    assert job.ai["key"] == FAKE_KEY and FAKE_KEY not in repr(job)
    assert job.deadline == pytest.approx(a.created + config.MAX_HOURS * 3600 - 120)
    assert m.ask_state(b.id, aid_b)["label"].startswith("Waiting for the AI service: 1 question")
    m._tick()
    assert len(env.launched) == 1
    child_ends(env, 0, state="done", label="Done")
    assert len(env.launched) == 2 and env.launched[1][0].ask_dir.name == aid_b


def test_second_active_ask_for_one_owner_is_refused(env):
    m = env.manager
    s = env.session()
    m.start_ask(s.id, s.owner, "Java placements in 2024")
    with pytest.raises(SessionError) as e:
        m.start_ask(s.id, s.owner, "Guidewire placements")
    assert e.value.status == 409 and e.value.code == "busy"
    aid, state = m.start_ask(s.id, s.owner, "Everyone in this mailbox", "directory")      # needs no AI
    assert state == "searching"


def test_directory_is_allowed_while_ask_is_switched_off(env):
    m = env.manager
    s = env.session()
    m.ai_broken = "auth"
    with pytest.raises(SessionError) as e:
        m.start_ask(s.id, s.owner, "Java placements in 2024")
    assert e.value.status == 503 and e.value.code == "ai_broken"
    aid, state = m.start_ask(s.id, s.owner, "Everyone in this mailbox", "directory")
    assert state == "searching" and m.build_directory(s.id, aid) == "done"


# ---------------------------------------------------------------------------------------------- 4.5.1 (d), row by row
def _running(env, request="Java placements in 2024"):
    s = env.session()
    aid, _ = env.manager.start_ask(s.id, s.owner, request)
    env.manager._tick()
    assert s.ask_running == aid
    return s, aid


def test_second_question_while_a_rerun_waits_is_refused(env):
    """The child wrote "done", but a refine arrived meanwhile: the ask runs again, so it still counts as active."""
    m = env.manager
    s, aid = _running(env)
    with askstore.AskStore(s.dir / "asks" / aid) as a:
        a.add_task("refine", [], [], {"text": "x", "base_v": 1}, -100)
    m.enqueue_ask(s.id, aid)
    askstore.AskStore.write_state(s.dir / "asks" / aid, state="done", label="Done")     # not collected yet
    with pytest.raises(SessionError) as e:
        m.start_ask(s.id, s.owner, "Guidewire placements")
    assert e.value.code == "busy"
    child_ends(env, 0)
    assert len(env.launched) == 2 and s.ask_running == aid       # collected and run again at once
    with pytest.raises(SessionError) as e:
        m.start_ask(s.id, s.owner, "Guidewire placements")
    assert e.value.code == "busy"


def test_row_paused_is_requeued_at_resume_at(env):
    s, aid = _running(env)
    resume = time.time() + 900
    child_ends(env, askjob.EXIT_PAUSED, state="paused", why="quota", resume_at=resume, label="Paused")
    m = env.manager
    assert entries(m) == [aid] and m.ai_queue[0].not_before == resume
    assert state_of(s, aid)["state"] == "paused"             # the child's state is kept
    m._tick()
    assert len(env.launched) == 1                            # not before resume_at
    m.ai_queue[0].not_before = time.time() - 1
    m._tick()
    assert len(env.launched) == 2


def test_row_yield_goes_to_the_back_of_the_queue(env):
    m = env.manager
    s, aid = _running(env)
    other = env.session(owner="owner-b")
    aid_b, _ = m.start_ask(other.id, other.owner, "Guidewire placements")
    child_ends(env, askjob.EXIT_YIELD, state="queued", why="yield", label="Taking turns")
    assert env.launched[-1][0].ask_dir.name == aid_b         # the other question runs now
    assert entries(m) == [aid] and state_of(s, aid)["why"] == "yield"


def test_row_stop_is_never_requeued(env):
    m = env.manager
    s, aid = _running(env)
    assert m.stop_ask(s.id, aid) == "stopping"
    assert (s.dir / "asks" / aid / "stop.flag").exists()
    child_ends(env, 0, state="partial", label="Read 3 of 9 matching conversations. Stopped by you.")
    assert entries(m) == [] and s.ask_running is None
    m._tick()
    assert len(env.launched) == 1


def test_stop_after_the_last_check_does_not_stop_the_next_round(env):
    """Stop pressed while the child was finishing: it ended done without seeing stop.flag. The flag must not
    linger and cut short the next round (for example the one a later refine starts)."""
    m = env.manager
    s, aid = _running(env)
    assert m.stop_ask(s.id, aid) == "stopping"
    with askstore.AskStore(s.dir / "asks" / aid) as a:
        a.add_task("refine", [], [], {"text": "x", "base_v": 1}, -100)
    m.enqueue_ask(s.id, aid)                                 # a refine arrived while the child ran: rerun
    child_ends(env, 0, state="done", label="Done: read all 9 matching conversations · 4 rows · 0 need review.")
    assert not (s.dir / "asks" / aid / "stop.flag").exists()
    assert entries(m) == [] and len(env.launched) == 1       # Stop wins over the rerun
    m.enqueue_ask(s.id, aid)                                 # a later refine
    m._tick()
    assert len(env.launched) == 2 and not (s.dir / "asks" / aid / "stop.flag").exists()


def test_stop_during_the_last_batch_of_a_paused_round(env):
    """The child paused (allowance used up) before it saw the Stop: the ask is stopped, not requeued."""
    m = env.manager
    s, aid = _running(env)
    with askstore.AskStore(s.dir / "asks" / aid) as a:
        a.add_task("extract", ["U1"], [], {}, 0)
    assert m.stop_ask(s.id, aid) == "stopping"
    child_ends(env, askjob.EXIT_PAUSED, state="paused", why="quota", resume_at=time.time() + 900, label="Paused")
    st = state_of(s, aid)
    assert st["state"] == "partial" and st["label"].endswith("Stopped by you.")
    assert entries(m) == [] and not (s.dir / "asks" / aid / "stop.flag").exists()
    with askstore.AskStore(s.dir / "asks" / aid) as a:
        assert a.get("stopped") and len(a.tasks(status="held")) == 1
    assert m.continue_ask(s.id, aid) == "queued" and entries(m) == [aid]


def test_row_auth_switches_ask_off_and_fails_queued_asks(env):
    m = env.manager
    s, aid = _running(env)
    other = env.session(owner="owner-b")
    aid_b, _ = m.start_ask(other.id, other.owner, "Guidewire placements")
    waiting = env.session(indexed=False, owner="owner-c")
    aid_c, st_c = m.start_ask(waiting.id, waiting.owner, "Salesforce submissions")
    assert st_c == "queued_index"
    child_ends(env, 0, state="failed", error="auth", label=sessions.LABEL_AUTH)
    assert m.ai_broken == "auth" and m.ai_queue == []
    for sess, a in ((other, aid_b), (waiting, aid_c)):
        st = state_of(sess, a)
        assert st["state"] == "failed" and st["error"] == "auth" and st["label"] == sessions.LABEL_AUTH
    with pytest.raises(SessionError) as e:
        m.start_ask(other.id, "owner-d", "Java")
    assert e.value.code == "ai_broken"
    assert m.start_ask(other.id, "owner-d", "Everyone in this mailbox", "directory")[1] == "searching"


def test_row_crash_fails_internal(env):
    s, aid = _running(env)
    askstore.AskStore.write_state(s.dir / "asks" / aid, state="reading", label="Reading")
    child_ends(env, 1)
    st = state_of(s, aid)
    assert st["state"] == "failed" and st["error"] == "internal" and st["label"] == sessions.LABEL_INTERNAL
    assert env.manager.ai_broken is None


def test_row_rerun_with_pending_tasks_is_enqueued_once(env):
    m = env.manager
    s, aid = _running(env)
    with askstore.AskStore(s.dir / "asks" / aid) as st:
        st.add_task("refine", [], [], {"text": "add visa", "base_v": 1}, -100)
    m.enqueue_ask(s.id, aid)
    m.enqueue_ask(s.id, aid)
    assert entries(m) == [] and m._ai_entry.rerun
    child_ends(env, 0, state="done", label="Done")
    assert len(env.launched) == 2                            # run once more, at once
    child_ends(env, 0, state="done", label="Done")           # nothing new: not run again
    assert len(env.launched) == 2 and entries(m) == []


def test_row_rerun_without_pending_tasks_is_not_enqueued(env):
    m = env.manager
    s, aid = _running(env)
    m.enqueue_ask(s.id, aid)
    child_ends(env, 0, state="done", label="Done")
    assert len(env.launched) == 1 and entries(m) == []


def test_row_deadline_exit_does_nothing_more(env):
    s, aid = _running(env)
    label = "Read 3 of 9 matching conversations. This mailbox session is ending."
    child_ends(env, askjob.EXIT_DEADLINE, state="partial", label=label)
    assert entries(env.manager) == [] and state_of(s, aid)["label"] == label
    env.manager._tick()
    assert len(env.launched) == 1


# ---------------------------------------------------------------------------------------------- turns, stop, continue
def test_two_asks_take_turns_through_yield_flag(env, monkeypatch):
    m = env.manager
    s, aid = _running(env)
    other = env.session(owner="owner-b")
    aid_b, _ = m.start_ask(other.id, other.owner, "Guidewire placements")
    m._tick()
    flag = s.dir / "asks" / aid / "yield.flag"
    assert not flag.exists()                                 # the slice is not over
    s.ask_started -= config.AI_SLICE_SECONDS + 1
    m._tick()
    assert flag.exists() and m._ai_entry.yielded
    flag.unlink()
    m._tick()
    assert not flag.exists()                                 # asked once per round
    child_ends(env, askjob.EXIT_YIELD, state="queued", why="yield", label="Taking turns")
    assert env.launched[-1][0].ask_dir.name == aid_b and entries(m) == [aid]


def test_no_yield_when_nobody_waits(env):
    m = env.manager
    s, aid = _running(env)
    s.ask_started -= config.AI_SLICE_SECONDS + 1
    m._tick()
    assert not (s.dir / "asks" / aid / "yield.flag").exists()


def test_stop_while_queued_holds_tasks_and_continue_releases(env):
    m = env.manager
    s, aid = _running(env)
    other = env.session(owner="owner-b")
    aid_b, _ = m.start_ask(other.id, other.owner, "Guidewire placements")
    with askstore.AskStore(other.dir / "asks" / aid_b) as st:
        st.add_task("extract", ["E1.B1"], [], {}, 0)
    assert m.stop_ask(other.id, aid_b) == "partial"
    st = state_of(other, aid_b)
    assert st["state"] == "partial" and st["label"].endswith("Stopped by you.")
    assert entries(m) == []
    with askstore.AskStore(other.dir / "asks" / aid_b) as a:
        assert a.get("stopped") and len(a.tasks(status="held")) == 1
    assert m.continue_ask(other.id, aid_b) == "queued"
    assert entries(m) == [aid_b]
    with askstore.AskStore(other.dir / "asks" / aid_b) as a:
        assert not a.get("stopped") and len(a.tasks(status="pending")) == 1
    with pytest.raises(SessionError) as e:
        m.continue_ask(other.id, aid_b)
    assert e.value.code == "not_stopped"


def test_stop_that_cannot_write_leaves_the_ask_queued(env, monkeypatch):
    """ask.db could not be written: the ask stays in the queue and its state stays true, so it is not lost."""
    m = env.manager
    _running(env)
    other = env.session(owner="owner-b")
    aid_b, _ = m.start_ask(other.id, other.owner, "Guidewire placements")

    def locked(ask_dir):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Manager, "_hold", staticmethod(locked))
    with pytest.raises(sqlite3.OperationalError):
        m.stop_ask(other.id, aid_b)
    assert entries(m) == [aid_b] and state_of(other, aid_b)["state"] == "queued"


def test_continue_while_the_stopped_child_is_exiting(env):
    m = env.manager
    s, aid = _running(env)
    assert m.stop_ask(s.id, aid) == "stopping"
    with askstore.AskStore(s.dir / "asks" / aid) as a:
        a.put("stopped", True)
    assert m.continue_ask(s.id, aid) == "queued"
    assert not (s.dir / "asks" / aid / "stop.flag").exists()
    child_ends(env, 0, state="partial", label="Stopped by you.")
    assert len(env.launched) == 2                            # it runs once more


def test_delete_ask_stops_its_child(env):
    m = env.manager
    s, aid = _running(env)
    p = env.launched[-1][1]
    m.delete_ask(s.id, aid)
    assert p.terminated and s.ask_running is None and m._ai_entry is None
    assert not (s.dir / "asks" / aid).exists()
    with pytest.raises(SessionError):
        m.ask_state(s.id, aid)


def test_a_follow_up_joins_its_chat_and_the_chat_workspace_goes_with_its_last_ask(env):
    """Stage 2: every ask keeps the chat it belongs to (the first ask of its chain); the chat's workspace of saved
    results stays while any of its asks does, and goes with the last one."""
    from pstviewer import workspace
    m = env.manager
    s, first = _running(env, "Totals by month")
    child_ends(env, 0, state="done", label="Done.")
    second, _ = m.start_ask(s.id, s.owner, "and by client?", earlier=first)
    m._tick()
    child_ends(env, 0, state="done", label="Done.")
    alone, _ = m.start_ask(s.id, s.owner, "Something else")
    asks = s.dir / "asks"
    assert [workspace.chat_of(asks / a) for a in (first, second, alone)] == [first, first, alone]
    with workspace.Workspace.open(s.dir, first) as ws:
        with ws.create("totals", ["month", "n"]) as w:
            w.add(["2024-01", 2], src="e:1")
    m.delete_ask(s.id, first)
    assert (s.dir / "chats" / first).exists() and workspace.chat_of(asks / second) == first
    m.delete_ask(s.id, second)
    assert not (s.dir / "chats" / first).exists()


def test_deleting_asks_cleans_the_chat_memory(env):
    """Stage 2b: deleting an ask removes its turns and steps from its chat's memory; deleting the chat's last ask
    also removes what the session memory knew only from that chat (facts resting on its result sets)."""
    from pstviewer import memory
    m = env.manager
    s, first = _running(env, "Totals by month")
    child_ends(env, 0, state="done", label="Done.")
    second, _ = m.start_ask(s.id, s.owner, "and by client?", earlier=first)
    m._tick()
    child_ends(env, 0, state="done", label="Done.")
    with memory.Memory(s.dir) as mem:
        cm = mem.chat(first, create=True)
        cm.add_turn(first, "user", "Totals by month")
        cm.add_turn(second, "user", "and by client?")
        b = memory.Batch("t:1", chat=first)
        b.fact(("company", "Northwind"), "total", 10, evidence=[{"result": "totals", "row": 1}])
        b.fact(("company", "Northwind"), "city", "Seattle", evidence=["e:1"])
        mem.submit(b)
    m.delete_ask(s.id, first)
    with memory.Memory(s.dir) as mem:
        assert [t.ask for t in mem.chat(first).turns()] == [second]
        assert mem.store.counts()["facts"] == 2
    m.delete_ask(s.id, second)
    assert not (s.dir / "chats" / first).exists()
    with memory.Memory(s.dir) as mem:
        assert mem.chat(first) is None
        assert [f.attribute for f in mem.store.facts()] == ["city"]
    assert (s.dir / "memory" / "memory.db").exists()
    m.delete(s)                                   # the session goes: its memory with it
    assert not (s.dir / "memory").exists()


# ---------------------------------------------------------------------------------------------- kill and expiry
@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no process groups")
def test_kill_clears_queue_and_killpgs_only_after_sigkill(env, monkeypatch):
    m = env.manager
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(sessions.os, "killpg", lambda pg, sig: calls.append((pg, sig)))
    own = sessions.os.getpgrp()
    s, aid = _running(env)
    other = env.session(owner="owner-b")
    aid_b, _ = m.start_ask(other.id, other.owner, "Guidewire placements")
    idx = indexdb.index_dir(other.dir)
    (idx / "preindex.json").write_text(json.dumps({"pgids": [4242, own, 1, "x"]}))
    # A pre-index that stops when asked: its own handler stopped the readers, so no killpg.
    polite = _FakeProc("index")
    polite.start()
    other.preindex = polite
    m._kill(other, wait=0)
    assert polite.terminated and not polite.killed and calls == []
    assert entries(m) == [] and s.ask_running == aid         # only the other session's entry went
    # A pre-index that ignores SIGTERM is killed; then only the listed live groups (never ours or 1) are signalled.
    stubborn = _FakeProc("index", stubborn=True)
    stubborn.start()
    other.preindex = stubborn
    m._kill(other, wait=0)
    assert stubborn.killed and calls == [(4242, sessions.signal.SIGKILL)]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no process groups")
def test_killed_preindex_child_stops_its_readers(env, monkeypatch):
    m = env.manager
    calls = []
    monkeypatch.setattr(sessions.os, "killpg", lambda pg, sig: calls.append(pg))
    s = env.session(indexed=False)
    m.want_index(s.id)
    m._tick()
    idx = indexdb.index_dir(s.dir)
    idx.mkdir(exist_ok=True)
    (idx / "preindex.json").write_text(json.dumps({"pgids": [5151]}))
    env.indexes[-1][1].end(-9)                               # killed by a signal (out of memory)
    m._tick()
    assert calls == [5151]


def test_refusal_near_expiry(env):
    m = env.manager
    old = time.time() - config.MAX_HOURS * 3600 + (config.ASK_MIN_MINUTES * 60 - 30)
    s = env.session(created=old)
    with pytest.raises(SessionError) as e:
        m.start_ask(s.id, s.owner, "Java placements in 2024")
    assert e.value.status == 409 and e.value.code == "too_late"


def test_queued_ask_ends_partial_when_the_session_is_ending(env):
    m = env.manager
    s = env.session(created=time.time() - config.MAX_HOURS * 3600 + 400)
    aid, state = m.start_ask(s.id, s.owner, "Java placements in 2024")
    assert state == "queued"
    s.created -= 300                                         # time passes while it waits
    m._tick()
    assert not env.launched
    st = state_of(s, aid)
    assert st["state"] == "partial" and st["label"].endswith(sessions.WHY_ENDING)


def test_follow_up_work_obeys_the_new_question_rules(env, monkeypatch):
    """New AI work on a finished ask is refused like a new question would be; an ask already queued just takes
    the work along."""
    m = env.manager
    s, aid = _running(env)
    child_ends(env, 0, state="done", label="Done")
    assert m.check_enqueue(s.id, aid) is False                          # nothing else going on: allowed
    other, _ = m.start_ask(s.id, s.owner, "Guidewire placements")
    for call in (m.check_enqueue, m.enqueue_ask):
        with pytest.raises(SessionError) as e:
            call(s.id, aid)
        assert e.value.status == 409 and e.value.code == "busy"
    assert m.check_enqueue(s.id, other) is True
    m.enqueue_ask(s.id, other)
    assert entries(m) == [other]
    monkeypatch.setattr(config, "AI_QUEUE_MAX", 1)
    b = env.session(owner="owner-b")
    d_aid, _ = m.start_ask(b.id, b.owner, "Everyone in this mailbox", "directory")
    with pytest.raises(SessionError) as e:
        m.check_enqueue(b.id, d_aid)
    assert e.value.status == 429 and e.value.code == "queue_full"
    m.ai_broken = "auth"
    with pytest.raises(SessionError) as e:
        m.check_enqueue(s.id, other)
    assert e.value.status == 503 and e.value.code == "ai_broken"


def test_too_many_asks_and_queue_full(env, monkeypatch):
    m = env.manager
    monkeypatch.setattr(config, "ASK_MAX_ASKS_PER_SESSION", 2)
    s = env.session()
    m.start_ask(s.id, s.owner, "Everyone in this mailbox", "directory")
    m.start_ask(s.id, s.owner, "Everyone in this mailbox", "directory")
    with pytest.raises(SessionError) as e:
        m.start_ask(s.id, s.owner, "Everyone in this mailbox", "directory")
    assert e.value.code == "too_many"
    monkeypatch.setattr(config, "AI_QUEUE_MAX", 1)
    a = env.session(owner="o1")
    b = env.session(owner="o2")
    m.start_ask(a.id, a.owner, "Java")
    with pytest.raises(SessionError) as e:
        m.start_ask(b.id, b.owner, "Java")
    assert e.value.status == 429 and e.value.code == "queue_full"


def test_ask_ids_are_checked(env):
    m = env.manager
    s = env.session()
    for bad in ("", "../../etc", "a" * 15, "a" * 16):
        with pytest.raises(SessionError) as e:
            m.ask_dir(s.id, bad)
        assert e.value.status == 404
    with pytest.raises(SessionError):
        m.ask_dir("not-a-session", "a" * 16)
