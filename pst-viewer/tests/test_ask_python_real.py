"""The agent's python tool runs the AI's code in the real stage 3 sandbox (no fake): the code reads a saved result
of the chat, its table becomes a new result set shown as a block, and code that tries the network is refused."""

from __future__ import annotations

import pytest

from pstviewer import agentadapters, sandbox
from test_ask_agent_v2 import SQL_BY_SENDER, Script, _ask, _paid, session  # noqa: F401 (fixture)

pytestmark = [pytest.mark.agent,
              pytest.mark.skipif(not sandbox.available()[0], reason="the sandbox cannot run on this platform")]


def test_python_runs_in_the_real_sandbox_over_a_saved_result(session, monkeypatch):
    _paid(monkeypatch)
    assert agentadapters.python_available() == (True, "")
    code = ("rows = list(table('by_sender'))\n"
            "total = sum(int(r['n']) for r in rows)\n"
            "save_table('totals', [{'senders': len(rows), 'emails': total}])\n"
            "print('senders', len(rows), 'emails', total)\n")
    prov = Script({"step": "sql", "query": SQL_BY_SENDER, "name": "by_sender"},
                  {"step": "python", "code": code, "inputs": ["by_sender"]},
                  {"content": "Totals:\n[[table:totals]]"})
    _, ask_dir, answer, steps = _ask(session, "how many emails per sender, and in all?", prov)
    py = steps[1]
    assert py["action"]["tool"] == "python" and "senders" in py["result"], py["result"]
    assert "totals" in answer["blocks"]["tables"], answer["blocks"]
    assert answer["blocks"]["tables"]["totals"]["total"] == 1


def test_python_code_that_tries_the_network_is_refused(session, monkeypatch):
    _paid(monkeypatch)
    code = "import socket\nsocket.create_connection(('example.com', 80), timeout=2)\nprint('connected')\n"
    prov = Script({"step": "python", "code": code, "inputs": []}, {"content": "It could not connect."})
    _, _, _, steps = _ask(session, "try the network", prov)
    out = steps[0]["result"]
    print("RESULT>>", out[:800])
    assert "\nconnected" not in out and not out.strip().endswith("connected")
    assert any(w in out.lower() for w in ("blocked", "not allowed", "refused", "error", "permission")), out


def test_a_missing_library_is_told_with_what_to_use_instead(session):
    """Seen live: the AI's code imported pandas. The sandbox has the standard library only: the RESULT says so and
    names what to use, so the next step does not try the same import again."""
    from pstviewer import agentadapters, workspace
    ws = workspace.Workspace.open(session.dir, "chatnolib1", create=True)
    try:
        out = agentadapters.run_python(ws, "import pandas as pd\nprint(1)", [], mask=lambda t: t)
    finally:
        ws.close()
    assert not out.ok
    assert "pandas is not available here" in out.note and "standard library only" in out.note and "APP NOTE" not in out.text
