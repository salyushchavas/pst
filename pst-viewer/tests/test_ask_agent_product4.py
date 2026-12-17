"""Ask's chat as people use it, fourth round (r4). The AI is always a stand-in (never Groq); every name is made up.

- "put that in a table", "shorter", "as bullet points" after an answer the AI looked up is that answer again, by the
  lookup with it: never a PLAN call that sends it to a table read over thousands of emails (owner-4). On every
  path: the chat's REFINE, a new question asked with the answer it came from, and the job that plans it.
- "yes go ahead" at a Start card never asks a second question (r4-fixed-a-3); polite file requests download
  (r4-fixed-a-4); "as excel" while a question waits for Start is kept for its answer (r4-product-1).
- "add their visa status" on a table shows the cost first (r4-product-3).
- A mail list's headline says every condition of its search (r4-product-4); "show me those emails" after a count
  says what it is (r4-product-10).
- A mail or table question that names a file type downloads nothing by itself (r4-product-5).
- Grouped tables whose labels hold numbers keep their groups (r4-product-7).
- The page: a follow-up typed while the question is understood is queued (r4-product-6); it polls fast while a
  question is queued (r4-product-9)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time

import pytest

import fake_ai
from pstviewer import app as web
from pstviewer import askagent, askchat, askjob, askplan, refine, table
from pstviewer.askstore import AskStore
from test_ask_agent_product import APP_JS, _ask_dir, _Lookup
from test_ask_api import H, site  # noqa: F401  (site is a fixture)

_NODE = shutil.which("node") is None


# ---------------------------------------------------------------------------------------------- owner-4
REWORKS = ["put that in a table", "make it a table", "as a table please", "can you put it in a list", "shorter",
           "as bullet points", "in table format", "Put that in a table.", "table please", "make it shorter",
           "summarize that", "by month in a table", "as a numbered list", "bullet points please",
           "can you show it as a table?", "weekly, in a table", "TL;DR", "in one line"]
NOT_REWORKS = ["list the emails from Ravi", "put that in a table with their rates", "add their visa status",
               "emails from Ravi in 2024", "table of placements in 2024", "list clients", "how many emails in 2023",
               "show me those emails", "what about Bluepeak", "as excel", "summary of the invoices",
               "who sent the most", "list the candidates we placed in 2024", "and in 2023?"]


@pytest.mark.parametrize("text", REWORKS)
def test_a_message_that_only_reshapes_the_answer_is_read_as_such(text):
    assert askchat.reworks(text)


@pytest.mark.parametrize("text", NOT_REWORKS)
def test_a_message_with_anything_else_is_not_only_a_reshaping(text):
    assert not askchat.reworks(text)


@pytest.mark.parametrize("text", ["as a table please", "shorter", "as bullet points", "table please"])
def test_refine_marks_a_reshaping_new_question_as_a_lookup(text):
    """owner-4: REFINE's new question for "as a table please" had no lookup flag (it leans on no word), so the
    question it asked was planned alone: PLAN sent it to the table engine over 3,677 emails, waiting for Start."""
    plan = askplan.answer_plan("how many emails did Northwind send each week in 2024?")
    assert refine._looked_up_again(plan, text, "Weekly counts of Northwind's emails in 2024, as a table") == \
        {"lookup": True}
    table_plan = askplan.answer_plan("x")
    table_plan.route = "table"
    assert refine._looked_up_again(table_plan, text, "Weekly counts as a table") == {}


def _weekly(req):
    """The lookup: count, then an answer in words."""
    from test_ask_agent_product import _step, _steps
    if not _steps(req):
        return _step("count", query="java", group_by="week")
    return {"content": "Java emails came in every week: **12** emails in all."}


def _no_plan(prov, n0):
    purposes = [x.purpose for x in prov.requests[n0:]]
    return purposes and "plan" not in purposes and "extract" not in purposes and set(purposes) == {"agent"}


@pytest.mark.agent
@pytest.mark.ai_first
def test_reshaping_a_table_answer_through_refine_is_looked_up_with_it(site):
    """owner-4, the chat's REFINE path: a lookup answer with a table goes to REFINE, whose new question is asked
    with the lookup flag; the question it asks is looked up (no PLAN, no extract)."""
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    s.provider._plan = lambda req: {**fake_ai.fallback_plan(fake_ai.between(req.user, "<<<", ">>>") or ""),
                                    "route": "answer"}
    q = "what did the vendor say about the java role? as a table"
    aid = s.ask(q).json()["id"]
    a = s.wait(aid)
    assert a["answer"]["agent"] and a["answer"]["table"] is True
    s.provider._refine = lambda req: {"ops": [], "reply": "",
                                      "new_question": "What the vendor said about the java role, as bullet points"}
    j = s.post(aid, "/refine", {"text": "as bullet points", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "queued"
    end = time.monotonic() + 30
    while True:
        chat = s.get(aid)["chat"]
        last = chat[-1]
        if last["state"] in ("new", "asked"):
            break
        assert time.monotonic() < end and last["state"] == "working", last
        time.sleep(0.05)
    with AskStore(_dir(s, aid)) as st:
        assert refine.chat_notes(st)[str(last["n"])].get("lookup") is True
    n0 = len(s.provider.requests)
    r = s.c.post(s.url("/asks"), json={"request": last["reply"], "shown": "as bullet points",
                                       "from": {"ask": aid, "n": last["n"]}}, headers=H)
    b = s.wait(r.json()["id"])
    assert b["state"] == "done" and b["route"] == "answer" and b["answer"]["agent"]
    assert _no_plan(s.provider, n0)


def _dir(s, aid):
    from pstviewer.sessions import manager
    return manager.root / s.sid / "asks" / aid


@pytest.mark.agent
@pytest.mark.ai_first
@pytest.mark.parametrize("message", ["put that in a table", "as a table please", "shorter"])
def test_a_new_question_from_a_reshaping_message_is_looked_up_with_its_answer(site, monkeypatch, message):
    """owner-4, create_ask with earlier: a "new" message kept with no plan and no lookup flag (REFINE's question
    for it) was planned by PLAN. Now create_ask reads it as the answer above in another shape (the job's own
    check is switched off here, so only create_ask decides)."""
    monkeypatch.setattr(askjob._Job, "reworks_earlier", lambda self, request: False, raising=False)
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    aid = s.ask("how many java emails did we get each week?").json()["id"]
    a = s.wait(aid)
    assert a["answer"]["agent"]
    with AskStore(_dir(s, aid)) as st:
        n = st.add_chat(message, "Weekly counts of java emails, as a table", "new")
    n0 = len(s.provider.requests)
    r = s.c.post(s.url("/asks"), json={"request": "Weekly counts of java emails, as a table", "shown": message,
                                       "from": {"ask": aid, "n": n}}, headers=H)
    assert r.status_code == 201, r.text
    b = s.wait(r.json()["id"])
    assert b["state"] == "done" and b["route"] == "answer" and b["answer"]["agent"], b["state"]
    assert _no_plan(s.provider, n0)


@pytest.mark.agent
@pytest.mark.ai_first
@pytest.mark.parametrize("shown,request_", [
    ("put that in a table", "how many java emails each week? (follow-up: put that in a table)"),
    ("in table format", "Java emails per week in table format"),
    ("", "how many java emails each week? (follow-up: as bullet points)"),
])
def test_the_job_never_plans_a_reshaping_of_a_lookup_answer(indexed_small, ask_runner, tmp_path, shown, request_):
    """owner-4, askjob: a request with earlier_ask (the answer above was looked up by the AI) that only reshapes it
    is looked up again with that answer: no PLAN call, no table read waiting for Start."""
    first = _Lookup(indexed_small.truth, agent=_weekly)
    _, q1 = ask_runner(indexed_small, "how many java emails each week?", first)
    with AskStore(q1) as st:
        assert st.get("answer")["agent"]
    prov = _Lookup(indexed_small.truth, agent=_weekly, plan={"route": "table"})
    put = {"earlier_ask": q1.name, **({"shown": shown} if shown else {})}
    q2 = _ask_dir(tmp_path, request_, **put)
    ask_runner(indexed_small, request_, prov, ask_dir=q2)
    assert _no_plan(prov, 0)
    with AskStore(q2) as st:
        assert st.plan().route == "answer" and st.get("answer")["agent"] and not st.get("estimate")


@pytest.mark.agent
@pytest.mark.ai_first
def test_the_job_still_plans_a_question_of_its_own_after_a_lookup(indexed_small, ask_runner, tmp_path):
    """A question of its own typed after a lookup answer ("table of placements in 2024") is planned as always."""
    first = _Lookup(indexed_small.truth, agent=_weekly)
    _, q1 = ask_runner(indexed_small, "how many java emails each week?", first)
    prov = _Lookup(indexed_small.truth, agent=_weekly, plan={"route": "answer"})
    q2 = _ask_dir(tmp_path, "table of placements in 2024", earlier_ask=q1.name, shown="table of placements in 2024")
    ask_runner(indexed_small, "table of placements in 2024", prov, ask_dir=q2)
    assert [x.purpose for x in prov.requests][:1] == ["plan"]


# ---------------------------------------------------------------------------------------------- r4-fixed-a-3
def _deep(s, q="what about the invoice?"):
    r = s.c.post(s.url("/asks"), json={"request": q, "kind": "question", "depth": "deep"}, headers=H)
    aid = r.json()["id"]
    a = s.wait(aid)
    assert a["state"] == "partial" and a["stopped"] and a["confirm"], a["state"]
    return aid, a


@pytest.mark.parametrize("text", ["yes go ahead", "start", "ok", "start reading", "yes please", "Go ahead!",
                                  "ok, start", "sure", "yes, read them all", "proceed", "let's go", "okay go"])
def test_a_typed_yes_at_the_start_card_is_read_as_yes(text):
    assert web._said_at_start(text) == "yes"


@pytest.mark.parametrize("text", ["no", "cancel", "not now", "don't start", "no thanks", "stop", "thanks"])
def test_a_typed_no_at_the_start_card_is_read_as_no(text):
    assert web._said_at_start(text) == "no"


@pytest.mark.parametrize("text", ["ok, and what about 2023", "ok so who sent the most", "yes but only from Ravi",
                                  "start with the invoices from Bluepeak", "who sent the invoice?",
                                  "only the ones in 2024", "go with emails from Priya"])
def test_anything_else_at_the_start_card_is_a_message_of_its_own(text):
    assert web._said_at_start(text) is None


@pytest.mark.ai_first
@pytest.mark.parametrize("text", ["yes go ahead", "start", "ok"])
def test_typing_yes_at_a_waiting_start_card_presses_start(site, text):
    """r4-fixed-a-3: "yes go ahead" became a second question ("what about the invoice? (follow-up: yes go ahead)")
    with its own Start card, while the first kept waiting: nothing was read, and Start on both paid twice."""
    s = site(ASK_AI_FIRST=True)
    aid, a = _deep(s)
    j = s.post(aid, "/refine", {"text": text, "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "said" and j["reply"] == web.STARTED and j.get("started") is True
    b = s.wait(aid, states={"done", "failed"})
    assert not b["confirm"] and not b["stopped"]
    assert [e["state"] for e in b["chat"]] == ["said"]           # no new question
    assert [x for x in s.provider.requests if x.purpose in ("answer", "extract")]


@pytest.mark.ai_first
def test_typing_no_at_a_waiting_start_card_reads_nothing(site):
    s = site(ASK_AI_FIRST=True)
    aid, a = _deep(s)
    n0 = len(s.provider.requests)
    j = s.post(aid, "/refine", {"text": "not now", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "said" and j["reply"] == web.NOT_STARTED
    b = s.get(aid)
    assert b["confirm"] and b["stopped"] and len(s.provider.requests) == n0


@pytest.mark.ai_first
def test_a_question_typed_at_the_start_card_is_still_its_own(site):
    s = site(ASK_AI_FIRST=True)
    aid, a = _deep(s)
    j = s.post(aid, "/refine", {"text": "ok, and what about 2023", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new" and "yes" not in j["question"]


# ---------------------------------------------------------------------------------------------- r4-product-1
@pytest.mark.ai_first
@pytest.mark.parametrize("text,fmt", [("as pdf", "pdf"), ("as a zip", "emails"), ("as excel", "xlsx")])
def test_a_file_asked_for_while_the_question_waits_for_start_comes_once_it_is_read(site, text, fmt):
    """r4-product-1: "as pdf" at a waiting Start card downloaded a PDF saying "not finished"; "as a zip" said
    "This answer cites no emails"; the final answer never downloaded. Now it is kept for the answer."""
    s = site(ASK_AI_FIRST=True)
    aid, a = _deep(s)
    j = s.post(aid, "/refine", {"text": text, "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "said" and j.get("later") == fmt and "download" not in j
    assert "Nothing has been read yet" in j["reply"] and "Start reading" in j["reply"]
    assert "cites no emails" not in j["reply"]
    entry = s.get(aid)["chat"][-1]
    assert entry["later"] == fmt and entry["state"] == "said"


@pytest.mark.ai_first
def test_a_file_asked_for_while_the_table_is_read_comes_once_it_is_ready(site):
    s = site(ASK_AI_FIRST=True, delay=0.3)
    import synth
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    end = time.monotonic() + 30
    while True:
        a = s.get(aid)
        if a["state"] == "reading" and a["route"]:
            break
        assert time.monotonic() < end and a["state"] not in ("done", "failed", "partial"), a["state"]
        time.sleep(0.02)
    j = s.post(aid, "/refine", {"text": "as pdf", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "said" and j.get("later") == "pdf" and "once it is ready" in j["reply"]
    b = s.wait(aid)
    assert b["state"] == "done" and b["chat"][-1]["later"] == "pdf"
    # once it is done, "as pdf" is a file at once, as before
    j = s.post(aid, "/refine", {"text": "as pdf", "base_v": b["current_v"], "open": True}).json()
    assert j["kind"] == "file" and j["download"]["url"]


# ---------------------------------------------------------------------------------------------- r4-product-3
@pytest.mark.ai_first
def test_a_new_column_that_reads_much_again_shows_its_cost_first(indexed_small, ask_runner, monkeypatch):
    """r4-product-3: "add their visa status" on a table queued an extract task over every read unit with rows,
    started at once with no Start card, until the share ran out part-way. Now a big one waits for Start, held."""
    import synth
    prov = fake_ai.OracleProvider(indexed_small.truth)
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov)
    n0 = len([r for r in prov.requests if r.purpose == "extract"])
    with AskStore(ask_dir) as st:
        st.add_task("ops", [], [], {"ops": [{"op": "add_field", "field": "work_authorization",
                                             "label": "Visa status"}]}, -100)
    monkeypatch.setattr(askjob, "BIG_READ_MIN", 1)
    monkeypatch.setattr(askjob, "BIG_READ_CONVS", 1)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    assert len([r for r in prov.requests if r.purpose == "extract"]) == n0        # nothing read unasked
    state = json.loads((ask_dir / "state.json").read_text())
    assert state["state"] == "partial" and state["why"] == "confirm"
    assert "for the new column" in state["label"] and "Visa" not in state["label"]
    with AskStore(ask_dir) as st:
        est = st.get("estimate")
        assert st.get("stopped") and not st.get("confirmed") and est["widen"] and est["column"]
        kinds = [(t.kind, t.status) for t in st.tasks()]
        assert ("ops", "done") in kinds and ("extract", "held") in kinds and ("extract", "pending") not in kinds
        # the column waiting for Start is not read yet: its empty cells say "Reading…", never "Not stated"
        assert "work_authorization" in table._pending_fields(st)
        # Start reading (sessions.continue_ask)
        st.put("stopped", False)
        st.put("confirmed", True)
        st.release_held()
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    assert len([r for r in prov.requests if r.purpose == "extract"]) > n0
    assert json.loads((ask_dir / "state.json").read_text())["state"] == "done"
    with AskStore(ask_dir) as st:
        assert [t.kind for t in st.tasks()].count("ops") == 1


@pytest.mark.ai_first
def test_a_small_new_column_is_read_at_once(indexed_small, ask_runner):
    import synth
    prov = fake_ai.OracleProvider(indexed_small.truth)
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov)
    n0 = len([r for r in prov.requests if r.purpose == "extract"])
    with AskStore(ask_dir) as st:
        st.add_task("ops", [], [], {"ops": [{"op": "add_field", "field": "work_authorization",
                                             "label": "Visa status"}]}, -100)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    assert len([r for r in prov.requests if r.purpose == "extract"]) > n0
    assert json.loads((ask_dir / "state.json").read_text())["state"] == "done"


# ---------------------------------------------------------------------------------------------- r4-fixed-a-4, r4-product-5
POLITE = [("could you share the placements tracker as an excel sheet?", "xlsx"),
          ("can I get the rate confirmation details as a pdf?", "pdf"),
          ("can you send the placements tracker as an excel?", "xlsx"),
          ("could you email the rate sheet as a pdf?", "pdf"),
          ("could you please share the timesheet summary as a pdf", "pdf"),
          ("may I have the list of placements as an excel?", "xlsx"),
          # a document a person sends, or a question about how one was sent: never the answer as a file
          ("can I get Rhea's resume as a pdf?", None), ("did Ravi send the tracker as an excel?", None),
          ("did Ravi share the tracker as an excel?", None)]


@pytest.mark.parametrize("text,fmt", POLITE)
def test_a_polite_request_for_a_file_downloads_it(text, fmt):
    """r4-fixed-a-4: "could you share …" and "can I get …" read as how a document was sent: no file."""
    assert askchat.wants_for(text, "answer") == fmt


@pytest.mark.parametrize("text,fmt", [("can you share this as excel?", "xlsx"), ("could you share it as a pdf?", "pdf"),
                                      ("email it as a pdf", "pdf"), ("forward this as a word doc", "docx")])
def test_a_polite_file_request_after_an_answer_is_a_file_of_it(text, fmt):
    assert askchat.file_only(text) == fmt


KIND_OF_FILE = [("emails Marcus sent us with a spreadsheet attached", "mails", None),
                ("emails from Marcus with a pdf", "mails", None),
                ("list emails that have a pdf attached", "mails", None),
                ("show me the pdf resumes Rhea sent", "mails", None),
                ("which candidates sent their resume as a pdf?", "mails", None),
                ("show me rhea's resume pdf", "mails", None),
                ("placements with an excel tracker attached", "table", None),
                ("which consultants sent a word document?", "table", None),
                # said as the answer's format: still downloads
                ("list the placements in excel", "table", "xlsx"),
                ("which consultants started in 2024 in excel?", "table", "xlsx"),
                ("table of placements in 2024 as excel", "table", "xlsx"),
                ("placements in 2024 excel", "table", "xlsx"),
                ("emails from rhea as a pdf", "mails", "pdf"),
                ("emails from Ravi in 2024, excel please", "mails", "xlsx"),
                ("emails from ravi in a zip", "mails", "emails"),
                # a list of attachments keeps its own rule: a kind of file unless said as a format
                ("excel files we sent to ben", "files", None), ("resumes from rhea as excel", "files", "xlsx")]


@pytest.mark.parametrize("text,route,fmt", KIND_OF_FILE)
def test_a_mail_or_table_question_that_names_a_kind_of_file_downloads_nothing(text, route, fmt):
    """r4-product-5: "emails Marcus sent us with a spreadsheet attached" listed the emails, then downloaded an
    Excel file of them unasked: on mails and table routes any format word started a download."""
    assert askchat.wants_for(text, route) == fmt


def _js_want(cases: list[tuple[str, str]]) -> list:
    js = APP_JS.read_text(encoding="utf-8")
    start = js.index("  const ASK_KIND_AFTER = ")
    end = js.index("  /** A zip of an answer's emails or attachments is offered", start)
    stub = "function askZipHolds() { return true; }\n"
    infos = [{"a": {"request": t}, "d": {"route": r}} for t, r in cases]
    script = stub + js[start:end] + f"\nconsole.log(JSON.stringify({json.dumps(infos)}.map((i) => askWantFor(i))));"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30,
                                     check=True).stdout)


@pytest.mark.skipif(_NODE, reason="needs node")
def test_the_page_reads_kinds_of_files_and_polite_requests_as_the_server_does():
    cases = [(t, r) for t, r, _ in KIND_OF_FILE] + [(t, "answer") for t, _ in POLITE]
    want = [askchat.wants_for(t, r) for t, r in cases]
    assert want == [f for _, _, f in KIND_OF_FILE] + [f for _, f in POLITE]
    assert _js_want(cases) == want


# ---------------------------------------------------------------------------------------------- r4-product-7
_TWO = ("| Candidate | Rate |\n|---|---|\n| Kavya Raghunathan | $66/hr [#24] |\n| Sanjay Brightwater | $69/hr [#36] |"
        "\n\n{second}\n\n| Candidate | Rate |\n|---|---|\n| Lucas Ferrante | $70/hr [#100] |\n\nThat is all.")
NUMBERED_GROUPS = [("**Northwind Bank (2)**", "**Larkspur Tech (1)**", "Northwind Bank", "Larkspur Tech"),
                   ("### Northwind Bank – 2 placements", "### Larkspur Tech – 1 placement", "Northwind Bank",
                    "Larkspur Tech"),
                   ("**1. Northwind Bank**", "**2. Larkspur Tech**", "Northwind Bank", "Larkspur Tech"),
                   ("### 1. Northwind Bank", "### 2. Larkspur Tech", "Northwind Bank", "Larkspur Tech"),
                   ("1. **Northwind Bank**", "2. **Larkspur Tech**", "Northwind Bank", "Larkspur Tech"),
                   ("**Northwind Bank (2 consultants)**", "**Larkspur Tech (1 consultant)**", "Northwind Bank",
                    "Larkspur Tech"),
                   ("**Northwind Bank** (2)", "**Larkspur Tech** (1)", "Northwind Bank", "Larkspur Tech"),
                   ("**Northwind Bank:** 2", "**Larkspur Tech:** 1", "Northwind Bank", "Larkspur Tech"),
                   ("### Northwind Bank (2) [#24]", "### Larkspur Tech (1) [#100]", "Northwind Bank [#24]",
                    "Larkspur Tech [#100]"),
                   # a period is a group of its own
                   ("### 2024", "### 2023", "2024", "2023"), ("**Q1 2024**", "**Q2 2024**", "Q1 2024", "Q2 2024"),
                   ("### Week of 2024-06-24", "### Week of 2024-07-01", "Week of 2024-06-24", "Week of 2024-07-01"),
                   ("### June 2024", "### May 2024", "June 2024", "May 2024"),
                   ("**Northwind Bank**", "**Larkspur Tech**", "Northwind Bank", "Larkspur Tech")]


@pytest.mark.parametrize("first,second,g1,g2", NUMBERED_GROUPS)
def test_numbered_or_counted_group_labels_keep_every_group(first, second, g1, g2):
    """r4-product-7: a label with a digit ("**Northwind Bank (2)**", "### 1. Northwind Bank") was no label, so
    only the first group's table became the grid and the Answer sheet, without its group."""
    rest, head, rows = askagent._split_table(first + "\n\n" + _TWO.format(second=second))
    assert head == ["Candidate", "Rate", "Group"]
    assert [(r[0], r[-1]) for r in rows] == [("Kavya Raghunathan", g1), ("Sanjay Brightwater", g1),
                                             ("Lucas Ferrante", g2)]
    assert "|" not in rest and rest.endswith("That is all.")


