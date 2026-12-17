"""Ask's lookup mode as people use it: what a question is routed to, the follow-ups typed after an answer in words,
its files, its labels and its chat. The AI is always a stand-in (never Groq).

- "How many emails …" (per month, sender, domain; "as a table") is counted by the lookup at once, never planned
  as a table that has the AI read every matching conversation; how many placements or submissions is a table.
- A big Moderate read shows what it will send and cost first, and starts when Start reading is pressed.
- A follow-up that leans on an answer in words is looked up again with that answer, given with its [#id] cites
  and its table's rows; never planned alone ("put it in a table" read the whole mailbox).
- Excel and CSV of an answer in words hold the answer itself, with its sources in [n] order.
- A table-only answer keeps its answer block; a table's Sources are the emails of its rows.
- An answer the check left wholly out says the details could not be confirmed, not that the AI service failed.
- Stop: its labels say the answer was not written, and a Stop pressed once the answer is whole changes nothing."""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import subprocess
import time
from datetime import date
from pathlib import Path

import pytest

import fake_ai
import synth
from pstviewer import app as web
from pstviewer import askchat, askexport, askjob, askplan, prompts
from pstviewer.askstore import AskStore
from test_ask_api import H, site  # noqa: F401  (site is a fixture)
from test_ask_export import read_sheet, sheet_names, table_rows

APP_JS = Path(askjob.__file__).with_name("static") / "app.js"
STATS = {"date_from": "2023-01-02", "date_to": "2024-06-30"}
_EMAIL = re.compile(r"^#(\d+) \| (\S+)[^\n|]*\| From: ([^|\n]*?) \|.*?Subject: ([^|\n]*?)(?: \||$)", re.M)


def _state(ask_dir) -> dict:
    return json.loads((ask_dir / "state.json").read_text())


def _results(req) -> list[str]:
    return re.findall(r"<<<DATA\n(.*?)\nDATA>>>", req.user, re.S)


def _steps(req) -> list[dict]:
    return [json.loads(s) for s in re.findall(r"^STEP \d+ (\{.*\})$", req.user, re.M)]


def _shown(req) -> list[tuple[int, str, str]]:
    """(#id, from, subject) of every email the results so far list, in order."""
    out = {}
    for r in _results(req):
        for i, _, frm, subj in _EMAIL.findall(r):
            out.setdefault(int(i), (int(i), frm.strip(), subj.strip()))
    return list(out.values())


def _step(tool, **kw) -> dict:
    return {"step": tool, "query": None, "order": None, "group_by": None, "ids": [], "answer": None, "columns": [],
            "rows": [], "emails_query": None, "file": "none", **kw}


class _Lookup(fake_ai.OracleProvider):
    """The oracle, with every question planned as one looked up in words (or as `plan` says), and the lookup's
    steps from `agent(req)`."""

    def __init__(self, truth, agent=None, plan: dict | None = None):
        super().__init__(truth)
        self.agent = agent or fake_ai.answer_agent
        self.plan = plan or {}

    def _plan(self, req):
        return {**fake_ai.fallback_plan(fake_ai.between(req.user, "<<<", ">>>") or ""), "route": "answer",
                **self.plan}

    def chat(self, req):
        if req.purpose == "agent":
            with self._lock:
                self.requests.append(req)
            return fake_ai.chat_result(self.agent(req), req)
        return super().chat(req)


def _ask_dir(tmp_path, request: str, **put) -> Path:
    ask_dir = tmp_path / "asks" / f"a{abs(hash((request, time.time_ns()))) % 10**15:015d}"[:16]
    with AskStore(ask_dir, create=True) as st:
        st.put("request", request)
        st.put("kind", "question")
        for k, v in put.items():
            st.put(k, v)
    return ask_dir


