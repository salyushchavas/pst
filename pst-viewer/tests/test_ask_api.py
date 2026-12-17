"""The Ask routes end to end (spec 4.6 and 14): TestClient over the real app and Manager, with the AI child run in
a thread by OracleProvider (never Groq). Covers the off switch, the whole life of an ask, owners, the Ask code,
request sizes and what events may contain."""
import hashlib
import json
import secrets
import shutil
import time

import pytest

pytest.importorskip("httpx")
from starlette.testclient import TestClient  # noqa: E402

import fake_ai  # noqa: E402
import synth  # noqa: E402
from fake_ai import OracleProvider  # noqa: E402
from pstviewer import app as web  # noqa: E402
from pstviewer import askstore, config, sessions  # noqa: E402
from pstviewer.sessions import FINAL_STATES, Session, manager  # noqa: E402

H = {"X-PSTV": "1"}
FAKE_KEY = "gsk_test_" + "0" * 40          # never a real key; GROQ_BASE_URL stays unroutable (conftest)
WAIT_S = 60


class _Made:
    """What POST /asks answers, for a question started on the manager (Site.depth "planned")."""

    def __init__(self, status_code: int, body: dict):
        self.status_code, self._body = status_code, body
        self.text = json.dumps(body)

    def json(self) -> dict:
        return self._body


class Site:
    """One running app with one synthetic mailbox registered for the first browser."""

    def __init__(self, main: TestClient, sid: str, truth: dict, provider: OracleProvider, depth: str | None = None):
        self.c, self.sid, self.truth, self.provider = main, sid, truth, provider
        # A question typed in the chat in Moderate goes to the lookup AI as typed. The list and table engines are
        # reached as In depth reaches them: "deep" (tests marked in_depth) asks In depth and presses Start once;
        # "planned" (tests marked planned) starts the question on the manager with no plan, so it is planned (PLAN,
        # or the rules without the AI) and read as a Moderate read is (what the search found, no Start)
        self.depth = depth
        self._started: set[str] = set()

    def url(self, tail: str = "") -> str:
        return f"/api/sessions/{self.sid}{tail}"

    def ask(self, request: str, *, kind: str = "question", client: TestClient | None = None):
        if self.depth == "planned" and client is None:
            owner = manager.sessions[self.sid].owner
            try:
                aid, state = manager.start_ask(self.sid, owner, request, kind)
                if kind in askstore.STATIC_KINDS and state == "searching":
                    state = manager.build_static(self.sid, aid)
            except sessions.SessionError as e:
                return _Made(e.status, {"error": str(e), "code": e.code})
            return _Made(201, {"id": aid, "state": state})
        body = {"request": request, "kind": kind, **({"depth": self.depth} if self.depth == "deep" else {})}
        return (client or self.c).post(self.url("/asks"), json=body, headers=H)

    def get(self, aid: str, client: TestClient | None = None) -> dict:
        r = (client or self.c).get(self.url(f"/asks/{aid}"))
        assert r.status_code == 200, r.text
        return r.json()

    def wait(self, aid: str, states=FINAL_STATES, timeout: float = WAIT_S) -> dict:
        end = time.monotonic() + timeout
        while True:
            a = self.get(aid)
            if self.depth == "deep" and a["state"] == "partial" and a.get("confirm") and aid not in self._started:
                # In depth shows what its read will cost and waits for Start: pressed once, as the user does
                self._started.add(aid)
                assert self.post(aid, "/continue").status_code == 200
                while self.get(aid)["state"] == "partial":       # until the read has started
                    assert time.monotonic() < end, "In depth did not start"
                    time.sleep(0.02)
                continue
            if a["state"] in states:
                return a
            assert time.monotonic() < end, f"ask still {a['state']}: {a['label']}"
            time.sleep(0.05)

    def post(self, aid: str, tail: str, body: dict | None = None):
        return self.c.post(self.url(f"/asks/{aid}{tail}"), json=body or {}, headers=H)

    def table(self, aid: str, **params) -> dict:
        r = self.c.get(self.url(f"/asks/{aid}/table"), params=params)
        assert r.status_code == 200, r.text
        return r.json()

    def events(self, aid: str) -> list[dict]:
        out, after = [], 0
        while True:
            r = self.c.get(self.url(f"/asks/{aid}/events"), params={"after": after}).json()
            out += r["events"]
            if r["last"] == after:
                return out
            after = r["last"]


