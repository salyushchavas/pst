"""Live checks against the real Groq service (spec 14 and 15.2 step 9). Run ONLY by the lead engineer:

    GROQ_API_KEY=… .venv/bin/python -m pytest -q -m live tests/test_ask_live_groq.py

Skipped unless selected with -m live AND a key is set (conftest). About 4 to 6 requests in all: the smoke
request of each schema, one PLAN and one EXTRACT. Every other EXTRACT of the small ask is answered locally with
no rows, so the free allowance is barely touched. Only counts are recorded, never content."""
import time
from datetime import date

import pytest

import synth
from fake_ai import chat_result
from pstviewer import askjob, askplan, config, indexdb, llm
from pstviewer.askstore import AskStore

pytestmark = pytest.mark.live

TODAY = date(2024, 7, 1)


@pytest.fixture(scope="module")
def provider():
    ai = llm.provider_settings()
    if ai is None:
        pytest.skip("Ask is off here: GROQ_API_KEY is not set (or the provider settings are wrong)")
    return llm.make_provider(ai)


class OneRealExtract:
    """Sends PLAN and the first EXTRACT that carries the wanted name to the real service; every other EXTRACT
    gets an empty answer locally. Keeps the usage of the real calls."""

    def __init__(self, real, name: str):
        self.real, self.name_wanted = real, name
        self.name, self.model = "groq", real.model
        self.real_calls: list = []
        self.extract_sent = False

    @property
    def send_include_reasoning(self) -> bool:
        return getattr(self.real, "send_include_reasoning", False)

    @send_include_reasoning.setter
    def send_include_reasoning(self, value: bool) -> None:
        self.real.send_include_reasoning = value

    def chat(self, req):
        wanted = req.purpose == "extract" and not self.extract_sent and self.name_wanted in req.user
        if req.purpose != "extract" or wanted:
            self.extract_sent = self.extract_sent or wanted
            result = self.real.chat(req)
            self.real_calls.append((req.purpose, result.usage))
            return result
        return chat_result({"rows": []}, req)


def test_smoke_every_schema(provider, record_property):
    results = llm.smoke(provider)
    assert [r["purpose"] for r in results] == ["plan", "extract", "refine", "answer", "agent"]
    for r in results:
        for k in ("status", "ms", "prompt", "completion", "reasoning", "include_reasoning"):
            record_property(f"smoke_{r['purpose']}_{k}", r[k])
        print(f"\nsmoke {r['purpose']}: status {r['status']} {r['error'] or ''} prompt {r['prompt']} "
              f"output {r['completion']} (reasoning {r['reasoning']}) {r['ms']} ms "
              f"include_reasoning={'sent' if r['include_reasoning'] else 'fallback'}")
    assert all(r["status"] == 200 for r in results), results
    assert all(r["headers_seen"] for r in results)


def test_one_plan(provider, indexed_small, record_property):
    conn = indexdb.open_mail(indexed_small.dir)
    try:
        stats = askplan.mailbox_stats(conn)
    finally:
        conn.close()
    seen = []

    def call(req):
        res = provider.chat(req)
        seen.append(res)
        return res

    plan = askplan.make_plan("Java placements in 2024", stats, call, TODAY)
    assert plan.source == "ai", "the PLAN answer was not usable (the rules plan was used)"
    assert "java" in plan.skills
    assert (str(plan.date_from), str(plan.date_to)) == ("2024-01-01", "2024-12-31")
    assert set(plan.events) & {"start", "placed", "offer_accepted"}
    u = seen[0].usage
    record_property("plan_prompt", u.prompt)
    record_property("plan_output", u.completion)
    record_property("plan_reasoning", u.reasoning)
    print(f"\nPLAN: prompt {u.prompt} output {u.completion} (reasoning {u.reasoning})")


def test_one_extract_on_p01(provider, indexed_small, session_copy, tmp_path, record_property):
    """A person ask about P01's candidate (no PLAN call): one real EXTRACT on the unit that names him."""
    session = session_copy(indexed_small)
    wrapper = OneRealExtract(provider, "Nikhil Varmaan")
    ask_dir = tmp_path / "asks" / "liveextractlive0"
    with AskStore(ask_dir, create=True) as st:
        st.put("request", synth.Q_PERSON)
        st.put("kind", "question")
    code = askjob.run(ask_dir, session.dir, provider=wrapper, ledger_path=tmp_path / "ledger.json",
                      deadline=time.time() + 1800, today=TODAY)
    assert code == askjob.EXIT_DONE
    assert wrapper.extract_sent, "no EXTRACT named the candidate"
    state = AskStore.read_state(ask_dir)
    assert state["state"] in ("done", "partial"), state
    with AskStore(ask_dir) as st:
        facts = [f for f in st.facts() if f.origin == "ai"]
        verified = [f for f in facts if f.verdict in ("ok", "ok_near")]
        usage = st.usage_totals()
    assert len(verified) >= 3, f"{len(verified)} verified of {len(facts)}"
    assert usage["requests"] >= 1 and usage["tokens"] > 0
    purpose, u = next(x for x in wrapper.real_calls if x[0] == "extract")
    record_property("extract_prompt", u.prompt)
    record_property("extract_output", u.completion)
    record_property("extract_reasoning", u.reasoning)
    record_property("extract_facts", len(facts))
    record_property("extract_verified", len(verified))
    record_property("include_reasoning", bool(getattr(provider, "send_include_reasoning", False)))
    print(f"\nEXTRACT: prompt {u.prompt} output {u.completion} (reasoning {u.reasoning}); "
          f"{len(verified)} of {len(facts)} facts verified; budget {config.AI_MAX_OUTPUT_TOKENS}")


def test_one_extract_vendor_on_p04(provider, indexed_small, session_copy, tmp_path, record_property):
    """G2: one real EXTRACT on Meera Joshitha's thread (P04: submission from our side, interview, start "Billing
    through Bluepeak Systems"), as a person ask (no PLAN call). The vendor note says who our side is, so the model
    gives no vendor that is our own company, and the start's vendor ends up verified."""
    session = session_copy(indexed_small)
    wrapper = OneRealExtract(provider, "Meera Joshitha")
    ask_dir = tmp_path / "asks" / "livevendorlive01"
    with AskStore(ask_dir, create=True) as st:
        st.put("request", "What do we know about meera.joshitha@freemail.test")
        st.put("kind", "question")
    code = askjob.run(ask_dir, session.dir, provider=wrapper, ledger_path=tmp_path / "ledger.json",
                      deadline=time.time() + 1800, today=TODAY)
    assert code == askjob.EXIT_DONE and wrapper.extract_sent
    assert [p for p, _ in wrapper.real_calls] == ["extract"]
    with AskStore(ask_dir) as st:
        vend = [f for f in st.facts() if f.origin == "ai" and f.field == "vendor"]
    own = [f for f in vend if verify_reason(f) == "your own company"]
    good = [f for f in vend if f.value_norm == "bluepeak systems" and f.verdict in ("ok", "ok_near")]
    record_property("vendor_facts", len(vend))
    record_property("vendor_own_company", len(own))
    record_property("vendor_verified", len(good))
    assert not own, "the model still gave our own company as the vendor"
    assert good, "the placement's vendor was not verified"


def verify_reason(f) -> str:
    from pstviewer import verify
    return verify.reason(f)