# ---------------------------------------------------------------------------------------------- real-1: routing
def test_plan_counts_emails_with_the_lookup_and_rows_with_a_table():
    """real-1, coverage-1, coverage-7, coverage-11: the PLAN prompt's rules and examples (kept short: the PLAN
    request must stay under AI_MAX_REQUEST_TOKENS, test_ask_throughput)."""
    sys_ = prompts.PLAN_SYSTEM
    assert 'how\n  many emails (also "as a table" or "in excel": counted exactly)' in sys_
    assert "every one in the mailbox), or how many of them there are;" in sys_
    assert '"how many emails did Kavya send us each month in 2025, as a table" -> answer' in sys_
    assert '"how many placements, by client" -> table' in sys_
    # one routing for one question (it was given as answer and as table)
    assert sys_.count('"which vendor sent us the most requirements"') == 1
    assert '"which vendor sent us the most requirements" -> answer' in sys_
    # emails exchanged with a company are those from or to it, not every email that mentions it
    assert '"how many emails did we exchange with Quillon" -> answer; search "from:quillon OR to:quillon"' in sys_


@pytest.mark.parametrize("question", [
    "Show me how many emails we got each month in 2026, as a table",
    "emails per sender domain in excel",
    "who sent us the most emails? as a table",
    "number of emails from Bluepeak per month",
])
def test_an_email_count_planned_as_a_table_is_counted_by_the_lookup(question):
    """real-1: PLAN routed "how many emails each month, as a table" to the table (about 1,600 AI calls); an email
    count is the lookup's, which counts it exactly in one step."""
    data = {**fake_ai.fallback_plan(question), "route": "table"}
    plan = askplan.validate(data, question, STATS, date(2026, 12, 17))
    assert plan.route == "answer"
    assert askplan.rules_plan(question, date(2026, 12, 17), STATS).route == "answer"


@pytest.mark.parametrize("question", ["how many candidates did we place in 2024",
                                      "how many submissions did we send to Northwind", "count placements by client"])
def test_a_count_of_placements_or_submissions_stays_a_table(question):
    """ai-pov-1, coverage-1: one placement is told in several emails; its rows are counted, never the emails."""
    data = {**fake_ai.fallback_plan(question), "route": "table"}
    assert askplan.validate(data, question, STATS, date(2024, 7, 1)).route == "table"


@pytest.mark.ai_first
def test_a_big_moderate_read_shows_its_cost_first(indexed_small, ask_runner, monkeypatch):
    """real-1: a Moderate table of hundreds of conversations started at once, without saying what it costs.
    Now it waits for Start reading, as In depth does, and nothing is sent before."""
    monkeypatch.setattr(askjob, "BIG_READ_MIN", 1)
    monkeypatch.setattr(askjob, "BIG_READ_CONVS", 1)
    prov = fake_ai.OracleProvider(indexed_small.truth)
    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov)
    assert code == askjob.EXIT_DONE
    with AskStore(ask_dir) as st:
        est = st.get("estimate")
        assert st.get("stopped") and not st.get("confirmed") and est and est["deep"] is False
        assert est["convs"] == len(st.ranked("queued")) and est["tokens"] > 0
        assert not st.units()
    state = _state(ask_dir)
    assert state["state"] == "partial" and state["why"] == "confirm"
    assert askjob.confirm_label(est).startswith("Ready to read what the search found:")
    assert not [r for r in prov.requests if r.purpose == "extract"]
    with AskStore(ask_dir) as st:            # Start reading (sessions.continue_ask)
        st.put("stopped", False)
        st.put("confirmed", True)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    assert _state(ask_dir)["state"] == "done"
    assert [r for r in prov.requests if r.purpose == "extract"]


@pytest.mark.ai_first
def test_a_moderate_read_estimated_above_the_cost_setting_waits_too(indexed_small, ask_runner, monkeypatch):
    from pstviewer import config
    monkeypatch.setattr(askjob, "BIG_READ_MIN", 1)
    monkeypatch.setattr(config, "AI_CONFIRM_COST", 0.0)
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, fake_ai.OracleProvider(indexed_small.truth))
    assert _state(ask_dir)["why"] == "confirm"


@pytest.mark.ai_first
def test_a_small_moderate_read_starts_at_once(indexed_small, ask_runner):
    prov = fake_ai.OracleProvider(indexed_small.truth)
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov)
    assert _state(ask_dir)["state"] == "done" and [r for r in prov.requests if r.purpose == "extract"]


