"""Security and robustness checks: access code limits, the desktop start link, host names, request sizes,
uploads (space, magic bytes, gzip), the work folder, cookies and job limits."""
import base64
import gzip
import hashlib
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("httpx")
from starlette.testclient import TestClient  # noqa: E402

from pstviewer import app as web  # noqa: E402
from pstviewer import config, workfolder, worker  # noqa: E402
from pstviewer import sessions  # noqa: E402
from pstviewer.sessions import SIZE_STEP, Session, manager  # noqa: E402

H = {"X-PSTV": "1"}
TUS = {"X-PSTV": "1", "Tus-Resumable": "1.0.0"}
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def site(tmp_path, monkeypatch):
    """Run the app in-process. site(...) returns a new browser; the first call starts the app."""
    state = {"main": None}
    web._fails_by_ip.clear()
    web._fails_all.clear()
    web._used_tickets.clear()
    web._probes_by_ip.clear()

    def make(mode="server", host="127.0.0.1", addr=("203.0.113.5", 50000), scheme="http", **settings):
        if state["main"] is None:
            monkeypatch.setattr(config, "WORK_DIR", tmp_path / "work")
            monkeypatch.setattr(config, "MODE", mode)
            monkeypatch.setattr(config, "LOCAL_FILES", mode == "local")
            monkeypatch.setattr(config, "BIND_HOST", "127.0.0.1")
            monkeypatch.setattr(config, "ALLOWED_HOSTS",
                                frozenset({"localhost", "127.0.0.1", "::1", "pst.example.com", "*.corp.example"})
                                if mode == "server" else config.LOOPBACK_NAMES)
            for k, v in settings.items():
                monkeypatch.setattr(config, k, v)
            main = TestClient(web.app, base_url=f"{scheme}://{host}", client=addr)
            main.__enter__()
            state["main"] = c = main
        else:
            c = TestClient(web.app, base_url=f"{scheme}://{host}", client=addr)
        if config.MODE == "server":
            c.get("/static/icon.svg")      # like opening the page: the browser gets its signed owner cookie
        return c

    yield make
    if state["main"] is not None:
        state["main"].__exit__(None, None, None)


def _create(c, length, name="mail.pst"):
    meta = "filename " + base64.b64encode(name.encode()).decode()
    return c.post("/api/uploads", headers={**TUS, "Upload-Length": str(length), "Upload-Metadata": meta})


def _patch(c, sid, offset, body, encoding=None):
    h = {**TUS, "Upload-Offset": str(offset), "Content-Type": "application/offset+octet-stream"}
    if encoding:
        h["Content-Encoding"] = encoding
    return c.patch(f"/api/uploads/{sid}", content=body, headers=h)


def _stored(sid) -> Path:
    return manager.sessions[sid].dir / "source.pst"


# ---------------------------------------------------------------------- 1. access code
def test_access_code_per_address_limit_ignores_untrusted_forwarded_for(site):
    c = site(ACCESS_CODE="correct-horse-1", ACCESS_TRIES_PER_IP=5, ACCESS_TRIES_TOTAL=100, PROXY=True,
             PROXY_IPS=["127.0.0.1"])
    assert c.get("/api/sessions").status_code == 401
    codes = [c.post("/api/access", json={"code": f"{i:04d}"}, headers={**H, "X-Forwarded-For": f"10.0.0.{i}"}).status_code
             for i in range(5)]
    assert codes == [403] * 5
    r = c.post("/api/access", json={"code": "correct-horse-1"}, headers={**H, "X-Forwarded-For": "10.9.9.9"})
    assert r.status_code == 429 and "retry-after" in r.headers
    # someone else (another address) is not locked out
    other = site(addr=("203.0.113.77", 50000))
    assert other.post("/api/access", json={"code": "correct-horse-1"}, headers=H).status_code == 200
    assert other.get("/api/sessions").status_code == 200


