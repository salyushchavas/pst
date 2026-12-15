"""Backend hardening: one JSON error shape for every /api error, each browser's and address's share of the day's AI
allowance, ask.db made outside the manager lock (and /healthz without it), events read from a byte offset, the
ledger in per-minute buckets (migrated, never reset), ask.db's schema version, and one list made at a time per
browser."""
import json
import logging
import sqlite3
import threading
import time

import pytest

pytest.importorskip("httpx")

from pstviewer import app as web  # noqa: E402
from pstviewer import askjob, askstore, config, ratelimit, sessions  # noqa: E402
from pstviewer.ratelimit import DAY, Ledger  # noqa: E402
from pstviewer.sessions import SessionError, manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (fixture)
from test_ask_sessions import child_ends, entries, env, state_of  # noqa: E402,F401  (fixture)


# ---------------------------------------------------------------------------------------------- 1. error shape
def test_validation_error_is_a_plain_400(site):
    s = site()
    r = s.c.get(s.url("/asks/abcdefghijklmnop/events"), params={"after": "not-a-number"})
    assert r.status_code == 400
    body = r.json()
    assert body["code"] == "bad_request" and "detail" not in body and "not valid" in body["error"]


def test_locked_database_is_a_retryable_503(site, monkeypatch):
    s = site()

    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(config, "ask_info", locked)
    r = s.c.get("/api/config")
    assert r.status_code == 503 and r.json() == {"error": web.BUSY, "code": "busy"}
    assert r.headers["Retry-After"] == "2" and r.headers["Cache-Control"] == "no-store"


def test_unexpected_error_is_json_and_only_its_type_is_logged(site, monkeypatch, caplog):
    s = site()

    def broken():
        raise RuntimeError("Subject: SECRET mailbox words")

    monkeypatch.setattr(config, "ask_info", broken)
    with caplog.at_level(logging.DEBUG):
        r = s.c.get("/api/config")
    assert r.status_code == 500 and r.json() == {"error": web.INTERNAL, "code": "internal"}
    assert r.headers["X-Content-Type-Options"] == "nosniff"          # the guard still adds its headers
    assert "RuntimeError" in caplog.text and "SECRET" not in caplog.text
    assert s.sid not in caplog.text


# ---------------------------------------------------------------------------------------------- 2. user share
def _ledger(m) -> Ledger:
    return Ledger(m.ledger_path(), config.GROQ_MODEL)


def _cap_tokens() -> int:
    return int(config.ASK_USER_SHARE * config.GROQ_TOKENS_PER_DAY)


def test_a_browser_over_its_share_is_refused_with_the_reset_time(env, monkeypatch):
    monkeypatch.setattr(config, "ASK_USER_SHARE", 0.4)
    m = env.manager
    s = env.session(owner="heavy")
    t0 = time.time() - 3600
    _ledger(m).charge(sessions._user_keys("heavy", ""), requests=10, tokens=_cap_tokens(), t=t0)
    with pytest.raises(SessionError) as e:
        m.start_ask(s.id, s.owner, "Java placements in 2024")
    assert e.value.status == 429 and e.value.code == "share_used"
    assert "about 23 hours" in str(e.value) and e.value.extra["resume_at"] == pytest.approx(t0 + DAY, abs=5)
    assert not (s.dir / "asks").exists() or not any((s.dir / "asks").iterdir())
    m.start_ask(s.id, s.owner, "Everyone in this mailbox", "directory")   # lists need no AI: still made
    other = env.session(owner="light")
    m.start_ask(other.id, other.owner, "Java placements in 2024")         # another browser is not held up


def test_the_same_address_shares_one_share(env, monkeypatch):
    m = env.manager
    a = env.session(owner="cookie-1")
    a.client = "198.51.100.7"
    _ledger(m).charge(sessions._user_keys("cookie-1", "198.51.100.7"), requests=1, tokens=_cap_tokens(),
                      t=time.time())
    b = env.session(owner="cookie-2")              # a new cookie, the same network address
    b.client = "198.51.100.7"
    with pytest.raises(SessionError) as e:
        m.start_ask(b.id, b.owner, "Java placements in 2024")
    assert e.value.code == "share_used"
    raw = m.ledger_path().read_text()
    assert "198.51.100.7" not in raw and "cookie-1" not in raw    # hashed keys only


