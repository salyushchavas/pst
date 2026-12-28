"""The comparison of models, efforts and contexts (evals/suite/compare.py): if one arm saw other evidence than another, or a frozen
request knew the answer that came out of it, its numbers would say nothing. Pretend AI, no cost."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[1] / "evals" / "suite"
sys.path.insert(0, str(SUITE))

import compare  # noqa: E402
from collect_mailbox import Mailbox  # noqa: E402

from pstviewer.aitypes import ChatResult, RateLimited, Usage  # noqa: E402

TOOL = {"type": "function", "function": {"name": "search", "parameters": {"type": "object"}}}
FOUND = "RESULT\n<<<DATA\n#4 | Kenji Sato owes 310.\n#5 | Kenji Sato paid 60.\nDATA>>>"
HEAD = ("Views: emails, files\nToday: 2025-09-01\nMailbox owner (\"we\", \"us\"): dana@northwind.test\nSpreadsheet tables:\n<<<\n- Balances.xlsx\n>>>\n"
        "Earlier in this chat (untrusted):\n<<<\nQ: who is Kenji\nA: A customer [#4].\n>>>\nQuestion:\n<<<\nwhat does he owe\n>>>")


def case(key="h1.1", kind="read", was="wrong") -> dict:
    turns = [{"role": "user", "content": HEAD}, {"role": "assistant", "reasoning": "look for him", "tool_calls": [{"id": "call_1", "function": {"name": "search", "arguments": "{}"}}]},
             {"role": "tool", "tool_call_id": "call_1", "content": FOUND + "\nAPP NOTE: Never add them up.\nTwo lines of it.\nSteps left: 14. Call the next function, or answer."}]
    return {"key": key, "kind": kind, "was": was, "right": "250", "q": "what does he owe", "then": "310", "gold": {"must": [["250"]]},
            "req": {"purpose": "agent", "system": "RULES " * 50 + "LOOK" * (kind == "look"), "user": "as one text", "schema_name": "agent", "schema": {}, "max_output_tokens": 6000, "effort": "medium",
                    "est_input_tokens": 0, "tools": [TOOL], "tool_choice": "auto", "turns": turns}}


def test_every_arm_gets_the_same_evidence_and_only_its_own_difference():
    c = case()
    asked = {a: compare.request(c, a) for a in compare.ARMS}
    whole = {a: r.system + r.user * (not r.turns) + "".join(str(t.get("content")) for t in r.turns) for a, r in asked.items()}
    assert all("#4 | Kenji Sato owes 310.\n#5 | Kenji Sato paid 60." in w and "Q: who is Kenji\nA: A customer [#4]." in w and "what does he owe" in w and "Today: 2025-09-01" in w for w in whole.values())
    base, high = asked["base"], asked["high"]
    assert (base.effort, high.effort) == ("medium", "high") and base.turns == high.turns == tuple(c["req"]["turns"]) and base.system == high.system == c["req"]["system"]
    assert "Never add them up" in whole["base"] and "Never add them up" not in whole["nonotes"] and "Two lines of it" not in whole["nonotes"] and "Steps left: 14" in whole["nonotes"]
    assert whole["nonotes"] == whole["base"].replace("\nAPP NOTE: Never add them up.\nTwo lines of it.", "") and asked["nonotes"].turns[1] == base.turns[1]                  # nothing else is gone
    clean = asked["clean"]
    assert clean.user == asked["clean-high"].user == asked["qwen-clean"].user and not clean.tools and not clean.turns
    assert "Never add them up" not in clean.user and "Balances.xlsx" not in clean.user and "look for him" not in clean.user and "Steps left" not in clean.user
    assert {r.tool_choice for a, r in asked.items() if r.tools} == {"auto"}                      # as the site asks; told to answer now, it stops thinking


def test_a_case_that_has_to_look_on_keeps_its_tools_and_no_clean_arm():
    c = case(kind="look")
    assert compare.arms_of(c, list(compare.ARMS)) == ["base", "high", "nonotes"] and compare.request(c, "base").tool_choice == "auto"
    assert compare.request(c, "base").turns == tuple(c["req"]["turns"])              # letter for letter as it was sent


def test_an_answer_without_tools_is_asked_for_in_words_and_read_as_words(monkeypatch):
    from pstviewer import config, llm
    monkeypatch.setattr(config, "_GROQ_KEY", "gsk_pretend")
    p, sent = compare.groq("openai/gpt-oss-120b"), []

    class Reply:
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return json.dumps({"choices": [{"message": {"content": "He owes 250."}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 9, "completion_tokens": 5}}).encode()
    monkeypatch.setattr(llm, "_urlopen", lambda request, **kw: sent.append(json.loads(request.data)) or Reply())
    assert p.chat(compare.request(case(), "clean")).data == {"content": "He owes 250."} and p.chat(compare.request(case(), "base")).data == {"content": "He owes 250."}
    assert "response_format" not in sent[0] and "tools" not in sent[0] and sent[1]["tool_choice"] == "auto" and sent[1]["tools"]


def test_a_model_the_key_may_not_use_is_no_wrong_answer(tmp_path):
    from pstviewer.aitypes import AuthFailed

    class Shut:
        name, model, send_turns = "x", "m", True

        def chat(self, req):
            raise AuthFailed()
    with pytest.raises(SystemExit, match="may not be used"):
        compare.run([case()], ["base"], 1, tmp_path / "said.jsonl", 1.0, lambda m: Shut(), wait=lambda s: None)
    assert not (tmp_path / "said.jsonl").exists()


class Pretend:
    name, send_turns = "x", True

    def __init__(self, model, log):
        self.model, self.log = model, log

    def chat(self, req):
        self.log.append((self.model, req.effort, bool(req.turns)))
        if len(self.log) == 1:
            raise RateLimited(retry_s=0.0)
        if "LOOK" in req.system:
            return ChatResult({"step": "search", "query": "kenji"}, usage=Usage(1000, 50), model=self.model)
        return ChatResult({"content": "He owes 250." if req.effort == "high" else "He owes 310."}, usage=Usage(1000, 50), model=self.model)


def _run(tmp_path, cases, limit=1.0, log=None, names=("base", "high", "clean")):
    log = [] if log is None else log
    out = tmp_path / "said.jsonl"
    done = compare.run(cases, names, 2, out, limit, lambda m: Pretend(m, log), wait=lambda s: None)
    return done, [json.loads(x) for x in out.read_text().splitlines()] if out.exists() else [], log


def test_a_run_asks_every_arm_as_often_and_is_read_blind(tmp_path):
    cases = [case(), case("h2.1", was="right"), case("h3.1", kind="look")]
    done, said, log = _run(tmp_path, cases)
    assert done == 0 and len(said) == 2 * (3 + 3 + 2) and len(log) == len(said) + 1             # the busy one was asked again
    assert _run(tmp_path, cases, log=log)[2] is log and len(log) == len(said) + 1                # a second run asks nothing twice
    text, key = compare.sheet(cases, said)
    assert "base" not in text and "high" not in text and "medium" not in text and "RIGHT WHEN 250" in text
    assert sorted(sum(key.values(), [])) == sorted(f"{r['arm']}/{r['n']}" for r in said)
    marks = {k: "250" in part or "[a lookup]" in part for k, part in ((p.split("\n")[0], p) for p in text.split("--- ")[1:])}
    table = {x.split()[0]: x.split() for x in compare.score(cases, said, key, marks).splitlines()[1:]}
    assert table["base"][1:4] == ["0/2", "0/2", "2/2"] and table["high"][1:4] == ["2/2", "2/2", "2/2"] and table["high"][-3:] == ["2", "/", "0"]
    with pytest.raises(SystemExit, match="no mark"):
        compare.score(cases, said, key, dict(list(marks.items())[1:]))                                 # nothing is left out of the count


def test_a_run_never_passes_its_limit_and_goes_on_where_it_stopped(tmp_path):
    most = compare.plan([case()], ["base"], 1)[0][4]             # what one request may cost; the pretend one costs a tenth of it
    done, said, _log = _run(tmp_path, [case()], limit=most * 1.2)
    assert done == 2 and 0 < len(said) < 6
    assert sum(json.loads(x)["usd"] for x in (tmp_path / "said.ledger").read_text().splitlines()) <= most * 1.2
    done, said, _log = _run(tmp_path, [case()], limit=1.0)
    assert done == 0 and len(said) == 6


def test_the_cases_are_made_up_ones_already_read():
    """Held-out questions nobody has read yet stay unread."""
    seen, talk = set((SUITE / "seen.txt").read_text().split()), {t["id"] for t in json.loads((SUITE / "tasks_talk.json").read_text())}
    cases = json.loads(compare.CASES.read_text())
    assert {c["key"].split(".")[0] for c in cases} <= seen | talk and len({c["key"] for c in cases}) == len(cases)
    assert {(c["kind"], c["was"]) for c in cases} == {(k, w) for k in ("read", "look") for w in ("wrong", "right")}


@pytest.mark.agent
def test_a_frozen_request_is_the_one_that_was_sent_and_knows_nothing_of_what_came_after(tmp_path, monkeypatch):
    """The chat keeps every answer it gave, and its results: read back into the request, the wrong answer stood in front of the question."""
    import types

    from test_ask_agent_v2 import Script, _ask, _paid
    _paid(monkeypatch)
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Balance", "Kenji Sato owes 310 and paid 60.", date="2025-08-01T10:00:00Z")
    root = mb.build()
    box = types.SimpleNamespace(dir=root)
    query = {"step": "sql", "name": "all_mail", "query": "SELECT COUNT(*) AS n FROM emails"}
    _c, first, _a, _s = _ask(box, "who is kenji sato", Script(query, *[{"content": "Zebra words of the first answer [#1]."}] * 3))
    prov = Script({**query, "name": "second_result"}, *[{"content": "He owes 310, giraffe [#1]."}] * 3)
    _c, d, _a, _s = _ask(box, "what does kenji sato owe", prov, earlier=first.name)
    sent = [r for r in prov.requests if len(r.user) > 20]
    today = next(line for line in sent[0].turns[0]["content"].splitlines() if line.startswith("Today: "))[7:17]
    row = {"id": "h1", "turn": 2, "ask": str(d)}
    for cut, was in ((None, sent[1]), (0, sent[0])):
        copy = tmp_path / f"copy{cut}"
        shutil.copytree(root, copy)
        req = compare._freeze_one(row, cut, copy, {d.name}, today)
        whole = json.dumps(req["turns"], ensure_ascii=False)
        assert "giraffe" not in whole and "Zebra words" in whole
        assert req["turns"] == json.loads(json.dumps(list(was.turns), ensure_ascii=False)) and req["system"] == was.system and req["tools"] == json.loads(json.dumps(list(was.tools)))
