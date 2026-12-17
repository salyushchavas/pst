"""Ask's chat as people use it, fifth round (r5). The AI is always a stand-in (never Groq); every name is made up.

- "make a table of that", "same but as a table", "tabulate it", "shorten it", "condense it", "simplify that" after
  an answer the AI looked up are that answer again, never a PLAN call (r5-fixed-a-8); a new year, person, company or
  field still makes a question of its own.
- At a waiting Start card, "not yet", "forget it", "thanks", "ok thanks" never press Start and never ask a duplicate
  question (r5-fixed-a-9); "yes go ahead" typed after another question presses the newest waiting card
  (r5-product-3), and with no card waiting it is a reply to the answer above, as before.
- "excel of all placements in 2024", "pdf of emails from Rhea in May" download in that format; "pdf of the offer
  letter" is the document sent, never a PDF of the answer (r5-fixed-b-4).
- A list the AI showed with show_emails and no words is led by what it is (r5-product-4).
- A new column waiting for Start says "Waiting for Start", not "Reading…" (r5-product-5)."""

from __future__ import annotations

import pytest

import fake_ai
import synth
from pstviewer import app as web
from pstviewer import askchat, askjob, mails, refine, table
from pstviewer.askstore import AskStore
from test_ask_agent_product import _ask_dir, _Lookup, _step, _steps
from test_ask_agent_product4 import _NODE, _js_want, _no_plan, _weekly
from test_ask_api import H, site  # noqa: F401  (site is a fixture)


# ---------------------------------------------------------------------------------------------- r5-fixed-a-8
REWORKS5 = ["make a table of that", "can you make a table of that?", "same but as a table", "tabulate it",
            "a table would be better", "shorten it", "make that a table with totals", "condense it", "simplify that",
            "simplify", "explain that simply", "in plain english", "Tabulate that please", "shorten that",
            "same but shorter", "a list of that", "condensed please", "put the totals in a table",
            "summarize it in 3 bullet points"]
NOT_REWORKS5 = ["a table of placements", "put the 2023 numbers in a table", "make a table of that for 2023",
                "tabulate the Bluepeak emails", "shorten it to Ravi only", "make a table of their visa status",
                "same but for Northwind", "summary of the invoices", "a table with their rates",
                "table of placements in 2024", "put that in a table with their rates", "simplify the invoice terms",
                "make a table of the emails from Kavya Raghunathan", "same but as a table for Q1 2024",
                "shorten it to 2024 only", "same but as a table 2023"]


@pytest.mark.parametrize("text", REWORKS5)
def test_more_ways_to_reshape_the_answer_are_read_as_such(text):
    assert askchat.reworks(text)


@pytest.mark.parametrize("text", NOT_REWORKS5)
def test_a_new_year_person_company_or_field_is_still_a_question_of_its_own(text):
    assert not askchat.reworks(text)


@pytest.mark.agent
@pytest.mark.ai_first
@pytest.mark.parametrize("shown", ["make a table of that", "same but as a table", "tabulate it", "shorten it",
                                   "condense it", "simplify that", "a table would be better"])
def test_the_job_never_plans_these_reshapings(indexed_small, ask_runner, tmp_path, shown):
    """r5-fixed-a-8: each of these went to PLAN (purposes ['plan', 'agent', …]), the call that sent "put that in a
    table" to a 3,677-email table read waiting for Start on the real mailbox (owner-4)."""
    first = _Lookup(indexed_small.truth, agent=_weekly)
    _, q1 = ask_runner(indexed_small, "how many java emails each week?", first)
    prov = _Lookup(indexed_small.truth, agent=_weekly, plan={"route": "table"})
    request_ = f"how many java emails each week? (follow-up: {shown})"
    q2 = _ask_dir(tmp_path, request_, earlier_ask=q1.name, shown=shown)
    ask_runner(indexed_small, request_, prov, ask_dir=q2)
    assert _no_plan(prov, 0)
    with AskStore(q2) as st:
        assert st.plan().route == "answer" and st.get("answer")["agent"] and not st.get("estimate")


