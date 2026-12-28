"""Many people at once on large mailboxes: the real website, its real question processes, and a stand-in for the AI on this computer.

    cd pst-viewer && PYTHONPATH=.:tests .venv/bin/python evals/load.py [--people 20] [--emails 60000] [--also-prepare] [--at-once 6]

No AI is called and nothing leaves this computer: the address of the AI service is this program's own. Everybody has a mailbox of their own
(made up, copied without taking more disk where the system can) that holds one number no other holds. Everybody searches at once, then everybody asks
at once and goes on searching. Printed: how long pages took (middle, 95 in 100, worst), how long answers took, what failed, whose number an
answer gave, and the memory of the server with its question processes. The numbers are this computer's: a smaller server is slower."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

for k in list(os.environ):
    if "GROQ" in k or k == "PSTV_AI_PROVIDER":
        del os.environ[k]
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "tests")]
WORK = HERE.parent / "build" / "load"
WORDS = "invoice rate contract holiday crane budget paint anchor window bridge signal carpet engine garden market orbit pencil quarry ribbon saddle timber velvet walnut".split()
FAKE_KEY = "gsk_load_test_not_a_real_key_" + "0" * 20
PAD = "-of-the-load-test"   # a session's name is long
LIMIT = 250_000             # tokens a minute, as the service gives a paid key


# ------------------------------------------------------------------------------------------------ the mailbox
def mailbox(n: int) -> Path:
    """One large made-up mailbox, prepared for Ask once and kept."""
    import fake_ai
    from collect_mailbox import Mailbox, email_of, person
    root = WORK / f"box-{n}"
    if (root / "done").exists():
        return root
    shutil.rmtree(root, ignore_errors=True)
    rnd = random.Random(7)
    box = Mailbox(root)
    # words as often as in real text: a few in most emails, most in a few
    many = WORDS + ["".join(rnd.choices("bcdfglmnprst", k=1) + rnd.choices("aeiou", k=1) + rnd.choices("bdklmnrstv", k=2) + rnd.choices("aeio", k=1) + rnd.choices("lnrst", k=1)) for _ in range(12_000)]
    weights = [1 / (j + 12) for j in range(len(many))]
    box.mail("Locker", "The locker code of this mailbox is 000000.", date="2024-05-05T10:00:00Z")
    for k in range(n - 1):
        who = person(k % 900)
        words = rnd.choices(many, weights, k=90)
        body = f"Hello,\n\n{' '.join(words[:45])}. The total is ${rnd.randrange(100, 9000)}.00 for number N-{k}.\n\n{' '.join(words[45:])}.\n\nRegards\n{who}"
        box.mail(f"{words[0]} {words[1]} {k // 6}", body, date=f"202{k % 4 + 1}-{k % 12 + 1:02d}-{k % 28 + 1:02d}T{k % 24:02d}:10:00Z",
                 sender=(who, email_of(who, f"firm{k % 60}.test")), thread=f"t:{k // 6}")
    t = time.time()
    box.build(index=False)
    print(f"  {n:,} emails written in {time.time() - t:.0f} s", flush=True)
    t = time.time()
    assert fake_ai.run_preindex(root) == 0
    print(f"  prepared for Ask in {time.time() - t:.0f} s", flush=True)
    (root / "done").write_text("")
    return root


def clone(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    for flags in (["-cR"], ["--reflink=auto", "-R"], ["-R"]):        # macOS, Linux, any
        if subprocess.run(["cp", *flags, str(src), str(dest)], capture_output=True).returncode == 0:
            return
        shutil.rmtree(dest, ignore_errors=True)
    raise SystemExit("the mailbox could not be copied")


def own_number(dest: Path, code: str) -> None:
    from pstviewer import indexdb  # noqa: F401  (its functions, where a trigger needs them)
    import sqlite3
    c = sqlite3.connect(dest / "mail.db")
    c.execute("UPDATE items SET body_text = replace(body_text, '000000', ?) WHERE id = 1", (code,))
    c.commit()
    c.close()


# ------------------------------------------------------------------------------------------------ the stand-in for the AI
class AI(BaseHTTPRequestHandler):
    """Like the service with a real question (79 saved ones, December 2026): 8 requests, a second or two each, three quarters of
    what is sent already known to it (not counted), and no more than LIMIT counted tokens a minute: above that it refuses."""
    protocol_version = "HTTP/1.1"
    delay = 1.4
    known = 0.75
    steps = 7
    sent: list[tuple[float, int]] = []
    refused = 0
    lock = threading.Lock()

    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        req = json.loads(raw)
        text = "\n".join(str(m.get("content") or "") for m in req["messages"])
        done = sum(m.get("role") == "tool" for m in req["messages"])
        tools = {t["function"]["name"] for t in req.get("tools") or []}
        msg: dict = {"role": "assistant", "content": None}
        if "search" not in tools:
            msg["content"] = '{"kind":"one","what":"","fields":[]}' if "kind" in text else "HOLDS"
        elif done >= self.steps or req.get("tool_choice") == "none":
            code = re.findall(r"locker code of this mailbox is (\d+)", text)
            msg["content"] = f"The locker code is {code[-1] if code else 'unknown'} [#1]."
        else:
            word = WORDS[len(raw) % len(WORDS)]
            name, args = [("search", {"query": "locker code"}), ("read", {"ids": [1]}),
                          ("sql", {"query": f"SELECT sender_domain, COUNT(*) AS n FROM emails WHERE subject LIKE '%{word}%' GROUP BY sender_domain ORDER BY n DESC"})][min(done, 2)]
            msg["tool_calls"] = [{"id": f"c{done}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]
        tokens = len(raw) // 4
        known = int(tokens * self.known) if done else 0
        with AI.lock:
            now = time.time()
            AI.sent[:] = [x for x in AI.sent if x[0] > now - 60]
            left = LIMIT - sum(x[1] for x in AI.sent) - (tokens - known)
            if left >= 0:
                AI.sent.append((now, tokens - known + 60))
            else:
                AI.refused += 1
        if left < 0:
            body = b'{"error": {"message": "Rate limit reached", "type": "tokens", "code": "rate_limit_exceeded"}}'
            self.send_response(429)
            for k, v in (("Content-Type", "application/json"), ("Content-Length", str(len(body))), ("Retry-After", "3")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
            return
        time.sleep(self.delay)
        body = json.dumps({"id": "x", "model": req.get("model"), "choices": [{"index": 0, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop", "message": msg}],
                           "usage": {"prompt_tokens": tokens, "completion_tokens": 60, "total_tokens": tokens + 60, "prompt_tokens_details": {"cached_tokens": known}}}).encode()
        self.send_response(200)
        for k, v in (("Content-Type", "application/json"), ("Content-Length", str(len(body))), ("x-ratelimit-limit-tokens", str(LIMIT)),
                     ("x-ratelimit-remaining-tokens", str(left)), ("x-ratelimit-reset-tokens", "1s"), ("x-ratelimit-limit-requests", "500000"),
                     ("x-ratelimit-remaining-requests", "499000"), ("x-ratelimit-reset-requests", "1s")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256


# ------------------------------------------------------------------------------------------------ the website
def ask_child(ask_dir, session_dir, ledger, deadline, ai, debug, mode) -> None:
    """As pstviewer.sessions starts it, but the AI may be this computer."""
    from pstviewer import config, worker
    config._ALLOW_LOOPBACK_HTTP = True
    worker.ask_main(ask_dir, session_dir, ledger, deadline, ai, debug, mode)


def serve(port: int, ai_port: int, boxes: Path) -> None:
    from fastapi import Request
    from fastapi.responses import JSONResponse
    globals()["Request"] = Request          # the route's annotation is looked up here
    from pstviewer import config, sessions
    config.MODE, config.LOCAL_FILES, config.BIND_HOST = "server", False, "127.0.0.1"
    config.ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1"})
    config.WORK_DIR = boxes / "work"
    config._ALLOW_LOOPBACK_HTTP, config._GROQ_KEY, config.GROQ_BASE_URL = True, FAKE_KEY, f"http://127.0.0.1:{ai_port}/openai/v1"
    config.ASK_CODE = config.ACCESS_CODE = ""
    import uvicorn
    from pstviewer import app as web
    m = sessions.manager
    m.ask_launcher = lambda job: sessions._ctx.Process(target=ask_child, args=(str(job.ask_dir), str(job.session_dir), str(job.ledger), job.deadline, job.ai, job.debug, config.MODE), daemon=True)

    async def open_box(request: Request, name: str):
        owner = web._owner(request)
        if owner is None:
            return JSONResponse({}, status_code=409)            # the answer sets the cookie: ask again
        d = m.root / name
        if not d.exists():
            os.rename(boxes / "ready" / name, d)
        s = sessions.Session(id=name, owner=owner, filename=f"{name}.pst", length=1, dir=d, state="ready")
        s.finished = time.time()
        with m.lock:
            m.sessions[name] = s
        return JSONResponse({"id": name})
    web.app.add_api_route("/load-open/{name}", open_box, methods=["GET"])
    web.app.router.routes.insert(0, web.app.router.routes.pop())
    uvicorn.run(web.app, host="127.0.0.1", port=port, log_level="error")


# ------------------------------------------------------------------------------------------------ the people
class Person:
    def __init__(self, port: int, name: str, code: str):
        self.port, self.name, self.code, self.cookie = port, name, code, ""
        self.took: dict[str, list[float]] = {}
        self.failed: list[str] = []
        self.answer: tuple[float, str, str] | None = None

    def call(self, kind: str, path: str, body: dict | None = None):
        t = time.time()
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=90)
            c.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
                      {"Cookie": self.cookie, "Content-Type": "application/json", "X-PSTV": "1", "Origin": f"http://127.0.0.1:{self.port}"})
            r = c.getresponse()
            data = r.read()
            for v in r.headers.get_all("Set-Cookie") or []:
                k = v.split(";")[0]
                self.cookie = "; ".join([x for x in self.cookie.split("; ") if x and x.split("=")[0] != k.split("=")[0]] + [k])
            c.close()
        except OSError as e:
            self.failed.append(f"{kind}: {type(e).__name__}")
            return None
        self.took.setdefault(kind, []).append(time.time() - t)
        if r.status >= 400 and not (kind == "open" and r.status == 409):
            self.failed.append(f"{kind}: {r.status} {data[:120]!r}")
            return None
        return json.loads(data) if data[:1] in b"{[" else data

    def open(self):
        for _ in range(3):
            if (got := self.call("open", f"/load-open/{self.name}")) and got.get("id"):
                return
        raise SystemExit(f"{self.name} could not be opened: {self.failed[:2]}")

    def browse(self, until, rnd: random.Random):
        base = f"/api/sessions/{self.name}"
        while not until():
            a, b = rnd.sample(WORDS, 2)
            got = self.call("search", f"{base}/items?q={a}+{b}&limit=100")
            rows = (got or {}).get("items") or (got or {}).get("rows") or []
            if rows:
                self.call("email", f"{base}/items/{rows[0]['id']}")
            self.call("filters", f"{base}/facets?q={a}+{b}")          # the page asks for both
            if rnd.random() < 0.1:
                self.call("overview", f"{base}/overview")
            time.sleep(rnd.uniform(1.0, 3.0))

    def ask(self):
        t = time.time()
        got = self.call("ask", f"/api/sessions/{self.name}/asks", {"request": "What is the locker code?"})
        if not got:
            return
        while time.time() - t < 420:
            st = self.call("poll", f"/api/sessions/{self.name}/asks/{got['id']}") or {}
            state = st.get("state") or (st.get("status") or {}).get("state") or ""
            if state in ("done", "partial", "failed", "stopped"):
                self.answer = (time.time() - t, state, str((st.get("answer") or {}).get("text") or st.get("label") or ""))
                return
            time.sleep(1.0)
        self.answer = (time.time() - t, "never", "")


def say(kind: str, x: list[float]) -> str:
    x = sorted(x)
    return f"{kind:9} {len(x):5} times   middle {x[len(x) // 2]:6.2f} s   95 in 100 {x[int(len(x) * .95)]:6.2f} s   worst {x[-1]:6.2f} s" if x else f"{kind}: none"


def memory(pid: int) -> tuple[int, int, int]:
    """(MB of the server, MB of its children, how many children)."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,rss="], capture_output=True, text=True).stdout
    rows = [tuple(map(int, ln.split())) for ln in out.splitlines() if len(ln.split()) == 3]
    kids, todo = [], [pid]
    while todo:
        p = todo.pop()
        new = [r for r in rows if r[1] == p]
        kids += new
        todo += [r[0] for r in new]
    return sum(r[2] for r in rows if r[0] == pid) // 1024, sum(r[2] for r in kids) // 1024, len(kids)


