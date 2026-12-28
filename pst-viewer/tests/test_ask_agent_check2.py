"""The lookup's answer checker, round 2 (askagent.Check, review, finish, the repair note, the cites).

Both directions again, each with a table of cases: a correct answer survives (a follow-up that reworks the earlier,
already checked answer; head()'s own facts whatever their order; a company named by its domain; a period the
lookup searched; a total of the emails read; a heading of plain words; an average of the cited emails' rates), and
an invented or misplaced value is caught (a rate cited to the email of another person, even after the repair; a
number of emails said to be a number of candidates, bold or not; a name mixed from two candidates; "95 C2C"; a bare
"Yes." left over a dropped premise). Synthetic names only."""

from __future__ import annotations

import re
from datetime import date

import pytest

import fake_ai
from pstviewer import askagent, indexdb

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair

TODAY = date(2024, 7, 1)

# The synthetic mailbox's own emails (tests/synth.py), as the tools print them
KAVYA = ("#24 | 2024-06-04 09:00 | From: Ivy Lockridge <ivy@quillonpartners.test> | To: Dana Whitfield "
         "<dana@acmetalent.test> | Subject: RE: Submission - Kavya Raghunathan - Java\nHi Dana, Good news: Kavya "
         "Raghunathan has joined Northwind Bank on 06/03/2024. Billing through Quillon Partners at $66/hr C2C.")
SANJAY = ("#36 | 2024-05-21 09:00 | From: Selma Brightman <selma@larkspurtech.test> | To: Dana Whitfield "
          "<dana@acmetalent.test> | Subject: RE: Submission - Sanjay Brightwater - Java\nHi Dana, Good news: Sanjay "
          "Brightwater has joined Northwind Bank on 05/20/2024. Billing through Larkspur Tech at $69/hr C2C.")
BLUEPEAK = ("#98 | 2024-06-03 09:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield "
            "<dana@acmetalent.test> | Subject: Start date confirmed - Northwind Bank via Bluepeak Systems\n"
            "Arjun Castellano - start date confirmed for 06/10/2024 - rate $68/hr C2C.\n"
            "Sofia Delacroix - start date confirmed for 06/17/2024 - rate $72/hr C2C.")
STARTS = ("#112 | 2024-03-12 10:00 | From: Tariq Benhamou <tariq@quillonpartners.test> | To: Dana Whitfield "
          "<dana@acmetalent.test> | Subject: RE: Submission - Sneha Venkatram - Java\nSneha Venkatram onboarded at "
          "Northwind Bank on 03/11/2024.\n\n"
          "#27 | 2024-03-19 09:10 | From: Owen Partridge <owen@bluepeak.test> | To: Dana Whitfield "
          "<dana@acmetalent.test> | Subject: Onboarding confirmation - Northwind Bank\nRohan Talwarkar has joined "
          "Northwind Bank on 03/18/2024 through Bluepeak Systems at $70/hr C2C.")
STATS = {"n_items": 216, "date_from": "2023-01-09", "date_to": "2024-06-30", "own_domains": ["acmetalent.test"],
         "tz_min": 0}


def _check(question: str, *results: str, earlier: str = "", hint: str = "", stats: dict | None = None):
    c = askagent.Check()
    c.add(question, asked=True)
    c.add(askagent.head(question, TODAY, "Dana Whitfield <dana@acmetalent.test>", STATS if stats is None else stats,
                        earlier, hint), asked=True)
    for r in results:
        c.add(r)
    return c


def _act(answer, **kw):
    return {"tool": "answer", "answer": answer, "columns": None, "rows": None, "emails_query": None, "file": None,
            **kw}


def _box(session, paid=True):
    size = askagent.sizes(True, 16000, 6000) if paid else askagent.sizes(False, 6500, 1800)
    return askagent.Mailbox(indexdb.open_mail(session.dir), size, today=TODAY)


def _run(box, prov, question, earlier="", hint=""):
    head = askagent.head(question, TODAY, "dana@acmetalent.test", box.stats(), earlier, hint)
    return askagent.run(prov.chat, box, question=question, head_text=head, steps=[], save=lambda st: None,
                        label=lambda _: None, checkpoint=lambda: None)


def _scripted(*actions):
    """Each action in turn, then the last one again (a model that repeats its answer after the repair note)."""
    last = actions[-1]

    class Again:
        def chat(self, req):
            return fake_ai.chat_result(last, req)
    return fake_ai.ScriptedProvider([lambda req, a=a: fake_ai.chat_result(a, req) for a in actions], fallback=Again())


def _notes(prov) -> list[str]:
    return [ln for r in prov.requests for ln in r.user.split("\n") if ln.startswith("APP NOTE: ")]


# ------------------------------------------------------- r2-merge-1, r2-ai-pov-4, r2-fixed-a-1, r2-fixed-b-1
EARLIER = ("Q: Who joined Northwind Bank in May and June 2024?\n"
           "A: Kavya Raghunathan joined Northwind Bank on 2024-06-03 at $66/hr C2C through Quillon Partners [#24]. "
           "Sanjay Brightwater joined on 2024-05-20 at $69/hr C2C through Larkspur Tech [#36].")
# askjob.earlier_answer's rows: the row's cites after the closing "|"
EARLIER_ROWS = ("Q: the two newest java submissions, with rates?\nA: Here they are [#96].\n"
                "| Candidate | Date | Rate |\n| Arjun Castellano | 2024-05-06 | $68/hr | [#96]\n"
                "| Sofia Delacroix | 2024-05-08 | $72/hr | [#97]")