def _register(owner_raw: str, src) -> str:
    """Put a copy of a synthetic session under the Manager, owned by the browser whose cookie is owner_raw."""
    sid = secrets.token_urlsafe(18)
    dest = manager.root / sid
    shutil.copytree(src.dir, dest, ignore=shutil.ignore_patterns("asks"))
    s = Session(id=sid, owner=hashlib.sha256(owner_raw.encode()).hexdigest(), filename="synthetic.pst",
                length=(dest / "mail.db").stat().st_size, dir=dest, state="ready")
    with manager.lock:
        manager.sessions[sid] = s
    return sid


@pytest.fixture()
def site(tmp_path, monkeypatch, indexed_small, request):
    """site(key=True, delay=0, **config) -> Site. The first call starts the app."""
    opened: list[TestClient] = []
    web._fails_by_ip.clear()
    web._fails_all.clear()
    web._ask_fails.by_ip.clear()
    web._ask_fails.all.clear()

    def make(*, key: bool = True, delay: float = 0.0, **settings) -> Site:
        monkeypatch.setattr(config, "WORK_DIR", tmp_path / "work")
        monkeypatch.setattr(config, "MODE", "server")
        monkeypatch.setattr(config, "LOCAL_FILES", False)
        monkeypatch.setattr(config, "BIND_HOST", "127.0.0.1")
        monkeypatch.setattr(config, "ALLOWED_HOSTS", frozenset({"localhost", "127.0.0.1", "::1"}))
        monkeypatch.setattr(config, "_GROQ_KEY", FAKE_KEY if key else "")
        monkeypatch.setattr(config, "ASK_CODE", "")
        for k, v in settings.items():
            monkeypatch.setattr(config, k, v)
        provider = OracleProvider(indexed_small.truth, delay=delay)
        monkeypatch.setattr(manager, "ask_launcher", fake_ai.thread_ask_launcher(provider))
        monkeypatch.setattr(manager, "preindex_launcher", fake_ai.thread_preindex_launcher())
        main = TestClient(web.app, base_url="http://127.0.0.1", client=("203.0.113.5", 50000))
        main.__enter__()
        opened.append(main)
        main.get("/static/icon.svg")               # the browser gets its signed owner cookie
        sid = _register(main.cookies.get("pstv_owner"), indexed_small)
        depth = "deep" if "in_depth" in request.keywords else "planned" if "planned" in request.keywords else None
        return Site(main, sid, indexed_small.truth, provider, depth=depth)

    yield make
    for c in opened:
        c.__exit__(None, None, None)


def other_browser(addr=("203.0.113.9", 50000)) -> TestClient:
    c = TestClient(web.app, base_url="http://127.0.0.1", client=addr)
    c.get("/static/icon.svg")
    return c


# ---------------------------------------------------------------------------------------------- off switch
def test_ask_off_without_a_key(site):
    s = site(key=False)
    info = s.c.get("/api/config").json()["ask"]
    assert info["enabled"] is False and FAKE_KEY not in json.dumps(info)
    for method, tail in (("GET", "/ask/status"), ("POST", "/asks"), ("GET", "/asks/abcdefghijklmnop"),
                         ("POST", "/asks/abcdefghijklmnop/refine"), ("GET", "/asks/abcdefghijklmnop/download")):
        r = s.c.request(method, s.url(tail), headers=H, json={"request": "x"} if method == "POST" else None)
        assert r.status_code == 404 and r.json()["code"] == "ask_off", (method, tail)
    assert s.c.post("/api/ask-access", json={"code": "x"}, headers=H).json()["code"] == "ask_off"


