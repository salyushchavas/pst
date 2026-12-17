"""Ask's lookup mode (askagent): the AI answers a question by searching, counting and reading the mailbox in
steps, like a person with the mailbox open, and writes the answer in whatever shape the question needs.

- Every tool runs exactly here with no AI: search, count, read, thread, files, read_file.
- The answer is checked against everything the AI was shown: a name, address, phone, date, amount or number no
  result holds is sent back once to be put right, and left out if it still is not there.
- Every request is the one before plus the new step, so the service's prompt cache serves the part already sent.
- The job stores the answer with its numbered sources, the AI's own table or the exact emails it asked to list.
- Nothing of the question, the emails or the answer is written to events.jsonl or state.json."""

from __future__ import annotations

import json
import re
from datetime import date

import pytest

import fake_ai
from pstviewer import askagent, askjob, indexdb
from pstviewer.aitypes import BadOutput, Refused
from pstviewer.askstore import AskStore
from test_ask_api import H, site  # noqa: F401  (site is a fixture)

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair


def _box(session, paid=False, **kw):
    conn = indexdb.open_mail(session.dir)
    size = askagent.sizes(paid, 6500, 1800)
    if kw:
        size = askagent.Sizes(**{**size.__dict__, **kw})
    return askagent.Mailbox(conn, size)


def _act(tool="answer", **kw):
    base = {"tool": tool, "query": None, "order": None, "group_by": None, "ids": [], "answer": None,
            "columns": [], "rows": [], "emails_query": None, "file": "none"}
    base.update(kw)
    return base


def _scripted(*actions):
    """A provider that answers each request with the next action (a dict, an exception or a callable)."""
    steps = []
    for a in actions:
        if isinstance(a, dict):
            steps.append(lambda req, a=a: fake_ai.chat_result(a, req))
        else:
            steps.append(a)
    return fake_ai.ScriptedProvider(steps)


def _run(box, provider, question="who sent the java requirement?", steps=None, saved=None):
    saved = saved if saved is not None else []
    labels = []
    final = askagent.run(provider.chat, box, question=question,
                         head_text=askagent.head(question, date(2024, 7, 1), "", {}),
                         steps=steps if steps is not None else [], save=lambda st: saved.append(list(st)),
                         label=labels.append, checkpoint=lambda: None)
    return final, labels


# ---------------------------------------------------------------------------------------------- the tools
def test_count_is_exact_and_matches_the_mailbox(indexed_small):
    box = _box(indexed_small)
    conn = box.conn
    from pstviewer import mails
    total = conn.execute(f"SELECT COUNT(*) FROM items i WHERE {mails._BASE}").fetchone()[0]
    assert box.run(_act("count", query="")).startswith(f"Total: {total:,} emails.")
    by_year = box.run(_act("count", query="", group_by="year"))
    years = [int(n.replace(",", "")) for n in re.findall(r"^([\d,]+)\s+\d{4}$", by_year, re.M)]
    assert sum(years) == total
    by_dir = box.run(_act("count", query="", group_by="direction"))
    assert sum(int(n.replace(",", "")) for n in re.findall(r"^([\d,]+)\s+", by_dir, re.M)) == total


def test_search_shows_ids_and_counts_every_match(indexed_small):
    box = _box(indexed_small)
    out = box.run(_act("search", query="java", order="best"))
    total = int(re.match(r"([\d,]+) emails match", out).group(1).replace(",", ""))
    counted = box.run(_act("count", query="java"))
    assert counted.startswith(f"Total: {total:,} emails.")
    shown = re.findall(r"^#(\d+) \|", out, re.M)
    assert 0 < len(shown) <= box.size.rows and {int(i) for i in shown} <= box.ids
    newest = box.run(_act("search", query="java", order="newest"))
    days = re.findall(r"^#\d+ \| (\d{4}-\d{2}-\d{2})", newest, re.M)
    assert days == sorted(days, reverse=True)


def test_read_opens_only_emails_shown_before(indexed_small):
    box = _box(indexed_small)
    assert box.run(_act("read", ids=[1, 2])).startswith("No email to read")
    out = box.run(_act("search", query="java"))
    first = int(re.search(r"^#(\d+) \|", out, re.M).group(1))
    read = box.run(_act("read", ids=[first, 999999]))
    assert read.startswith(f"#{first} | ") and "From: " in read and "#999999 |" not in read
    assert "Not in any RESULT, so not opened: 999999." in read       # never dropped without a word