REWORK_KEPT = [
    ("put that in a table", EARLIER, "| Kavya Raghunathan | 2024-06-03 | $66/hr C2C | Quillon Partners [#24] |"),
    ("shorter", EARLIER, "Kavya Raghunathan joined on June 3, 2024 at **$66/hr** [#24]."),
    ("and Sanjay?", EARLIER, "Sanjay Brightwater joined on 05/20/2024 at $69/hr C2C [#36]."),
    ("and the second one, what was the rate?", EARLIER_ROWS,
     "The second one is **Sofia Delacroix**, submitted on 2024-05-08 at **$72/hr** [#97]."),
    ("which came first?", EARLIER_ROWS, "Arjun Castellano came first, on 2024-05-06 [#96]."),
    # a count carried over, and the period it was said of
    ("as a table", "Q: How many emails did we get in March 2024?\nA: We received **20** emails from 2024-03-01 to "
                   "2024-03-31.", "| March 2024 (2024-03-01 to 2024-03-31) | 20 emails |"),
]
REWORK_CAUGHT = [
    # the rates swapped between the two people: each is the other email's (finish leaves them out)
    ("put that in a table", EARLIER, "Kavya Raghunathan joined at $69/hr C2C [#24].", "$69 (in #36, not in #24)"),
    ("put that in a table", EARLIER, "Sanjay Brightwater joined on 2024-06-03 [#36].",
     "2024-06-03 (in #24, not in #36)"),
    # a value the earlier answer never gave
    ("and her rate?", EARLIER, "Kavya Raghunathan's rate is $76/hr [#24].", "$76"),
    ("and her phone?", EARLIER, "Kavya Raghunathan's phone is (201) 555-0177 [#24].", "(201) 555-0177"),
]


@pytest.mark.parametrize("question, earlier, said", REWORK_KEPT, ids=[c[2][:40] for c in REWORK_KEPT])
def test_a_rework_keeps_the_earlier_answers_checked_values(question, earlier, said):
    c = _check(question, earlier=earlier)
    assert c.unsupported(said) == [] and c.misplaced(said) == []


@pytest.mark.parametrize("question, earlier, said, bad", REWORK_CAUGHT, ids=[c[3] for c in REWORK_CAUGHT])
def test_a_rework_that_changes_a_value_is_still_caught(question, earlier, said, bad):
    c = _check(question, earlier=earlier)
    assert bad in c.unsupported(said) + c.misplaced(said)


NEVER_EVIDENCE = [
    # the earlier question's own value: the user typed it
    ("Q: Did Bluepeak confirm $90/hr for Arjun Castellano?\nA: Arjun Castellano's rate is $68/hr C2C [#98].",
     "Arjun Castellano's rate is $90/hr [#98].", "$90"),
    # a value the earlier answer denied ("not $90/hr"): the user's, said not to be so
    ("Q: Did Bluepeak confirm $90/hr for Arjun?\nA: No, Arjun Castellano's rate is $68/hr C2C, not $90/hr [#98].",
     "Arjun Castellano's rate is $90/hr [#98].", "$90"),
    # a draft the user asked for keeps the user's values uncited: they are not facts
    ("Q: Draft a reply to Rhea offering $80/hr for Arjun.\nA: Hi Rhea, we can offer $80/hr for Arjun Castellano. "
     "Regards, Dana.", "Bluepeak agreed to $80/hr for Arjun Castellano [#98].", "$80"),
    # a date the earlier question typed, said as a period's start there: never an event's date here
    ("Q: Who joined since 2024-03-01?\nA: Since 2024-03-01, Rohan Talwarkar joined Northwind Bank [#27].",
     "Rohan Talwarkar joined Northwind Bank on 2024-03-01 [#27].", "2024-03-01"),
    # an answer of another route ([1]-style cites): not this checker's
    ("Q: Who joined?\nA: Rohan Talwarkar joined on 2024-03-02 at $71/hr [1].",
     "Rohan Talwarkar joined on 2024-03-02 [#27].", "2024-03-02"),
    # the ends of a period said there (a lookup's own bounds): never an event's date here
    ("Q: How many emails did we get in March 2024?\nA: We received 20 emails from 2024-03-01 to 2024-03-31.",
     "Rohan Talwarkar joined Northwind Bank on 2024-03-31 [#27].", "2024-03-31"),
    # the answer cut short at the end (askjob marks the cut: askagent.CUT_SHORT): "$7" of "$70/hr" is no value
    ("Q: Who joined?\nA: Rohan Talwarkar joined Northwind Bank on 03/18/2024 at $7 " + askagent.CUT_SHORT,
     "Rohan Talwarkar's rate is $7/hr [#27].", "$7"),
]


@pytest.mark.parametrize("earlier, said, bad", NEVER_EVIDENCE, ids=[c[2] for c in NEVER_EVIDENCE])
def test_what_the_earlier_answer_did_not_check_is_no_evidence(earlier, said, bad):
    c = _check("and so?", earlier=earlier)
    assert bad in c.unsupported(said)


