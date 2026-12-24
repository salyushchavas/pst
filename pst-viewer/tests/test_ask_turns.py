"""Each step of a question is sent as the conversation the model was trained on: its own call, with what it thought
before it, then that call's RESULT (askagent.conversation, llm.GroqProvider.body). Made-up mailbox, scripted AI, no
cost."""
from __future__ import annotations

import json
from datetime import date

import pytest

from collect_mailbox import Mailbox
from fake_ai import ScriptedProvider, chat_result
from pstviewer import askagent, config, indexdb, llm
from pstviewer.aitypes import ChatRequest, UnsupportedParam

pytestmark = pytest.mark.agent

RAVI, OMAR = ("Ravi Kumar", "ravi@northwind.test"), ("Omar Haddad", "omar@contoso.test")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("turns") / "mb")
    ids = [mb.mail("Kiosk lease", "The kiosk lease costs $4,200 a month.", sender=RAVI, date="2024-03-04T10:00:00Z"),
           mb.mail("Kiosk keys", "The keys are with Omar.", sender=OMAR, date="2024-03-05T10:00:00Z")]
    return mb.build(), ids


@pytest.fixture()
def box(built):
    conn = indexdb.open_mail(built[0])
    yield askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    conn.close()


def _call(name, why="", **args):
    r = chat_result({"step": name, **args})
    r.reasoning = why
    return r


def _ask(box, replies, question="What does the kiosk lease cost?", steps=None):
    prov = ScriptedProvider(replies)
    kept: list = []
    final = askagent.run(prov.chat, box, question=question, steps=steps if steps is not None else [],
                         head_text=askagent.head(question, date(2024, 4, 1), "", {}),
                         save=lambda st: kept.__setitem__(slice(None), st), label=lambda s: None, checkpoint=lambda: None)
    return final, prov.requests, kept


def _two_steps(box, ids):
    return _ask(box, [_call("search", "The rent is in an email about the kiosk.", query="kiosk lease"),
                      _call("read", "Number one looks right: open it.", ids=[ids[0]]),
                      _call("answer", answer=f"It costs $4,200 a month [#{ids[0]}].")])


# ------------------------------------------------------------------------------------------------ the conversation
def test_each_step_is_the_models_own_call_with_its_reasoning_and_then_the_result(box, built):
    final, reqs, kept = _two_steps(box, built[1])
    assert "4,200" in final.text
    turns = reqs[-1].turns
    assert [t["role"] for t in turns] == ["user", "assistant", "tool", "assistant", "tool"]
    assert turns[1]["reasoning"] == "The rent is in an email about the kiosk."
    call = turns[1]["tool_calls"][0]
    assert (call["function"]["name"], json.loads(call["function"]["arguments"])) == ("search", {"query": "kiosk lease"})
    assert turns[2]["tool_call_id"] == call["id"] and "<<<DATA" in turns[2]["content"]
    assert turns[3]["reasoning"].startswith("Number one") and turns[4]["tool_call_id"] != turns[2]["tool_call_id"]
    assert "Steps left" in turns[-1]["content"].rsplit("DATA>>>", 1)[1]        # the app's words, outside the data
    assert [s.get("why") for s in kept][:2] == [turns[1]["reasoning"], turns[3]["reasoning"]]


def test_every_request_begins_with_the_whole_one_before_it(box, built):
    """The service serves what is the same from its cache: only the app's last line may be new."""
    _final, reqs, _kept = _two_steps(box, built[1])
    for before, after in zip(reqs, reqs[1:]):
        a, b = list(before.turns), list(after.turns)
        assert a[:-1] == b[:len(a) - 1]
        body = b[len(a) - 1]["content"]
        assert a[-1]["content"].startswith(body) and a[-1]["content"][len(body):].lstrip().startswith("Steps left")


def test_the_reasoning_is_never_in_what_the_user_or_the_text_form_gets(box, built):
    final, reqs, _kept = _two_steps(box, built[1])
    assert "Number one looks right" not in final.text and "Number one looks right" not in reqs[-1].user