def test_config_shows_ask_without_the_key(site):
    s = site()
    info = s.c.get("/api/config").json()["ask"]
    assert info["enabled"] is True and info["needs_code"] is False and info["provider"] == "Groq"
    assert "Groq" in info["privacy"]
    assert FAKE_KEY not in s.c.get("/api/config").text


# ---------------------------------------------------------------------------------------------- the life of an ask
@pytest.mark.planned
def test_create_poll_table_with_sources(site):
    s = site()
    st = s.c.get(s.url("/ask/status")).json()
    assert st["enabled"] and st["unlocked"] and st["index"]["state"] == "ready"
    r = s.ask(synth.Q_JAVA_2024)
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    assert r.json()["state"] in ("queued", "planning", "searching", "reading")
    a = s.wait(aid)
    assert a["state"] == "done", a
    assert a["understood"] and a["stages"] and a["usage"]["requests"] == len(s.provider.requests)
    assert a["partial"] is False and a["current_v"] >= 1
    assert any(x["id"] == aid for x in s.c.get(s.url("/ask/status")).json()["asks"])
    t = s.table(aid)
    want = len(s.truth["questions"][synth.Q_JAVA_2024]["answer"])
    assert t["total"] == want == t["counts"]["answer"]
    for row in t["rows"]:
        for key, cell in row["cells"].items():
            if cell["flag"] in ("missing", "pending"):
                continue
            assert cell["src"] and cell["src_total"] >= 1, (key, cell)
            for src in cell["src"]:
                assert src["item_id"] and "subject" in src and "quote" in src and src["check"]
    kinds = {e.get("type") or e.get("kind") for e in s.events(aid)}
    assert kinds and None not in kinds


@pytest.mark.planned
def test_ops_undo_and_stale_versions(site):
    s = site()
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    v = s.wait(aid)["current_v"]
    r = s.post(aid, "/ops", {"ops": [{"op": "hide_column", "column": "rate"}], "base_v": v + 5})
    assert r.status_code == 409 and r.json()["code"] == "stale"
    r = s.post(aid, "/ops", {"ops": [{"op": "explode"}], "base_v": v})
    assert r.status_code == 400 and r.json()["code"] == "bad_op"
    calls = len(s.provider.requests)
    r = s.post(aid, "/ops", {"ops": [{"op": "hide_column", "column": "rate"}], "base_v": v})
    assert r.status_code == 200, r.text
    v2 = r.json()["v"]
    assert v2 == v + 1 and r.json()["queued"] is False
    assert len(s.provider.requests) == calls                     # a local change makes no AI call
    cols = {c["key"]: c for c in s.table(aid)["columns"]}
    assert cols["rate"].get("hidden") is True
    assert s.post(aid, "/undo", {"base_v": v}).status_code == 409
    r = s.post(aid, "/undo", {"base_v": v2})
    assert r.status_code == 200 and r.json()["v"] == v
    assert s.post(aid, "/ops", {"ops": [], "base_v": v}).status_code == 400
    assert s.post(aid, "/ops", {"ops": [{"op": "sort"}], "base_v": "1"}).status_code == 400


@pytest.mark.planned
def test_counts_shown_follow_the_table_after_a_change(site):
    """Deleting a row changes the Done line and the History count; Undo brings them back."""
    s = site()
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    a = s.wait(aid)
    rows = a["progress"]["rows"]
    assert rows >= 2 and f"· {rows} rows ·" in a["label"]
    first = s.table(aid)["rows"][0]["id"]
    r = s.post(aid, "/ops", {"ops": [{"op": "delete_rows", "rows": [first]}], "base_v": a["current_v"]})
    assert r.status_code == 200, r.text
    a = s.get(aid)
    assert a["progress"]["rows"] == rows - 1 and f"· {rows - 1} rows ·" in a["label"]
    listed = next(x for x in s.c.get(s.url("/ask/status")).json()["asks"] if x["id"] == aid)
    assert listed["rows"] == rows - 1
    assert s.post(aid, "/undo", {"base_v": a["current_v"]}).status_code == 200
    a = s.get(aid)
    assert a["progress"]["rows"] == rows and f"· {rows} rows ·" in a["label"]