def test_a_rework_with_no_lookup_keeps_its_table_whole(indexed_small):
    """r2-ai-pov-4, r2-merge-1: 'put that in a table' after a checked answer: one request, every cell kept."""
    answer = ("| Candidate | Joined | Rate | Vendor |\n|---|---|---|---|\n"
              "| Kavya Raghunathan | 2024‑06‑03 | $66/hr C2C | Quillon Partners 【#24】 |\n"
              "| Sanjay Brightwater | 2024‑05‑20 | $69/hr C2C | Larkspur Tech 【#36】 |")
    for paid in (False, True):
        box = _box(indexed_small, paid)
        box.ids |= {24, 36}                 # askjob seeds the earlier answer's ids
        prov = _scripted({"content": answer})
        final = _run(box, prov, "put that in a table", earlier=EARLIER)
        assert len(prov.requests) == 1 and final.dropped == 0
        assert final.rows == [(["Kavya Raghunathan", "2024-06-03", "$66/hr C2C", "Quillon Partners"], [24]),
                              (["Sanjay Brightwater", "2024-05-20", "$69/hr C2C", "Larkspur Tech"], [36])]


def test_a_follow_up_on_the_earlier_rows_keeps_its_rate(indexed_small):
    """r2-fixed-b-1, r2-fixed-a-1: 'and the second one, what was the rate?' answered from the earlier rows."""
    box = _box(indexed_small)
    box.ids |= {96, 97}
    said = "The second one is **Sofia Delacroix**, submitted on 2024-05-08 at **$72/hr** [#97]."
    prov = _scripted({"content": said})
    final = _run(box, prov, "and the second one, what was the rate?", earlier=EARLIER_ROWS)
    assert final.text == "The second one is **Sofia Delacroix**, submitted on 2024-05-08 at **$72/hr** [1]."
    assert final.sources == [97] and len(prov.requests) == 1


# ------------------------------------------------------- r2-ai-pov-7, r2-merge-4, r2-fixed-a-2, r2-fixed-b-3
def test_head_facts_are_evidence_whatever_lines_head_has(indexed_small):
    """'Our company:' ended the facts: the mailbox's own size became typed text. Built from the real stats."""
    stats = _box(indexed_small).stats()
    assert stats["own_domains"] == ["acmetalent.test"]
    q = "How many emails are in this mailbox and what dates do they cover?"
    head = askagent.head(q, TODAY, "dana@acmetalent.test", stats, EARLIER, "after:2024-03-01 before:2024-04-01")
    facts, typed, _ = askagent._head_parts(head)
    for line in ("Today: ", "Mailbox owner (", "Our company: ", "Mailbox: ", "Dates and times are "):
        assert line in facts and line not in typed
    assert "A search that may find it" in typed and "A search" not in facts and "Q: Who joined" in typed
    n = stats["n_items"]
    said = f"The mailbox holds **{n} emails**, sent from **2023‑01‑09** to **2024‑06‑30**."
    c = askagent.Check()
    c.add(q, asked=True)
    c.add(head, asked=True)
    assert c.unsupported(askagent._norm_cites(said)) == []
    # a new fact line, and the lines in another order: still facts; a typed date is still not one
    lines = head.split("\n")
    shuffled = "\n".join([lines[3], "Sent folder: 40 emails.", lines[0], lines[2], lines[1], *lines[4:]])
    facts, typed, _ = askagent._head_parts(shuffled)
    assert "Sent folder: 40 emails." in facts and "Mailbox: " in facts and "Today: " in facts
    assert "2024-03-01" not in facts


def test_the_mailbox_size_answered_from_the_head_is_kept(indexed_small):
    box = _box(indexed_small, paid=False)
    n = box.stats()["n_items"]
    prov = _scripted({"content": f"The mailbox holds **{n} emails**, sent from **2023‑01‑09** to **2024‑06‑30**."})
    final = _run(box, prov, "How many emails are in this mailbox and what dates do they cover?")
    assert final.text == f"The mailbox holds **{n} emails**, sent from **2023-01-09** to **2024-06-30**."
    assert final.dropped == 0 and len(prov.requests) == 1


# ------------------------------------------------------------------------------------------------ r2-ai-pov-2
DOMAINS = ("Total: 53 emails.\nBy sender domain:\n4  northwindbank.test\n4  larkspurtech.test\n"
           "3  contosohealth.test\n2  quillonpartners.test\n19  acmetalent.test (our company)")
COMPANY_KEPT = ["Northwind Bank and Larkspur Tech sent the most requirement emails, 4 each.",
                "**Larkspur Tech** sent 4.", "Northwind Bank's 4 emails were the most.",
                "Contoso Health sent 3.", "Quillon Partners sent 2.", "Northwind Bank Inc. sent 4."]
COMPANY_CAUGHT = [("Acme Data sent 4.", "Acme Data"), ("Larkspur Technologies sent 4.", "Larkspur Technologies"),
                  ("Bank Tech sent 4.", "Bank Tech"), ("Northwind Capital sent 4.", "Northwind Capital"),
                  ("Kestrel Bank sent 4.", "Kestrel Bank")]


def test_a_company_named_by_its_domain_is_shown():
    c = _check("Which client or vendor sent us the most requirements?", DOMAINS)
    assert [s for s in COMPANY_KEPT if c.unsupported(s)] == []
    assert [(s, b) for s, b in COMPANY_CAUGHT if b not in c.unsupported(s)] == []