def test_no_share_in_local_mode_or_at_one(env, monkeypatch):
    m = env.manager
    s = env.session(owner="solo")
    _ledger(m).charge(sessions._user_keys("solo", ""), requests=1, tokens=_cap_tokens() * 2, t=time.time())
    monkeypatch.setattr(config, "ASK_USER_SHARE", 1.0)
    assert m.share_reset_at("solo", "", time.time()) is None
    monkeypatch.setattr(config, "ASK_USER_SHARE", 0.4)
    monkeypatch.setattr(config, "MODE", "local")
    assert m.share_reset_at("solo", "", time.time()) is None
    monkeypatch.setattr(config, "MODE", "server")
    assert m.share_reset_at("solo", "", time.time()) is not None


def test_what_the_child_spends_is_charged_and_a_running_ask_over_its_share_waits(env):
    m = env.manager
    s = env.session(owner="busy-bee")
    aid, _ = m.start_ask(s.id, s.owner, "Java placements in 2024")
    m._tick()
    assert s.ask_running == aid
    led = _ledger(m)
    led.record(prompt=_cap_tokens(), cached=0, completion=10, t=time.time())    # the child's requests
    m._last_watch = 0
    m._tick()
    used = led.used(sessions._user_keys("busy-bee", "")[0], time.time())
    assert sum(b[2] for b in used) == _cap_tokens() + 10
    assert (s.dir / "asks" / aid / "yield.flag").exists()          # told to stop after its batch
    (s.dir / "asks" / aid / "yield.flag").unlink()
    child_ends(env, askjob.EXIT_YIELD, state="queued", why="yield", label="Taking turns")
    st = state_of(s, aid)
    assert st["state"] == "paused" and st["why"] == "share" and st["resume_at"] > time.time() + DAY - 120
    assert entries(m) == [aid] and m.ai_queue[0].not_before == pytest.approx(st["resume_at"])
    launched = len(env.launched)
    m._tick()
    assert len(env.launched) == launched                           # it waits for its share
    other = env.session(owner="someone-else")
    aid_b, _ = m.start_ask(other.id, other.owner, "Guidewire placements")
    m._tick()
    assert other.ask_running == aid_b                              # others go first
    assert sum(b[2] for b in led.used(sessions._user_keys("someone-else", "")[0], time.time())) == 0


def test_share_refusal_over_the_api_has_the_reset_time(site):
    s = site()
    sess = manager.sessions[s.sid]
    _ledger(manager).charge(sessions._user_keys(sess.owner, sess.client), requests=1, tokens=_cap_tokens(),
                            t=time.time())
    r = s.ask("Java placements in 2024")
    assert r.status_code == 429
    body = r.json()
    assert body["code"] == "share_used" and "share" in body["error"] and body["resume_at"] > time.time()


# ---------------------------------------------------------------------------------------------- 3. the lock
def test_healthz_and_the_lock_stay_free_while_an_ask_db_is_made(site, monkeypatch):
    s = site()
    entered, release = threading.Event(), threading.Event()
    real = sessions.Manager._create_store

    def slow(*args, **kwargs):
        entered.set()
        release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(sessions.Manager, "_create_store", staticmethod(slow))
    out = {}
    t = threading.Thread(target=lambda: out.update(r=s.ask("Java placements in 2024")))
    t.start()
    try:
        assert entered.wait(10)
        t0 = time.monotonic()
        r = s.c.get("/healthz")
        assert r.status_code == 200 and r.json()["files_open"] >= 1
        assert time.monotonic() - t0 < 1.0
        got = manager.lock.acquire(timeout=1.0)                    # nobody holds the manager lock meanwhile
        assert got
        manager.lock.release()
    finally:
        release.set()
        t.join(20)
    assert out["r"].status_code == 201


def test_session_gone_while_its_ask_db_was_made(env, monkeypatch):
    m = env.manager
    s = env.session()
    real = sessions.Manager._create_store

    def and_gone(ask_dir, *args, **kwargs):
        real(ask_dir, *args, **kwargs)
        out["dir"] = ask_dir
        with m.lock:
            m.sessions.pop(s.id)

    out = {}
    monkeypatch.setattr(sessions.Manager, "_create_store", staticmethod(and_gone))
    with pytest.raises(SessionError) as e:
        m.start_ask(s.id, s.owner, "Java placements in 2024")
    assert e.value.status == 404
    assert not out["dir"].exists() and not s.asks and not m.ai_queue


