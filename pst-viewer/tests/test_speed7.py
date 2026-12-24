"""Speed fixes (review S1, S2, S4, S5).

S1: several questions are answered at once on the server (config.AI_CHILDREN, each in its own child process), one
    at a time per browser; the children share one per-minute window in the ledger, so the key's limits hold and a
    request that does not fit waits its turn (never a 429); each child's spending is charged to its own browser.
S2: a pre-index being built is never stopped and built again from scratch when another file is opened.
S4: a busy AI service is retried with growing short waits shown in the chat line; a one-minute outage never pauses
    the ask, and the pauses after longer ones grow (1, 2, then 5 minutes) instead of a fixed 5 minutes.
S5: dropping a file on the home page's drop box uploads it once (checked in real Chrome).

Made-up names and synthetic data only; the AI is always a fake, never Groq."""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

import fake_ai
import synth
from fake_ai import FakeClock, OracleProvider, ScriptedProvider
from pstviewer import askjob, askstore, config, indexdb, llm, ratelimit, sessions
from pstviewer.aitypes import ChatRequest, ProviderUnavailable, QuotaExhausted, RateLimited
from pstviewer.askstore import AskStore, JobLimits
from pstviewer.ratelimit import Ledger, Limiter
from pstviewer.sessions import Session
from test_ask_sessions import child_ends, entries, env, state_of  # noqa: F401  (env is a fixture)

HERE = Path(__file__).resolve().parent


def _paid(m) -> None:
    """Groq stated a paid plan's limits (as a child keeps them in the ledger after its first answer)."""
    Ledger(m.ledger_path(), config.GROQ_MODEL).state_limits(tpm=250_000, rpd=500_000, t=time.time())


def _req(est_input: int = 4000, max_out: int = 1000) -> ChatRequest:
    return ChatRequest(purpose="agent", system="You look things up.", user="Who wrote about the Java role?",
                       schema_name="agent", schema={"type": "object"}, max_output_tokens=max_out, effort="low",
                       est_input_tokens=est_input)


# ============================================================================================== S1: several at once
def test_several_users_are_answered_at_once_on_a_paid_plan(env):
    m = env.manager
    _paid(m)
    users = [env.session(owner=f"owner-{c}") for c in "abcd"]
    aids = [m.start_ask(s.id, s.owner, "Who sent invoices in March?")[0] for s in users]
    m._tick()
    assert config.AI_CHILDREN == 3
    assert [job.ask_dir.name for job, _ in env.launched] == aids[:3]          # three children, one tick
    assert m.ai_status()["running"] == 3 and m.ai_status()["busy"]
    for s, aid in zip(users[:3], aids[:3]):
        assert s.ask_running == aid and m.ask_state(s.id, aid)["ahead"] == 0
    assert m.ask_state(users[3].id, aids[3])["label"] == sessions.queued_label(1)
    env.launched[1][1].end(0)                                                  # owner-b's answer is written
    askstore.AskStore.write_state(env.launched[1][0].ask_dir, state="done", label="Done")
    m._tick()
    assert len(env.launched) == 4 and env.launched[3][0].ask_dir.name == aids[3]
    assert m.ai_status()["running"] == 3


def test_one_browsers_questions_still_run_one_after_another(env):
    """Two asks of one browser (for example a list it asked the AI to change, queued behind its question) never
    run side by side, even with free AI children: the second starts when the first ends."""
    m = env.manager
    _paid(m)
    first, second = env.session(owner="owner-a"), env.session(owner="owner-a")
    aid1, _ = m.start_ask(first.id, first.owner, "Who sent invoices in March?")
    aid2 = "second-ask-0000x"
    (second.dir / "asks" / aid2).mkdir(parents=True)
    sessions.Manager._create_store(second.dir / "asks" / aid2, "Guidewire placements", "question", time.time())
    with m.lock:
        second.asks[aid2] = sessions.AskInfo(kind="question", request="Guidewire placements", created=time.time())
        m._enqueue(second, aid2)
    other = env.session(owner="owner-b")
    aid3, _ = m.start_ask(other.id, other.owner, "Java placements in 2024")
    m._tick()
    assert [job.ask_dir.name for job, _ in env.launched] == [aid1, aid3]       # owner-b is not held up
    assert entries(m) == [aid2]
    job, p = env.launched[0]
    askstore.AskStore.write_state(job.ask_dir, state="done", label="Done")
    p.end(0)
    m._tick()
    assert env.launched[-1][0].ask_dir.name == aid2