def test_a_company_named_by_its_domain_survives_the_run(indexed_small):
    said = "**Northwind Bank** and **Larkspur Tech** sent the most requirement emails."
    prov = _scripted({"step": "count", "query": "is:received", "group_by": "sender_domain"}, {"content": said})
    final = _run(_box(indexed_small, paid=False), prov, "Which client or vendor sent us the most?")
    assert final.text == said and final.dropped == 0 and len(prov.requests) == 2


# ------------------------------------------------------------------------------------- r2-ai-pov-5, r2-merge-9
MISPLACED = [
    # (the answer, what finish keeps (None: left out), the hint for the repair)
    ("Kavya Raghunathan joined Northwind Bank on 2024-06-03 at **$69/hr C2C** [#24].", None,
     "$69 (in #36, not in #24)"),
    ("Kavya Raghunathan joined Northwind Bank on **2024-05-20** [#24].", None, "2024-05-20 (in #36, not in #24)"),
    # a comparison: the other person's date has no cite of its own here, so it is not cited to #24
    ("Kavya Raghunathan joined on 2024-06-03 [#24], two weeks after Sanjay Brightwater's 2024-05-20.",
     "Kavya Raghunathan joined on 2024-06-03 [1], two weeks after Sanjay Brightwater's 2024-05-20.", None),
    # each value with its own cite
    ("Kavya joined at $66/hr [#24] and Sanjay at $69/hr [#36].", "Kavya joined at $66/hr [1] and Sanjay at $69/hr [2].",
     None),
    ("Kavya Raghunathan joined Northwind Bank on 2024-06-03 at $66/hr C2C [#24].",
     "Kavya Raghunathan joined Northwind Bank on 2024-06-03 at $66/hr C2C [1].", None),
]


@pytest.mark.parametrize("said, kept, hint", MISPLACED, ids=[c[0][:50] for c in MISPLACED])
def test_a_value_cited_to_the_wrong_email(indexed_small, said, kept, hint):
    c = _check("When and at what rate did Kavya join?", KAVYA, SANJAY)
    assert askagent.review(_act(said), c) == ([hint] if hint else [])
    box = _box(indexed_small)
    box.ids |= {24, 36}
    final = askagent.finish(_act(said), box, c, steps=2)
    assert final.text == (kept or "") and final.dropped == (0 if kept else 1)


def test_a_value_from_another_email_is_cited_to_it_when_the_cited_one_says_none_of_its_kind(indexed_small):
    """The cited reply says no phone; the submission shows it: its cite is added, the fact kept."""
    reply = ("#25 | 2024-06-05 09:00 | From: Ivy Lockridge <ivy@quillonpartners.test> | To: Dana Whitfield "
             "<dana@acmetalent.test> | Subject: RE: Kavya\nThanks, noted.")
    phone = ("#23 | 2024-06-02 09:00 | From: Ivy Lockridge <ivy@quillonpartners.test> | To: Dana Whitfield "
             "<dana@acmetalent.test> | Subject: Submission - Kavya Raghunathan\nHer cell: (732) 555-0136.")
    c = _check("What is Kavya's phone?", reply, phone)
    box = _box(indexed_small)
    box.ids |= {23, 25}
    final = askagent.finish(_act("Kavya Raghunathan's cell is (732) 555-0136 [#25]."), box, c, steps=2)
    assert final.text == "Kavya Raghunathan's cell is (732) 555-0136 [1][2]." and final.sources == [23, 25]


def test_the_repair_note_says_what_to_do_with_each_kind():
    step = {"draft": True, "answer": "x", "bad": ["$69 (in #36, not in #24)", "Mahesh Patel",
                                                  "26 candidates (an email count)"]}
    note = askagent._draft_lines(step)[-1]
    assert note.startswith("APP NOTE: no RESULT shows these values of the draft: \"Mahesh Patel\".")
    assert '"$69" is in #36, not in #24' in note and "no RESULT shows these values of the draft: \"$69" not in note
    # r3-fixed-a-1: never "or cite the email that shows the value" alone (another candidate's email would do)
    assert "write what the cited email says; cite the email that shows the value only when it is about the same " \
           "person or thing as your sentence, else leave the value out" in note
    assert '"26 candidates"' in note and "count counts emails" in note


def test_a_misplaced_rate_repeated_after_the_repair_is_left_out(indexed_small):
    """r2-ai-pov-5: the wrong rate, cited to an email that says another, passed after the one repair."""
    said = {"content": "Kavya Raghunathan joined Northwind Bank on 2024‑06‑03 at **$69/hr C2C** 【#24】."}
    prov = _scripted({"step": "search", "query": "joined northwind", "order": "newest"}, said)
    final = _run(_box(indexed_small), prov, "What rate did Kavya Raghunathan join Northwind at?")
    assert any(re.search(r'"\$69" is in #(?:36|89), not in #24', n) for n in _notes(prov))      # both are other people's, at $69
    assert "$69" not in final.text and final.dropped == 1


# ------------------------------------------------------------------------------------------------ r2-merge-3
def test_the_newest_emails_a_page_shows_are_a_count(indexed_small):
    box = _box(indexed_small, paid=False)
    out = box.run({"tool": "search", "query": "java", "order": "newest"})
    m = re.match(r"([\d,]+) emails match\. Showing 1-(\d+), the newest first\.", out)
    assert m
    total, shown = m.group(1), m.group(2)
    c = _check("show me the latest java emails", out)
    for said in (f"Here are the {shown} newest emails (of {total}) about Java:", f"The {shown} newest of {total} emails.",
                 f"These are the {shown} newest emails about Java, of {total}."):
        assert c.unsupported(said) == [], said
    assert c.unsupported(f"Here are the {int(shown) + 1} newest emails:") != []
    later = box.run({"tool": "search", "query": "java", "order": "newest", "page": 2})
    c.add(later)
    assert c.unsupported(f"The emails {int(shown) + 1} to {2 * int(shown)} are older.") == []