@pytest.mark.agent
@pytest.mark.ai_first
def test_the_job_still_plans_a_new_year_typed_as_a_reshaping(indexed_small, ask_runner, tmp_path):
    first = _Lookup(indexed_small.truth, agent=_weekly)
    _, q1 = ask_runner(indexed_small, "how many java emails each week?", first)
    prov = _Lookup(indexed_small.truth, agent=_weekly, plan={"route": "answer"})
    shown = "put the 2023 numbers in a table"
    q2 = _ask_dir(tmp_path, shown, earlier_ask=q1.name, shown=shown)
    ask_runner(indexed_small, shown, prov, ask_dir=q2)
    assert [x.purpose for x in prov.requests][:1] == ["plan"]


# ---------------------------------------------------------------------------------------------- r5-fixed-a-9
NOT_START = ["not yet", "ok not yet", "forget it", "ok forget it", "leave it", "ok leave it", "ok let it be",
             "thanks", "thank you", "ok thanks", "ok cool", "cool", "ok got it", "ok I see", "yes thats too many",
             "too expensive", "maybe later", "hold on", "never mind", "no problem", "not now", "nope", "ok, cancel"]
START = ["ok go ahead, thanks", "yes go ahead", "start", "ok", "yes please", "sure, why not", "no problem, go ahead",
         "yes please go ahead and start reading", "yes thanks", "alright", "let's go", "go ahead thanks"]
OWN = ["ok so how much will it cost", "ok, and what about 2023", "not from Rhea", "skip Bluepeak", "ok 2023",
       "leave out acmetalent", "thanks, and who sent the most?", "only the ones in 2024"]


@pytest.mark.parametrize("text", NOT_START)
def test_a_negation_or_a_thank_you_at_the_start_card_never_starts(text):
    assert web._said_at_start(text) == "no"


@pytest.mark.parametrize("text", START)
def test_a_yes_at_the_start_card_still_starts(text):
    assert web._said_at_start(text) == "yes"


@pytest.mark.parametrize("text", OWN)
def test_anything_else_at_the_start_card_is_still_its_own(text):
    assert web._said_at_start(text) is None


def _deep(s, q="what about the invoice?"):
    r = s.c.post(s.url("/asks"), json={"request": q, "kind": "question", "depth": "deep"}, headers=H)
    aid = r.json()["id"]
    a = s.wait(aid)
    assert a["state"] == "partial" and a["stopped"] and a["confirm"], a["state"]
    return aid, a