# ---------------------------------------------------------------------------------------------- 4. events
def _naive(ask_dir, after):
    lines = (ask_dir / "events.jsonl").read_text().split("\n")[:-1]
    return [dict(json.loads(x), seq=n) for n, x in enumerate(lines, 1) if n > after]


def test_events_are_read_from_where_the_last_poll_ended(tmp_path):
    d = tmp_path / "ask"
    st = askstore.AskStore(d, create=True)
    for i in range(30):
        st.event("state", label=f"step {i}")
    ev, last = askstore.AskStore.events_after(d, 0, 10)
    assert last == 10 and ev == _naive(d, 0)[:10]
    path = d / "events.jsonl"
    line, offset = askstore._event_offset(path, path.stat(), 10)
    assert line == 10 and offset == len(b"".join(path.read_bytes().splitlines(keepends=True)[:10]))
    ev, last = askstore.AskStore.events_after(d, 10, 200)
    assert last == 30 and ev == _naive(d, 10)
    assert askstore.AskStore.events_after(d, 30, 200) == ([], 30)
    assert askstore.AskStore.events_after(d, 99, 200) == ([], 99)   # past the end: nothing, cursor kept
    assert askstore.AskStore.events_after(d, 5, 3)[0] == _naive(d, 5)[:3]   # an older cursor (another tab)
    with open(path, "a") as f:
        f.write('{"type": "half')                                    # being written right now
    assert askstore.AskStore.events_after(d, 30, 200) == ([], 30)
    with open(path, "a") as f:
        f.write('"}\n')
    ev, last = askstore.AskStore.events_after(d, 30, 200)
    assert last == 31 and ev == [{"type": "half", "seq": 31}]
    st.close()


def test_a_new_events_file_is_not_read_from_an_old_offset(tmp_path):
    d = tmp_path / "ask"
    st = askstore.AskStore(d, create=True)
    for i in range(5):
        st.event("state", label=f"old {i}")
    assert askstore.AskStore.events_after(d, 0, 200)[1] == 5
    st.close()
    (d / "events.jsonl").unlink()
    (d / "events.jsonl").write_text("".join(json.dumps({"type": "new", "n": i}) + "\n" for i in range(7)))
    ev, last = askstore.AskStore.events_after(d, 5, 200)
    assert last == 7 and [e["n"] for e in ev] == [5, 6]


# ---------------------------------------------------------------------------------------------- 5. the ledger
def test_a_v2_ledger_is_migrated_not_reset(tmp_path):
    path = tmp_path / "ai-ledger.json"
    now = 1_718_000_000.0
    old = [[now - 3600 + i, 1, 1000] for i in range(50)] + [[now - 600, 2, 500]]
    path.write_text(json.dumps({"v": 2, "models": {"m": {"entries": old, "cpt": 3.0, "probe_at": None}}}))
    led = Ledger(path, "m")
    assert led.window(now) == {"requests": 52, "tokens": 50_500}
    led.record(prompt=100, cached=0, completion=0, t=now)
    data = json.loads(path.read_text())
    assert data["v"] == ratelimit.LEDGER_VERSION
    assert led.window(now) == {"requests": 53, "tokens": 50_600}
    assert len(data["models"]["m"]["entries"]) <= 4               # per-minute buckets, not one per request
    assert data["models"]["m"]["cpt"] == 3.0


def test_the_ledger_is_parsed_once_per_change(tmp_path, monkeypatch):
    path = tmp_path / "ai-ledger.json"
    Ledger(path, "m").record(prompt=10, cached=0, completion=0, t=1_718_000_000.0)
    parses = []
    real = Ledger._parse
    monkeypatch.setattr(Ledger, "_parse", lambda self: (parses.append(1), real(self))[1])
    for _ in range(20):                                            # the panel's status polls
        lim = ratelimit.Limiter(Ledger(path, "m"), tpm=8000, rpd=1000, tpd=200_000,
                                clock=lambda: 1_718_000_000.0)
        lim.allowance()
    assert len(parses) == 1
    Ledger(path, "m").record(prompt=10, cached=0, completion=0, t=1_718_000_001.0)
    n = len(parses)
    Ledger(path, "m").window(1_718_000_002.0)
    assert len(parses) == n + 1