def test_access_code_behind_trusted_proxy_uses_rightmost_address(site):
    proxy = site(addr=("127.0.0.1", 40000), ACCESS_CODE="correct-horse-1", ACCESS_TRIES_PER_IP=3,
                 ACCESS_TRIES_TOTAL=100, PROXY=True, PROXY_IPS=["127.0.0.1"])
    # a visitor puts random addresses on the left; the proxy appends the real one on the right
    for i in range(3):
        xff = f"{i}.{i}.{i}.{i}, 198.51.100.7"
        assert proxy.post("/api/access", json={"code": "x"}, headers={**H, "X-Forwarded-For": xff}).status_code == 403
    r = proxy.post("/api/access", json={"code": "correct-horse-1"},
                   headers={**H, "X-Forwarded-For": "1.2.3.4, 198.51.100.7"})
    assert r.status_code == 429
    r = proxy.post("/api/access", json={"code": "correct-horse-1"}, headers={**H, "X-Forwarded-For": "198.51.100.8"})
    assert r.status_code == 200


def test_access_code_site_wide_limit_and_pruning(site, monkeypatch):
    c = site(ACCESS_CODE="correct-horse-1", ACCESS_TRIES_PER_IP=3, ACCESS_TRIES_TOTAL=6)
    for n in range(2):
        b = site(addr=(f"198.51.100.{n + 1}", 1))
        for _ in range(3):
            assert b.post("/api/access", json={"code": "nope"}, headers=H).status_code == 403
    third = site(addr=("198.51.100.99", 1))
    assert third.post("/api/access", json={"code": "nope"}, headers=H).status_code == 429
    # old failures are forgotten and the table is pruned
    future = time.time() + config.ACCESS_WINDOW_SECONDS + 5
    monkeypatch.setattr(web.time, "time", lambda: future)
    web._prune_state["last"] = 0
    assert third.post("/api/access", json={"code": "correct-horse-1"}, headers=H).status_code == 200
    assert not web._fails_by_ip and not web._fails_all
    assert c.get("/api/config").status_code == 200


def test_access_cookie_is_signed_and_expires(site):
    c = site(ACCESS_CODE="correct-horse-1")
    assert c.post("/api/access", json={"code": "correct-horse-1"}, headers=H).status_code == 200
    token = c.cookies.get("pstv_access")
    issued, nonce, mac = token.split(".")
    assert c.get("/api/sessions").status_code == 200
    b = site()
    b.cookies.set("pstv_access", f"{issued}.{nonce}.{'0' * 32}")
    assert b.get("/api/sessions").status_code == 401                      # forged
    old = str(int(time.time()) - config.ACCESS_HOURS * 3600 - 120)
    b.cookies.set("pstv_access", f"{old}.{nonce}.{web._sign('access', old + '.' + nonce)}")
    assert b.get("/api/sessions").status_code == 401                      # expired
    b.cookies.set("pstv_access", web._new_access_token())
    assert b.get("/api/sessions").status_code == 200