@pytest.mark.parametrize("first,second", [("**$68/hr**", "**$70/hr**"), ("**Rate 70**", "**Rate 80**"),
                                          ("### Top 5 vendors", "### Top 3 clients"), ("**2**", "**3**")])
def test_a_label_that_is_a_value_is_never_a_group(first, second):
    rest, head, rows = askagent._split_table(first + "\n\n" + _TWO.format(second=second))
    assert head == ["Candidate", "Rate"] and len(rows) == 2 and "| Lucas Ferrante |" in rest


# ---------------------------------------------------------------------------------------------- r4-product-4
SEARCHES = [(None, "received", "is:unanswered", 133, "133 emails we received that we have not replied to."),
            (None, "any", "is:awaiting", 43, "43 emails still waiting for a reply."),
            ("Marcus Tillery <marcus@acmetalent.test>", "received", "from:marcus has:attachment", 4,
             "4 emails we received from Marcus Tillery <marcus@acmetalent.test> with attachments."),
            (None, "any", "cc:selma", 0, "I found no emails with selma in Cc."),
            (None, "received", "after:2024-03-01 before:2024-04-01", 20,
             "20 emails we received from 2024-03-01 to 2024-03-31."),
            (None, "received", "from:(northwind OR bluepeak) is:unanswered", 7,
             "7 emails we received from northwind or bluepeak, that we have not replied to."),
            (None, "any", 'subject:"rate confirmation" -has:attachment', 3,
             "3 emails with “rate confirmation” in the subject, with no attachments."),
            (None, "any", "invoice OR timesheet", 9, "9 emails that mention “invoice” or “timesheet”."),
            (None, "received", "year:2024 -is:unanswered", 5, "5 emails we received in 2024 that we have replied to."),
            (None, "any", "label:work", 2, "2 emails (searched: label:work)."),
            (None, "any", "", 12, "12 emails.")]