def test_steps_stored_before_and_steps_the_app_takes_itself_are_calls_too():
    n = askagent._normal
    for step in ({"step": "by_date", "query": "x", "first": "oldest"}, {"step": "list_emails", "query": "x"},
                 {"step": "read_file", "ids": [7], "part": 2}, {"step": "thread", "id": 3}, {"step": "search", "query": "x"},
                 {"step": "read", "ids": [1, 2]}, {"step": "count", "query": "x", "group_by": "month"},
                 {"step": "sql", "query": "SELECT 1", "name": "one"}):
        name, args = askagent._as_call({"action": askagent._kept(n(step))})
        assert {"step": name, **args} == step
        # run again from the call, it is the same lookup
        assert askagent._same(n({"step": name, **args})) == askagent._same(n(step))


def test_two_calls_in_one_reply_are_two_steps_and_the_thought_stands_before_the_first(box, built):
    ids = built[1]
    first = _call("read", "Both of them.", ids=[ids[0]])
    first.data["_more"] = [{"step": "read", "ids": [ids[1]]}]
    _final, reqs, _kept = _ask(box, [_call("search", query="kiosk"), first, _call("answer", answer=f"$4,200 [#{ids[0]}].")])
    said = [t for t in reqs[-1].turns if t["role"] == "assistant"]
    assert [json.loads(t["tool_calls"][0]["function"]["arguments"]).get("ids") for t in said[1:]] == [[ids[0]], [ids[1]]]
    assert said[1]["reasoning"] == "Both of them." and "reasoning" not in said[2]


def test_a_request_too_large_drops_old_reasoning_last():
    steps = [{"action": {"tool": "search", "query": str(k)}, "result": "r" * 900, "why": "w"} for k in range(4)]
    soft = askagent._compacted(steps)
    assert [s.get("why") for s in soft] == ["w"] * 4
    assert [s.get("why") for s in askagent._compacted(soft, hard=True)] == [None, None, None, "w"]


def test_the_free_plan_and_the_switch_send_one_text_as_before(built, monkeypatch):
    conn = indexdb.open_mail(built[0])
    try:
        said = f"$4,200 [#{built[1][0]}]."        # given twice: the app opens the email it cites in between
        def replies():
            return [_call("search", "w", query="kiosk"), _call("answer", answer=said), _call("answer", answer=said)]
        _f, reqs, kept = _ask(askagent.Mailbox(conn, askagent.sizes(False, 5_000, 1_000)), replies())
        assert all(r.turns == () for r in reqs) and not any(s.get("why") for s in kept)
        monkeypatch.setattr(config, "ASK_TURNS", False)
        _f, reqs, kept = _ask(askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000)), replies())
        assert all(r.turns == () for r in reqs) and not any(s.get("why") for s in kept)
    finally:
        conn.close()


# ------------------------------------------------------------------------------------------------ the request
def _req(**kw):
    return ChatRequest(purpose="agent", system="S", user="U", schema_name="agent", schema={}, max_output_tokens=100,
                       tools=({"type": "function", "function": {"name": "search"}},), **kw)


TURNS = ({"role": "user", "content": "Q"},
         {"role": "assistant", "reasoning": "hm", "tool_calls": [{"id": "call_1", "type": "function", "function": {
             "name": "search", "arguments": "{}"}}]}, {"role": "tool", "tool_call_id": "call_1", "content": "R"})


def test_the_service_gets_the_conversation_and_is_asked_for_the_reasoning_only_then():
    p = llm.GroqProvider("k", "m", "https://api.example.test/v1", 5)
    plain, talk = p.body(_req()), p.body(_req(turns=TURNS))
    assert plain["messages"][1:] == [{"role": "user", "content": "U"}] and plain["include_reasoning"] is False
    assert talk["messages"] == [{"role": "system", "content": "S"}, *TURNS] and talk["include_reasoning"] is True