@pytest.mark.planned
def test_refine_local_then_queued(site):
    s = site()
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    v = s.wait(aid)["current_v"]
    calls = len(s.provider.requests)
    r = s.post(aid, "/refine", {"text": "hide Rate", "base_v": v})
    assert r.status_code == 200 and r.json()["kind"] == "local"
    assert len(s.provider.requests) == calls                     # a local change makes no AI call
    v = r.json()["v"]
    r = s.post(aid, "/refine", {"text": "show their visa status too", "base_v": v})
    assert r.status_code == 200 and r.json()["kind"] == "queued", r.text
    deadline = time.monotonic() + WAIT_S
    started = False
    while not any(r.purpose == "refine" for r in s.provider.requests) or s.get(aid)["state"] != "done":
        assert time.monotonic() < deadline
        a = s.get(aid)
        if a["confirm"] and a["confirm"].get("column") and not started:
            # the new column reads more than this browser's share has left: its cost is shown first
            # (r4-product-3), and Start reads it
            assert s.post(aid, "/continue").status_code == 200
            started = True
        time.sleep(0.05)
    a = s.get(aid)
    assert a["current_v"] > v
    labels = [c["label"] for c in s.table(aid)["columns"]]
    assert "Visa status" in labels
    r = s.post(aid, "/refine", {"text": "x" * 501, "base_v": a["current_v"]})
    assert r.status_code == 400


def _refine_tasks(s: Site, aid: str) -> list:
    with askstore.AskStore(manager.sessions[s.sid].dir / "asks" / aid) as a:
        return a.tasks(kinds=("refine",))


@pytest.mark.planned
def test_one_typed_change_for_the_ai_at_a_time(site):
    """A second change for the AI while the first is being worked on is refused and leaves no task behind;
    so is AI work on a finished question while the same browser has another question running."""
    s = site()
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    v = s.wait(aid)["current_v"]
    s.provider.delay = 1.0
    r = s.post(aid, "/refine", {"text": "show their visa status too", "base_v": v})
    assert r.status_code == 200 and r.json()["kind"] == "queued", r.text
    r = s.post(aid, "/refine", {"text": "show their notice period too", "base_v": v})
    assert r.status_code == 409 and r.json()["code"] == "busy"
    assert "last change" in r.json()["error"]
    assert len(_refine_tasks(s, aid)) == 1
    s.provider.delay = 0.0
    deadline = time.monotonic() + WAIT_S
    started = False
    while _refine_tasks(s, aid)[0].status != "done" or s.get(aid)["state"] != "done":
        assert time.monotonic() < deadline
        a = s.get(aid)
        if a["confirm"] and a["confirm"].get("column") and not started:
            # filling the new column needs more than the share left: Start reads it (r4-product-3)
            assert s.post(aid, "/continue").status_code == 200
            started = True
        time.sleep(0.05)
    v = s.get(aid)["current_v"]
    s.provider.delay = 0.15
    r = s.ask(synth.Q_GUIDEWIRE)
    assert r.status_code == 201, r.text
    other = r.json()["id"]
    s.wait(other, states={"reading"})
    r = s.post(aid, "/refine", {"text": "show their notice period too", "base_v": v})
    # the running question is in this file's own chat: never "another file" (r4-product-6)
    assert r.status_code == 409 and r.json()["code"] == "busy" and r.json()["error"] == sessions.ONE_ACTIVE_ASK_HERE
    r = s.post(aid, "/ops", {"ops": [{"op": "add_column", "label": "Notice period"}], "base_v": v})
    assert r.status_code in (400, 409)
    assert len(_refine_tasks(s, aid)) == 1 and s.get(aid)["current_v"] == v
    s.post(other, "/stop")
    s.wait(other)