def test_on_the_free_plan_waiting_questions_wait_in_the_queue(env):
    """The free plan's tokens a minute set the pace however many children run: one at a time (AI_CHILDREN_FREE),
    the others wait their turn with how many are ahead, and none fails."""
    m = env.manager
    users = [env.session(owner=f"owner-{c}") for c in "abc"]
    aids = [m.start_ask(s.id, s.owner, "Who sent invoices in March?")[0] for s in users]
    m._tick()
    assert len(env.launched) == 1
    assert [m.ask_state(s.id, a)["ahead"] for s, a in zip(users, aids)] == [0, 1, 2]
    assert all(state_of(s, a)["state"] == "queued" for s, a in zip(users[1:], aids[1:]))


def test_children_share_one_minute_window_in_the_ledger(tmp_path):
    """Two children started in the same minute: the second's request waits while the first's is out (before,
    each kept its own window and both went: 10,000 tokens in one minute on an 8,000 limit)."""
    clock = FakeClock()
    led = tmp_path / "ai-ledger.json"
    a = Limiter(Ledger(led, "m"), tpm=8000, rpd=1000, tpd=200_000, clock=clock, sleep=clock.sleep)
    b = Limiter(Ledger(led, "m"), tpm=8000, rpd=1000, tpd=200_000, clock=clock, sleep=clock.sleep)
    assert a.before(5000) == 0
    assert b.before(5000) == pytest.approx(60, abs=0.01)
    a.after(fake_ai.chat_result({"content": "x"}, prompt=4600, completion=400))
    assert b.before(5000) == pytest.approx(60, abs=0.01)                      # its place in line is kept
    clock.advance(60)
    assert b.before(5000) == 0


def test_a_large_request_is_never_passed_by_small_ones(tmp_path):
    """Requests wait in line: a small one that would fit now does not jump ahead of a large one waiting."""
    clock = FakeClock()
    led = tmp_path / "ai-ledger.json"
    lims = [Limiter(Ledger(led, "m"), tpm=8000, rpd=1000, tpd=200_000, clock=clock, sleep=clock.sleep)
            for _ in range(3)]
    assert lims[0].before(5000) == 0
    big = lims[1].before(6000)
    small = lims[2].before(1000)
    assert big == pytest.approx(60, abs=0.01) and small >= big


def test_requests_of_several_children_wait_and_never_fail_on_the_free_plan(tmp_path):
    """A fake service that enforces 8,000 tokens a minute: three children's requests all go through, each waiting
    its turn in the shared window, with no 429 (before: the later ones were refused by the service)."""
    clock = FakeClock()
    sent: list[float] = []
    refused: list[float] = []

    class Service:
        name, model = "fake", "m"

        def chat(self, req):
            now = clock()
            if sum(5000 for t in sent if t > now - 60) + 5000 > 8000:
                refused.append(now)
                raise fake_ai.rate_limited(retry_s=10.0)
            sent.append(now)
            clock.advance(2)
            return fake_ai.chat_result({"content": "ok"}, prompt=4000, completion=1000)

    led = tmp_path / "ai-ledger.json"
    lims = [Limiter(Ledger(led, "m"), tpm=8000, rpd=1000, tpd=200_000, clock=clock, sleep=clock.sleep)
            for _ in range(3)]
    waits = []
    for lim in lims:
        llm.call(Service(), lim, _req(), should_stop=lambda: False, on_wait=lambda s, why: waits.append(why))
    assert len(sent) == 3 and refused == []
    assert waits and set(waits) == {"minute_limit"}
    assert all(b - a >= 60 for a, b in zip(sent, sent[1:]))


def test_a_killed_childs_places_in_the_minute_window_are_let_go(env):
    """A child killed while it waited to send (it could not give its place up itself): the place is dropped, so
    nobody waits behind it; a request it had sent still counts."""
    m = env.manager
    s = env.session(owner="owner-a")
    m.start_ask(s.id, s.owner, "Who sent invoices in March?")
    m._tick()
    job, p = env.launched[-1]
    p.pid = 4242
    led = Ledger(m.ledger_path(), config.GROQ_MODEL)
    now = time.time()
    assert led.reserve("4242.1.1", 5000, now, 7200) == 0                      # sent
    assert led.reserve("4242.1.2", 5000, now, 7200) > 0                       # waiting behind it
    assert led.reserve("777.1.1", 1000, now, 7200) > 0                        # someone else, behind both
    child_ends(env, -9)
    window = json.loads(m.ledger_path().read_text())["models"][config.GROQ_MODEL]["minute"]
    assert sorted((x[1], x[2], x[3]) for x in window) == [(1000, "777.1.1", ratelimit.WAITING),
                                                         (5000, "", ratelimit.FINAL)]