def test_thread_and_files(indexed_small):
    box = _box(indexed_small)
    out = box.run(_act("search", query="java", order="oldest"))
    first = int(re.search(r"^#(\d+) \|", out, re.M).group(1))
    assert box.run(_act("thread", ids=[first])).startswith("This conversation has ")
    files = box.run(_act("files", query="has:attachment"))
    assert re.match(r"[\d,]+ attachments", files)
    att = int(re.search(r"^@(\d+) \|", files, re.M).group(1))
    text = box.run(_act("read_file", ids=[att]))
    assert text.startswith(f"@{att} ")
    assert box.run(_act("read_file", ids=[att + 100000])).startswith("No file to read")


def test_one_side_of_the_mailbox(indexed_small):
    """is:sent and is:received: "who sent us the most" never counts our own emails."""
    box = _box(indexed_small)
    total = int(re.match(r"Total: ([\d,]+)", box.run(_act("count", query=""))).group(1).replace(",", ""))
    got = int(re.match(r"Total: ([\d,]+)", box.run(_act("count", query="is:received"))).group(1).replace(",", ""))
    ours = int(re.match(r"Total: ([\d,]+)", box.run(_act("count", query="is:sent"))).group(1).replace(",", ""))
    assert 0 < got < total and 0 < ours < total and got + ours == total
    not_ours = int(re.match(r"Total: ([\d,]+)", box.run(_act("count", query="-is:sent"))).group(1).replace(",", ""))
    assert not_ours == got
    java_got = box.run(_act("count", query="java is:received"))
    java = box.run(_act("count", query="java"))
    assert int(re.match(r"Total: ([\d,]+)", java_got).group(1)) <= int(re.match(r"Total: ([\d,]+)", java).group(1))
    senders = box.run(_act("count", query="is:received", group_by="sender"))
    owner = indexdb.owner(box.conn).get("email") or "dana@acmetalent.test"
    assert owner not in senders


def test_steps_written_loosely_are_taken_as_meant(indexed_small):
    """Null lists and ids written "#12" (as RESULTs show them) are what the model often writes."""
    assert askagent._ints(["#12", "@7", 3, "x", True, " 40 "]) == [12, 7, 3, 40]
    box = _box(indexed_small)
    out = box.run(_act("search", query="java"))
    one = int(re.search(r"^#(\d+) \|", out, re.M).group(1))
    assert box.run({"tool": "read", "query": None, "order": None, "group_by": None, "ids": [f"#{one}"],
                    "answer": None, "columns": None, "rows": None, "emails_query": None, "file": None}) \
        .startswith(f"#{one} | ")
    check = askagent.Check()
    check.add(out)
    final = askagent.finish({"tool": "answer", "answer": f"See [#{one}].", "columns": None, "rows": None,
                             "emails_query": None, "file": None}, box, check, steps=1)
    assert final.text == "See [1]." and final.file == "none" and not final.rows
    sch = askagent.schema()["properties"]
    assert {"type": "null"} in sch["ids"]["anyOf"] and {"type": "null"} in sch["rows"]["anyOf"]


def test_bad_query_is_told_to_the_ai_not_raised(indexed_small):
    box = _box(indexed_small)
    out = box.run(_act("search", query="after:notadate"))
    assert "Write it another way" in out or "match" in out


def test_results_are_cut_to_their_room(indexed_small):
    box = _box(indexed_small, result_tokens=120, rows=25)
    out = box.run(_act("search", query=""))
    # the rows that do not fit are named (they may still be read), never counted as shown without a word
    assert len(out) <= int(120 * box.cpt) + 60 and out.endswith("read them by id]")
    shown = [int(i) for i in re.findall(r"^#(\d+) \|", out, re.M)]
    assert shown and set(shown) <= box.ids and "Showing 1-%d," % len(shown) in out


# ---------------------------------------------------------------------------------------------- checking
def _check(text):
    c = askagent.Check()
    c.add(text)
    return c


SHOWN = ("#12 | 2024-03-05 | From: Ravi Kumar <ravi.kumar@bluepeak.test> | Subject: Java developer\n"
         "Rate $68/hr C2C. Call 408-555-0199. Start date 03/11/2024. Client Northwind Bank. 1,250 hours.")


