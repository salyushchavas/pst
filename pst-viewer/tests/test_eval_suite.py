"""The evaluation's own parts: a grader that lets a wrong answer through, or a limit that lets a request through, makes every number
it gives worthless. No AI, no cost."""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[1] / "evals" / "suite"
sys.path.insert(0, str(SUITE))

from grade import grade  # noqa: E402
from spend import GPT_OSS_120B_GROQ, Metered, Purse  # noqa: E402

from pstviewer.aitypes import ChatRequest, ChatResult, QuotaExhausted, Usage  # noqa: E402

GOLD = {"must": [], "must_not": [], "records": None, "absent": False, "either": None, "file": None, "sources": [], "note": ""}


def _of(text: str, gold: dict, **answer) -> str:
    return grade({**GOLD, **gold}, {"text": text, "finished": True, **answer})["verdict"]


def test_one_wrong_value_fails_the_whole_answer():
    must = {"must": [["1,225"], ["2025-11-01"]]}
    assert _of("The rent is £1,225 a month from 1 November 2025 [#170].", must) == "right"
    assert _of("The rent is £1,225 a month.", must) == "wrong"
    assert _of("The rent is £1,150 a month from 1 November 2025.", must) == "wrong"
    assert _of("The rent is £11,225 from 1 November 2025.", must) == "wrong"                    # no part of a longer number
    assert _of("It is in email [#1225], from 1 November 2025.", must) == "wrong"                # no email's number
    assert _of("$3,880.00 in all, not $7,760.00", {"must": [["3,880.00"]], "must_not": [["7,760.00", "adds the total row"]]}) == "wrong"
    assert grade({**GOLD, **must}, {"text": "", "finished": False})["verdict"] == "unfinished"


ROWS = {"key": "tenant", "complete": True, "rows": [{"key": ["Ravi Kumar", "Kumar, Ravi"], "fields": {"rent": ["940"]}},
                                                      {"key": ["Lena Moreau"], "fields": {"rent": ["1,060"]}}]}


def test_a_list_is_right_only_with_every_row_and_its_own_values():
    table = lambda *rows: [{"columns": ["Tenant", "Rent"], "rows": [list(r) for r in rows]}]       # noqa: E731
    gold = {"records": ROWS}
    assert _of("Here they are.", gold, tables=table(("Kumar, Ravi", "940"), ("Lena Moreau", "1060.00"))) == "right"
    assert _of("- Ravi Kumar: £940\n- Lena Moreau: £1,060", gold) == "right"
    assert _of("- Ravi Kumar\n  rent £940\n- Lena Moreau\n  rent £1,060", gold) == "right"
    assert _of("- Ravi Kumar: £1,060\n- Lena Moreau: £940", gold) == "wrong"                       # another row's values
    assert _of("- Ravi Kumar: £940", gold) == "wrong"
    assert _of("Here.", gold, tables=table(("Ravi Kumar", "940"), ("Lena Moreau", "1060"), ("Omar Haddad", "5"))) == "look"


def test_what_code_cannot_judge_is_for_a_person():
    assert _of("The mailbox does not say who the dentist is.", {"absent": True}) == "look"
    assert _of("The dentist is Ravi Kumar.", {"absent": True}) == "wrong"
    assert _of("Which one do you mean, M8 or M10?", {"either": "both, or it asks"}) == "look"
    assert _of("Three.", {"must": [["three", "3"]], "note": "Wrong as the answer, though it may be named on the way: 5"}) == "look"
    assert _of("Done.", {"file": {"format": "xlsx"}}) == "wrong"
    assert _of("Done.", {"file": {"format": "xlsx"}}, files=[{"name": "a.xlsx", "ext": "xlsx", "text": ""}]) == "right"


class Paid:
    name, model, send_turns = "x", "m", True

    def __init__(self):
        self.sent = 0

    def chat(self, req):
        self.sent += 1
        return ChatResult({"content": "ok"}, Usage(prompt=1_000, completion=1_000))


def _req() -> ChatRequest:
    return ChatRequest("agent", "s" * 3_000, "u" * 3_000, "agent", {}, 1_000)


def test_the_limit_is_never_passed_by_many_at_once_or_by_a_second_run(tmp_path):
    p, purse = Paid(), Purse(tmp_path / "l.jsonl", 0.01, "g")
    held = []

    def go():
        m = Metered(p, GPT_OSS_120B_GROQ, purse, "a")
        for _ in range(5):
            try:
                m.chat(_req())
            except QuotaExhausted:
                held.append(m.stopped)
    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert held and all(held) and 0 < purse.spent() <= 0.01 and purse.held == pytest.approx(0)
    n = p.sent
    with pytest.raises(QuotaExhausted):                                 # the same ledger, another run
        for _ in range(3):
            Metered(p, GPT_OSS_120B_GROQ, Purse(tmp_path / "l.jsonl", 0.01, "g"), "b").chat(_req())
    assert p.sent <= n + 2


def test_a_broken_answer_is_counted_at_its_most(tmp_path):
    class Bad(Paid):
        def chat(self, req):
            e = RuntimeError("cut")
            e.code = "truncated"
            raise e
    purse = Purse(tmp_path / "l.jsonl", 1.0, "g")
    m = Metered(Bad(), GPT_OSS_120B_GROQ, purse, "a")
    with pytest.raises(RuntimeError):
        m.chat(_req())
    assert purse.spent() >= 1_000 * 0.71e-6 and purse.held == pytest.approx(0)