def test_each_childs_spending_is_charged_to_its_own_browser(env):
    m = env.manager
    _paid(m)
    a, b = env.session(owner="owner-a"), env.session(owner="owner-b")
    aid_a, _ = m.start_ask(a.id, a.owner, "Who sent invoices in March?")
    aid_b, _ = m.start_ask(b.id, b.owner, "Java placements in 2024")
    m._tick()
    assert a.ask_running == aid_a and b.ask_running == aid_b
    led = Ledger(m.ledger_path(), config.GROQ_MODEL)
    led.record(prompt=3000, cached=0, completion=100, t=time.time(), holder=ratelimit.holder_key(aid_a))
    led.record(prompt=500, cached=0, completion=20, t=time.time(), holder=ratelimit.holder_key(aid_b))
    m._tick()

    def used(owner):
        return sum(x[2] for x in led.used(sessions._user_keys(owner, "")[0], time.time()))

    assert used("owner-a") == 3100 and used("owner-b") == 520
    raw = m.ledger_path().read_text()
    assert aid_a not in raw and aid_b not in raw                               # hashed keys only


def test_a_child_counts_its_requests_under_its_own_ask(tmp_path, indexed_small, ask_runner):
    """askjob names its requests in the ledger by its ask (hashed), which _charge_ai reads."""
    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, OracleProvider(indexed_small.truth))
    assert code == askjob.EXIT_DONE
    requests, tokens = Ledger(tmp_path / "ai-ledger.json", "scripted-model").spent_by(
        ratelimit.holder_key(ask_dir.name))
    total = Ledger(tmp_path / "ai-ledger.json", "x").spent()
    assert requests > 0 and (requests, tokens) == total


def test_paid_batches_share_the_minute_among_every_child(monkeypatch):
    """The minute's tokens are shared by every call that may be out at once: each child's calls sent ahead times
    the children the server runs."""
    lim = type("L", (), {"tpm": 60_000})()
    base = dataclasses.replace(JobLimits.from_config(), batch_set=frozenset())
    monkeypatch.setattr(config, "AI_CONCURRENCY", 3)
    monkeypatch.setattr(config, "AI_CHILDREN", 1)
    alone = askjob._paid_sizes(base, lim)
    monkeypatch.setattr(config, "AI_CHILDREN", 3)
    shared = askjob._paid_sizes(base, lim)
    assert alone.max_request_tokens == 16_000                                 # 0.9 * 60,000 / 3 = 18,000
    assert shared.max_request_tokens == max(base.max_request_tokens, 6000)    # 0.9 * 60,000 / 9


# ============================================================================================== S2: the pre-index
def test_a_preindex_in_progress_is_never_stopped_for_another_file(env, indexed_small):
    m = env.manager
    assert config.MAX_PARALLEL_JOBS == 2 and config.PREINDEX_PARALLEL == 1
    a = env.session(indexed=False, owner="owner-a")
    m.want_index(a.id)
    m._tick()
    (_, index_child), = env.indexes
    idx = indexdb.index_dir(a.dir)
    idx.mkdir(exist_ok=True)
    (idx / "status.json").write_text(json.dumps({"state": "building", "stage": "attachments", "done": 9000,
                                                 "total": 10000}))
    (idx / "index.db.part").write_bytes(b"made up progress")

    def queued_file(letter):
        f = Session(id=letter * 24, owner=f"owner-{letter}", filename=f"{letter}.pst", length=10,
                    dir=m.root / (letter * 24), state="queued")
        f.dir.mkdir()
        with m.lock:
            m.sessions[f.id] = f
            m.queue.append(f.id)
        return f

    b = queued_file("b")
    m._tick()
    assert b.state == "processing"
    c = queued_file("c")
    m._tick()
    m._tick()
    assert not index_child.terminated and a.preindex is index_child           # never stopped
    assert (idx / "index.db.part").exists() and indexdb.status(a.dir)["done"] == 9000
    assert c.state == "queued"                                                # it waits for a reading slot
    env.ingest.made[0].end(1)                                                 # b's reading ends
    m._tick()
    assert c.state == "processing" and not index_child.terminated
    # the pre-index finishes what it started: ready, built once
    shutil.rmtree(idx)
    shutil.copytree(indexdb.index_dir(indexed_small.dir), idx)
    index_child.end(0)
    m._tick()
    assert a.index_ready and len(env.indexes) == 1 and a.index_attempts == 0