@pytest.mark.parametrize("said, bad", [
    ("Ravi Kumar sent it [#12].", []),
    ("The rate is **$68/hr** [#12].", []),
    ("The rate is $70/hr [#12].", ["$70"]),
    ("Write to ravi.kumar@bluepeak.test.", []),
    ("Write to ravi@bluepeak.test.", ["ravi@bluepeak.test"]),
    ("He starts on 2024-03-11.", []),
    ("He starts on March 11, 2024.", []),
    ("He starts on 2024-03-12.", ["2024-03-12"]),     # named as the answer writes it
    ("Call 408-555-0199.", []),
    ("Call 408-555-0100.", ["408-555-0100"]),
    ("It was Priya Shah who sent it.", ["Priya Shah"]),
    ("The client is Northwind Bank.", []),
    ("He billed 1,250 hours.", []),
    ("He billed 1,300 hours.", ["1,300"]),
    ("There were 7 emails in 2024.", ["7 emails"]),   # a number of emails is checked whatever its size
    ("There were 7 junior roles in 2024.", []),       # other small numbers and years are not
])
def test_values_nothing_shown_holds_are_found(said, bad):
    assert _check(SHOWN).unsupported(said) == bad


def test_the_models_own_cite_marks_are_read():
    """gpt-oss cites as 【#12】 (or 【12†L3】, (#12), a bare #12): each is a cite, never a number to check."""
    t = askagent._norm_cites("Ravi sent it 【#12】 and Kavya 【40†L3-L9】 (#12).")
    assert t == "Ravi sent it [#12] and Kavya [#40] [#12]."
    text, order = askagent._number_cites(t + " See #40 and ticket #7.", {12, 40})
    assert order == [12, 40] and text == "Ravi sent it [1] and Kavya [2] [1]. See [2] and ticket #7."
    assert _check(SHOWN).unsupported("Ravi Kumar sent it [#4242].") == []


def test_cites_are_numbered_in_order_and_unknown_ids_dropped():
    text, order = askagent._number_cites("Ravi [#12] and Kavya [#40, #12]; nobody [#77].", {12, 40})
    assert order == [12, 40]
    assert text == "Ravi [1] and Kavya [2][1]; nobody."


def test_sentences_with_unsupported_values_are_left_out_headings_kept():
    c = _check(SHOWN)
    text, dropped = askagent._drop_unsupported(
        "## Ravi Kumar\nRavi Kumar sent it [#12]. Priya Shah approved it.\n- Rate $68/hr\n- Rate $90/hr", c)
    assert dropped == 2
    assert text == "## Ravi Kumar\nRavi Kumar sent it [#12].\n- Rate $68/hr"


# ---------------------------------------------------------------------------------------------- the loop
def test_steps_then_an_answer_with_numbered_sources(indexed_small):
    box = _box(indexed_small)
    holder = {}

    def read_first(req):
        ids = [int(i) for i in re.findall(r"^#(\d+) \|", req.user, re.M)][:2]
        holder["ids"] = ids
        return fake_ai.chat_result(_act("read", ids=ids), req)

    def answer(req):
        a, b = holder["ids"]
        return fake_ai.chat_result(_act(answer=f"Two emails are about it [#{a}] [#{b}]."), req)

    prov = _scripted(_act("search", query="java", order="best"), read_first, answer)
    final, labels = _run(box, prov)
    assert not final.failed and final.sources == holder["ids"]
    assert final.text == "Two emails are about it [1] [2]."
    assert [r.purpose for r in prov.requests] == ["agent"] * 3
    assert askagent.LABELS["search"] in labels and askagent.LABELS["check"] in labels


def test_each_request_starts_with_the_one_before(indexed_small):
    """The prompt cache: request n+1 is request n with the new step added (only the last line changes)."""
    box = _box(indexed_small)
    prov = _scripted(_act("search", query="java"), _act("count", query="java", group_by="year"),
                     _act(answer="Java comes up often."))
    _run(box, prov)
    users = [r.user for r in prov.requests]
    for a, b in zip(users, users[1:]):
        stem = a.rsplit("\n", 1)[0]
        assert b.startswith(stem)
    assert len({r.system for r in prov.requests}) == 1
    assert len({json.dumps(r.schema, sort_keys=True) for r in prov.requests}) == 1


