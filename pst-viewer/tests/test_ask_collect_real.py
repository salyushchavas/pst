"""The agent's collect tool runs the real stage 4 engine (no fake adapter): the AI asks for every record, collect
reads a made-up 172-row workbook with its own (scripted) AI requests, and the answer's table serves all 172 rows,
with their identities, across /results pages."""

from __future__ import annotations

import types

import pytest

from collect_mailbox import FakeAI, Mailbox, sheet, xlsx
from pstviewer import agentadapters, askwork
from test_ask_agent_v2 import Script, _ask, _paid
from test_collect import FIELDS, HEADER, as_truth, roster

pytestmark = pytest.mark.agent


class Router:
    """One provider for the whole ask: collect's own requests go to FakeAI, the agent's to the script."""

    name, model = "scripted", "scripted-model"

    def __init__(self, agent: Script, collect_ai: FakeAI):
        self.agent, self.collect_ai = agent, collect_ai

    def chat(self, req):
        if str(getattr(req, "schema_name", "")).startswith("collect_"):
            return self.collect_ai(req)
        return self.agent.chat(req)


def test_collect_through_the_agent_serves_every_record(tmp_path, monkeypatch):
    _paid(monkeypatch)
    assert agentadapters.collect_available() == (True, "")
    mb = Mailbox(tmp_path / "sess")
    data = roster(172)
    mb.mail("Roster", "Attached.", files=[("roster.xlsx", "xlsx", xlsx(sheet("People", [HEADER] + data)))])
    root = mb.build()
    spec = {"step": "collect", "what": "a person who started at a company", "fields": list(FIELDS), "query": "",
            "match_on": ["Name", "Start date"]}
    agent = Script(spec, {"content": "Here is every record I found.\n[[table:records]]"})

    prov = Router(agent, FakeAI())
    session = types.SimpleNamespace(dir=root)
    code, ask_dir, ans, steps = _ask(session, "list every person who started at a company", prov)
    assert steps[0]["action"]["tool"] == "collect", steps
    tables = ans["blocks"]["tables"]
    assert len(tables) == 1, tables
    name = next(iter(tables))
    assert tables[name]["total"] == 172
    got, off = [], 0
    while True:
        page = askwork.results_page(root, ask_dir, ans, name, off, 50)
        assert page is not None
        got += page["rows"]
        off += 50
        if off >= page["total"]:
            break
    assert len(got) == 172
    cols = page["columns"]
    idx = [cols.index(f) for f in FIELDS]
    assert {tuple(r["cells"][i] for i in idx) for r in got} == as_truth(data)
    assert all(r["item"] == 1 for r in got)          # every row opens the email that carried the workbook