# ------------------------------------------------------------------------------------------------ r2-merge-6
def test_a_file_read_in_parts_is_its_emails_text():
    search = ("2 emails match.\n#21 | 2024-05-01 | From: Ivy Lockridge <ivy@quillon.test> | To: Dana Lee "
              "<dana@acme.test> | Subject: Submission - Kavya Rao | Att: @7 Kavya_Rao_Resume.pdf | “Resume attached.”")
    read = ("#23 | 2024-05-06 15:00 | From: Ivy Lockridge <ivy@quillon.test> | To: Dana Lee <dana@acme.test> | "
            "Subject: RE: Submission - Kavya Rao - Java\nHi Dana, Kavya Rao's rate is $72/hr C2C. Cell: (732) 555-0136.")
    part = ("@7 Kavya_Rao_Resume.pdf (attached to #21), part 1 of 2:\nKAVYA RAO\nJava Developer | (732) 555-0136 | "
            "Rate $72/hr\n[part 1 of 2: read_file id=7 part=2 goes on]")
    c = _check("What is Kavya Rao's phone and rate, per her resume?", search, read, part)
    assert c.by_id[21]["phones"] == {"+17325550136"} and c.att_of[7] == 21
    for said in ("Kavya Rao's phone is (732) 555-0136 and her rate is $72/hr [#21].",
                 "Kavya Rao's phone is (732) 555-0136 [@7]."):
        assert askagent.review(_act(said), c) == []
    assert askagent._FILE_HEAD.match(part).groups() == ("7", "21")


def test_an_attached_email_cited_by_its_file_id():
    """[@30] is the email inside the file: its values are that email's, not the forwarding one's."""
    row = ("#91 | 2024-01-30 | From: Marcus Tillery <marcus@acmetalent.test> | To: Dana Whitfield "
           "<dana@acmetalent.test> | Subject: FW: Hugo Brandvold has joined | Att: @30 Hugo.msg (attached email: "
           "read_file opens it) | “Dana, forwarding Quillon's confirmation for Hugo (attached).”")
    inner = ("@30 Hugo.msg is an attached email:\n#140 | 2024-01-29 10:00 | From: Tariq Benhamou "
             "<tariq@quillonpartners.test> | To: Marcus Tillery <marcus@acmetalent.test> | Subject: Hugo Brandvold "
             "has joined\nHugo Brandvold has joined Tailspin Retail on 01/29/2024 at $71/hr C2C.")
    c = _check("When did Hugo join?", row, inner, KAVYA)
    said = "Hugo Brandvold joined Tailspin Retail on 01/29/2024 at $71/hr [@30]."
    assert c.att_of[30] == 140 and c.misplaced(said) == [] and c.recite(said) == said
    assert c.misplaced("Hugo Brandvold joined at $66/hr [@30].") == ["$66 (in #24, not in #140)"]


# ------------------------------------------------------------------------------------------------ r2-merge-5
def test_a_period_the_lookup_searched_may_be_said_but_is_no_event_date():
    count = "Total: 20 emails."
    c = _check("How many emails did we get in March 2024?")
    c.add(count, query="is:received after:2024-03-01 before:2024-04-01")
    kept = ["We received **20** emails from 2024-03-01 to 2024-03-31.",
            "Between March 1 and March 31, 2024 we received **20** emails.",
            "We received 20 emails (2024-03-01 to 2024-03-31)."]
    assert [s for s in kept if c.unsupported(s)] == []
    # never an event's date: the AI chose it, no email says it
    assert c.unsupported("The offer was signed on 2024-03-31.") == ["2024-03-31"]
    assert c.unsupported("We received 20 emails from 2024-03-01 to 2024-03-30.") == ["2024-03-30"]
    # the search the question was first read as (head's hint), and this week from Today
    c = _check("How many emails did we get in March 2024?", count, hint="is:received after:2024-03-01 before:2024-04-01")
    assert c.unsupported("We received **20** emails from 2024-03-01 to 2024-03-31.") == []
    c = _check("How many emails did we get this week?")
    c.add("Total: 1 emails.", query="is:received after:2024-06-24 before:2024-07-01")
    assert c.unsupported("From 2024-06-24 to 2024-06-30 we received **1** email.") == []
    assert askagent._filter_days("year:2024 on:2024-02-14 newer_than:7d", TODAY) >= {
        (2024, 1, 1), (2024, 12, 31), (2024, 2, 14), (2024, 6, 24)}


# ------------------------------------------------------------------------------------------------ r2-merge-8
def test_the_emails_read_over_several_reads_are_counted_together(indexed_small):
    box = _box(indexed_small, paid=False)
    q = "How many candidates did Quillon place with us in 2024?"
    found = box.run({"tool": "search", "query": "from:quillonpartners joined year:2024"})
    ids = [int(i) for i in re.findall(r"^#(\d+) \|", found, re.M)][:4]
    assert len(ids) == 4
    c = _check(q, found)
    c.add(box.run({"tool": "read", "ids": ids[:2]}))
    c.add(box.run({"tool": "read", "ids": ids[2:]}))
    assert {2.0, 4.0} <= c.read_sizes
    for said in ("I read 4 emails: Quillon placed 4 candidates in 2024.",
                 "Quillon placed 4 candidates in 2024 (from the 4 emails I read).",
                 "The 2 emails I read last say so."):
        assert c.unsupported(said) == [], said
    assert c.unsupported("I read 5 emails: Quillon placed 5 candidates.") != []