# ---------------------------------------------------------------------------------------------- coverage-6: dates
def test_the_hint_keeps_the_dates_the_emails_were_sent():
    plan = askplan.answer_plan("what did northwind send us in 2023?")
    plan.search, plan.date_from, plan.date_to, plan.date_meaning = "from:northwind", "2023-01-01", "2023-12-31", "email"
    assert askjob.agent_hint(plan) == "from:northwind after:2023-01-01 before:2024-01-01"
    plan.date_meaning = "event"              # "who started in March": the email telling it may be sent before
    assert askjob.agent_hint(plan) == "from:northwind"
    plan.search, plan.date_meaning = "", "email"
    assert askjob.agent_hint(plan) == "after:2023-01-01 before:2024-01-01"


def test_an_answer_plan_keeps_what_its_dates_mean():
    q = "who started at Northwind in March 2024?"
    data = {**fake_ai.fallback_plan(q), "route": "answer", "date_from": "2024-03-01", "date_to": "2024-03-31",
            "date_meaning": "event"}
    assert askplan.validate(data, q, STATS, date(2024, 7, 1)).date_meaning == "event"


@pytest.mark.agent
@pytest.mark.ai_first
def test_the_lookup_is_told_the_questions_dates(indexed_small, ask_runner):
    """coverage-6: "how many emails did Bluepeak send us in 2023": the plan keeps the year as its dates, and its
    search lost year:2023; the lookup was told to start from every year's emails."""
    q = "how many emails did Bluepeak send us in 2023"
    prov = _Lookup(indexed_small.truth, plan={"search": "from:bluepeak year:2023", "date_from": "2023-01-01",
                                              "date_to": "2023-12-31", "date_meaning": "email"})
    ask_runner(indexed_small, q, prov)
    agent = [r for r in prov.requests if r.purpose == "agent"]
    assert agent and ("A search that may find it (use it, change it or ignore it): from:bluepeak "
                      "after:2023-01-01 before:2024-01-01") in agent[0].user


# ---------------------------------------------------------------------------------------------- coverage-8
@pytest.mark.parametrize("question,ai,want", [
    ("emails we got this week", ("2024-07-01", "2024-07-07"), ("2024-06-24", "2024-06-30")),
    ("emails from this month", ("2024-07-01", "2024-07-31"), ("2024-06-01", "2024-06-30")),
    ("emails we got today", ("2024-07-01", "2024-07-01"), ("2024-06-30", "2024-06-30")),
])
def test_this_week_after_the_mailbox_ends_is_its_last_week_not_a_year_back(question, ai, want):
    """A PST is an export: "this week" after its last email was moved back a whole year (July 2023)."""
    d1, d2, note = askplan.fix_dates(date.fromisoformat(ai[0]), date.fromisoformat(ai[1]), question, STATS)
    assert (d1.isoformat(), d2.isoformat()) == want
    assert note and "counted back from this mailbox's last email (Jun 30, 2024)" in note


def test_this_year_is_still_read_by_the_rules():
    d1, d2, _ = askplan.fix_dates(date(2025, 1, 1), date(2025, 12, 31), "emails this year", STATS)
    assert (d1, d2) == (date(2024, 1, 1), date(2024, 12, 31))