@pytest.mark.ai_first
@pytest.mark.parametrize("text", ["ok not yet", "ok forget it", "thanks", "ok thanks", "ok got it", "ok leave it"])
def test_a_negation_or_thanks_typed_at_a_waiting_card_reads_nothing_and_asks_nothing(site, text):
    """r5-fixed-a-9: these became "what about the invoice? (follow-up: ok not yet)", a duplicate question with a
    card of its own; "ok thanks" pressed Start and paid for the whole read."""
    s = site(ASK_AI_FIRST=True)
    aid, a = _deep(s)
    n0 = len(s.provider.requests)
    j = s.post(aid, "/refine", {"text": text, "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "said" and j["reply"] == web.NOT_STARTED and not j.get("started")
    b = s.get(aid)
    assert b["confirm"] and b["stopped"] and len(s.provider.requests) == n0
    assert [e["state"] for e in b["chat"]] == ["said"]


# ---------------------------------------------------------------------------------------------- r5-product-3
def _answered(s, q="emails from Rhea Castellan"):
    aid = s.ask(q).json()["id"]
    a = s.wait(aid)
    assert a["state"] == "done" and not a.get("confirm"), a["state"]
    return aid, a


@pytest.mark.ai_first
@pytest.mark.parametrize("text", ["yes go ahead", "go ahead", "start reading", "yes please"])
def test_yes_after_another_question_presses_the_waiting_card(site, text):
    """r5-product-3: "yes go ahead" typed under a later answer became a new AI question "yes go ahead" with its own
    card, while the first card kept waiting."""
    s = site(ASK_AI_FIRST=True)
    first, _ = _deep(s)
    aid, a = _answered(s)
    j = s.post(aid, "/refine", {"text": text, "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "said" and j.get("started") is True and j.get("ask") == first, j
    assert "what about the invoice?" in j["reply"]
    b = s.wait(first, states={"done", "failed"})
    assert not b["confirm"] and not b["stopped"]
    assert [e["state"] for e in s.get(aid)["chat"]] == ["said"]           # no new question
    assert all(x["id"] in (first, aid) for x in s.c.get(s.url("/asks")).json().get("asks", []))


@pytest.mark.ai_first
def test_yes_with_no_card_waiting_is_a_reply_to_the_answer_as_before(site):
    """The trap: with no card waiting, "yes go ahead" after an answer that offered something is still a reply to
    it (never "nothing to start")."""
    s = site(ASK_AI_FIRST=True)
    aid, a = _answered(s)
    j = s.post(aid, "/refine", {"text": "yes go ahead", "base_v": a["current_v"], "open": True}).json()
    assert not j.get("ask") and not j.get("started") and "Started reading" not in str(j.get("reply") or "")


@pytest.mark.ai_first
@pytest.mark.parametrize("text", ["ok", "ok thanks", "sure", "ok I read it"])
def test_an_ok_after_another_answer_never_presses_an_older_card(site, text):
    s = site(ASK_AI_FIRST=True)
    first, _ = _deep(s)
    aid, a = _answered(s)
    j = s.post(aid, "/refine", {"text": text, "base_v": a["current_v"], "open": True}).json()
    assert not j.get("ask") and not j.get("started")
    b = s.get(first)
    assert b["confirm"] and b["stopped"]


def test_the_page_follows_the_question_whose_card_was_started():
    from test_ask_agent_product import APP_JS
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index("    async follow(info, text) {")
    body = js[i:js.index("\n    },\n", i)]
    assert "r.ask !== info.aid" in body and "this.info.get(r.ask)" in body and "await this.reload(other)" in body


# ---------------------------------------------------------------------------------------------- r5-fixed-b-4
LEADING = [("excel of all placements in 2024", "table", "xlsx"), ("pdf of emails from Rhea in May", "mails", "pdf"),
           ("spreadsheet of all submissions this year", "table", "xlsx"),
           ("pdf of the placements in 2024", "table", "pdf"), ("excel sheet of placements in 2024", "table", "xlsx"),
           ("excel report of placements by client", "table", "xlsx"), ("excel of emails from Rhea", "mails", "xlsx"),
           ("need excel of candidates submitted in 2024", "table", "xlsx"),
           ("excel export of emails from Rhea", "mails", "xlsx"), ("csv of emails from Kavya in 2024", "mails", "csv"),
           ("excel: placements in 2024", "table", "xlsx"), ("pdf: the offer letter", "answer", None),
           # a document a person sends, or a kind of file: never the answer's format
           ("pdf of the offer letter", "answer", None), ("pdf of the offer letter", "mails", None),
           ("pdf of Rhea's resume", "answer", None), ("pdf of Rhea’s resume", "table", None),
           ("pdf of her résumé", "answer", None), ("pdf of the signed SOW", "mails", None),
           ("pdf of the invoice from Bluepeak", "mails", None), ("emails with a pdf", "mails", None),
           ("emails from Marcus with a pdf", "mails", None), ("text of the email from Rhea", "answer", None),
           ("pdf of the offer letter", "files", None), ("excel files we sent to ben", "files", None)]


@pytest.mark.parametrize("text,route,fmt", LEADING)
def test_a_request_that_opens_with_the_format_downloads_it(text, route, fmt):
    """r5-fixed-b-4: after r4-product-5, "excel of all placements in 2024" downloaded nothing (the format was neither
    last nor said as "as/in a X"); "an excel with …" did, so it hung on an article."""
    assert askchat.wants_for(text, route) == fmt


@pytest.mark.skipif(_NODE, reason="needs node")
def test_the_page_reads_a_leading_format_as_the_server_does():
    cases = [(t, r) for t, r, _ in LEADING]
    want = [askchat.wants_for(t, r) for t, r in cases]
    assert want == [f for _, _, f in LEADING]
    assert _js_want(cases) == want


# ---------------------------------------------------------------------------------------------- r5-product-4
HEADLINES = [
    ("is:unanswered", 133, "133 emails that we have not replied to."),
    # after: on a month's last day with no before: keeps its own day (round 5: only a whole-month window moves on)
    ("is:unanswered after:2024‑02‑29 has:attachment -from:acmetalent.test", 133,
     "133 emails since 2024-02-29 that we have not replied to, with attachments, not from acmetalent.test."),
    ("from:(rhea@bluepeak.test OR ravi@northwind.test) after:2024-04-30 before:2024-06-01", 12,
     "12 emails from 2024-05-01 to 2024-05-31 from rhea@bluepeak.test or ravi@northwind.test."),
    ("is:received after:2023-12-31 before:2025-01-01 placement", 40,
     "40 emails we received in 2024 that mention “placement”."),
    ("to:kavya@contoso.test is:sent", 7, "7 emails we sent to kavya@contoso.test."),
    ("from:rhea@bluepeak.test", 1, "1 email from rhea@bluepeak.test."),
    ("", 5, "5 emails."),
]


@pytest.mark.parametrize("query,n,want", HEADLINES)
def test_a_list_the_ai_showed_is_led_by_what_it_is(query, n, want):
    assert askjob.list_headline(n, query) == want


def test_a_list_cut_to_the_newest_says_so():
    assert askjob.list_headline(30000, "is:received", cut=True).endswith(f"The newest {mails.MAX_MAILS:,} are listed.")


def _shows(query):
    def agent(req):
        if not _steps(req):
            return _step("count", query=query)
        return {"step": "show_emails", "query": query}
    return agent


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_show_emails_answer_gets_a_full_headline(indexed_small, ask_runner):
    """r5-product-4: "emails about java with attachments" ended with show_emails and no words: the chat showed only
    "N emails." Now it says what the list is; the line is the program's, never the AI's words (own_text)."""
    query = "java has:attachment"
    _, ask_dir = ask_runner(indexed_small, "emails about java with attachments",
                            _Lookup(indexed_small.truth, agent=_shows(query)))
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        n = ans["count"]
        assert n > 0 and ans["listed"] and not ans["own_text"]
        noun = "email" if n == 1 else "emails"
        assert ans["text"] == f"{n:,} {noun} that mention “java”, with attachments.", ans["text"]


# ---------------------------------------------------------------------------------------------- r5-product-5
def _held_column(indexed_small, ask_runner, monkeypatch):
    prov = fake_ai.OracleProvider(indexed_small.truth)
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov)
    with AskStore(ask_dir) as st:
        # as the table's "add a column" does (app._apply_ops): the column at once, its reading as tasks
        cur = st.current_v()
        ops = table.validate_ops([{"op": "add_field", "field": "work_authorization", "label": "Visa status"}],
                                 table.columns(st, cur))
        local, _ = table.split_ops(ops)
        if local:
            table.apply_local(st, cur, local, origin="user")
        for t in refine.followup(ops, st.plan(), st.get("searched") or {}):
            st.add_task(t["kind"], [], [], t.get("payload") or {}, int(t.get("priority") or 0))
    monkeypatch.setattr(askjob, "BIG_READ_MIN", 1)
    monkeypatch.setattr(askjob, "BIG_READ_CONVS", 1)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    return prov, ask_dir


def _visa_cells(st) -> list[dict]:
    v = st.current_v()
    key = next(c["key"] for c in table.columns(st, v) if c.get("field") == "work_authorization")
    rows = table.materialize(st, v, "answer")["rows"]
    assert rows
    return [r["cells"][key] for r in rows]


@pytest.mark.ai_first
def test_a_column_waiting_for_start_says_so_then_reading(indexed_small, ask_runner, monkeypatch):
    """r5-product-5: every cell of a column waiting for Start said "Reading…" beside a card saying nothing is read
    until Start. Now "Waiting for Start" (never "Not stated", r4-product-3), "Reading…" once Start is pressed, and
    "Not read yet" when it is stopped after Start."""
    _, ask_dir = _held_column(indexed_small, ask_runner, monkeypatch)
    with AskStore(ask_dir) as st:
        assert st.get("stopped") and not st.get("confirmed")
        cells = _visa_cells(st)
        assert {c["v"] for c in cells} == {table.WAITING} and {c["flag"] for c in cells} == {"pending"}
        # Start reading (sessions.continue_ask): its tasks pending, the cells "Reading…"
        st.put("stopped", False)
        st.put("confirmed", True)
        st.release_held()
        cells = _visa_cells(st)
        assert {c["v"] for c in cells} == {table.READING}
        # Stop after Start (sessions._hold): nothing read, the button says Continue
        st.put("stopped", True)
        st.hold_pending(("extract",))
        cells = _visa_cells(st)
        assert {c["v"] for c in cells} == {table.NOT_READ_YET} and table.NOT_STATED not in {c["v"] for c in cells}