def test_a_service_that_refuses_the_conversation_is_sent_one_text_at_once():
    p = llm.GroqProvider("k", "m", "https://api.example.test/v1", 5)
    for said in ("'messages.2' : property 'reasoning' is unsupported", "messages[3].role must be one of"):
        e = p._error_for(400, "invalid_request_error", said, {})
        assert isinstance(e, UnsupportedParam) and e.param == "turns"
    assert not isinstance(p._error_for(400, "", "max_completion_tokens is too large", {}), UnsupportedParam)
    p.send_turns = False
    assert p.body(_req(turns=TURNS))["messages"][1:] == [{"role": "user", "content": "U"}]
    assert not isinstance(p._error_for(400, "", "property 'reasoning' is unsupported", {}), UnsupportedParam)


def test_the_size_of_a_conversation_counts_its_reasoning_and_calls():
    assert llm._request_chars(_req(turns=TURNS)) == llm._request_chars(_req()) - len("U") + len("Q" "hm" "search" "{}" "R")


# ------------------------------------------------------------------------------------------------ what the app holds the AI to
def test_an_answer_with_a_date_nothing_holds_is_sent_back_once(box, built):
    i = built[1][0]
    read, wrong, right = _call("read", ids=[i]), f"It was sent on 9 March 2024 [#{i}].", f"It was sent on 4 March 2024 [#{i}]."
    final, reqs, _ = _ask(box, [_call("search", query="kiosk lease"), read, _call("answer", answer=wrong), _call("answer", answer=right)])
    assert "4 March 2024" in final.text and "9 March" not in final.text and len(reqs) == 4
    said = reqs[-1].turns[-1]["content"]
    assert "No RESULT holds this date: 9 March 2024." in said and wrong in said and "hange nothing else" in said
    assert reqs[-1].tool_choice == "none"           # nothing is looked up again: only the date is put right
    # a call where only the answer was asked for, twice: the answer as it was stays
    final, reqs, _ = _ask(askagent.Mailbox(box.conn, box.size), [_call("search", query="kiosk lease"), read, _call("answer", answer=wrong),
                                                                 _call("search", query="kiosk"), _call("search", query="kiosk keys")])
    assert "9 March 2024" in final.text and len(reqs) == 5 and not final.failed
    final, reqs, _ = _ask(askagent.Mailbox(box.conn, box.size), [_call("search", query="kiosk lease"), read, _call("answer", answer=wrong),
                                                                 _call("answer", answer=wrong)])
    assert "9 March 2024" in final.text and len(reqs) == 4            # once: what it keeps to is its answer
    final, reqs, _ = _ask(askagent.Mailbox(box.conn, box.size), [_call("search", query="kiosk lease"), read, _call("answer", answer=right)])
    assert "4 March 2024" in final.text and len(reqs) == 3            # a date the email holds costs nothing
    # a question that needs no email: its date is general knowledge
    final, reqs, _ = _ask(askagent.Mailbox(box.conn, box.size), [_call("answer", answer="New Year's Eve is on 31 Dec, Epiphany on 6 Jan 2025.")] * 2,
                          "Hi! On which day is Epiphany next year?")
    assert "6 Jan 2025" in final.text and "No RESULT holds this date" not in str(reqs[-1].turns or reqs[-1].user)


def test_the_answer_is_asked_for_after_three_calls_for_a_name_that_is_nowhere(box):
    looks = [_call("search", query=q) for q in ("lena moreau", "lena moreau pay", "moreau", "lena")]
    final, reqs, kept = _ask(box, [*looks, _call("answer", answer="Nothing in the mailbox names Lena Moreau.")], "lena moreau pay")
    assert "Nothing in the mailbox" in final.text and [r.tool_choice for r in reqs] == ["auto"] * 4 + ["none"]
    assert sum("stands in no email" in str(s.get("result")) for s in kept) == 3 and not final.checks.get("out_of_steps")
