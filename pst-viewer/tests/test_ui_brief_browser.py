"""The chat asks "Do you want this?" and is answered by typing, in a real browser (tests/ui_brief_browser.py) against the
real site with a scripted AI (tests/brief_server.py). Skipped without Playwright or Chrome. No cost."""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_ui_v2_browser import _free_port, _has_browser

HERE = Path(__file__).resolve().parent


@pytest.fixture(scope="module")
def found():
    if not _has_browser():
        pytest.skip("needs Playwright for /usr/bin/python3 and Google Chrome")
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": f"{HERE.parent}{os.pathsep}{HERE}"}
    server = subprocess.Popen([sys.executable, str(HERE / "brief_server.py"), "--port", str(port)], env=env, cwd=str(HERE.parent),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 120
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                if time.time() > deadline or server.poll() is not None:
                    pytest.fail("the site did not start")
                time.sleep(0.3)
        r = subprocess.run(["/usr/bin/python3", str(HERE / "ui_brief_browser.py"), f"http://127.0.0.1:{port}"],
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0 and "Executable doesn't exist" in r.stderr + r.stdout:
            pytest.skip("Google Chrome is not installed")
        assert r.returncode == 0, r.stderr[-3000:]
        return json.loads(r.stdout.strip().splitlines()[-1])
    finally:
        server.send_signal(signal.SIGINT)
        try:
            server.wait(30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(5)


def test_the_chat_asks_only_what_is_unclear_and_runs_on_a_yes(found):
    assert found["errors"] == []
    for key in ("light1440", "dark375"):
        r = found[key]
        assert r["start"] == "What do you need from this mailbox?"                       # nothing else on the empty chat
        assert "Do you want this?" in r["turn1"] and "at a school" in r["turn1"]
        for turn in (r["turn2"], r["turn3"]):                                          # after a yes; and a clear request, at once
            assert "Here are the pupils" in turn and "Omar Haddad" in turn and "Do you want this?" not in turn
        assert [r["boxes1"], r["boxes2"], r["boxes3"]] == [0, 0, 0]                       # plain chat: no form in it
        assert r["files1"] == 0 and r["files2"] > 0 and r["files3"] > 0 and r["overflow"] == 0