# ------------------------------------------------------------------------------------------------ r2-fixed-a-3
def test_a_bare_yes_goes_with_the_values_it_stood_on(indexed_small):
    c = _check("Grace's .NET requirement pays $95/hr and starts 2024-05-06, right?", BLUEPEAK)
    text, dropped = askagent._drop_unsupported("Yes. It pays **$95/hr** and starts **2024-05-06** [#98].", c)
    assert (text, dropped) == ("", 2)
    text, dropped = askagent._drop_unsupported(
        "Yes, that's right. Arjun Castellano starts on 06/10/2024 [#98]. He bills $95/hr [#98].", c)
    assert (text, dropped) == ("Arjun Castellano starts on 06/10/2024 [#98].", 2)
    # nothing left out: the yes stands; a "no one …" sentence is no bare answer
    assert askagent._drop_unsupported("Yes. Arjun Castellano starts on 06/10/2024 [#98].", c)[1] == 0
    assert askagent._drop_unsupported("No one replied. He bills $95/hr [#98].", c) == ("No one replied.", 1)


WRITES = [("Draft a reply to Grace offering $80/hr", True), ("Reply to Grace offering $80/hr", True),
          ("Can you write me a reply to Ravi offering $80/hr?", True), ("Send Ravi an email offering $80/hr", True),
          ("Make an offer of $80/hr to Ravi", True), ("Calculate 160 hours at $68/hr", True),
          ("Send me a draft reply to Ravi offering $80/hr", True),
          ("Send me Arjun Castellano's rate, I think Bluepeak confirmed $90/hr?", False),
          ("Make a list of candidates above $90/hr", False), ("Create a table of the rates, $90/hr or more", False),
          ("Write a summary of Kavya's emails", False), ("Forward me the $90/hr offer", False),
          ("Did Bluepeak confirm $90/hr?", False)]


@pytest.mark.parametrize("question, writes", WRITES, ids=[q for q, _ in WRITES])
def test_only_a_request_for_something_written_takes_the_users_values(question, writes):
    c = _check(question, BLUEPEAK)
    assert c.writes is writes
    if not writes:
        assert c.unsupported("Arjun Castellano's rate is $90/hr.") == ["$90"]


def test_a_line_of_the_earlier_answer_never_makes_this_question_a_draft():
    earlier = "Q: what did Rhea ask?\nA: Rhea asked:\nSend the signed timesheet with $90/hr by Friday [#98]."
    assert _check("and Arjun's rate?", BLUEPEAK, earlier=earlier).writes is False


# ------------------------------------------------------------------------------------------------ r2-fixed-a-4
HEADINGS_KEPT = ["Bottom Line", "Big Picture", "Red Flags", "Fine Print", "Headcount Trends", "Weekly Digest",
                 "Bench Strength", "Short Answer", "Quick Facts", "Key Highlights", "Rate Card", "Open Issues"]
HEADINGS_CAUGHT = ["Mahesh Patel", "Rohan Venkatram", "Kavya Montbrun", "Greta Holloway"]


def test_a_heading_of_plain_words_is_no_name():
    c = _check("Summarise the onboarding news", STARTS, BLUEPEAK)
    assert [h for h in HEADINGS_KEPT if c.unsupported(h, loose=True)] == []
    assert [h for h in HEADINGS_CAUGHT if not c.unsupported(h, loose=True)] == []
    for label in ("**Bottom Line:** Two consultants joined Northwind Bank in March 2024 [#112][#27].",
                  "**Red Flags:** none in these emails.", "**Weekly Digest:** Sneha Venkatram onboarded [#112]."):
        assert c.unsupported(label) == [], label
    text, dropped = askagent._drop_unsupported(
        "## Short Answer\nTwo consultants joined in March 2024 [#112][#27].\n\n## Bottom Line\nRohan Talwarkar joined "
        "Northwind Bank on 03/18/2024 at $70/hr [#27].", c)
    assert dropped == 0 and "Rohan Talwarkar joined" in text


# ------------------------------------------------------------------------------------------------ r2-fixed-a-5
def test_an_average_of_the_cited_emails_rates():
    two = BLUEPEAK + "\n\n" + ("#107 | 2024-06-05 09:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana "
                               "Whitfield <dana@acmetalent.test> | Subject: Rate\nThe Guidewire role pays $80/hr C2C.")
    c = _check("What is the average rate Bluepeak confirmed?", two)
    assert c.unsupported("The average rate Bluepeak confirmed is **$70/hr** [#98].") == []
    one_each = ("#40 | 2024-02-01 09:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield "
                "<dana@acmetalent.test> | Subject: Rate\nRate $67/hr C2C.")
    other = ("#48 | 2024-03-01 09:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield "
             "<dana@acmetalent.test> | Subject: Rate\nRate $73/hr C2C.")
    c = _check("What is the average rate Bluepeak confirmed?", one_each, other)
    assert c.unsupported("The average rate is **$70/hr** [#40][#48].") == []
    assert c.unsupported("Together they bill **$140** an hour [#40][#48].") == []
    # never of emails it does not cite, never a value that is no mean of them
    assert c.unsupported("The average rate is **$70/hr** [#40].") == ["$70"]
    assert c.unsupported("The average rate is **$71/hr** [#40][#48].") == ["$71"]
    assert c.unsupported("The rate is **$70/hr** [#40][#48].") == ["$70"]