# ---------------------------------------------------------------------------------------------- the earlier answer
def _table_answer(req, *, text="Two emails about Java [#{a}].", cells=None):
    """Search java, then a table of the first two emails shown (from, subject), each row cited."""
    if not _steps(req):
        return _step("search", query="java", order="newest")
    rows = _shown(req)[:2]
    a, b = rows[0][0], rows[1][0]
    body = "\n".join(f"| {frm} | {subj} [#{i}] |" for i, frm, subj in rows)
    return {"content": text.format(a=a, b=b) + "\n\n| From | Subject |\n|---|---|\n" + body}


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_follow_up_gets_the_earlier_answer_with_its_ids_and_rows(indexed_small, ask_runner, tmp_path):
    """ai-pov-18, integration-ui-4: the next question got "A: Two emails about Java [1]." (no rows, and a bare [1]
    that the lookup reads as email #1). Now [#id] and the rows; and the emails it cites may be cited again."""
    first = _Lookup(indexed_small.truth, agent=_table_answer)
    _, q1 = ask_runner(indexed_small, "what are the two newest java emails?", first)
    with AskStore(q1) as st:
        ans = st.get("answer")
        assert ans["table"] is True and ans["text"].startswith("Two emails about Java [1].")
        a = ans["items"][0]
        rows = [(r.info["cells"]["c1"]["v"], r.info["cells"]["c1"]["src"][0]["item_id"]) for r in st.rows()]
    b = rows[1][1]
    heads = []

    def follow(req):
        heads.append(req.user)
        return {"content": f"The second one is from **{rows[1][0].split(' <')[0]}** [#{b}]."}

    second = _Lookup(indexed_small.truth, agent=follow)
    q2 = _ask_dir(tmp_path, "and who sent the second one?", earlier_ask=q1.name)
    ask_runner(indexed_small, "and who sent the second one?", second, ask_dir=q2)
    head = heads[0].split("Question:")[0]
    assert f"A: Two emails about Java [#{a}]." in head and "[1]" not in head
    assert "| From | Subject |" in head and f"[#{b}]" in head
    with AskStore(q2) as st:
        ans = st.get("answer")
        # cited straight from the earlier answer (not searched again this round): kept, with its source
        assert ans["items"] == [b] and "[1]" in ans["text"] and not ans["failed"]


