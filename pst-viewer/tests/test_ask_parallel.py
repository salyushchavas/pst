"""On a paid plan Ask sends the next reading calls while one is out (config.AI_CONCURRENCY at once). The answer
is the same as one call at a time; each task is still checked and stored in its turn on the main thread."""

from __future__ import annotations

import threading
import time

from conftest import run_ask
from fake_ai import OracleProvider
from pstviewer import askjob, config, verify
from pstviewer.askstore import AskStore
from pstviewer.ratelimit import Limiter

Q = "Who was placed at Northwind Bank?"


class _Counting(OracleProvider):
    """The oracle, slow enough that calls overlap, counting how many reading calls are out at once."""

    def __init__(self, truth):
        super().__init__(truth)
        self.out = self.most = 0
        self.gate = threading.Lock()

    def chat(self, req):
        if req.purpose != "extract":
            return super().chat(req)
        with self.gate:
            self.out += 1
            self.most = max(self.most, self.out)
        try:
            time.sleep(0.03)
            return super().chat(req)
        finally:
            with self.gate:
                self.out -= 1


def _run(session, tmp_path, monkeypatch, n: int, name: str):
    monkeypatch.setattr(config, "AI_CONCURRENCY", n)
    monkeypatch.setattr(askjob._Job, "_paid", lambda self: True)
    monkeypatch.setattr(Limiter, "daily_cap", lambda self: False)
    provider = _Counting(session.truth)
    code, ask_dir = run_ask(session, Q, provider, ask_root=tmp_path / name, ledger=tmp_path / f"{name}.json")
    with AskStore(ask_dir) as st:
        facts = {(f.row_key, f.field, f.value_norm) for f in st.facts(verdicts=verify.VERIFIED)}
        extracts = sum(1 for r in provider.requests if r.purpose == "extract")
    return AskStore.read_state(ask_dir)["state"], facts, provider.most, extracts


def test_paid_plan_sends_calls_at_once_with_the_same_answer(indexed_small, tmp_path, monkeypatch):
    state1, one, most1, calls1 = _run(indexed_small, tmp_path, monkeypatch, 1, "one")
    state3, many, most3, calls3 = _run(indexed_small, tmp_path, monkeypatch, 3, "three")
    assert state1 == state3 == "done"
    assert most1 == 1 and most3 >= 2
    assert many == one and one
    assert calls3 == calls1          # nothing sent twice


def test_free_plan_sends_one_call_at_a_time(indexed_small, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AI_CONCURRENCY", 3)
    provider = _Counting(indexed_small.truth)
    run_ask(indexed_small, Q, provider, ask_root=tmp_path / "free", ledger=tmp_path / "free.json")
    assert provider.most == 1