def test_an_invented_value_is_sent_back_once_then_left_out(indexed_small):
    box = _box(indexed_small)
    prov = _scripted(_act("count", query=""),
                     _act(answer="Zed Quorrel sent 9,999 emails. The mailbox is busy."),
                     _act(answer="Zed Quorrel sent 9,999 emails. The mailbox is busy."))
    final, _ = _run(box, prov)
    assert len(prov.requests) == 3
    assert "no RESULT shows" in prov.requests[2].user and "Zed Quorrel" in prov.requests[2].user
    assert final.text == "The mailbox is busy." and final.dropped == 1


def test_the_repair_is_used_when_it_is_put_right(indexed_small):
    box = _box(indexed_small)
    prov = _scripted(_act("count", query=""), _act(answer="There are 123,456 emails."),
                     lambda req: fake_ai.chat_result(_act(answer="There are " + re.search(
                         r"Total: ([\d,]+) emails", req.user).group(1) + " emails."), req))
    final, _ = _run(box, prov)
    assert final.dropped == 0 and re.fullmatch(r"There are [\d,]+ emails\.", final.text)


def test_the_last_step_must_answer(indexed_small):
    box = _box(indexed_small, steps=2)
    prov = _scripted(_act("search", query="java"), _act("search", query="python"),
                     _act("search", query="react", answer="Java and Python come up."))
    final, _ = _run(box, prov)
    assert "Answer now" in prov.requests[-1].user and "Steps left: 1" in prov.requests[1].user
    assert final.text == "Java and Python come up."


def test_the_same_step_twice_is_not_run_again(indexed_small):
    box = _box(indexed_small)
    prov = _scripted(_act("search", query="java"), _act("search", query="java"), _act(answer="Done looking."))
    _run(box, prov)
    assert "Already done above" in prov.requests[2].user


def test_bad_output_is_tried_again_then_stops(indexed_small):
    box = _box(indexed_small)
    bad = BadOutput("no json")
    with pytest.raises(askagent.Stop):
        _run(box, _scripted(bad, bad, bad))
    box2 = _box(indexed_small)
    # (an answer is taken once something was looked up: one given before any lookup is sent back once)
    final, _ = _run(box2, _scripted(_act("count", query=""), bad, _act(answer="Fine.")))
    assert final.text == "Fine."


def test_a_reply_with_no_call_is_asked_again(indexed_small):
    """Each step is one function call (gpt-oss is made for that; left to write JSON it sometimes answered
    nothing). A reply with no call is tried again, saying so after the cached part."""
    box = _box(indexed_small)
    prov = _scripted(_act("search", query="java"), BadOutput("empty"),
                     {**_act(answer="Java comes up."), "step": "answer"})
    final, _ = _run(box, prov)
    assert final.text == "Java comes up."
    assert "was empty or not a whole call" not in prov.requests[1].user
    assert "was empty or not a whole call" in prov.requests[2].user
    assert prov.requests[2].user.startswith(prov.requests[1].user.rsplit("\n", 1)[0])
    assert '"step":"search"' in prov.requests[1].user and '"tool"' not in prov.requests[1].user
    assert "step" in askagent.schema()["properties"] and "tool" not in askagent.schema()["properties"]
    fns = prov.requests[0].tools
    assert [f["function"]["name"] for f in fns] == [t for t in askagent.TOOLS if t != "answer"]
    assert all(r.tools == fns for r in prov.requests)


def test_calls_become_steps():
    """What the service returns for a call, and what the loop reads from it."""
    from pstviewer import llm
    call = [{"id": "c1", "type": "function", "function": {"name": "thread", "arguments": "{\"id\": 42}"}}]
    data = llm._called(call)
    assert data == {"id": 42, "step": "thread"}
    assert askagent._normal(data)["ids"] == [42] and askagent._normal(data)["tool"] == "thread"
    assert llm._draft('{"name": "read", "arguments": {"ids": [3]}}') == {"ids": [3], "step": "read"}
    body = llm.GroqProvider.__new__(llm.GroqProvider)
    body.model, body.send_include_reasoning, body.output_cap = "m", False, None
    from pstviewer.aitypes import ChatRequest
    req = ChatRequest(purpose="agent", system="s", user="u", schema_name="agent", schema={}, max_output_tokens=10,
                      tools=askagent.functions())
    b = llm.GroqProvider.body(body, req)
    assert "response_format" not in b and b["tool_choice"] == "auto" and len(b["tools"]) == len(askagent.TOOLS) - 1