def test_minute_buckets_keep_the_latest_time(tmp_path):
    led = Ledger(tmp_path / "l.json", "m")
    t = 1_718_000_070.0                                            # 30 s into a minute
    led.record(prompt=100, cached=0, completion=0, t=t)
    led.record(prompt=100, cached=0, completion=0, t=t + 15)
    led.record(prompt=100, cached=0, completion=0, t=t + 30)        # the next minute
    entries = json.loads((tmp_path / "l.json").read_text())["models"]["m"]["entries"]
    assert entries == [[t + 15, 2, 200], [t + 30, 1, 100]]
    assert led.window(t + 15 + DAY - 1)["tokens"] == 300            # nothing leaves before its last request
    assert led.spent() == (3, 300)


# ---------------------------------------------------------------------------------------------- 6. schema version
def test_ask_db_has_a_schema_version_and_old_ones_are_upgraded(tmp_path, monkeypatch):
    d = tmp_path / "ask"
    st = askstore.AskStore(d, create=True)
    assert st.schema_version() == askstore.SCHEMA_VERSION
    st.conn.execute("PRAGMA user_version=0")                       # as made before the version was kept
    st.close()
    assert askstore.AskStore(d).schema_version() == askstore.SCHEMA_VERSION
    ran = []
    monkeypatch.setattr(askstore, "SCHEMA_VERSION", askstore.SCHEMA_VERSION + 1)
    monkeypatch.setitem(askstore.MIGRATIONS, askstore.SCHEMA_VERSION - 1, lambda c: ran.append(1))
    st = askstore.AskStore(d)
    assert ran == [1] and st.schema_version() == askstore.SCHEMA_VERSION
    st.close()
    askstore.AskStore(d).close()
    assert ran == [1]                                              # once


# ---------------------------------------------------------------------------------------------- 8. static lists
def test_one_list_at_a_time_per_browser(env, monkeypatch):
    m = env.manager
    a, b = env.session(owner="lister"), env.session(owner="lister")
    started, release = threading.Event(), threading.Event()
    real = askjob.run_static

    def slow(ask_dir, session_dir):
        started.set()
        release.wait(10)
        return real(ask_dir, session_dir)

    monkeypatch.setattr(askjob, "run_static", slow)
    aid1, st1 = m.start_ask(a.id, a.owner, "Everyone in this mailbox", "directory")
    aid2, st2 = m.start_ask(b.id, b.owner, "Everyone in this mailbox", "directory")
    assert st1 == st2 == "searching"
    out, t3 = {}, None
    t = threading.Thread(target=lambda: out.update(state=m.build_static(a.id, aid1)))
    t.start()
    try:
        assert started.wait(10)
        with pytest.raises(SessionError) as e:
            m.build_static(b.id, aid2)
        assert e.value.status == 429 and e.value.code == "busy"
        assert aid2 not in b.asks and not (b.dir / "asks" / aid2).exists()     # nothing left behind
        other = env.session(owner="another-browser")
        aid3, _ = m.start_ask(other.id, other.owner, "Everyone in this mailbox", "directory")
        started.clear()
        t3 = threading.Thread(target=lambda: out.update(other=m.build_static(other.id, aid3)))
        t3.start()                                                  # another browser is not held up
        assert started.wait(10)
    finally:
        release.set()
        t.join(20)
        if t3 is not None:
            t3.join(20)
    assert out["state"] == "done" and out["other"] == "done"
    aid4, _ = m.start_ask(b.id, b.owner, "Everyone in this mailbox", "directory")
    assert m.build_static(b.id, aid4) == "done"                     # free again once the first is made


def test_a_second_list_over_the_api_is_a_busy_429(site, monkeypatch):
    s = site()
    started, release = threading.Event(), threading.Event()
    real = askjob.run_static

    def slow(ask_dir, session_dir):
        started.set()
        release.wait(10)
        return real(ask_dir, session_dir)

    monkeypatch.setattr(askjob, "run_static", slow)
    out = {}
    t = threading.Thread(target=lambda: out.update(r=s.ask("Everyone in this mailbox", kind="directory")))
    t.start()
    try:
        assert started.wait(10)
        r = s.ask("Everyone in this mailbox", kind="directory")
        assert r.status_code == 429 and r.json()["code"] == "busy" and "list" in r.json()["error"]
    finally:
        release.set()
        t.join(20)
    assert out["r"].status_code == 201
    assert len(s.c.get(s.url("/ask/status")).json()["asks"]) == 1