@pytest.mark.parametrize("person,direction,search_,n,said", SEARCHES)
def test_a_mail_lists_headline_says_every_condition_of_its_search(person, direction, search_, n, said):
    """r4-product-4: "emails I have not replied to" was "133 emails we received." (every email, to the reader);
    a cc: search with no match said "I found no emails.", as if the mailbox were empty."""
    from pstviewer import mails
    plan = askplan.mails_plan(person, direction=direction)
    plan.search = search_
    assert mails.headline({"count": n}, plan) == said


def test_the_plans_own_dates_are_not_said_twice():
    from pstviewer import mails
    plan = askplan.mails_plan(None, direction="received", date_from="2024-03-01", date_to="2024-03-31")
    plan.search = "after:2024-02-29 before:2024-04-01 is:unanswered"
    assert mails.headline({"count": 3}, plan) == \
        "3 emails we received from 2024-03-01 to 2024-03-31 that we have not replied to."


# ---------------------------------------------------------------------------------------------- r4-product-10
def _count_answer(req):
    from test_ask_agent_product import _step, _steps
    if not _steps(req):
        return _step("count", query="java")
    total = next(m.group(1) for r in re.findall(r"<<<DATA\n(.*?)\nDATA>>>", req.user, re.S)
                 for m in [re.search(r"Total: ([\d,]+) emails", r)] if m)
    return {"content": f"We got **{total}** java emails."}