def test_a_table_written_in_the_answer_becomes_its_rows(indexed_small):
    box = _box(indexed_small)
    out = box.run(_act("search", query="java"))
    m = re.search(r"^#(\d+) \| [\d-]+ \| From: ([^|<]+?)\s*(?:<[^>]*>)?\s*\|", out, re.M)
    one, sender = int(m.group(1)), m.group(2).strip()
    check = askagent.Check()
    check.add(out)
    final = askagent.finish(_act(answer=f"Here they are:\n\n| **Name** | Rate |\n|---|:-:|\n| {sender} [#{one}] | |\n"
                                        f"| Qwerty Zxcvbn | $5 |\n\nThat is all [#{one}]."), box, check, steps=1)
    # r3-product-2: the table stays where it was written (its place marked), its lead-in right above it
    assert final.text == f"Here they are:\n\n{askagent.TABLE_MARK}\n\nThat is all [1]."
    assert final.columns == ["Name", "Rate"] and final.rows == [([sender, ""], [one])] and final.dropped == 1


def test_an_answer_written_as_text_with_no_cites_keeps_the_emails_it_read(indexed_small):
    """gpt-oss writes its final answer as the reply's text: that is the answer; when it cites no email, the
    emails it opened are its Sources."""
    box = _box(indexed_small)
    holder = {}

    def read_two(req):
        holder["ids"] = [int(i) for i in re.findall(r"^#(\d+) \|", req.user, re.M)][:2]
        return fake_ai.chat_result({"step": "read", "ids": holder["ids"]}, req)

    prov = _scripted({"step": "search", "query": "java"}, read_two, {"content": "Java comes up in both."})
    final, _ = _run(box, prov)
    assert final.text == "Java comes up in both." and final.sources == holder["ids"]


def test_refused_stops(indexed_small):
    with pytest.raises(askagent.Stop):
        _run(_box(indexed_small), _scripted(Refused("no")))


def test_a_resumed_round_keeps_its_steps(indexed_small):
    box = _box(indexed_small)
    first = box.run(_act("search", query="java"))
    one = int(re.search(r"^#(\d+) \|", first, re.M).group(1))
    stored = [{"action": {"tool": "search", "query": "java", "order": None, "group_by": None, "ids": []},
               "result": first}]
    fresh = _box(indexed_small)          # a new round: nothing seen yet but what the stored steps show
    prov = _scripted(_act("read", ids=[one]), _act(answer=f"See [#{one}]."))
    final, _ = _run(fresh, prov, steps=stored)
    assert prov.requests[0].user.count("STEP 1 ") == 1 and f"#{one} | " in prov.requests[1].user
    assert final.sources == [one]


def test_a_table_answer_keeps_only_rows_the_emails_hold(indexed_small):
    box = _box(indexed_small)
    out = box.run(_act("search", query="java"))
    m = re.search(r"^#(\d+) \| [\d-]+ \| From: ([^|<]+?)\s*(?:<[^>]*>)?\s*\|", out, re.M)
    one, sender = int(m.group(1)), m.group(2).strip()
    check = askagent.Check()
    check.add(out)
    final = askagent.finish(_act(answer="Here they are.", columns=["Name", "Rate"],
                                 rows=[{"cells": [sender, "$999/hr"], "ids": [one, 424242]},
                                       {"cells": ["Qwerty Zxcvbn", "$1"], "ids": [one]}]),
                            box, check, steps=1)
    assert final.columns == ["Name", "Rate"]
    assert final.rows == [([sender, ""], [one])]
    assert final.dropped == 2


# ---------------------------------------------------------------------------------------------- the job
def _state(ask_dir):
    return json.loads((ask_dir / "state.json").read_text())


class _AnswerPlan(fake_ai.OracleProvider):
    """The oracle, with every question planned as one answered in words (the PLAN's choice on the site)."""

    def _plan(self, req):
        return {**fake_ai.fallback_plan(fake_ai.between(req.user, "<<<", ">>>") or ""), "route": "answer"}