def run(people: int, emails: int, seconds: float, also_prepare: bool, at_once: int = 0) -> dict:
    import socket
    ports = []
    for _ in range(2):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        ports.append(s.getsockname()[1])
        s.close()
    src = mailbox(emails)
    boxes = WORK / f"run-{os.getpid()}"
    crowd = []
    for k in range(people):
        code = str(100_000 + 7919 * (k + 1))
        clone(src, boxes / "ready" / f"person{k:02d}{PAD}")
        own_number(boxes / "ready" / f"person{k:02d}{PAD}", code)
        crowd.append(Person(ports[0], f"person{k:02d}{PAD}", code))
    if also_prepare:
        clone(src, boxes / "ready" / f"newcomer{PAD}")
        shutil.rmtree(boxes / "ready" / f"newcomer{PAD}" / "index")
    ai = Server(("127.0.0.1", ports[1]), AI)
    threading.Thread(target=ai.serve_forever, daemon=True).start()
    site = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--serve", str(ports[0]), str(ports[1]), str(boxes)],
                            env={**os.environ, **({"PSTV_AI_CHILDREN": str(at_once)} if at_once else {})})
    out: dict = {}
    peak = [0, 0, 0]
    over = threading.Event()

    def watch():
        while not over.wait(0.7):
            now = memory(site.pid)
            peak[:] = [max(a, b) for a, b in zip(peak, now)]
    try:
        for _ in range(200):
            try:
                http.client.HTTPConnection("127.0.0.1", ports[0], timeout=2).request("GET", "/healthz")
                break
            except OSError:
                time.sleep(0.1)
        for p in crowd:
            p.open()
        threading.Thread(target=watch, daemon=True).start()

        def phase(title: str, who: list[Person], length: float, asking: bool, more=None) -> None:
            for p in who:
                p.took, p.answer = {}, None
            end = time.time() + length
            asks = [threading.Thread(target=p.ask) for p in who] if asking else []
            over_ = (lambda: time.time() > end and not any(t.is_alive() for t in asks))
            looks = [threading.Thread(target=p.browse, args=(over_, random.Random(k))) for k, p in enumerate(who)]
            for t in asks + looks:
                t.start()
            if more:
                more()
            for t in asks + looks:
                t.join()
            print(f"\n{title}", flush=True)
            for kind in ("search", "filters", "email", "overview", "poll", "ask"):
                if x := [v for p in who for v in p.took.get(kind, [])]:
                    print("  " + say(kind, x), flush=True)
                    out[f"{title}|{kind}"] = sorted(x)
            if asking:
                x = [p.answer[0] for p in who if p.answer]
                print("  " + say("answer", x), flush=True)
                out[f"{title}|answer"] = sorted(x)
                wrong = [(p.name, p.answer) for p in who if not p.answer or p.answer[1] != "done" or p.code not in p.answer[2]]
                print(f"  answers with their own mailbox's number: {len(who) - len(wrong)} of {len(who)}" + (f"   {wrong[:3]}" if wrong else ""), flush=True)
                out["wrong"] = out.get("wrong", 0) + len(wrong)
        phase("One person", crowd[:1], 4, True)
        phase(f"{people} people search at once", crowd, seconds, False)
        phase(f"{people} people ask at once and go on searching", crowd, seconds, True)
        if also_prepare:
            new = Person(ports[0], f"newcomer{PAD}", "")
            new.open()
            phase(f"The same while another mailbox of {emails:,} emails is prepared", crowd, seconds, True, lambda: new.call("status", f"/api/sessions/newcomer{PAD}/ask/status"))
        failed = [f"{p.name} {x}" for p in crowd for x in p.failed]
        print(f"\nfailed requests: {len(failed)} {failed[:5]}\nmemory at most: server {peak[0]:,} MB, question processes {peak[1]:,} MB ({peak[2]} at once)", flush=True)
        print(f"refused by the stand-in AI for too many tokens in a minute: {AI.refused}", flush=True)
        out.update(failed=len(failed), memory=list(peak), refused=AI.refused)
        return out
    finally:
        over.set()
        site.terminate()
        try:
            site.wait(15)
        except subprocess.TimeoutExpired:
            site.kill()
            site.wait(5)
        ai.shutdown()
        shutil.rmtree(boxes, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(int(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4]))
    else:
        ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
        ap.add_argument("--people", type=int, default=20)
        ap.add_argument("--emails", type=int, default=60_000)
        ap.add_argument("--seconds", type=float, default=12)
        ap.add_argument("--also-prepare", action="store_true")
        ap.add_argument("--at-once", type=int, default=0, help="questions answered at once (PSTV_AI_CHILDREN)")
        a = ap.parse_args()
        got = run(a.people, a.emails, a.seconds, a.also_prepare, a.at_once)
        sys.exit(1 if got.get("wrong") or got.get("failed") else 0)