@pytest.mark.agent
@pytest.mark.ai_first
def test_those_emails_after_a_count_say_what_they_are(site):
    """r4-product-10: "show me those emails" after a count answer was headed "52 emails. Only the emails shown in
    the list it was asked about, with the changes made there, were counted." (written for a changed list)."""
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    orig = s.provider.chat

    def chat(req):
        if req.purpose == "agent":
            with s.provider._lock:
                s.provider.requests.append(req)
            return fake_ai.chat_result(_count_answer(req), req)
        return orig(req)

    s.provider.chat = chat
    aid = s.ask("how many java emails did we get?").json()["id"]
    a = s.wait(aid)
    assert a["answer"]["agent"] and a["answer"]["count"]
    n = a["answer"]["count"]
    j = s.post(aid, "/refine", {"text": "show me those emails", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new"
    r = s.c.post(s.url("/asks"), json={"request": j["question"], "shown": "show me those emails",
                                       "from": {"ask": aid, "n": j["n"]}}, headers=H)
    b = s.wait(r.json()["id"])
    text = b["answer"]["text"]
    assert text == f"{n:,} email{'s' if n != 1 else ''}: the ones the answer it was asked after counted."
    assert "Only the emails shown" not in text


def test_the_three_kinds_of_those_emails_have_their_own_words():
    assert askjob._THOSE_WORDS == {askjob.CITED_SOURCE: "cites", askjob.COUNTED_SOURCE: "counted",
                                   askjob.LISTED_SOURCE: "lists"}


# ---------------------------------------------------------------------------------------------- r4-product-6
def test_busy_says_another_file_only_when_the_busy_question_is_in_another_one():
    from pstviewer import sessions
    assert sessions._one_active("abc", "abc") == sessions.ONE_ACTIVE_ASK_HERE
    assert "another file" not in sessions.ONE_ACTIVE_ASK_HERE
    assert sessions._one_active("abc", "xyz") == sessions.ONE_ACTIVE_ASK


def test_a_second_question_in_the_same_file_is_refused_in_its_own_words(site):
    s = site(delay=0.5, ASK_AGENT=True, ASK_AI_FIRST=True)
    s.ask("what did the vendor say about the java role?")
    r = s.ask("who sent the most emails?")
    assert r.status_code == 409 and r.json()["code"] == "busy"
    assert "another file" not in r.json()["error"] and r.json()["error"] == \
        __import__("pstviewer.sessions", fromlist=["x"]).ONE_ACTIVE_ASK_HERE


# ---------------------------------------------------------------------------------------------- the page (node)
def _chat_methods(names: list[str]) -> str:
    """The Chat object's methods `names`, as written in app.js, for a stand-in object."""
    js = APP_JS.read_text(encoding="utf-8")
    chat = js[js.index("  const Chat = {"):]
    out = []
    for name in names:
        m = re.search(rf"\n    (?:async )?{name}\(", chat)
        assert m, name
        start = m.start() + 1
        line_end = chat.index("\n", start)
        if chat[start:line_end].rstrip().endswith("},"):
            out.append(chat[start:line_end])
            continue
        end = chat.index("\n    },", start) + len("\n    },")
        out.append(chat[start:end])
    return "\n".join(out)


_STUB = r"""
const ASK_FINAL = new Set(["done", "partial", "failed"]);
const ASK_WAITING = new Set(["queued_index", "queued", "paused"]);
const ASK_RUNNING = new Set(["planning", "searching", "reading"]);
const ASK_FILE_NAMES = { xlsx: "Excel", pdf: "PDF", csv: "CSV", emails: "Emails (.zip)" };
const ASK_STATIC = new Set(["directory", "mails", "files"]);
function askZipHolds() { return true; }
function askWantFor(info) { return info.want || null; }
"""


def _node(script: str):
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(_NODE, reason="needs node")
def test_the_page_looks_at_a_new_question_every_second_while_it_is_queued():
    """r4-product-9: a question answered in 0.6 s showed "Starting…" for about 5 s: the page looked every 5 s
    while the question was "queued". Now every second, then every 2 s, then 5 s; 5 s while others are ahead."""
    script = _STUB + "const C = {\n" + _chat_methods(["followList", "chatBusy", "waitingNew", "delay"]) + r"""
      info: new Map(), indexBusy() { return false; },
    };
    const mk = (state, ahead, ago) => ({ loaded: true, st: { state, ahead }, pending: 0, previewDue: false,
      outbox: [], d: { chat: [] }, queuedAt: Date.now() - ago, busyWait: new Set() });
    const out = [];
    for (const [state, ahead, ago] of [["queued", 0, 0], ["queued", 0, 15000], ["queued", 0, 40000],
                                       ["queued", 2, 0], ["paused", 0, 0], ["reading", 0, 0], ["done", 0, 0]]) {
      C.info = new Map([["a", mk(state, ahead, ago)]]);
      out.push(C.delay());
    }
    console.log(JSON.stringify(out));
    """
    assert _node(script) == [1000, 2000, 5000, 5000, 5000, 1000, 0]


@pytest.mark.skipif(_NODE, reason="needs node")
def test_a_message_typed_while_the_question_is_understood_waits_for_it_then_goes_to_it():
    """r4-product-6: "as excel" typed while "Understanding your question…" was posted as a new question, refused
    with "perhaps in another file you have open", and put back in the box. Now it waits with its question and is
    sent to it once the question is understood."""
    script = _STUB + "const C = {\n" + _chat_methods(["ordered", "understanding", "hold", "releaseHeld"]) + r"""
      info: new Map(), sent: [], el: { input: { value: "" } }, stick: false,
      renderInfo() {}, scrollEnd() {}, schedule() {}, onInput() {},
      async follow(info, text) { this.sent.push([info.aid, text]); },
    };
    (async () => {
      const q = { aid: "q1", a: { created: 1 }, loaded: true, d: { chat: [] }, st: { state: "planning" }, outbox: [] };
      C.info = new Map([["q1", q]]);
      const out = [C.understanding() === q];
      C.hold(q, "as excel");
      out.push(q.outbox.map((x) => x.state));
      await C.releaseHeld(q);                   // not understood yet: it waits
      out.push(C.sent.length);
      q.d.route = "table";
      await C.releaseHeld(q);
      out.push(C.sent, q.outbox.length, C.understanding());
      // a question that ended with no reading of it: the message goes back into the box
      const r = { aid: "q2", a: { created: 2 }, loaded: true, d: { chat: [] }, st: { state: "failed" }, outbox: [] };
      C.info.set("q2", r);
      out.push(C.understanding());
      r.outbox.push({ text: "and in 2023?", state: "held" });
      await C.releaseHeld(r);
      out.push(C.el.input.value, r.outbox.length);
      console.log(JSON.stringify(out));
    })();
    """
    assert _node(script) == [True, ["held"], 0, [["q1", "as excel"]], 0, None, None, "and in 2023?", 0]


@pytest.mark.skipif(_NODE, reason="needs node")
def test_a_file_typed_before_the_answer_was_read_downloads_when_it_is():
    """r4-product-1: the page downloads the file a message asked for while the question waited for Start (or was
    read), once the answer is there; never the question's own format in its place; once only."""
    script = _STUB + "const C = {\n" + _chat_methods(["hasTable", "autoFile"]) + r"""
      got: [], download(info, fmt, url, n) { this.got.push([fmt, n]); info.downloaded.add(n === null ? "q" : n); },
    };
    const info = { downloaded: new Set(), want: "pdf", preview: { columns: [{}], counts: { answer: 3 } },
      d: { route: "table", answer: null, chat: [{ n: 1, state: "said", later: "xlsx" }] } };
    C.autoFile(info);
    C.autoFile(info);                        // once only
    const plain = { downloaded: new Set(), want: "pdf", preview: { columns: [{}], counts: { answer: 3 } },
      d: { route: "table", answer: null, chat: [] } };
    C.autoFile(plain);
    // "yes go ahead" typed after it (a reply only): still that file
    const typed = { downloaded: new Set(), want: null, preview: { columns: [{}], counts: { answer: 3 } },
      d: { route: "table", answer: null, chat: [{ n: 4, state: "said", later: "pdf" }, { n: 5, state: "said" }] } };
    C.autoFile(typed);
    // a change made since: newer than it, never downloaded again (a page opened again later)
    const since = { downloaded: new Set(), want: null, preview: { columns: [{}], counts: { answer: 3 } },
      d: { route: "table", answer: null, chat: [{ n: 6, state: "said", later: "csv" }, { n: 7, state: "done" }] } };
    C.autoFile(since);
    console.log(JSON.stringify([C.got]));
    """
    assert _node(script) == [[["xlsx", 1], ["pdf", None], ["pdf", 4]]]


@pytest.mark.skipif(_NODE, reason="needs node")
def test_a_typed_column_waiting_for_start_says_so_and_its_table_fills_in():
    """r4-product-3, seen in the browser: under "add their visa status" the reply said "Done: Added Visa status
    column." while the card waiting for Start sat out of view above; and once read, the table under the reply kept
    "Reading…" in every new cell (its look ignored cells that change with no new version)."""
    js = APP_JS.read_text(encoding="utf-8")
    waits = re.search(r"\n  const ASK_COLUMN_WAITS = [^\n]+", js).group(0)
    script = _STUB + waits + r"""
    const h = (tag, attrs, ...kids) => ({ tag, kids: kids.flat().filter((k) => k !== null && k !== undefined) });
    const plainDates = (x) => x, plural = (n, w) => `${n} ${w}s`, crocDots = () => "";
    const C = {
""" + _chat_methods(["followNodes"]) + r"""
      waitNote() { return ""; }, followList(info) { return info.d.chat; }, hasTable() { return false; },
    };
    const text = (nodes) => JSON.stringify(nodes);
    const f = { n: 3, state: "done", reply: "Added Visa status column.", rows: 31 };
    const mk = (state, stopped, confirm) => ({ aid: "a", a: {}, askErr: {}, busyWait: new Set(), downloaded: new Set(),
      st: { state }, d: { stopped, confirm, chat: [f] } });
    console.log(JSON.stringify([
      text(C.followNodes(mk("partial", true, { column: true, widen: true }), f, 0, true)).includes(ASK_COLUMN_WAITS),
      text(C.followNodes(mk("done", false, null), f, 0, true)).includes(ASK_COLUMN_WAITS),
      text(C.followNodes(mk("partial", true, { widen: true }), f, 0, true)).includes(ASK_COLUMN_WAITS),
    ]));
    """
    assert _node(script) == [True, False, False]
    # the replies' look follows the rows themselves, not only the table's version
    fsig = re.search(r"const fsig = JSON\.stringify\(\[([^\n]+)", js).group(1)
    assert "info.previewSig" in fsig and "info.preview.v" not in fsig