@pytest.mark.agent
@pytest.mark.ai_first
def test_job_answers_in_words_with_sources(indexed_small, ask_runner):
    prov = _AnswerPlan(indexed_small.truth)
    q = "what did the vendor say about the java role?"
    code, ask_dir = ask_runner(indexed_small, q, prov)
    assert code == askjob.EXIT_DONE
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        assert ans["agent"] and not ans["failed"] and ans["table"] is False
        assert ans["sources"] and "[1]" in ans["text"]
        assert len(st.rows()) == len(ans["sources"])        # the cited emails, for downloads and Sources
        assert st.get("searched") == {"agent": True}
    assert _state(ask_dir)["state"] == "done"
    purposes = [r.purpose for r in prov.requests]
    assert purposes[0] == "plan" and set(purposes[1:]) == {"agent"} and len(purposes) <= 5
    # privacy: no words of the question, the emails or the answer in the files any process may log
    for name in ("events.jsonl", "state.json"):
        body = (ask_dir / name).read_text().casefold()
        assert "java" not in body and "vendor" not in body


@pytest.mark.agent
@pytest.mark.ai_first
def test_job_counts_with_the_count_tool(indexed_small, ask_runner):
    prov = _AnswerPlan(indexed_small.truth)
    code, ask_dir = ask_runner(indexed_small, "how many times did people write about java?", prov)
    assert code == askjob.EXIT_DONE
    conn = indexdb.open_mail(indexed_small.dir)
    box = askagent.Mailbox(conn, askagent.sizes(False, 6500, 1800))
    with AskStore(ask_dir) as st:
        step = st.get("agent_steps")[0]["action"]
        assert step["tool"] == "count"
        total = re.match(r"Total: ([\d,]+)", box.run(_act("count", query=step["query"]))).group(1)
        assert st.get("answer")["text"] == f"**{total}** emails match."


@pytest.mark.agent
@pytest.mark.ai_first
def test_job_lists_the_exact_emails_asked_for(indexed_small, ask_runner):
    prov = _AnswerPlan(indexed_small.truth)
    code, ask_dir = ask_runner(indexed_small, "which ones talk about guidewire? show me the emails", prov)
    assert code == askjob.EXIT_DONE
    conn = indexdb.open_mail(indexed_small.dir)
    box = askagent.Mailbox(conn, askagent.sizes(False, 6500, 1800))
    where, args, _ = box._where("guidewire")
    total = box._total(where, args)
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        assert ans["table"] is True and ans["count"] == total and len(st.rows()) == total


@pytest.mark.agent
@pytest.mark.ai_first
def test_job_keeps_the_ais_table_and_file_format(indexed_small, ask_runner):
    prov = _AnswerPlan(indexed_small.truth)
    code, ask_dir = ask_runner(indexed_small, "what did they say about java? as a table in excel", prov)
    assert code == askjob.EXIT_DONE
    with AskStore(ask_dir) as st:
        assert st.get("answer")["table"] is True and st.get("want_format") == "xlsx"
        cols = st.get("columns")
        assert [c["label"] for c in cols] == ["From", "Subject", "Date"]
        rows = st.rows()
        assert rows and all(r.info["kind"] == "agent" and r.info["cells"]["c1"]["src"] for r in rows)


@pytest.mark.agent
@pytest.mark.ai_first
def test_in_depth_still_reads_every_conversation(indexed_small, new_ask, tmp_path):
    prov = _AnswerPlan(indexed_small.truth)
    ask_dir, st = new_ask("what did the vendor say about the java role?")
    st.put("depth", "deep")
    st.close()
    job = askjob._Job.__new__(askjob._Job)
    job.store = AskStore(ask_dir)
    try:
        assert job.uses_agent() is False
    finally:
        job.store.close()


@pytest.mark.agent
@pytest.mark.ai_first
def test_the_earlier_answer_is_given_to_a_follow_up(indexed_small, ask_runner):
    prov = _AnswerPlan(indexed_small.truth)
    _, first = ask_runner(indexed_small, "what did the vendor say about the java role?", prov)
    second = first.parent / "followup00000001"
    with AskStore(second, create=True) as st:
        st.put("request", "and who sent the first one?")
        st.put("kind", "question")
        st.put("earlier_ask", first.name)
    n = len(prov.requests)
    ask_runner(indexed_small, "and who sent the first one?", prov, ask_dir=second)
    agent_reqs = [r for r in prov.requests[n:] if r.purpose == "agent"]
    assert agent_reqs and "Earlier in this chat" in agent_reqs[0].user
    assert "what did the vendor say about the java role?" in agent_reqs[0].user


