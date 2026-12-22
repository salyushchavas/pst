"""The first question on a fresh server with a paid key: one tiny probe learns the plan from Groq's stated limits,
so that question already gets the full tools (not the free plan's lookups). Scripted AI only: no network."""
from __future__ import annotations

import dataclasses
import secrets
import time

import fake_ai
from pstviewer import askagent, askjob, askplan, workspace
from pstviewer.aitypes import RateHeaders
from pstviewer.askstore import AskStore
from test_ask_agent_v2 import TODAY, session  # noqa: F401
import pytest

pytestmark = pytest.mark.agent


class Groq:
    """States the given limits on every reply; the probe gets {"ok": true}, the question a plain answer."""

    def __init__(self, tpm: int, rpd: int):
        self.tpm, self.rpd = tpm, rpd
        self.name, self.model = "groq", "fake-model"
        self.requests = []

    def chat(self, req):
        self.requests.append(req)
        h = RateHeaders(limit_tokens=self.tpm, limit_requests=self.rpd, at=time.time())
        data = {"ok": True} if req.schema_name == "probe" else {"content": "Hello."}
        return fake_ai.chat_result(data, req, headers=h)


Q = "How many emails did we get in 2024?"


def _ask(s, provider, limits):
    asks = s.dir / "asks"
    aid = ("a" + secrets.token_hex(8))[:16]
    ask_dir = asks / aid
    with AskStore(ask_dir, create=True) as st:
        st.put("request", Q)
        st.put("kind", "question")
        st.put("chat", workspace.chat_for_new(asks, aid, None))
        st.save_plan(askplan.answer_plan(Q))
    askjob.run(ask_dir, s.dir, provider=provider, ledger_path=s.dir.parent / "ledger.json",
               deadline=time.time() + 600, limits=limits, today=TODAY)


def _free_settings():
    # the app's defaults as a fresh server has them: nothing set by the owner, nothing stated by Groq yet
    return dataclasses.replace(fake_ai.fast_limits(), tpm=8000, rpd=1000, tpd=200_000, owner_set=frozenset())


def test_a_paid_key_gets_the_full_tools_on_its_first_question(session_copy, indexed_small):
    s = session_copy(indexed_small)
    prov = Groq(tpm=250_000, rpd=500_000)
    _ask(s, prov, _free_settings())
    assert prov.requests[0].schema_name == "probe", [(r.purpose, r.schema_name, r.system[:50]) for r in prov.requests]
    assert prov.requests[0].max_output_tokens <= 200
    assert prov.requests[1].system == askagent.SYSTEM_FULL


def test_a_free_key_keeps_the_lookups_and_is_probed_once(session_copy, indexed_small):
    s = session_copy(indexed_small)
    prov = Groq(tpm=8000, rpd=1000)
    _ask(s, prov, _free_settings())
    assert [r.schema_name for r in prov.requests][0] == "probe"
    assert prov.requests[1].system == askagent.SYSTEM
    n = len(prov.requests)
    _ask(s, prov, _free_settings())                 # the ledger now knows the plan: no second probe
    assert "probe" not in [r.schema_name for r in prov.requests[n:]]
