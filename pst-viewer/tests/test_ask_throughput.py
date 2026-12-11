"""How much one AI request carries (spec 7.5 and 14). On the large synthetic mailbox with OracleProvider: calls,
units per call and estimated tokens per call are recorded (the integrator copies them into 7.5 and the README);
mean units per call must be at least 1.5 and no request may be estimated above 6,500 tokens."""
import json
import statistics

import pytest

import fake_ai
import synth
from fake_ai import OracleProvider
from pstviewer import askjob, config
from pstviewer.askstore import AskStore

MAX_EST = 6500
MIN_UNITS_PER_CALL = 1.5


@pytest.mark.parametrize("question", [synth.Q_JAVA_2024, synth.Q_SALESFORCE])
def test_units_per_call_and_request_size(question, indexed_large, ask_runner, record_property):
    prov = OracleProvider(indexed_large.truth)
    code, ask_dir = ask_runner(indexed_large, question, prov)
    assert code == askjob.EXIT_DONE
    state = AskStore.read_state(ask_dir)
    assert state["state"] in ("done", "partial"), state
    extract = [r for r in prov.requests if r.purpose == "extract"]
    assert extract, "no EXTRACT request was made"
    units = []
    for r in extract:
        data = json.loads(fake_ai.between(r.user, "<<<DATA", "DATA>>>"))
        units.append(len(data["units"]))
    est = [r.est_input_tokens for r in prov.requests]
    with AskStore(ask_dir) as st:
        usage = st.usage_totals()
    mean_units = statistics.mean(units)
    record_property("question", question)
    record_property("calls", len(prov.requests))
    record_property("extract_calls", len(extract))
    record_property("units", sum(units))
    record_property("units_per_call_mean", round(mean_units, 2))
    record_property("est_tokens_mean", round(statistics.mean(est)))
    record_property("est_tokens_max", max(est))
    record_property("tokens_recorded", usage.get("tokens"))
    print(f"\n{question!r}: {len(prov.requests)} calls ({len(extract)} extract), {sum(units)} units, "
          f"{mean_units:.2f} units/call, est tokens mean {statistics.mean(est):.0f} max {max(est)}")
    assert max(est) <= min(MAX_EST, config.AI_MAX_REQUEST_TOKENS)
    assert all(r.est_input_tokens > 0 for r in prov.requests)
    assert mean_units >= MIN_UNITS_PER_CALL, f"only {mean_units:.2f} units per call"
