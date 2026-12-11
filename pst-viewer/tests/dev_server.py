"""Start the website on a synthetic mailbox for manual checks of the Ask panel (spec 15.3). Never calls Groq.

    cd pst-viewer && .venv/bin/python tests/dev_server.py [--size large|small] [--port 8765] [--indexed]
                                                        [--quota-after N] [--delay 0.3]

Then open http://127.0.0.1:PORT/dev-login in a browser: it gives the browser an owner cookie, registers the
synthetic mailbox as that browser's file (state ready) and opens it. Every AI request is answered by
OracleProvider from the synthetic truth; --quota-after N makes request N+1 report the free allowance used up
(a pause of about 7 minutes) so the paused state can be seen. Without --indexed the pre-index is built in a
thread when the Ask panel is first opened, as on the real site.

The data is synthetic and lives in a new temporary folder; nothing outside it is read or written."""
from __future__ import annotations

import argparse
import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from fastapi import Request  # noqa: E402 - at module level: the route's annotation is resolved here

import fake_ai  # noqa: E402
import synth  # noqa: E402
from pstviewer import classify, config  # noqa: E402

classify.PUBLIC_MAIL_DOMAINS.add("freemail.test")
FAKE_KEY = "gsk_dev_server_not_a_real_key_" + "0" * 20
UNROUTABLE = "https://127.0.0.1:9/openai/v1"


class QuotaAfter:
    """Answers like `inner` until `n` requests were made, then reports the day's allowance used up once."""

    def __init__(self, inner, n: int, retry_s: float = 432.5):
        self.inner, self.n, self.retry_s = inner, n, retry_s
        self.name, self.model = "oracle", inner.model
        self.calls = 0

    def chat(self, req):
        self.calls += 1
        if self.calls == self.n + 1:
            raise fake_ai.rate_limited(retry_s=self.retry_s, day=True)
        return self.inner.chat(req)


def configure(work: Path) -> None:
    """Server mode on this computer only, Ask on with a fake key, the AI address unroutable."""
    config.MODE = "server"
    config.LOCAL_FILES = False
    config.BIND_HOST = "127.0.0.1"
    config.ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
    config.WORK_DIR = work
    config._GROQ_KEY = FAKE_KEY
    config.GROQ_BASE_URL = UNROUTABLE
    config.ASK_CODE = ""
    config.ACCESS_CODE = ""


def build_mailbox(size: str, base: Path, indexed: bool):
    print(f"Building the {size} synthetic mailbox…", flush=True)
    s = synth.build(base / f"synth-{size}", size=size)
    if indexed:
        print("Building its pre-index…", flush=True)
        if fake_ai.run_preindex(s.dir) != 0:
            raise SystemExit("The pre-index could not be built.")
    return s


def install(app_module, manager, mailbox, provider) -> None:
    """The thread launchers and the dev-only /dev-login route (registered on the app object here only)."""
    from fastapi.responses import RedirectResponse
    from pstviewer.sessions import Session

    manager.ask_launcher = fake_ai.thread_ask_launcher(provider)
    manager.preindex_launcher = fake_ai.thread_preindex_launcher()

    @app_module.app.get("/dev-login")
    def dev_login(request: Request):
        owner = app_module._owner(request)
        if owner is None:
            # No signed owner cookie yet: the app's middleware sets one (app._new_owner_token) on this answer,
            # and would replace any cookie set here, so come back once the browser has it.
            return RedirectResponse("/dev-login", status_code=303)
        sid = secrets.token_urlsafe(18)
        dest = manager.root / sid
        shutil.copytree(mailbox.dir, dest, ignore=shutil.ignore_patterns("asks", "truth.json"))
        s = Session(id=sid, owner=owner, filename=f"synthetic-{mailbox.dir.name}.pst",
                    length=(dest / "mail.db").stat().st_size, dir=dest, state="ready")
        s.finished = time.time()
        with manager.lock:
            manager.sessions[sid] = s
        return RedirectResponse(f"/#/f/{sid}", status_code=303)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--size", choices=("small", "large"), default="large")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--indexed", action="store_true", help="build the pre-index before starting")
    ap.add_argument("--quota-after", type=int, default=0, metavar="N",
                    help="after N AI requests, report the free allowance used up once")
    ap.add_argument("--delay", type=float, default=0.3, help="seconds each fake AI request takes")
    args = ap.parse_args(argv)

    base = Path(tempfile.mkdtemp(prefix="pstv-dev-"))
    configure(base / "work")
    mailbox = build_mailbox(args.size, base, args.indexed)

    import uvicorn

    from pstviewer import app as app_module
    from pstviewer.sessions import manager

    provider = fake_ai.OracleProvider(mailbox.truth, delay=args.delay)
    if args.quota_after > 0:
        provider = QuotaAfter(provider, args.quota_after)
    install(app_module, manager, mailbox, provider)
    print(f"\nOpen http://127.0.0.1:{args.port}/dev-login  (synthetic data in {base})\n", flush=True)
    try:
        uvicorn.run(app_module.app, host="127.0.0.1", port=args.port, log_level="info")
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    main()