# ------------------------------------------------------------------------------------------------ r2-fixed-a-6
MIXED = ["Sofia Castellano starts on 06/10/2024 [#98].", "Arjun Delacroix starts on 06/17/2024 [#98].",
         "Sneha Talwarkar onboarded at Northwind Bank on 03/11/2024 [#112].",
         "Rohan Venkatram joined Northwind Bank on 03/18/2024 [#27]."]
WHOLE_NAMES = ["Arjun Castellano starts on 06/10/2024 [#98].", "Sofia Delacroix starts on 06/17/2024 [#98].",
               "Sneha Venkatram onboarded at Northwind Bank on 03/11/2024 [#112].",
               "Rohan Talwarkar joined Northwind Bank on 03/18/2024 [#27].",
               "Vendor Manager Selma Brightman confirmed it [#98].", "Account Manager Rhea Castellan wrote [#98].",
               "Bluepeak Systems placed Rohan Talwarkar [#27].", "Java consultant Sneha Venkatram joined Northwind Bank [#112]."]


def test_a_name_mixed_from_two_candidates_is_caught():
    c = _check("When do they start?", BLUEPEAK, STARTS, SANJAY)
    assert [s for s in MIXED if not c.unsupported(s)] == []
    assert [s for s in WHOLE_NAMES if c.unsupported(s)] == []


# ------------------------------------------------------------------------------------------------ r2-fixed-a-9
def test_a_rate_written_with_its_tax_term_is_an_amount(indexed_small):
    c = _check("What are their rates?", BLUEPEAK)
    assert c.unsupported("Arjun Castellano's rate is 95 C2C [#98].") == ["95 C2C"]
    assert c.unsupported("Arjun Castellano's rate is 68 C2C [#98].") == []
    assert c.unsupported("Arjun Castellano needs 2 W-2 forms [#98].") == []
    box = _box(indexed_small)
    box.ids.add(98)
    final = askagent.finish(_act("| Candidate | Bill Rate |\n|---|---|\n| Arjun Castellano [#98] | 68 C2C |\n"
                                 "| Sofia Delacroix [#98] | 95 C2C |"), box, c, steps=1)
    assert final.rows == [(["Arjun Castellano", "68 C2C"], [98]), (["Sofia Delacroix", ""], [98])]
    assert final.dropped == 1


# --------------------------------------------------------------------- r2-fixed-a-10, r2-fixed-b-13, r2-ai-pov-8
def _table(indexed_small, answer, *results, ids=(24, 36)):
    box = _box(indexed_small)
    box.ids |= set(ids)
    return askagent.finish(_act(answer), box, _check("Who joined, with rates?", *results), steps=1)


def test_a_source_column_written_with_commas_or_bare_ids(indexed_small):
    for src24, src36 in (("[#24], [#36]", "[#36]"), ("#24", "#36"), ("[#24]; [#36]", "#36")):
        final = _table(indexed_small, f"| Candidate | Rate | Source |\n|---|---|---|\n"
                                      f"| Kavya Raghunathan | $66/hr | {src24} |\n"
                                      f"| Sanjay Brightwater | $69/hr | {src36} |", KAVYA, SANJAY)
        assert final.columns == ["Candidate", "Rate"], src24
        assert [ids for _, ids in final.rows][1] == [36] and 24 in final.rows[0][1]
    # a "#4521" that is no email shown stays as written
    final = _table(indexed_small, "| Candidate | Ticket |\n|---|---|\n| Kavya Raghunathan [#24] | #4521 |", KAVYA)
    assert final.rows == [(["Kavya Raghunathan", "#4521"], [24])]


def test_a_column_whose_values_were_all_left_out_is_kept(indexed_small):
    final = _table(indexed_small, "| Candidate | Rate |\n|---|---|\n| Kavya Raghunathan | $987/hr [#24] |\n"
                                  "| Sanjay Brightwater | $988/hr [#36] |", KAVYA, SANJAY)
    assert final.columns == ["Candidate", "Rate"] and final.dropped == 2
    assert final.rows == [(["Kavya Raghunathan", ""], [24]), (["Sanjay Brightwater", ""], [36])]


def test_a_rows_cite_after_its_last_pipe_is_its_source(indexed_small):
    final = _table(indexed_small, "| Candidate | Joined | Rate |\n|---|---|---|\n"
                                  "| Kavya Raghunathan | 2024-06-03 | $66/hr | [#24]\n"
                                  "| Sanjay Brightwater | 2024-05-20 | $69/hr | [#36] |", KAVYA, SANJAY)
    assert final.rows == [(["Kavya Raghunathan", "2024-06-03", "$66/hr"], [24]),
                          (["Sanjay Brightwater", "2024-05-20", "$69/hr"], [36])]