# ============================================================================================== S4: a busy service
def _busy():
    return fake_ai.make_error(ProviderUnavailable, "busy")


def test_busy_service_retries_with_growing_short_waits(tmp_path):
    clock = FakeClock()
    lim = Limiter(Ledger(tmp_path / "l.json", "m"), tpm=8000, rpd=1000, tpd=200_000, clock=clock,
                  sleep=clock.sleep)
    prov = ScriptedProvider([_busy(), _busy(), _busy(), fake_ai.chat_result({"content": "ok"})])
    waits = []
    result = llm.call(prov, lim, _req(400, 200), should_stop=lambda: False,
                      on_wait=lambda s, why: waits.append((s, why)))
    assert result.data == {"content": "ok"}
    assert waits == [(2, "server_busy"), (10, "server_busy"), (30, "server_busy")]


def test_a_one_minute_outage_is_waited_out_without_a_pause(tmp_path):
    """Before: 2 + 5 + 15 + 30 s of retries, then a fixed 5-minute pause for an outage of one minute."""
    clock = FakeClock()
    lim = Limiter(Ledger(tmp_path / "l.json", "m"), tpm=8000, rpd=1000, tpd=200_000, clock=clock,
                  sleep=clock.sleep)
    back = clock() + 60

    def service(req):
        if clock() < back:
            raise _busy()
        return fake_ai.chat_result({"content": "ok"})

    prov = ScriptedProvider([service] * 10)
    result = llm.call(prov, lim, _req(400, 200), should_stop=lambda: False, on_wait=lambda s, why: None)
    assert result.data == {"content": "ok"} and clock() - (back - 60) < 120


def test_the_busy_wait_is_shown_in_the_chat_line(indexed_small, ask_runner, tmp_path):
    """Each wait is the chat line's note while it lasts ("The AI service is busy; trying again in 10 s")."""
    ask_dir = tmp_path / "asks" / "busyaskbusyask00"
    with AskStore(ask_dir, create=True) as st:
        st.put("request", synth.Q_JAVA_2024)
        st.put("kind", "question")
    oracle = OracleProvider(indexed_small.truth)
    notes = []

    def note_then_answer(req):
        notes.append(askstore.AskStore.read_state(ask_dir).get("note"))
        return oracle.chat(req)

    prov = ScriptedProvider([_busy(), _busy(), note_then_answer], fallback=oracle)
    code, _ = ask_runner(indexed_small, synth.Q_JAVA_2024, prov, clock=FakeClock(), ask_dir=ask_dir)
    assert code == askjob.EXIT_DONE
    assert notes == ["The AI service is busy; trying again in 10 s"]
    events = [json.loads(x) for x in (ask_dir / "events.jsonl").read_text().splitlines()]
    assert [(e["seconds"], e["why"]) for e in events if e["type"] == "wait"] == [(2, "server_busy"),
                                                                                (10, "server_busy")]


def test_busy_pauses_grow_and_start_again_short_once_answered(indexed_small, ask_runner):
    clock = FakeClock()
    oracle = OracleProvider(indexed_small.truth)
    prov = ScriptedProvider([None, None] + [_busy()] * 5, fallback=oracle)
    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov, clock=clock)
    assert code == askjob.EXIT_PAUSED
    pauses = []
    st = state_of_dir(ask_dir)
    assert st["state"] == "paused" and st["why"] == "busy" and st["label"] == askjob.LABEL_PAUSED_BUSY
    pauses.append(st["resume_at"] - clock())
    for _ in range(3):                               # still busy after each pause
        clock.advance(st["resume_at"] - clock())
        code, _ = ask_runner(indexed_small, synth.Q_JAVA_2024, ScriptedProvider([_busy()] * 5, fallback=oracle),
                             clock=clock, ask_dir=ask_dir)
        assert code == askjob.EXIT_PAUSED
        st = state_of_dir(ask_dir)
        pauses.append(st["resume_at"] - clock())
    assert [round(p) for p in pauses] == [60, 120, 300, 300]
    clock.advance(st["resume_at"] - clock())
    code, _ = ask_runner(indexed_small, synth.Q_JAVA_2024, oracle, clock=clock, ask_dir=ask_dir)
    assert code == askjob.EXIT_DONE
    with AskStore(ask_dir) as s:
        assert not s.get("busy_pauses")              # answered: a later outage starts with a short pause again


def state_of_dir(ask_dir: Path) -> dict:
    return askstore.AskStore.read_state(ask_dir)