@pytest.mark.planned
def test_stop_continue_download_and_delete(site):
    s = site(delay=0.15)
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    s.wait(aid, states={"reading"})
    second = s.ask(synth.Q_GUIDEWIRE)
    assert second.status_code == 409 and second.json()["code"] == "busy"
    r = s.post(aid, "/stop")
    assert r.status_code == 200 and r.json()["state"] in ("stopping", "partial")
    a = s.wait(aid)
    assert a["state"] == "partial" and a["stopped"] is True and a["label"].endswith("Stopped by you.")
    r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "xlsx", "tz": -300})
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert "-partial.xlsx" in r.headers["content-disposition"]
    assert r.headers["cache-control"] == "no-store"
    r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "csv"})
    assert r.status_code == 200 and r.content.startswith("﻿".encode())
    assert "-partial.csv" in r.headers["content-disposition"]
    r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "pdf"})
    assert r.status_code == 200 and r.content.startswith(b"%PDF-") and r.headers["content-type"] == "application/pdf"
    assert "-partial.pdf" in r.headers["content-disposition"]
    r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"})
    assert r.status_code == 200 and r.content[:2] == b"PK" and "-partial.docx" in r.headers["content-disposition"]
    assert "wordprocessingml" in r.headers["content-type"]
    assert s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "exe"}).status_code == 400
    r = s.post(aid, "/continue")
    assert r.status_code == 200 and r.json()["state"] in ("queued", "planning", "searching", "reading", "done")
    a = s.wait(aid, states={"done"})
    assert a["stopped"] is False
    r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "xlsx"})
    assert "-partial" not in r.headers["content-disposition"]
    assert s.post(aid, "/continue").json()["code"] == "not_stopped"
    r = s.c.delete(s.url(f"/asks/{aid}"), headers=H)
    assert r.status_code == 204
    r = s.c.get(s.url(f"/asks/{aid}"))
    assert r.status_code == 404 and r.json()["code"] == "ask_gone"
    assert not (manager.sessions[s.sid].dir / "asks" / aid).exists()


def test_another_owner_gets_404(site):
    s = site()
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    s.wait(aid)
    stranger = other_browser()
    try:
        for tail in ("", "/table", "/events", "/download"):
            assert stranger.get(s.url(f"/asks/{aid}{tail}")).status_code == 404, tail
        assert stranger.post(s.url("/asks"), json={"request": "hi"}, headers=H).status_code == 404
        assert stranger.delete(s.url(f"/asks/{aid}"), headers=H).status_code == 404
    finally:
        stranger.close()
    assert s.get(aid)["state"] == "done"


def test_bad_ids_and_requests(site):
    s = site()
    assert s.c.get(s.url("/asks/short")).status_code == 404
    assert s.c.get(s.url("/asks/" + "a" * 16)).json()["code"] == "ask_gone"
    assert s.ask("").status_code == 400
    assert s.ask("x" * 1001).status_code == 400
    assert s.ask("hi", kind="poem").status_code == 400
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    assert s.c.get(s.url(f"/asks/{aid}/table"), params={"tab": "secrets"}).status_code == 400


def test_index_asked_for_reads_as_preparing(site, synth_small):
    """Opening Ask on a file with no index yet: the status says it is being prepared at once (not "missing"),
    so the panel keeps watching until it is ready."""
    s = site()
    sid = _register(s.c.cookies.get("pstv_owner"), synth_small)
    st = s.c.get(f"/api/sessions/{sid}/ask/status").json()
    assert st["index"]["state"] == "building" and st["index"]["label"].startswith("Preparing this mailbox")
    deadline = time.monotonic() + WAIT_S
    while st["index"]["state"] != "ready":
        assert st["index"]["state"] == "building" and time.monotonic() < deadline
        time.sleep(0.1)
        st = s.c.get(f"/api/sessions/{sid}/ask/status").json()