def test_a_row_with_another_persons_rate_loses_that_cell(indexed_small):
    final = _table(indexed_small, "| Candidate | Rate |\n|---|---|\n| Kavya Raghunathan | $69/hr [#24] |\n"
                                  "| Sanjay Brightwater | $69/hr [#36] |", KAVYA, SANJAY)
    assert final.rows == [(["Kavya Raghunathan", ""], [24]), (["Sanjay Brightwater", "$69/hr"], [36])]
    c = _check("Who joined, with rates?", KAVYA, SANJAY)
    assert askagent.review(_act("| Candidate | Rate |\n|---|---|\n| Kavya Raghunathan | $69/hr [#24] |"), c) == \
        ["$69 (in #36, not in #24)"]


# ----------------------------------------------------------------------------------------------- r2-fixed-a-11
def test_dot_net_keeps_its_space():
    text, _ = askagent._number_cites("Grace Holloway sent the .NET Developer requirement [#217]. The .NET role "
                                     "needs .docx files [#99].\n- **Role:** .NET Developer [#217]", {217})
    assert text == ("Grace Holloway sent the .NET Developer requirement [1]. The .NET role needs .docx files.\n"
                    "- **Role:** .NET Developer [1]")
    assert askagent._number_cites("Ravi wrote [#99]. Then [1] he called [#12] , twice.", {12})[0] == \
        "Ravi wrote. Then he called [1], twice."


# ------------------------------------------------------------------------------------------------ r2-fixed-b-4
COUNT26 = "Total: 26 emails."
ENTITY = [
    ("We placed **26** candidates in 2024.", "26 candidates (an email count)"),
    ("We placed 26 candidates in 2024.", "26 candidates (an email count)"),
    ("Quillon made 26 placements.", "26 placements (an email count)"),
    ("Northwind sent **41** emails in 2024.", "41 emails"),
    ("Northwind sent **41 emails** in 2024.", "41 emails"),
]
ENTITY_KEPT = ["We got **26** emails about placements in 2024.", "Bluepeak submitted 3 candidates [#98].",
               "We placed 2 candidates in June [#98][#24].", "Quillon placed 26 candidates, per the tracker's total."]


def test_a_number_of_emails_is_no_number_of_candidates():
    c = _check("How many candidates did we place in 2024?", COUNT26, BLUEPEAK, KAVYA)
    assert [(s, b) for s, b in ENTITY if b not in c.unsupported(s)] == []
    c.add("@9 Placements_2024.xlsx (attached to #98):\nPlaced in 2024: 26 candidates")
    assert [s for s in ENTITY_KEPT if c.unsupported(s)] == []
    c = _check("How many candidates did we place in 2024?", COUNT26)
    listed = "We placed 3 candidates in 2024:\n- Arjun [#98]\n- Sofia [#98]\n- Kavya [#24]"
    assert askagent._drop_unsupported(listed, c)[1] == 0
    assert c.unsupported("We placed 26 candidates in 2024.") == ["26 candidates (an email count)"]


# ------------------------------------------------------------------------------------------------ both directions
def test_both_directions_are_measured():
    """The tables above at once: every correct answer kept, every invented or misplaced value caught."""
    kept = caught = 0
    for question, earlier, said in REWORK_KEPT:
        c = _check(question, earlier=earlier)
        kept += not (c.unsupported(said) or c.misplaced(said))
    for question, earlier, said, bad in REWORK_CAUGHT:
        c = _check(question, earlier=earlier)
        caught += bad in c.unsupported(said) + c.misplaced(said)
    for earlier, said, bad in NEVER_EVIDENCE:
        caught += bad in _check("and so?", earlier=earlier).unsupported(said)
    c = _check("Which client or vendor sent us the most requirements?", DOMAINS)
    kept += sum(not c.unsupported(s) for s in COMPANY_KEPT)
    caught += sum(b in c.unsupported(s) for s, b in COMPANY_CAUGHT)
    c = _check("Summarise", STARTS, BLUEPEAK, SANJAY)
    kept += sum(not c.unsupported(h, loose=True) for h in HEADINGS_KEPT)
    caught += sum(bool(c.unsupported(h, loose=True)) for h in HEADINGS_CAUGHT)
    kept += sum(not c.unsupported(s) for s in WHOLE_NAMES)
    caught += sum(bool(c.unsupported(s)) for s in MIXED)
    want_kept = len(REWORK_KEPT) + len(COMPANY_KEPT) + len(HEADINGS_KEPT) + len(WHOLE_NAMES)
    want_caught = len(REWORK_CAUGHT) + len(NEVER_EVIDENCE) + len(COMPANY_CAUGHT) + len(HEADINGS_CAUGHT) + len(MIXED)
    assert (kept, caught) == (want_kept, want_caught)


def test_a_label_lead_in_goes_with_its_table_when_text_follows():
    from pstviewer.askagent import _split_table
    text = ("Two starts are confirmed.\n\nThey confirmed these starts:\n| Name | Start |\n|---|---|\n"
            "| Ravi Kumar | 2024-03-04 [#12] |\n| Kavya Raghunathan | 2024-03-11 [#14] |\n\nBoth are remote.")
    rest, head, rows = _split_table(text)
    assert head == ["Name", "Start"] and len(rows) == 2
    # r3-product-2 / r3-ai-pov-15: the table stays where it was written (its place marked), the lead-in right
    # above it and the text after it after it
    from pstviewer.askagent import TABLE_MARK
    assert rest == ("Two starts are confirmed.\n\nThey confirmed these starts:\n\n" + TABLE_MARK +
                    "\n\nBoth are remote.")