# ---------------------------------------------------------------------- 3. desktop app start link
def test_local_mode_needs_the_start_link(site, tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(web.picker, "choose_file", lambda: called.append(1))
    c = site(mode="local", host="localhost", addr=("127.0.0.1", 50000))
    for method, path in (("GET", "/api/config"), ("POST", "/api/local/open"), ("POST", "/api/local/pick"),
                         ("GET", "/api/sessions")):
        r = c.request(method, path, headers=H, json={"path": "/x.pst"} if method == "POST" else None)
        assert r.status_code == 401 and r.json()["code"] == "start_again", path
    assert not called                        # no file window popped up
    assert c.get("/").status_code == 200     # the page itself is public
    assert c.get("/start?t=bogus", follow_redirects=False).status_code == 403
    ticket = workfolder.make_ticket(config.LAUNCH_KEY)
    r = c.get(f"/start?t={ticket}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    sc = r.headers["set-cookie"].lower()
    assert "pstv_local=" in sc and "httponly" in sc and "samesite=strict" in sc
    assert c.get("/api/config").status_code == 200
    other = site(mode="local", host="localhost", addr=("127.0.0.1", 50001))
    assert other.get(f"/start?t={ticket}", follow_redirects=False).status_code == 403   # one time only
    assert other.get("/api/config").status_code == 401
    expired = workfolder.make_ticket(config.LAUNCH_KEY, now=time.time() - workfolder.TICKET_SECONDS - 5)
    assert other.get(f"/start?t={expired}", follow_redirects=False).status_code == 403


def test_local_open_errors_do_not_reveal_what_exists(site, tmp_path):
    c = site(mode="local", host="localhost", addr=("127.0.0.1", 50000))
    c.get(f"/start?t={workfolder.make_ticket(config.LAUNCH_KEY)}")
    (tmp_path / "folder.pst").mkdir()
    locked = tmp_path / "locked.pst"
    locked.write_bytes(b"!BDN" + b"\0" * 600)
    locked.chmod(0)
    answers = set()
    for p in (tmp_path / "missing.pst", tmp_path / "folder.pst", *([locked] if os.name != "nt" else []),        # (chmod locks nothing on Windows)
              config.WORK_DIR / workfolder.APP_FOLDER / "x.pst"):
        r = c.post("/api/local/open", json={"path": str(p)}, headers=H)
        answers.add((r.status_code, r.json()["error"]))
    locked.chmod(0o600)
    assert len(answers) == 1, answers


def test_second_launch_opens_the_running_copy(tmp_path):
    """Start the desktop viewer, then start it again: the second start finds it (any port) and prints a fresh link."""
    env = {**os.environ, "PSTV_WORK_DIR": str(tmp_path)}
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([sys.executable, "-m", "pstviewer", "--no-browser", "--port", str(port)], cwd=ROOT, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        link = None
        deadline = time.time() + 30
        while time.time() < deadline and link is None:
            m = re.search(r"(http://localhost:\d+/start\?t=\S+)", p.stdout.readline())
            link = m and m.group(1)
        assert link
        import httpx
        base = link.split("/start")[0]
        for _ in range(100):
            try:
                if httpx.get(base + "/healthz", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert httpx.get(base + "/api/config").status_code == 401
        r = subprocess.run([sys.executable, "-m", "pstviewer", "--no-browser"], cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=60)
        assert "already running" in r.stdout
        again = re.search(r"(http://localhost:\d+/start\?t=\S+)", r.stdout).group(1)
        assert again.startswith(base) and again != link
        browser = httpx.Client(base_url=base, follow_redirects=True)
        assert browser.get(again).status_code == 200
        assert browser.get("/api/config").json()["mode"] == "local"
        # everything it writes is private to this user
        for f in tmp_path.rglob("*") if os.name != "nt" else ():        # (on Windows the folder of the user is)
            assert f.stat().st_mode & 0o077 == 0, f
    finally:
        # asked to stop: on Windows SIGTERM is no question, it ends the program on the spot
        p.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
        p.wait(timeout=20)
    assert [x.name for x in (tmp_path / workfolder.APP_FOLDER).iterdir()] == [workfolder.MARKER]


# ---------------------------------------------------------------------- 5. host names
def test_unknown_host_names_are_refused_everywhere(site):
    c = site()
    for path in ("/", "/static/app.js", "/healthz", "/api/config", "/start"):
        assert c.get(path, headers={"Host": "evil.example"}).status_code == 400, path
    for host in ("127.0.0.1:8080", "10.1.2.3", "[::1]:8080", "localhost", "pst.example.com", "a.corp.example"):
        assert c.get("/api/config", headers={"Host": host}).status_code == 200, host


def test_local_mode_answers_only_to_loopback_names(site):
    c = site(mode="local", host="localhost", addr=("127.0.0.1", 1))
    assert c.get("/", headers={"Host": "10.1.2.3"}).status_code == 400
    assert c.get("/", headers={"Host": "attacker.example:8080"}).status_code == 400
    assert c.get("/", headers={"Host": "127.0.0.1:8080"}).status_code == 200


def test_default_allowed_hosts(monkeypatch):
    monkeypatch.setattr(config, "MODE", "server")
    monkeypatch.setattr(config, "LOCAL_FILES", False)
    monkeypatch.setattr(config, "BIND_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "EXTRA_ALLOWED_HOSTS", ["Pst.Example.com."])
    monkeypatch.setattr(config, "ON_RAILWAY", True)
    monkeypatch.setattr(config, "RAILWAY_PUBLIC_DOMAIN", "viewer.up.railway.app")
    names = config.compute_allowed_hosts()
    assert {"localhost", "pst.example.com", "viewer.up.railway.app", "healthcheck.railway.app",
            socket.gethostname().lower().rstrip(".")} <= names


# ---------------------------------------------------------------------- 7. request size
def test_large_bodies_are_refused_before_reading(site):
    c = site(ACCESS_CODE="correct-horse-1")
    r = c.post("/api/access", content=b" " * (config.MAX_JSON_BYTES + 1),
               headers={**H, "Content-Type": "application/json"})
    assert r.status_code == 413

    def chunked():
        for _ in range(100):
            yield b" " * 4096
    r = c.post("/api/access", content=chunked(), headers={**H, "Content-Type": "application/json"})
    assert r.status_code == 413
    assert c.post("/api/access", json={"code": "correct-horse-1"}, headers=H).status_code == 200


# ---------------------------------------------------------------------- 8. uploads
def test_an_announced_upload_does_not_hold_space(site):
    a = site()
    before = web._max_now()
    assert before > SIZE_STEP
    assert _create(a, before // SIZE_STEP * SIZE_STEP).status_code == 201   # announces everything, sends nothing
    b = site(addr=("203.0.113.9", 1))
    assert web._max_now() > before * 0.9
    assert _create(b, 14_000_000).status_code == 201


def test_website_does_not_show_how_much_space_the_server_has(site, monkeypatch):
    c = site()
    cfg = c.get("/api/config").json()
    assert cfg["has_room"] is True
    assert not {"free_bytes", "max_now_bytes", "max_ever_bytes"} & set(cfg)
    assert not {"free_bytes", "reserve_bytes"} & set(c.get("/healthz").json())
    # bigger than the whole disk: refused at once, pointed to the desktop app, no sizes in the answer
    r = _create(c, 10 ** 15)
    assert r.status_code == 413 and r.json()["code"] == "too_big"
    assert "desktop app" in r.json()["error"] and not re.search(r"\d", r.json()["error"])
    # fits the disk but not right now: try later, again with no sizes
    monkeypatch.setattr(manager, "available_bytes", lambda: 0)
    r = _create(c, 1000)
    assert r.status_code == 507 and r.json()["code"] == "no_room" and not re.search(r"\d", r.json()["error"])
    assert c.get("/api/config").json()["has_room"] is False


def test_sizes_are_compared_in_steps(site, monkeypatch):
    c = site()
    monkeypatch.setattr(manager, "available_bytes", lambda: int(SIZE_STEP * config.SPACE_FACTOR))
    assert _create(c, 1).status_code == 201
    assert _create(c, SIZE_STEP).status_code == 201
    assert _create(c, SIZE_STEP + 1).status_code == 507   # the next step: refused like any bigger size


def test_trying_many_sizes_is_limited(site):
    c = site(UPLOAD_PROBES_PER_IP=3)
    for _ in range(2):
        assert _create(c, 10 ** 15).status_code == 413          # refused for space: counts
    sid = _create(c, 1000).json()["id"]
    assert c.delete(f"/api/uploads/{sid}", headers=TUS).status_code == 204   # cancelled before any data: counts
    r = _create(c, 1000)
    assert r.status_code == 429 and r.json()["code"] == "too_many_tries"
    assert _create(site(addr=("198.51.100.7", 1)), 1000).status_code == 201   # another address is not affected


def test_a_disk_smaller_than_the_reserve_says_too_big(site, monkeypatch):
    c = site()
    usage = type(shutil.disk_usage("/"))(config.GB, config.GB // 2, config.GB // 2)
    monkeypatch.setattr(sessions.shutil, "disk_usage", lambda _p: usage)
    r = _create(c, 10 * config.MB)
    assert r.status_code == 413 and r.json()["code"] == "too_big"    # waiting would never help


def test_space_used_by_other_programs_does_not_count(site, monkeypatch):
    c = site()
    # a 100 GB disk, 95 GB used by other programs: a 4 GB file can never fit, whatever the disk size says
    usage = type(shutil.disk_usage("/"))(100 * config.GB, 95 * config.GB, 5 * config.GB)
    monkeypatch.setattr(sessions.shutil, "disk_usage", lambda _p: usage)
    r = _create(c, 4 * config.GB)
    assert r.status_code == 413 and r.json()["code"] == "too_big"


def test_desktop_limit_message_does_not_send_people_to_the_desktop_app(site):
    site(mode="local", MAX_FILE_GB=1)
    ok, why, status, code = manager.capacity_for(2 * config.GB)
    assert not ok and status == 413 and "this viewer" in why and "desktop app" not in why


def test_uploads_per_address_are_capped(site):
    site(MAX_UPLOADS_PER_IP=2, MAX_SESSIONS_PER_BROWSER=10)
    codes = [_create(site(), 1000).status_code for _ in range(3)]
    assert codes == [201, 201, 429]
    assert _create(site(addr=("198.51.100.4", 1)), 1000).status_code == 201


def test_magic_bytes_checked_however_small_the_pieces(site):
    c = site()
    sid = _create(c, 1000).json()["id"]
    assert _patch(c, sid, 0, b"Z").status_code == 204
    r = _patch(c, sid, 1, b"this is not an outlook file" + b"\0" * 100)
    assert r.status_code == 415 and r.json()["code"] == "not_pst"
    assert c.get(f"/api/sessions/{sid}").json()["state"] == "failed"
    sid = _create(c, 1000).json()["id"]
    for i, b in enumerate(b"!BD"):
        assert _patch(c, sid, i, bytes([b])).status_code == 204
    assert _patch(c, sid, 3, b"N" + b"\0" * 50).status_code == 204


def test_upload_stops_when_space_runs_out(site, monkeypatch):
    c = site()
    sid = _create(c, 20 * config.MB).json()["id"]
    monkeypatch.setattr(manager, "free_bytes", lambda: int(config.DISK_RESERVE_GB * config.GB))
    r = _patch(c, sid, 0, b"!BDN" + b"\0" * (9 * config.MB))
    assert r.status_code == 507 and r.headers["upload-offset"] == "0"


def test_stalled_upload_expires():
    s = Session(id="x" * 24, owner="o", filename="a.pst", length=10, dir=Path("."))
    s.last_progress = time.time() - config.UPLOAD_STALL_MINUTES * 60 - 1
    s.last_seen = time.time()                     # pings do not keep it alive
    assert s.expires_at() < time.time()
    s.state = "processing"
    assert s.expires_at() > time.time()          # never idle-expired while being read


def test_drain_flag_refuses_new_files(site):
    c = site()
    workfolder.drain_flag(manager.app_dir).touch()
    r = _create(c, 1000)
    assert r.status_code == 503
    assert c.get("/api/config").json()["draining"] is True
    assert c.get("/healthz").json()["draining"] is True


def test_healthz_reports_low_disk(site, monkeypatch):
    c = site()
    h = c.get("/healthz").json()
    assert h["ok"] and {"low_disk", "queue", "busy"} <= set(h) and h["low_disk"] is False
    monkeypatch.setattr(config, "DISK_RESERVE_GB", 10 ** 9)
    r = c.get("/healthz")
    assert r.status_code == 503 and r.json()["low_disk"] is True


# ---------------------------------------------------------------------- gzip-packed upload pieces
def _sample(n: int) -> bytes:
    rnd = secrets.token_bytes(n // 4)
    return b"!BDN" + (rnd + b"\0" * (n // 2) + b"text " * (n // 20))[: n - 4]


def test_gzip_pieces_round_trip_and_resume_after_a_cut(site):
    c = site()
    assert c.get("/api/config").json()["upload_gzip"] is True
    data = _sample(3 * config.MB + 123)
    sid = _create(c, len(data)).json()["id"]
    half = len(data) // 2
    r = _patch(c, sid, 0, gzip.compress(data[:half]), "gzip")
    assert r.status_code == 204 and int(r.headers["upload-offset"]) == half
    # a cut gzip stream keeps what arrived and says where to go on
    packed = gzip.compress(data[half:len(data) - 10])
    r = _patch(c, sid, half, packed[: len(packed) // 2], "gzip")
    assert r.status_code == 400 and r.json()["code"] == "gzip_truncated"
    off = int(r.headers["upload-offset"])
    assert half <= off < len(data) - 10
    assert c.head(f"/api/uploads/{sid}", headers=TUS).headers["upload-offset"] == str(off)
    r = _patch(c, sid, off, gzip.compress(data[off:len(data) - 10]), "gzip")
    assert r.status_code == 204
    stored = _stored(sid).read_bytes()
    assert hashlib.sha256(stored).hexdigest() == hashlib.sha256(data[:-10]).hexdigest()
    r = _patch(c, sid, len(data) - 10, data[-10:])            # plain pieces still work
    assert r.status_code == 204 and r.headers["upload-offset"] == str(len(data))


def test_gzip_bomb_and_bad_data_are_refused(site):
    c = site()
    sid = _create(c, 200 * config.MB).json()["id"]
    bomb = gzip.compress(b"!BDN" + b"\0" * (web.gzip_piece_max() + config.MB))
    assert len(bomb) < config.MB
    r = _patch(c, sid, 0, bomb, "gzip")
    assert r.status_code == 413 and r.json()["code"] == "piece_too_large" and r.headers["upload-offset"] == "0"
    assert _stored(sid).stat().st_size == 0
    small = _create(c, 1000).json()["id"]
    r = _patch(c, small, 0, gzip.compress(b"!BDN" + b"\0" * 5000), "gzip")       # more than the file size
    assert r.status_code == 413 and _stored(small).stat().st_size == 0
    r = _patch(c, small, 0, b"\x1f\x8b not really gzip" * 10, "gzip")
    assert r.status_code == 400 and r.json()["code"] == "bad_gzip" and r.headers["upload-offset"] == "0"
    r = _patch(c, small, 0, gzip.compress(b"!BDN" + b"\0" * 100) + b"trailing", "gzip")
    assert r.status_code == 400 and r.json()["code"] == "bad_gzip" and _stored(small).stat().st_size == 0
    r = _patch(c, small, 0, b"!BDN", "br")
    assert r.status_code == 415 and r.json()["code"] == "unsupported_encoding"
    assert c.get(f"/api/sessions/{small}").json()["state"] == "uploading"
    r = _patch(c, small, 0, gzip.compress(b"MZ\x90\0" + b"\0" * 100), "gzip")       # magic checked after unpacking
    assert r.status_code == 415 and r.json()["code"] == "not_pst"


# ---------------------------------------------------------------------- 10 and 4. work folder
def test_work_folder_never_deletes_what_it_did_not_make(tmp_path):
    base = tmp_path / "base"
    base.mkdir(mode=0o700)
    (base / "keep.txt").write_text("mine")
    (base / "photos").mkdir()
    taken = base / workfolder.APP_FOLDER
    taken.mkdir()
    (taken / "report.docx").write_text("important")
    with pytest.raises(workfolder.WorkFolderError):
        workfolder.ensure_app_dir(base)
    assert (taken / "report.docx").read_text() == "important"
    (taken / "report.docx").unlink()
    app = workfolder.ensure_app_dir(base)           # empty: adopted and marked
    assert (app / workfolder.MARKER).is_file()
    stale = app / "run-0000"
    stale.mkdir()
    (stale / workfolder.RUN_MARKER).write_text("")
    (stale / "lock").write_text("")
    unmarked = app / "run-1111"
    unmarked.mkdir()
    live = workfolder.Run(app)
    workfolder.clean_stale(app)
    assert not stale.exists() and unmarked.exists() and live.path.exists()
    assert workfolder.live_runs(app) == [] and workfolder._held(live.path)
    live.close()
    assert not live.path.exists()
    assert (base / "keep.txt").read_text() == "mine" and (base / "photos").is_dir()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_work_folder_must_be_private(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    with pytest.raises(workfolder.WorkFolderError, match="Other users"):
        workfolder.ensure_app_dir(shared)
    with pytest.raises(workfolder.WorkFolderError, match="another user"):
        workfolder.ensure_app_dir(Path("/"))  # owned by root
    fresh = tmp_path / "new" / "deeper"
    app = workfolder.ensure_app_dir(fresh)
    assert app.stat().st_mode & 0o777 == 0o700


# ---------------------------------------------------------------------- 13. owner cookie
def test_owner_cookie_must_be_signed(site):
    c = site()
    c.get("/api/config")
    good = c.cookies.get("pstv_owner")
    r, mac = good.split(".")
    assert len(mac) == 32
    sid = _create(c, 1000).json()["id"]
    planted = TestClient(web.app, base_url="http://127.0.0.1", client=("203.0.113.5", 1))
    planted.cookies.set("pstv_owner", "A" * 40)            # an unsigned value of the old kind
    assert _create(planted, 1000).status_code == 401
    planted = TestClient(web.app, base_url="http://127.0.0.1", client=("203.0.113.5", 1))
    planted.cookies.set("pstv_owner", f"{r}.{'f' * 32}")   # right shape, wrong signature
    resp = planted.get("/api/sessions")
    assert resp.json() == {"sessions": []}
    assert "pstv_owner=" in resp.headers.get("set-cookie", "") and r not in resp.headers["set-cookie"]
    assert c.get(f"/api/sessions/{sid}").status_code == 200


def test_cookies_use_host_prefix_over_https_from_trusted_proxy(site):
    proxy = site(addr=("127.0.0.1", 1), PROXY=True, PROXY_IPS=["127.0.0.1"])
    r = proxy.get("/api/config", headers={"X-Forwarded-Proto": "https"})
    sc = r.headers["set-cookie"]
    assert sc.startswith("__Host-pstv_owner=") and "Secure" in sc and "Path=/" in sc and "Domain" not in sc
    stranger = TestClient(web.app, base_url="http://127.0.0.1", client=("203.0.113.50", 1))
    sc = stranger.get("/api/config", headers={"X-Forwarded-Proto": "https"}).headers["set-cookie"]
    assert sc.startswith("pstv_owner=") and "Secure" not in sc


def test_client_ip_header_mode(site):
    """Railway style: any peer is the proxy, and X-Real-IP (overwritten by the edge) names the client."""
    c = site(addr=("100.64.0.3", 1), PROXY=True, PROXY_IPS=["*"], CLIENT_IP_HEADER="x-real-ip",
             ACCESS_CODE="correct-horse-1", ACCESS_TRIES_PER_IP=2)
    for i in range(2):
        c.post("/api/access", json={"code": "no"}, headers={**H, "X-Real-IP": "198.51.100.1",
                                                            "X-Forwarded-For": f"9.9.9.{i}"})
    assert c.post("/api/access", json={"code": "correct-horse-1"},
                  headers={**H, "X-Real-IP": "198.51.100.1"}).status_code == 429
    assert c.post("/api/access", json={"code": "correct-horse-1"},
                  headers={**H, "X-Real-IP": "198.51.100.2"}).status_code == 200


# ---------------------------------------------------------------------- 2. pages that show email content
def test_content_security_policies():
    for csp in (web.BODY_CSP, web.PRINT_CSP):
        assert "sandbox" in csp and "frame-ancestors 'self'" in csp and "default-src 'none'" in csp
        assert "allow-scripts" not in csp and "allow-same-origin" not in csp
    assert "allow-modals" in web.PRINT_CSP


# ---------------------------------------------------------------------- 9. job limits, worker start
class _FakeProc:
    def __init__(self):
        self.alive = True
        self.exitcode = None

    def is_alive(self):
        return self.alive

    def terminate(self):
        self.alive = False
        self.exitcode = -15

    kill = terminate

    def join(self, *_):
        pass


def _job(tmp_path, **kw) -> Session:
    d = tmp_path / ("s" * 24)
    d.mkdir()
    (d / "mail.db").write_bytes(b"partial")
    (d / "triage.json").write_text("{}")
    s = Session(id="s" * 24, owner="o", filename="a.pst", length=config.GB, dir=d, state="processing", **kw)
    s.proc = _FakeProc()
    return s


def test_reader_time_limit_and_stall(tmp_path, monkeypatch):
    s = _job(tmp_path)
    s.started = time.time() - config.job_seconds(s.length) - 1
    manager._watch(s, time.time())
    assert s.state == "failed" and "longer than" in s.message
    assert [p.name for p in s.dir.iterdir()] == ["triage.json"]      # partial data deleted
    t = tmp_path / "two"
    t.mkdir()
    s = _job(t)
    s.started = s.progress_at = time.time()
    worker.write_json(s.dir / "progress.json", {"phase": "reading", "done": 5, "total": 9})
    manager._watch(s, time.time())
    assert s.state == "processing"
    manager._watch(s, time.time() + config.STALL_MINUTES * 60 + 1)
    assert s.state == "failed" and "no progress" in s.message


def test_worker_starts_without_os_nice(monkeypatch):
    monkeypatch.delattr(os, "nice", raising=False)
    monkeypatch.setattr(worker.multiprocessing, "parent_process", lambda: None)
    worker._limit_resources(0)          # must not raise (Windows has no os.nice)


def test_progress_writes_never_raise(tmp_path, monkeypatch):
    def boom(*_):
        raise PermissionError("in use")
    monkeypatch.setattr(worker.os, "replace", boom)
    assert worker.write_json(tmp_path / "progress.json", {"a": 1}) is False