# ---------------------------------------------------------------------------------------------- the Ask code
def test_ask_code_gate_and_its_own_limiter(site):
    s = site(ASK_CODE="blue-heron-42", ACCESS_TRIES_PER_IP=3, ACCESS_TRIES_TOTAL=100)
    assert s.c.get("/api/config").json()["ask"]["needs_code"] is True
    st = s.c.get(s.url("/ask/status")).json()
    assert st["unlocked"] is False and st["asks"] == [] and st["index"]["state"] == "missing"
    r = s.ask(synth.Q_JAVA_2024)
    assert r.status_code == 403 and r.json()["code"] == "ask_code"
    for _ in range(3):
        r = s.c.post("/api/ask-access", json={"code": "wrong"}, headers=H)
        assert r.status_code == 403 and r.json()["code"] == "ask_code"
    r = s.c.post("/api/ask-access", json={"code": "blue-heron-42"}, headers=H)
    assert r.status_code == 429 and r.json()["code"] == "too_many_tries" and "retry-after" in r.headers
    assert not web._fails_by_ip and not web._fails_all          # the site's own code limiter is untouched
    other = other_browser(("203.0.113.77", 50000))
    try:
        r = other.post("/api/ask-access", json={"code": "blue-heron-42"}, headers=H)
        assert r.status_code == 200
        sc = r.headers.get("set-cookie", "")
        assert "pstv_ask=" in sc and "max-age" not in sc.lower() and "samesite=strict" in sc.lower()
        assert other.get(s.url("/ask/status")).status_code == 404     # someone else's file stays hidden
    finally:
        other.close()
    s.c.cookies.set("pstv_ask", "forged.0123456789abcdef0123456789abcdef")
    assert s.ask(synth.Q_JAVA_2024).status_code == 403


# ---------------------------------------------------------------------------------------------- sizes
def test_chunked_body_over_64kb_is_refused(site):
    s = site()

    def chunks():
        yield b'{"request": "'
        for _ in range(70):
            yield b"a" * 1024
        yield b'"}'

    r = s.c.post(s.url("/asks"), content=chunks(), headers={**H, "Content-Type": "application/json"})
    assert r.status_code == 413
    big = json.dumps({"request": "a" * (config.MAX_JSON_BYTES + 10)})
    assert s.c.post(s.url("/asks"), content=big, headers={**H, "Content-Type": "application/json"}).status_code == 413
    assert not s.c.get(s.url("/ask/status")).json()["asks"]


# ---------------------------------------------------------------------------------------------- directory and privacy
@pytest.mark.in_depth
def test_directory_returns_done_at_once(site):
    s = site()
    r = s.ask(synth.Q_DIRECTORY, kind="directory")
    assert r.status_code == 201 and r.json()["state"] == "done", r.text
    aid = r.json()["id"]
    assert s.table(aid)["total"] == len(s.truth["people"])
    assert not s.provider.requests                               # no AI for the directory
    r = s.post(aid, "/refine", {"text": "show their visa status too", "base_v": s.get(aid)["current_v"]})
    assert r.status_code == 400 and r.json()["code"] == "not_understood"
    # A question that is a directory request is built at once, also without AI
    r = s.ask("List everyone in this mailbox")
    assert r.status_code == 201 and r.json()["state"] == "done"


def test_events_carry_no_email_text(site):
    s = site()
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    s.wait(aid)
    text = json.dumps(s.events(aid))
    assert synth.CANARY not in text
    for v in s.truth["cases"]["C01"]["values"]:
        assert v not in text
    for case in ("P01", "N01"):
        for marker in (s.truth["cases"].get(case) or {}).get("markers", []):
            assert marker not in text
    assert FAKE_KEY not in text