# ---------------------------------------------------------------------------------------------- follow-ups in the chat
@pytest.mark.agent
@pytest.mark.ai_first
# "show me those emails" lists exactly the emails the answer cites, with no AI (test_ask_agent_product2)
@pytest.mark.parametrize("message", ["put it in a table", "and their dates?"])
def test_a_follow_up_that_leans_on_an_answer_in_words_is_looked_up_with_it(site, message):
    """integration-ui-2: "put it in a table" was planned alone as a table (1 plan + 30 extract calls over 82
    conversations); "show me those emails" listed every email. Now it is the question before with the message,
    looked up again with the answer given to it: no PLAN of its own, nothing read for a table."""
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    q = "what did the vendor say about the java role?"
    aid = s.ask(q).json()["id"]
    a = s.wait(aid)
    assert a["answer"]["agent"] and a["answer"]["table"] is False
    j = s.post(aid, "/refine", {"text": message, "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new" and j["question"] == f"{q} (follow-up: {message})"
    n0 = len(s.provider.requests)
    r = s.c.post(s.url("/asks"), json={"request": j["question"], "shown": message,
                                       "from": {"ask": aid, "n": j["n"]}}, headers=H)
    assert r.status_code == 201, r.text
    b = s.wait(r.json()["id"])
    assert b["state"] == "done" and b["route"] == "answer" and b["answer"]["agent"]
    purposes = [x.purpose for x in s.provider.requests[n0:]]
    assert purposes and set(purposes) == {"agent"}           # no plan, no extract
    first = next(x for x in s.provider.requests[n0:] if x.purpose == "agent")
    assert "Earlier in this chat" in first.user and "[#" in first.user


@pytest.mark.agent
@pytest.mark.ai_first
def test_undo_after_an_answer_in_words_is_said_not_asked(site):
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    aid = s.ask("what did the vendor say about the java role?").json()["id"]
    a = s.wait(aid)
    j = s.post(aid, "/refine", {"text": "undo", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "said" and j["reply"] == web.NOTHING_TO_UNDO


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_message_typed_while_the_lookup_runs_is_never_a_change_to_its_hidden_emails(site):
    """integration-ui-9: "remove row 2" typed while the answer was looked up was queued as a change to the hidden
    list of cited emails ("Done: Deleted 1 row." while the answer still cited it). Now it is the next question;
    "as a pdf" is the answer's file, downloaded once it is ready."""
    s = site(delay=0.5, ASK_AGENT=True, ASK_AI_FIRST=True)
    aid = s.ask("what did the vendor say about the java role?").json()["id"]
    end = time.monotonic() + 30
    while True:
        a = s.get(aid)
        if a["state"] == "reading" and a["route"] == "answer":
            break
        assert time.monotonic() < end and a["state"] not in ("done", "failed"), a["state"]
        time.sleep(0.02)
    j = s.post(aid, "/refine", {"text": "remove row 2", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new"
    f = s.post(aid, "/refine", {"text": "as a pdf", "base_v": a["current_v"], "open": True}).json()
    assert f["kind"] == "said" and "PDF" in f["reply"]
    a = s.wait(aid)
    assert a["state"] == "done" and a["answer"]["file"] == "pdf"
    assert len(a["answer"]["sources"]) == 2
    assert not [x for x in s.provider.requests if x.purpose == "refine"]


# ---------------------------------------------------------------------------------------------- files
@pytest.mark.agent
@pytest.mark.ai_first
def test_excel_and_csv_of_an_answer_in_words_hold_the_answer(indexed_small, ask_runner):
    """integration-ui-3: the Answer sheet and the CSV were the cited emails, newest first (S.No 1 was [2]); the
    answer itself was only in the last sheet. Now the answer, then its Sources in [n] order."""
    _, ask_dir = ask_runner(indexed_small, "what did the vendor say about the java role?",
                            _Lookup(indexed_small.truth))
    with AskStore(ask_dir) as st:
        v, ans = st.current_v(), st.get("answer")
        assert ans["agent"] and not ans["table"] and len(ans["items"]) == 2
        data = askexport.build_xlsx(st, v)
        assert sheet_names(data) == ["Answer", "Sources"]
        lines = [x for x in (r.get("A", ("", ""))[1] for r in read_sheet(data, 1)) if x]
        assert lines[0] == st.get("request") and lines[1] == "These emails are about it:"
        assert "Sources" not in lines                       # the Sources have a sheet of their own
        cited = table_rows(read_sheet(data, 2))
        assert [r["A"][1] for r in cited] == ["S.No", "1", "2"]
        subjects = {askexport._row_item(r.info): r.info["cells"]["subject"]["v"] for r in st.rows()}
        col = next(k for k, (_, t) in cited[0].items() if t == "Subject")
        assert [r[col][1] for r in cited[1:]] == [subjects[i] for i in ans["items"]]
        rows = list(csv.reader(io.StringIO(askexport.build_csv(st, v).decode("utf-8-sig"))))
        assert rows[0] == ["These emails are about it:"]     # its words, one line each: no title, no Sources
        assert not any(r and r[0] in ("Answer", "Sources") for r in rows)
        doc = json.loads(askexport.build_json(st, v))
        assert doc["tables"] == [] and [x["n"] for x in doc["sources"]] == [1, 2]
        assert doc["sources"][0]["subject"] == subjects[ans["items"][0]]


# ---------------------------------------------------------------------------------------------- tables
@pytest.mark.agent
@pytest.mark.ai_first
def test_an_answer_that_is_only_a_table_keeps_its_answer_block(indexed_small, ask_runner):
    """integration-ui-6: a reply that is only a table stored no text, so the chat showed "I found 3 emails." and
    never said that a value was left out."""
    def agent(req):
        if not _steps(req):
            return _step("search", query="java", order="newest")
        rows = _shown(req)[:3]
        body = "\n".join(f"| {frm} | $987/hr [#{i}] |" for i, frm, _ in rows)
        return {"content": f"| From | Rate |\n|---|---|\n{body}"}

    _, ask_dir = ask_runner(indexed_small, "who sent the java emails and at what rate?",
                            _Lookup(indexed_small.truth, agent=agent))
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        assert ans["text"] == "3 rows." and ans["table"] is True and ans["dropped"] == 3
        shown = web._answer(st)
        assert shown is not None and shown["agent"] and shown["dropped"] == 3


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_tables_sources_are_its_rows_emails_not_the_ones_it_opened(indexed_small, ask_runner):
    """integration-ui-7: the AI read two emails and wrote a table of two others; Sources were the two it read."""
    def agent(req):
        done = _steps(req)
        if not done:
            return _step("search", query="java", order="newest")
        shown = _shown(req)
        if len(done) == 1:
            return _step("read", ids=[shown[0][0], shown[1][0]])
        body = "\n".join(f"| {frm} | {subj} [#{i}] |" for i, frm, subj in shown[2:4])
        return {"content": f"The other two:\n\n| From | Subject |\n|---|---|\n{body}"}

    _, ask_dir = ask_runner(indexed_small, "which other emails are about java?",
                            _Lookup(indexed_small.truth, agent=agent))
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        assert ans["sources"] == [] and ans["items"] == []
        row_ids = [r.info["cells"]["c1"]["src"][0]["item_id"] for r in st.rows()]
        # "of the 85 that match": the search showed only some of the emails that match (r2-fixed-a-7)
        assert len(set(row_ids)) == 2 and st.get("list_label").startswith("Answered from 2 ")
        assert web._answer(st)["sources"] == []


# ---------------------------------------------------------------------------------------------- the check
@pytest.mark.agent
@pytest.mark.ai_first
def test_an_answer_left_wholly_out_says_it_could_not_be_confirmed(indexed_small, ask_runner):
    """checker-20, integration-ui-11: every sentence held a value no email showed; the chat said "The AI service
    could not answer" and the label "the AI service gave no answer", which sends people to ask again."""
    def agent(req):
        if not _steps(req):
            return _step("search", query="java")
        i = _shown(req)[0][0]
        return {"content": f"Kavya Raghunathan offered **$987/hr** for it [#{i}]."}

    _, ask_dir = ask_runner(indexed_small, "what rate did they offer for java?",
                            _Lookup(indexed_small.truth, agent=agent))
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        assert ans["text"] == askjob.NOT_CONFIRMED and ans["failed"] is False and ans["dropped"] >= 1
        assert st.get("list_label") == askjob.LABEL_NOT_CONFIRMED
        assert "AI service" not in st.get("list_label")
    assert _state(ask_dir)["state"] == "done"


def test_a_cite_inside_bold_is_moved_after_it():
    """integration-ui-15: "**Rhea Kapoor [1]**" showed its [1] as plain text, not as the link to its email."""
    assert askjob._cites_out_of_bold("**Rhea Kapoor [1]** wrote") == "**Rhea Kapoor** [1] wrote"
    assert askjob._cites_out_of_bold("**[2]** and **$68/hr [3][4]**") == "[2] and **$68/hr** [3][4]"
    assert askjob._cites_out_of_bold("**15** emails [1]") == "**15** emails [1]"


def test_the_chat_gets_every_source_of_an_answer(new_ask):
    """integration-ui-13: only the first 60 sources were sent, so [61]..[68] showed nothing."""
    ask_dir, st = new_ask("list every java email")
    ids = list(range(1, 69))
    st.put("answer", {"text": " ".join(f"[{n}]" for n in range(1, 69)), "parts": [], "agent": True,
                      "sources": [{"item_id": i} for i in ids], "items": ids, "table": False, "dropped": 0})
    assert len(web._answer(st)["sources"]) == 68


# ---------------------------------------------------------------------------------------------- formats
@pytest.mark.parametrize("question,want", [
    ("what does the pdf resume Rhea sent say about her visa?", None),
    ("what hours are on the excel timesheet Selma sent?", None),
    ("summarize the word document Ben attached", None),
    ("did Northwind sign the SOW pdf?", None),
    ("which sheet has the June rates?", None),
    ("what did they say about java? as a table in excel", "xlsx"),
    ("what did the vendor say? pdf please", "pdf"),
    ("give me a pdf of what Bluepeak said", "pdf"),
    ("how many emails per month in 2025 as a csv", "csv"),
    ("make an excel of the rates", "xlsx"),
    ("what did ravi say, pdf format", "pdf"),
])
def test_a_document_named_in_a_question_is_not_the_answers_format(question, want):
    """integration-ui-10: "what does the pdf resume say …" downloaded a PDF of the answer by itself."""
    assert askchat.wants_for(question, "answer") == want


@pytest.mark.agent
@pytest.mark.ai_first
def test_no_file_is_kept_for_a_question_about_a_pdf(indexed_small, ask_runner):
    _, ask_dir = ask_runner(indexed_small, "what does the pdf resume say about the java role?",
                            _Lookup(indexed_small.truth))
    with AskStore(ask_dir) as st:
        assert st.get("answer")["file"] == "none" and st.get("want_format") is None


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_page_reads_a_said_format_as_the_server_does():
    """The page's ASK_SAID_FORMAT (askWantFor) and askchat._SAID_FORMAT agree."""
    js = APP_JS.read_text(encoding="utf-8")
    start = js.index("  const ASK_AS_FORMAT = ")
    end = js.index("  /** askWants of an answer's question", start)
    questions = ["what does the pdf resume Rhea sent say about her visa?", "did Northwind sign the SOW pdf?",
                 "what did the vendor say? pdf please", "give me a pdf of what Bluepeak said",
                 "what hours are on the excel timesheet Selma sent?", "make an excel of the rates",
                 "what did ravi say, pdf format", "as a table in excel", "send me the excel timesheet Selma sent"]
    script = js[start:end] + f"\nconsole.log(JSON.stringify({json.dumps(questions)}" \
                             ".map((q) => ASK_SAID_FORMAT.test(q))));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == [bool(askchat._SAID_FORMAT.search(q)) for q in questions]


def test_the_page_shows_cites_in_bold_and_every_source():
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index("function askInline(")
    body = js[i:js.index("\n  }\n", i)]
    assert 'h("strong", null, cites(' in body                     # a cite inside bold is still a link
    assert "|| s;" in body                                       # an [n] with no email stays as written
    i = js.index("numberedSources(info, list, rows = [])")
    assert "slice(0, 60)" not in js[i:i + 2500]
    assert 'd.agent ? "Continue" : "Continue reading"' in js
    # a lookup stopped before its answer: never "Nothing in the emails matched."
    assert 'if (!rows && d.agent && st.state === "partial") return { rows, review, text: "Not answered yet." };' in js


# ---------------------------------------------------------------------------------------------- Stop
def _stopping(ask_dir, at: str):
    """A lookup that presses Stop while it searches (at="search") or while it writes the answer (at="answer")."""
    def agent(req):
        if not _steps(req):
            if at == "search":
                (ask_dir / "stop.flag").touch()
            return _step("search", query="java")
        if at == "answer":
            (ask_dir / "stop.flag").touch()
        i, frm, subj = _shown(req)[0]
        return {"content": f"It is **{subj}** [#{i}]."}
    return agent


@pytest.mark.agent
@pytest.mark.ai_first
def test_stop_during_a_lookup_says_the_answer_was_not_written(indexed_small, ask_runner, tmp_path):
    """loop-10: "Read 0 of 0 matching conversations. Stopped by you." (no conversations are read here)."""
    q = "what is the newest java email about?"
    ask_dir = _ask_dir(tmp_path, q)
    ask_runner(indexed_small, q, _Lookup(indexed_small.truth, agent=_stopping(ask_dir, "search")), ask_dir=ask_dir)
    st = _state(ask_dir)
    assert st["state"] == "partial" and st["label"] == f"{askjob.LABEL_AGENT_PARTIAL} {askjob.WHY_STOPPED}"


@pytest.mark.agent
@pytest.mark.ai_first
def test_stop_while_the_answer_is_written_keeps_it_whole(indexed_small, ask_runner, tmp_path):
    """loop-10: a Stop pressed while the final answer was written stored it, then marked it partial."""
    q = "what is the newest java email about?"
    ask_dir = _ask_dir(tmp_path, q)
    ask_runner(indexed_small, q, _Lookup(indexed_small.truth, agent=_stopping(ask_dir, "answer")), ask_dir=ask_dir)
    st = _state(ask_dir)
    assert st["state"] == "done" and st["label"].startswith("Answered from 1 ")
    with AskStore(ask_dir) as a:
        assert not a.get("answer")["failed"] and not a.get("stopped")