@pytest.mark.agent
@pytest.mark.ai_first
def test_files_keep_the_answers_shape_and_numbered_sources(indexed_small, ask_runner):
    from test_ask_export import sheet_names

    from pstviewer import askexport
    prov = _AnswerPlan(indexed_small.truth)
    _, ask_dir = ask_runner(indexed_small, "what did the vendor say about the java role?", prov)
    with AskStore(ask_dir) as st:
        v = st.current_v()
        ans = st.get("answer")
        doc = askexport.document(st, v)
        assert doc.tables == []                  # an answer in words: no table it never showed
        assert doc.blocks[0] == "These emails are about it:"
        assert all(b.kind == "li" and b.startswith("• ") and "**" not in b for b in doc.blocks[1:])
        # its Sources: one numbered row per email it cites, in the order of its [1] [2]
        assert [x["n"] for x in doc.sources] == list(range(1, len(ans["sources"]) + 1))
        md = askexport.build_md(st, v).decode()
        assert "## Sources" in md and "| S.No | Date | From | To | Subject |" in md
        txt = askexport.build_txt(st, v).decode()
        assert "Sources\r\n-------" in txt and "S.No   Date" in txt
        assert sheet_names(askexport.build_xlsx(st, v)) == ["Answer", "Sources"]     # no How sheet, no status
        assert askexport.build_pdf(st, v)[:4] == b"%PDF"
        assert askexport.build_docx(st, v)[:2] == b"PK"
        html = askexport.build_html(st, v).decode()
        assert "<h2>Sources</h2>" in html and "<th class=\"c\">S.No</th>" in html


# ---------------------------------------------------------------------------------------------- the chat
@pytest.mark.agent
@pytest.mark.ai_first
def test_a_message_after_an_answer_in_words_is_the_next_question(site):
    from pstviewer.sessions import manager
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    aid = s.ask("what did the vendor say about the java role?").json()["id"]
    a = s.wait(aid)
    assert a["state"] == "done" and a["answer"]["agent"] and a["answer"]["table"] is False
    assert len(a["answer"]["sources"]) == 2 and all(x["item_id"] for x in a["answer"]["sources"])
    v = a["current_v"]
    # "how many …" is the next question, never the count of the cited emails ("2 rows")
    j = s.post(aid, "/refine", {"text": "how many times did people write about java?", "base_v": v,
                                "open": True}).json()
    assert j["kind"] == "new" and j["question"] == "how many times did people write about java?"
    body = {"request": j["question"], "shown": j["question"], "from": {"ask": aid, "n": j["n"]}}
    r = s.c.post(s.url("/asks"), json=body, headers=H)
    assert r.status_code == 201, r.text
    b = s.wait(r.json()["id"])
    assert b["state"] == "done" and re.fullmatch(r"\*\*[\d,]+\*\* emails match\.", b["answer"]["text"])
    with AskStore(manager.ask_dir(s.sid, r.json()["id"])) as st:
        assert st.get("earlier_ask") == aid
    # "as a pdf" goes to the AI as typed, with this answer (every format downloads under it anyway)
    f = s.post(aid, "/refine", {"text": "as a pdf", "base_v": v, "open": True}).json()
    assert f["kind"] == "new" and f["question"] == "as a pdf"


@pytest.mark.agent
def test_steps_through_the_groq_client_as_function_calls(indexed_small, monkeypatch):
    """The real GroqProvider against the local stand-in: each step is sent with the functions and read back from
    the call; the answer comes back the same way."""
    from pstviewer import config, llm
    monkeypatch.setattr(config, "_ALLOW_LOOPBACK_HTTP", True)
    oracle = fake_ai.OracleProvider(indexed_small.truth)
    with fake_ai.FakeGroqServer(answer_with=oracle) as server:
        provider = llm.GroqProvider("gsk_" + "x" * 52, "openai/gpt-oss-120b", server.url, 10)
        box = _box(indexed_small)
        final, _ = _run(box, provider, question="what did the vendor say about the java role?")
    assert not final.failed and final.text.startswith("These emails are about it:") and len(final.sources) == 2
    assert all(r.tools and r.purpose == "agent" for r in oracle.requests)