def test_limit_pauses_keep_the_time_the_service_gives(tmp_path):
    """Unchanged: a per-minute 429 waits what it says; a daily one pauses until the time the service gives."""
    clock = FakeClock()
    lim = Limiter(Ledger(tmp_path / "l.json", "m"), tpm=8000, rpd=1000, tpd=200_000, clock=clock,
                  sleep=clock.sleep)
    assert lim.on_rate_limited(fake_ai.rate_limited(retry_s=7.5, at=clock())) == pytest.approx(8.5)
    with pytest.raises(QuotaExhausted) as ei:
        lim.on_rate_limited(fake_ai.rate_limited(retry_s=150.0, at=clock()))
    assert ei.value.resume_at == pytest.approx(clock() + 150)
    assert isinstance(fake_ai.rate_limited(retry_s=1.0), RateLimited)


# ============================================================================================== S5: one drop, one upload
def _has_browser() -> bool:
    py = Path("/usr/bin/python3")
    if not py.exists():
        return False
    r = subprocess.run([str(py), "-c", "import playwright.sync_api"], capture_output=True, timeout=60)
    return r.returncode == 0


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.skipif(not _has_browser(), reason="needs Playwright for /usr/bin/python3 and Google Chrome")
def test_a_file_dropped_on_the_drop_box_is_uploaded_once_in_a_real_browser():
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": f"{HERE.parent}{os.pathsep}{HERE}"}
    server = subprocess.Popen([sys.executable, str(HERE / "dev_server.py"), "--size", "small", "--port", str(port),
                               "--delay", "0.05"], env=env, cwd=str(HERE.parent),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 120
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                if time.time() > deadline or server.poll() is not None:
                    pytest.fail("the dev server did not start")
                time.sleep(0.5)
        r = subprocess.run(["/usr/bin/python3", str(HERE / "speed7_drop_browser.py"), f"http://127.0.0.1:{port}"],
                           capture_output=True, text=True, timeout=180)
        if r.returncode != 0 and "Executable doesn't exist" in r.stderr + r.stdout:
            pytest.skip("Google Chrome is not installed")
        assert r.returncode == 0, r.stderr[-2000:]
        counts = json.loads(r.stdout.strip().splitlines()[-1])
    finally:
        # Ctrl-C, not SIGTERM: uvicorn raises the signal again once it has stopped, and only an interrupt lets
        # dev_server.py's own clean-up delete its synthetic temporary folder
        server.send_signal(signal.SIGINT)
        try:
            server.wait(30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(5)
    # one POST /api/uploads per dropped file: on the box, on the page around it, and a file dropped twice at once
    assert counts == {"box": 1, "page": 1, "box_twice": 1}


def test_a_waiting_request_goes_as_soon_as_the_others_real_counts_leave_room(tmp_path):
    """Its time was fixed by what was set aside for the others, mostly several times what they used: three questions at once
    waited over six minutes while six sevenths of the minute's room stood empty."""
    led = Ledger(tmp_path / "l.json", "m")
    assert led.reserve("a", 60_000, 1000.0, 100_000) == 0 and led.reserve("b", 60_000, 1001.0, 100_000) == pytest.approx(59, abs=0.01)
    assert led.reserve("c", 30_000, 1002.0, 100_000) == pytest.approx(58, abs=0.01)         # behind b, though it would fit now
    led.record(prompt=52_000, cached=45_000, completion=400, t=1005.0, rid="a")             # 7,400 of the 60,000 set aside
    assert led.reserve("c", 30_000, 1005.5, 100_000) == 0.0                                 # b's 60,000 and its own fit together
    assert led.reserve("b", 60_000, 1006.0, 100_000) == 0.0


def test_the_line_keeps_its_order_and_a_large_request_is_never_passed(tmp_path):
    led = Ledger(tmp_path / "l.json", "m")
    assert led.reserve("a", 50_000, 1000.0, 100_000) == 0
    big = led.reserve("big", 90_000, 1001.0, 100_000)
    for k in range(20):                                 # small ones keep coming and asking
        assert led.reserve(f"s{k % 4}", 5_000, 1002.0 + k, 100_000) >= big - 25
    assert led.reserve("big", 90_000, 1060.1, 100_000) == 0.0
    assert led.reserve("s0", 5_000, 1060.2, 100_000) == 0.0 and led.reserve("s1", 5_000, 1060.3, 100_000) == 0.0
    assert led.reserve("s2", 5_000, 1060.4, 100_000) > 0
