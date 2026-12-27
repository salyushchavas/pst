"""Replies the AI service refuses (HTTP 400 after the work is done): 14 of 419 requests on 2026-12-27. Six were whole calls whose function name was
not letter for letter one of ours, eight came as no call at all. Made-up mailbox, scripted AI, no cost."""
from __future__ import annotations

import json
from datetime import date

import pytest

from collect_mailbox import Mailbox
from fake_ai import ScriptedProvider, chat_result
from pstviewer import askagent, indexdb, llm
from pstviewer.aitypes import BadOutput, ChatRequest, UnsupportedParam

pytestmark = pytest.mark.agent
FNS = askagent.functions(askagent.sizes(True, 60_000, 6_000))


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("refused") / "mb")
    mb.mail("Kiosk lease", "The kiosk lease costs $4,200 a month.", sender=("Ravi Kumar", "ravi@northwind.test"), files=[("lease.txt", "txt", b"Kiosk lease 4,200")])
    return mb.build()


@pytest.fixture()
def box(built):
    conn = indexdb.open_mail(built)
    yield askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    conn.close()


def _ask(box, replies, question="What does the kiosk lease cost?"):
    prov = ScriptedProvider(replies)
    final = askagent.run(prov.chat, box, question=question, steps=[], head_text=askagent.head(question, date(2024, 4, 1), "", {}),
                         save=lambda st: None, label=lambda s: None, checkpoint=lambda: None)
    return final, prov.requests


def _req(**kw):
    return ChatRequest(purpose="agent", system="s", user="u", schema_name="agent", schema={}, max_output_tokens=100, **kw)


def _groq():
    return llm.GroqProvider("k", "m", "https://x.test", 5)


# --------------------------------------------------------------------------------------- calls the service did not take for their name
def test_calls_are_asked_for_as_they_were_made_and_only_with_functions():
    assert _groq().body(_req(tools=FNS))["disable_tool_validation"] is True
    assert "disable_tool_validation" not in _groq().body(_req())


def test_a_service_that_does_not_know_the_switch_is_asked_without_it_once():
    p = _groq()
    e = p._error_for(400, "", "property 'disable_tool_validation' is unsupported", {})
    assert isinstance(e, UnsupportedParam) and e.param == "disable_tool_validation"
    p.send_unchecked_calls = False
    assert "disable_tool_validation" not in p.body(_req(tools=FNS))
    assert not isinstance(p._error_for(400, "", "property 'disable_tool_validation' is unsupported", {}), UnsupportedParam)     # no loop


def test_channel_marks_in_a_name_are_no_part_of_it():
    call = {"function": {"name": "search<|channel|>commentary", "arguments": '{"query": "kiosk"}'}}
    assert llm._called([call]) == {"query": "kiosk", "step": "search"}


def test_a_call_by_a_name_of_its_own_is_the_one_lookup_it_can_be():
    assert askagent._meant({"step": "list_files", "query": "kiosk", "kind": None}, FNS)["step"] == "files"


@pytest.mark.parametrize("call", [
    {"step": "find", "query": "kiosk"},                             # search, by_date, list_emails, count and files all fit
    {"step": "delete_emails", "query": "kiosk", "really": True},    # fits none
    {"step": "sum", "query": "kiosk", "name": "x"},                 # fits sql alone, which is no lookup
    {"step": "search", "query": "kiosk", "kind": "pdf"},            # a function there is
    {"content": "an answer"},
])
def test_a_call_that_may_be_several_things_or_none_is_left_as_it_came(call):
    assert askagent._meant(call, FNS) == call


def test_such_a_call_needs_no_second_request(box):
    final, reqs = _ask(box, [chat_result({"step": "list_attachments", "query": "kiosk", "kind": None}), chat_result({"step": "search", "query": "kiosk"}),
                             chat_result({"content": "It costs $4,200 a month [#1]."}),
                             chat_result({"content": "It costs $4,200 a month [#1]."})])      # the app opens what it cites, then asks again
    assert len(reqs) == 4 and "4,200" in final.text and "There is no function" not in reqs[1].user


# ------------------------------------------------------------------------------------------------- replies that came as no call at all
@pytest.mark.parametrize("raw", [
    'We need the file. to=functions.search commentary json {"query": "kiosk lease"}',
    'Look for it first.assistantcommentary to=search <|constrain|>json<|message|>{"query": "kiosk lease"}<|call|>',
])
def test_a_whole_call_at_the_end_of_its_thoughts_is_that_call(raw):
    assert llm._draft(raw, calls=True) == {"query": "kiosk lease", "step": "search"}


@pytest.mark.parametrize("raw", [
    'The lease says {"query": "kiosk lease"}',                      # no function named
    'to=functions.search commentary json {"query": "kiosk le',      # not whole
    "We should search for the kiosk lease now.",
    'to=functions.search. That did not help, so the answer in JSON, as the user asked, with every value that was found in it, is this one: {"rent": 4200}',
    "",
])
def test_nothing_else_is_taken_for_a_call(raw):
    assert llm._draft(raw, calls=True) is None


def test_the_log_says_how_it_was_written_and_never_what():
    shape = llm._failed_shape('Kiosk secret to=functions.search commentary {"query": "kiosk', "")
    assert "has-to=" in shape and "has-channel-word" in shape and "has-open-brace" in shape and "iosk" not in shape


def _parse_failed():
    e = BadOutput("x")
    e.error_code = "output_parse_failed"
    return e


def test_the_third_try_is_sent_another_way(box):
    final, reqs = _ask(box, [chat_result({"step": "search", "query": "kiosk"}), _parse_failed(), _parse_failed(), chat_result({"step": "read", "ids": [1]}),
                             chat_result({"content": "It costs $4,200 a month [#1]."})])
    assert [bool(r.turns) for r in reqs] == [True, True, True, False, True]
    assert "RESULT" in reqs[3].user and "4,200" in final.text


def test_refusals_end(box):
    """Never more than three broken replies in a row, then one request for words alone, and that is all."""
    final_or_stop = None
    prov = ScriptedProvider([chat_result({"step": "search", "query": "kiosk"})] + [_parse_failed()] * 30)
    q = "What does the kiosk lease cost?"
    try:
        final_or_stop = askagent.run(prov.chat, box, question=q, steps=[], head_text=askagent.head(q, date(2024, 4, 1), "", {}), save=lambda st: None,
                                     label=lambda s: None, checkpoint=lambda: None)
    except askagent.Stop:
        pass
    assert 4 <= len(prov.requests) <= 7, final_or_stop
    assert prov.requests[-1].tool_choice == "none"


def test_the_words_of_a_refused_reply_stay_in_memory():
    raw = "We should look for the kiosk lease"
    body = json.dumps({"error": {"message": "Parsing failed", "code": "output_parse_failed", "failed_generation": raw}}).encode()

    class E(Exception):
        code, headers = 400, {}
        def read(self, n=-1): return body
        def close(self): pass
    e = _groq()._http_error(E())
    assert e.failed_text == raw and raw not in str(e) and "kiosk" not in e.failed_shape
