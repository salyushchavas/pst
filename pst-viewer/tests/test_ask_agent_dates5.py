"""The lookup's answer checker, round 5: dates, names, table cells and things sent one email each (askagent.Check).

Both directions, each with a table of realistic cases. A start, interview or offer date in a table is held to what
the row's emails say, by its column ("Start date", "Joined", "Interview") or its row's label ("| Interview |
2024-02-16 |"), never a plain "Date" or "Sent" column of a list of emails; a cite to an email never shown is no way
past it, and a list item under a person's timeline is held to that person's emails. An event word in the cited
email's own subject ("Rafael Montbrun - onboarding") makes no event of the day the email was sent. "scheduled on D1
for D2" is the day it was set up. Each time the same date is written it is read by its own words. A week written
with weekday names ("Mon June 24 – Sun June 30") is a period. "Rhea did not email us on Friday, June 28, 2024"
after a lookup of that day with no email stands (another date the user typed does not). A one-word company where
only a company stands ("to Zentrix", a Vendor cell) is checked; "via LinkedIn", "on Zoom" are not. A "#" rank
column is no count. "N requirements" is said as emails only for the thing the count counts, its total or a line
whose key the sentence names, never a number the cited email writes, and review() reads it as finish() does.
Synthetic names only."""

from __future__ import annotations

import pytest

from pstviewer import askagent
from test_ask_agent_values4 import (KAVYA, INTERVIEW, OWNER, STATS, TODAY, _act, _bad, _box, _check, _finish, _notes,
                                    _run, _scripted)

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair

ONBOARD = ("#106 | 2024-01-09 10:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield "
           "<dana@acmetalent.test> | Subject: Rafael Montbrun - onboarding\nHi Dana, Rafael Montbrun has joined Contoso "
           "Health on 01/08/2024 through Bluepeak Systems at $66/hr C2C.")
PRIYA_IV = ("#52 | 2024-01-22 10:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield "
            "<dana@acmetalent.test> | Subject: RE: Submission - Priya Sharma - Java\nHi Dana, Interview scheduled for "
            "Priya Sharma with Northwind Bank on 01/25/2024 at 11 AM ET.")
NIKHIL = ("5 emails match, the oldest first.\n"
          "#1 | 2024-02-02 | From: Dana Whitfield <dana@acmetalent.test> | To: Rhea Castellan <rhea@bluepeak.test> | "
          "Subject: Submission - Nikhil Varmaan - Java | “Hi, Please find attached resume of Nikhil Varmaan for the "
          "Java Developer role at Northwind Bank. Rate: $68/hr C2C.”\n"
          "#2 | 2024-02-16 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield <dana@acmetalent.test> | "
          "Subject: RE: Submission - Nikhil Varmaan - Java | “Hi Dana, Interview scheduled for Nikhil Varmaan with "
          "Northwind Bank on 02/19/2024 at 11 AM ET.”\n"
          "#3 | 2024-03-12 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield <dana@acmetalent.test> | "
          "Subject: RE: Submission - Nikhil Varmaan - Java | “Hi Dana, Good news: Nikhil Varmaan has joined Northwind "
          "Bank on 03/11/2024. Billing through Bluepeak Systems at $68/hr C2C.”\n"
          # another candidate's email that gives 02/20/2024 (an offer deadline): no day one of Nikhil's was sent
          "#9 | 2024-02-12 | From: Selma Brightman <selma@larkspurtech.test> | To: Dana Whitfield "
          "<dana@acmetalent.test> | Subject: RE: Submission - Sanjay Brightwater - Java | “Offer deadline for Sanjay "
          "Brightwater is 02/20/2024.”")
NIKHIL_Q = "give me Nikhil Varmaan's timeline"
KAVYA_Q = "When did Kavya Raghunathan start, and when was her interview?"


def _rows(c, table: str) -> tuple[list, list[str], int]:
    """The rows finish() keeps of a markdown table (a cite-only column's cells empty), what review() names, and how
    many values were left out."""
    action = _act(table)
    _, cols, rows = askagent._parts(action)
    bad: list[str] = []
    kept, dropped, _ = askagent._check_rows(cols, rows, c, None, {}, bad)
    return [cells for cells, _ in kept], bad, dropped


# ------------------------------------------- r5-fixed-b-3, r5-product-1: an event's date in a table cell or list item
TABLE_KEPT = [
    (KAVYA_Q, [KAVYA], "| Candidate | Start date |\n|---|---|\n| Kavya Raghunathan | 2024-06-03 |"),
    (KAVYA_Q, [KAVYA], "| Candidate | Start date | Source |\n|---|---|---|\n| Kavya Raghunathan | 06/03/2024 | [#24] |"),
    (KAVYA_Q, [KAVYA], "| Candidate | Joined |\n|---|---|\n| Kavya Raghunathan | June 3, 2024 [#24] |"),
    (KAVYA_Q, [INTERVIEW], "| Candidate | Interview |\n|---|---|\n| Kavya Raghunathan | 05/09/2024 [#23] |"),
    # a list of emails: its Sent column, and its plain Date column, are the days the emails were sent
    (KAVYA_Q, [KAVYA], "| Subject | Sent |\n|---|---|\n| RE: Submission - Kavya Raghunathan - Java | 2024-06-04 [#24] |"),
    ("What did Rhea send in January?", [ONBOARD, PRIYA_IV],
     "| Date | From | Subject |\n|---|---|---|\n| 2024-01-09 | Rhea Castellan | Rafael Montbrun - onboarding [#106] |\n"
     "| 2024-01-22 | Rhea Castellan | RE: Submission - Priya Sharma - Java [#52] |"),
    ("What did Rhea send in January?", [ONBOARD], "| Subject | Date |\n|---|---|\n| Rafael Montbrun - onboarding | "
                                                  "2024-01-09 [#106] |"),
    # a timeline: each row's label makes its date an event's, held to what the row's email says
    (NIKHIL_Q, [NIKHIL], "| Event | Date | Source |\n|---|---|---|\n| Submitted | 2024-02-02 | [#1] |\n"
                         "| Interview | 02/19/2024 | [#2] |\n| Joined | 03/11/2024 | [#3] |"),
    (NIKHIL_Q, [NIKHIL], "| Event | Date |\n|---|---|\n| Interview | 2024-02-19 |\n| Joined | 2024-03-11 |"),
    (NIKHIL_Q, [NIKHIL], "| Date | Event | Source |\n|---|---|---|\n| 2024-02-19 | Interview | [#2] |"),
]
TABLE_CAUGHT = [
    (KAVYA_Q, [KAVYA], "| Candidate | Start date |\n|---|---|\n| Kavya Raghunathan | 2024-06-04 |",
     "2024-06-04 (the emails about Kavya Raghunathan say 06/03/2024)"),
    (KAVYA_Q, [KAVYA], "| Candidate | Start date | Source |\n|---|---|---|\n| Kavya Raghunathan | 2024-06-04 | [#24] |",
     "2024-06-04 (the day #24 was sent; it says 06/03/2024)"),
    (KAVYA_Q, [KAVYA], "| Candidate | Joined | Source |\n|---|---|---|\n| Kavya Raghunathan | 2024-06-04 | [#24] |",
     "2024-06-04 (the day #24 was sent; it says 06/03/2024)"),
    (KAVYA_Q, [INTERVIEW], "| Candidate | Interview date |\n|---|---|\n| Kavya Raghunathan | 2024-05-06 [#23] |",
     "2024-05-06 (the day #23 was sent; it says 05/09/2024)"),
    (NIKHIL_Q, [NIKHIL], "| Event | Date | Source |\n|---|---|---|\n| Submitted | 2024-02-02 | [#1] |\n"
                         "| Interview | 2024-02-16 | [#2] |", "2024-02-16 (the day #2 was sent; it says 02/19/2024)"),
    (NIKHIL_Q, [NIKHIL], "| Event | Date |\n|---|---|\n| Interview | 2024-02-16 |",
     "2024-02-16 (the emails about Nikhil Varmaan say 02/19/2024 or 03/11/2024)"),
    # a wrong date in a row's first cell takes the row with it, as any first cell does
    (NIKHIL_Q, [NIKHIL], "| Date | Event | Source |\n|---|---|---|\n| 2024-02-16 | Interview | [#2] |\n"
                         "| 03/11/2024 | Joined | [#3] |", "2024-02-16 (the day #2 was sent; it says 02/19/2024)"),
]


@pytest.mark.parametrize("question, results, table", TABLE_KEPT, ids=[t[2][:70] for t in TABLE_KEPT])
def test_a_right_date_in_a_table_stands(question, results, table):
    c = _check(question, *results)
    rows, bad, dropped = _rows(c, table)
    assert bad == [] and dropped == 0 and len(rows) == table.count("\n") - 1


@pytest.mark.parametrize("question, results, table, found", TABLE_CAUGHT, ids=[t[2][:70] for t in TABLE_CAUGHT])
def test_a_sent_day_written_as_an_event_date_in_a_table_is_caught(question, results, table, found):
    c = _check(question, *results)
    rows, bad, dropped = _rows(c, table)
    assert bad == [found] and dropped == 1 and not any(found.split(" (")[0] in cells for cells in rows)
    assert len(rows) == table.count("\n") - 1 - table.startswith("| Date")


ITEM_KEPT = [
    "**Nikhil Varmaan – timeline**\n\n- Submitted to Bluepeak: 2024-02-02 [#1]\n- Interview with Northwind Bank: "
    "02/19/2024 [#2]\n- Joined Northwind Bank: 03/11/2024 [#3]",
    "- Interview: 2024-02-19\n- Joined: 2024-03-11",
    # a date the emails give that is no day one of his emails was sent: whose it is, the item does not say
    "- Offer deadline: 2024-02-20",
]
ITEM_CAUGHT = [
    ("**Nikhil Varmaan – timeline**\n\n- Interview with Northwind Bank: 2024-02-16", "2024-02-16"),
    ("- Interview: 2024-02-16", "2024-02-16"),
    # a cite to an email never shown is read as none: held to the person's emails all the same
    ("- Interview: 2024-02-16 [#57]", "2024-02-16"),
    ("Nikhil Varmaan's interview with Northwind Bank was on 2024-02-16 [#144].", "2024-02-16"),
]


@pytest.mark.parametrize("answer", ITEM_KEPT, ids=[a[:60] for a in ITEM_KEPT])
def test_a_timeline_item_with_the_emails_dates_stands(answer):
    assert _bad(_check(NIKHIL_Q, NIKHIL), answer) == []


@pytest.mark.parametrize("answer, found", ITEM_CAUGHT, ids=[a[:60] for a, _ in ITEM_CAUGHT])
def test_a_timeline_item_with_a_sent_day_is_caught(answer, found):
    bad = _bad(_check(NIKHIL_Q, NIKHIL), answer)
    assert [b.split(" (")[0] for b in bad] == [found] and "02/19/2024" in bad[0]


def test_a_timeline_item_is_held_to_the_one_person_the_answer_names():
    """The question names no one: the answer's heading names whose timeline it is."""
    c = _check("Give me the timeline of our last Northwind Bank placement", NIKHIL)
    timeline = "**Nikhil Varmaan – timeline**\n\n- Submitted: 2024-02-02 [#1]\n- Interview: {}\n- Joined: 03/11/2024 [#3]"
    bad = _bad(c, timeline.format("2024-02-16"))
    assert [b.split(" (")[0] for b in bad] == ["2024-02-16"] and "Nikhil Varmaan" in bad[0]
    assert _bad(c, timeline.format("02/19/2024")) == []
    # two people in the answer: whose item it is, it does not say
    assert _bad(c, "**Nikhil Varmaan and Sanjay Brightwater**\n\n- Interview: 2024-02-16") == []


def test_the_question_s_person_is_never_put_on_another_s_item():
    """The unit names someone else (a first name), or the question names two people: no fallback."""
    c = _check("When did Nikhil Varmaan and Sanjay Brightwater get their offers?", NIKHIL)
    assert _bad(c, "- Interview: 2024-02-16") == []
    c = _check(NIKHIL_Q, NIKHIL)
    assert _bad(c, "- Sanjay's offer deadline: 2024-02-16") == []


def test_a_wrong_start_date_in_a_table_is_left_out_by_finish(indexed_small):
    """r5-product-1 end to end: the grid never shows the sent day as the start date (the row stays)."""
    c = _check("table of placements with start dates", ONBOARD)
    final = _finish(indexed_small, c, "| Candidate | Client | Start date |\n|---|---|---|\n"
                                      "| Rafael Montbrun | Contoso Health | 2024‑01‑09 【#106】 |", ids=[106])
    assert final.rows == [(["Rafael Montbrun", "Contoso Health", ""], [106])] and final.dropped == 1
    final = _finish(indexed_small, c, "| Candidate | Client | Start date |\n|---|---|---|\n"
                                      "| Rafael Montbrun | Contoso Health | 2024‑01‑08 【#106】 |", ids=[106])
    assert final.rows == [(["Rafael Montbrun", "Contoso Health", "2024-01-08"], [106])] and not final.dropped


# ---------------------------------------------------- r5-product-2: an event word in the cited email's own subject
SUBJECT_KEPT = [
    "- **Rafael Montbrun - onboarding** – from Rhea Castellan on 2024-01-09 [#106]",
    "- **Rafael Montbrun - onboarding** – 2024-01-09 [#106]",
    "- **Rafael Montbrun - onboarding** (2024-01-09) [#106]",
    "- **Rafael Montbrun - onboarding** – Rhea Castellan, 2024-01-09 [#106]",
    "1. **Rafael Montbrun - onboarding** – from Rhea Castellan on January 9, 2024 [#106]",
    "- **Rafael Montbrun – onboarding** – from Rhea Castellan on 2024-01-09",          # uncited, an en dash
    "Rafael Montbrun joined Contoso Health on 01/08/2024 [#106].",
]
SUBJECT_CAUGHT = [
    "Rafael Montbrun joined on 2024-01-09 [#106].",
    "Rafael Montbrun's onboarding was on 2024-01-09 [#106].",
    "- **Rafael Montbrun - onboarding** – he joined Contoso Health on 2024-01-09 [#106]",
]


@pytest.mark.parametrize("answer", SUBJECT_KEPT, ids=SUBJECT_KEPT)
def test_an_email_listed_by_its_subject_keeps_its_sent_day(answer):
    assert _bad(_check("What did Rhea send in January 2024?", ONBOARD, PRIYA_IV), answer) == []


@pytest.mark.parametrize("answer", SUBJECT_CAUGHT, ids=SUBJECT_CAUGHT)
def test_an_event_said_on_the_sent_day_is_still_caught(answer):
    bad = _bad(_check("What did Rhea send in January 2024?", ONBOARD, PRIYA_IV), answer)
    assert bad == ["2024-01-09 (the day #106 was sent; it says 01/08/2024)"]


def test_a_list_of_rhea_s_emails_keeps_both_emails(indexed_small):
    """r5-product-2 end to end: the onboarding email was left out of a list of Rhea's January emails."""
    box = _box(indexed_small)
    answer = ("Rhea Castellan sent these emails in January 2024:\n\n"
              "- **Rafael Montbrun - onboarding** – from Rhea Castellan on 2024‑01‑09 【#106】\n"
              "- **RE: Submission - Priya Sharma - Java** – from Rhea Castellan on 2024‑01‑22 【#52】")
    prov = _scripted({"step": "search", "query": "from:rhea@bluepeak.test after:2024-01-01 before:2024-02-01",
                      "order": "oldest"}, {"content": answer})
    final, steps = _run(box, prov, "what emails did Rhea send in January 2024?")
    assert not any(s.get("draft") for s in steps) and final.dropped == 0
    assert "2024-01-09 [1]" in final.text and "2024-01-22 [2]" in final.text


# ------------------------------------------------------------------- r5-fixed-b-9: "scheduled on D1 for D2"
SCHEDULED = [
    ("Kavya Raghunathan's interview was scheduled on 2024-05-06 [#23] for 05/09/2024.", []),
    ("Ivy scheduled Kavya Raghunathan's interview on May 6, 2024 [#23], for the call on 05/09/2024.", []),
    ("Kavya Raghunathan's interview was scheduled for 05/09/2024 [#23].", []),
    ("Kavya Raghunathan's interview was scheduled on 2024-05-06 [#23].",
     ["2024-05-06 (the day #23 was sent; it says 05/09/2024)"]),
    ("Kavya Raghunathan's interview is scheduled for 2024-05-06 [#23].",
     ["2024-05-06 (the day #23 was sent; it says 05/09/2024)"]),
]


@pytest.mark.parametrize("answer, bad", SCHEDULED, ids=[a for a, _ in SCHEDULED])
def test_the_day_an_interview_was_scheduled_is_no_interview_date(answer, bad):
    assert _bad(_check(KAVYA_Q, INTERVIEW), answer) == bad


# ------------------------------------------------------- r5-ai-pov-5: each time a date is written, its own words
SAME_DATE = [
    ("The last email from Quillon Partners came on 2024-06-04 [#24]: Kavya Raghunathan started at Northwind Bank on "
     "2024-06-04 [#24].", ["2024-06-04 (the day #24 was sent; it says 06/03/2024)"]),
    ("On 2024-06-04 Quillon Partners wrote that Kavya Raghunathan started at Northwind Bank on 2024-06-04 [#24].",
     ["2024-06-04 (the day #24 was sent; it says 06/03/2024)"]),
    ("Quillon last wrote on 2024-06-04 [#24]; Kavya Raghunathan started at Northwind Bank on 2024-06-04 [#24].",
     ["2024-06-04 (the day #24 was sent; it says 06/03/2024)"]),
    ("The last email from Quillon Partners came on 2024-06-04 [#24]: Kavya Raghunathan started at Northwind Bank on "
     "06/03/2024 [#24].", []),
    ("Ivy wrote on 2024-06-04 [#24] and her confirmation came on 2024-06-04 [#24].", []),
    ("Kavya Raghunathan started on 06/03/2024 [#24]; Ivy confirmed it on 2024-06-04 [#24].", []),
]


@pytest.mark.parametrize("answer, bad", SAME_DATE, ids=[a[:80] for a, _ in SAME_DATE])
def test_the_same_date_written_twice_is_read_by_its_own_words_each_time(answer, bad):
    assert _bad(_check(KAVYA_Q, KAVYA), answer) == bad


# --------------------------------------------------------------- r5-fixed-a-10: a week written with weekday names
LAST_WEEK = ("Total: 1 emails, 2024-06-24 to 2024-06-30.", "is:received after:2024-06-24 before:2024-07-01")
WEEKDAYS = [
    ("We received 1 email last week (Mon June 24 – Sun June 30).", []),
    ("We received 1 email last week (Monday, June 24 – Sunday, June 30, 2024).", []),
    ("We received 1 email last week (Mon 2024-06-24 to Sun 2024-06-30).", []),
    ("We received 1 email last week (Monday June 24 to Sunday June 30).", []),
    ("Between Monday, June 24 and Sunday, June 30, 2024 we received 1 email.", []),
    ("We received 1 email last week (Mon June 17 – Sun June 23).", ["June 17", "June 23"]),
    ("We received 4 emails last week (Mon June 24 – Sun June 30).", ["4 emails"]),
]


@pytest.mark.parametrize("answer, bad", WEEKDAYS, ids=[a for a, _ in WEEKDAYS])
def test_a_week_written_with_weekday_names_is_its_period(answer, bad):
    assert _bad(_check("How many emails did we get last week?", LAST_WEEK), answer) == bad


# ---------------------------------------------------------------- r5-ai-pov-8: "did not email us on <the day>"
RHEA_DAY = ("0 emails match. Days searched: 2024-06-28.", "from:rhea on:2024-06-28")
SELMA_DAY = ("0 emails match. Days searched: 2024-06-12.", "from:selma on:2024-06-12")
NO_MAIL = [
    ("Did Rhea email us on Friday?", RHEA_DAY, "No, Rhea did not email us on Friday, June 28, 2024.", []),
    ("Did Rhea email us on Friday?", RHEA_DAY, "Rhea did not write on Friday, June 28, 2024.", []),
    ("Did Rhea email us on Friday?", RHEA_DAY, "No, there were no emails from Rhea on Friday, June 28, 2024.", []),
    ("Did Rhea email us on Friday?", RHEA_DAY, "We did not hear from Rhea on 2024-06-28.", []),
    ("Did Selma send anything on June 12?", SELMA_DAY, "No, Selma didn't send anything on June 12, 2024.", []),
    ("Did Selma send anything on June 12?", SELMA_DAY, "No, Selma sent nothing on June 12, 2024.", []),
    ("Did Selma send anything on June 12?", SELMA_DAY, "Selma didn't send anything on 2024-06-12.", []),
    # another day, a day of mail said, or a typed date in another negated sentence: still checked
    ("Did Rhea email us on Friday?", RHEA_DAY, "Rhea did not email us on Friday, June 21, 2024.", ["June 21, 2024"]),
    ("Did Rhea email us on Friday?", RHEA_DAY, "Rhea emailed us on Friday, June 28, 2024.", ["June 28, 2024"]),
    ("Did Selma send anything on June 12?", SELMA_DAY, "Selma did not reply to the offer we sent on June 12, 2024.",
     ["June 12, 2024 (the question's own value)"]),
    ("Did Selma reply to our June 12 offer?", ("Total: 3 emails, 2024-06-01 to 2024-06-30.", "from:selma "
                                                "after:2024-06-01 before:2024-07-01"),
     "No, Selma did not reply to the offer we sent on June 12, 2024.", ["June 12, 2024 (the question's own value)"]),
]


@pytest.mark.parametrize("question, result, answer, bad", NO_MAIL, ids=[a for _, _, a, _ in NO_MAIL])
def test_a_no_mail_answer_for_a_day_with_no_email_stands(question, result, answer, bad):
    assert _bad(_check(question, result), answer) == bad


# ------------------------------------------------------- r5-ai-pov-2: one word where only a company stands
SUBMITTED = ("27 emails match, 2024-01-01 to 2024-12-31. Showing 1-2, the newest first; brief rows: who and subject "
             "(To: on an email we sent).\n#97 | 2024-05-08 | To: Rhea Castellan | Submission - Sofia Delacroix - Java\n"
             "#96 | 2024-05-06 | To: Rhea Castellan | Submission - Arjun Castellano - Java",
             "subject:submission is:sent -is:reply year:2024")
DOMAINS = ("Total: 41 emails.\nBy recipient domain:\n22  bluepeak.test\n19  quillonpartners.test", "is:sent year:2024")
VENDOR_Q = "Which vendor did we submit Sofia Delacroix to?"
FIRM_KEPT = [
    "We submitted Sofia Delacroix to Bluepeak on 2024-05-08 [#97].",
    "We submitted Sofia Delacroix to Rhea Castellan on 2024-05-08 [#97].",
    "We submitted Sofia Delacroix to Rhea on 2024-05-08 [#97].",
    "Sofia Delacroix's profile went to Quillon [#97].",
    "Sofia Delacroix was submitted via LinkedIn to Rhea Castellan [#97].",
    "Rhea set up a call with Sofia Delacroix on Zoom [#97].",
    "Sofia Delacroix came to us from Indeed [#97].",
    "The vendor is Bluepeak, through Rhea Castellan [#97].",
    "### Vendor Ranking\n\n- Bluepeak: 22 emails",
    "| Candidate | Vendor |\n|---|---|\n| Sofia Delacroix | Bluepeak |\n| Arjun Castellano | Direct |",
    "| Candidate | Client |\n|---|---|\n| Sofia Delacroix | Quillon |",
]
FIRM_CAUGHT = [
    ("We submitted Sofia Delacroix to Zentrix on 2024-05-08 [#97].", ["Zentrix"]),
    ("Sofia Delacroix went to Varnholt [#97].", ["Varnholt"]),
    ("The vendor is Zentrix [#97].", ["Zentrix"]),
    ("Vendor: Zentrix [#97]", ["Zentrix"]),
    ("Zentrix (vendor) has her profile [#97].", ["Zentrix"]),
    ("Sofia Delacroix was placed at Varnholt on 2024-05-08 [#97].", ["Varnholt"]),
    ("| Candidate | Vendor |\n|---|---|\n| Sofia Delacroix | Zentrix |", ["Zentrix"]),
    ("We submitted Sofia Delacroix to Zentrix Solutions [#97].", ["Zentrix Solutions"]),
]


@pytest.mark.parametrize("answer", FIRM_KEPT, ids=[a[:60] for a in FIRM_KEPT])
def test_a_company_shown_or_a_word_that_is_no_company_stands(answer):
    assert _bad(_check(VENDOR_Q, SUBMITTED, DOMAINS), answer) == []


@pytest.mark.parametrize("answer, bad", FIRM_CAUGHT, ids=[a[:60] for a, _ in FIRM_CAUGHT])
def test_a_one_word_company_shown_nowhere_is_caught(answer, bad):
    assert _bad(_check(VENDOR_Q, SUBMITTED, DOMAINS), answer) == bad


def test_a_company_in_a_draft_the_user_asked_for_is_the_users():
    c = _check("Draft an email to vendor Zentrix asking for Sofia Delacroix's availability", SUBMITTED, DOMAINS)
    assert _bad(c, "Hi team at Zentrix,\n\nCould you share when the vendor Zentrix can line up Sofia Delacroix?") == []


def test_a_vendor_cell_shown_nowhere_is_left_out_of_the_row():
    c = _check(VENDOR_Q, SUBMITTED, DOMAINS)
    rows, bad, _ = _rows(c, "| Candidate | Vendor | Submitted |\n|---|---|---|\n"
                            "| Sofia Delacroix | Zentrix | 2024-05-08 [#97] |")
    assert bad == ["Zentrix"] and rows == [["Sofia Delacroix", "", "2024-05-08"]]


# ----------------------------------------------------------------- r5-fixed-a-5: a "#" column of ranks is no count
BY_SENDER = ("Total: 91 emails.\nBy sender:\n18  Rhea Castellan <rhea@bluepeak.test>\n16  Selma Brightman "
             "<selma@larkspurtech.test>\n15  Tariq Benhamou <tariq@quillonpartners.test>", "is:received year:2024")
RANKS = [
    ("| # | Sender | Emails |\n|---|---|---|\n| 1 | Rhea Castellan | 18 |\n| 2 | Selma Brightman | 16 |\n"
     "| 3 | Tariq Benhamou | 15 |", [], [["1", "Rhea Castellan", "18"], ["2", "Selma Brightman", "16"],
                                     ["3", "Tariq Benhamou", "15"]]),
    ("| No. | Sender |\n|---|---|\n| 1 | Rhea Castellan |\n| 2 | Selma Brightman |", [],
     [["1", "Rhea Castellan"], ["2", "Selma Brightman"]]),
    ("| # | Sender | Emails |\n|---|---|---|\n| 1 | Rhea Castellan | 16 |\n| 2 | Selma Brightman | 18 |",
     ["16 emails (the count for Rhea Castellan is 18)", "18 emails (the count for Selma Brightman is 16)"],
     [["1", "Rhea Castellan", ""], ["2", "Selma Brightman", ""]]),
    # the only number column: counts, checked (a wrong one left out, never the row with its name)
    ("| Sender | # |\n|---|---|\n| Rhea Castellan | 16 |", ["16 emails (the count for Rhea Castellan is 18)"],
     [["Rhea Castellan", ""]]),
    ("| # | Sender |\n|---|---|\n| 17 | Rhea Castellan |", ["17"], [["", "Rhea Castellan"]]),
]


@pytest.mark.parametrize("table, bad, rows", RANKS, ids=[t[:40] for t, _, _ in RANKS])
def test_a_rank_column_is_no_count_and_never_takes_its_row(table, bad, rows):
    c = _check("Who were our top 3 senders in 2024?", BY_SENDER)
    got, found, _ = _rows(c, table)
    assert found == bad and got == rows


# --------------------------- r5-fixed-b-10, r5-merge-4, r5-fixed-b-6: "N requirements" said as emails, and reviewed so
BP_MONTHS = ("Total: 8 emails.\nBy month:\n1  2024-01\n2  2024-02\n3  2024-03\n1  2024-04\n1  2024-05",
             "from:bluepeak.test -is:reply year:2024")
BP_Q = "How many requirements did Bluepeak send us in 2024 and how many are still open?"
REQ_DOMAINS = ("Total: 13 emails.\nBy sender domain:\n4  larkspurtech.test\n4  northwindbank.test\n3  contosohealth.test\n"
               "2  quillonpartners.test", "requirement -is:reply is:received year:2024")
GRACE = ("#55 | 2024-03-04 10:00 | From: Grace Holloway <grace.holloway@northwindbank.test> | To: Dana Whitfield "
         "<dana@acmetalent.test> | Subject: Requirement - QA Engineers\nHi Dana, we have 3 requirements open for QA "
         "engineers, 3 openings in all, and 1 position for a Java lead.")
SAID = [
    (BP_Q, [BP_MONTHS], "Bluepeak sent us 8 requirements in 2024.", "Bluepeak sent us 8 requirement emails in 2024."),
    (BP_Q, [BP_MONTHS], "Bluepeak sent us 8 requirements in 2024; 2 of those positions are still open.",
     "Bluepeak sent us 8 requirement emails in 2024; 2 of those positions are still open."),
    (BP_Q, [BP_MONTHS], "Bluepeak sent 8 requirements in 2024. We made 3 submissions against them.",
     "Bluepeak sent 8 requirement emails in 2024. We made 3 submissions against them."),
    (BP_Q, [BP_MONTHS], "Bluepeak sent 3 requirements in March.", "Bluepeak sent 3 requirement emails in March."),
    (BP_Q, [BP_MONTHS], "Bluepeak sent 3 requirements.", "Bluepeak sent 3 requirements."),
    ("Which vendor sent us the most requirements?", [REQ_DOMAINS],
     "Larkspur Tech and Northwind Bank tie with 4 requirements each; Contoso Health sent 3 and Quillon Partners 2.",
     "Larkspur Tech and Northwind Bank tie with 4 requirement emails each; Contoso Health sent 3 and Quillon Partners 2."),
    ("Which vendor sent us the most requirements?", [REQ_DOMAINS], "Contoso Health sent 3 requirements.",
     "Contoso Health sent 3 requirement emails."),
    # the cited email's own number, and a table's row: as written
    ("Which vendor sent us the most requirements?", [REQ_DOMAINS, GRACE],
     "Grace's email lists 3 requirements for QA engineers [#55].",
     "Grace's email lists 3 requirements for QA engineers [#55]."),
    ("Which vendor sent us the most requirements?", [REQ_DOMAINS], "| Vendor | Requirements |\n|---|---|\n"
                                                                   "| Larkspur Tech | 4 requirements |",
     "| Vendor | Requirements |\n|---|---|\n| Larkspur Tech | 4 requirements |"),
    # a count with no thing named in its query: the question's
    ("How many submissions did we send in March 2024?", [("Total: 8 emails.", "from:bluepeak.test -is:reply")],
     "We received 8 requirements.", "We received 8 requirements."),
]


@pytest.mark.parametrize("question, results, answer, said", SAID, ids=[a[:70] for _, _, a, _ in SAID])
def test_only_the_counted_thing_s_numbers_are_said_as_emails(question, results, answer, said):
    assert _check(question, *results).say_emails(answer) == said


ONE_EACH = [
    (BP_Q, [BP_MONTHS], "Bluepeak sent us 8 requirements in 2024.", []),
    (BP_Q, [BP_MONTHS], "Bluepeak sent 3 requirements in March.", []),
    (BP_Q, [BP_MONTHS], "Bluepeak sent 8 requirements in 2024. We made 3 submissions against them.",
     ["3 submissions (an email count)"]),
    (BP_Q, [BP_MONTHS], "Bluepeak sent 8 requirements in 2024 covering 2 positions.", ["2 positions (an email count)"]),
    (BP_Q, [BP_MONTHS], "Bluepeak sent 3 requirements.", ["3 requirements (an email count)"]),
    ("Which vendor sent us the most requirements?", [REQ_DOMAINS, GRACE],
     "Grace's email lists 3 requirements for QA engineers and 1 position for a Java lead [#55].", []),
    ("How many submissions did we send in March 2024?", [("Total: 8 emails.", "from:bluepeak.test -is:reply")],
     "We received 8 requirements.", ["8 requirements (an email count)"]),
]


@pytest.mark.parametrize("question, results, answer, bad", ONE_EACH, ids=[a[:70] for _, _, a, _ in ONE_EACH])
def test_a_number_of_things_sent_one_email_each_stands_only_as_counted(question, results, answer, bad):
    assert _bad(_check(question, *results), answer) == bad


def test_review_reads_requirements_each_as_finish_does(indexed_small):
    """r5-fixed-b-6: "4 requirements each" was no count to review(): a right answer got a wrong note (copy 4 for
    Contoso), and a model that followed it lost the answer. Now nothing is sent back and the answer stands."""
    tie = "Larkspur Tech and Northwind Bank tie with 4 requirements each; Contoso Health sent 3 and Quillon Partners 2."
    for paid in (False, True):
        box = _box(indexed_small, paid=paid)
        prov = _scripted({"step": "count", "query": "requirement -is:reply is:received", "group_by": "sender_domain"},
                         {"content": tie})
        final, steps = _run(box, prov, "Which vendor sent us the most requirements?")
        assert _notes(prov) == [] and not any(s.get("draft") for s in steps)
        assert final.text == tie.replace("4 requirements each", "4 requirement emails each") and not final.dropped


def test_a_requirement_count_said_of_the_wrong_key_gets_its_one_repair(indexed_small):
    """r5-merge-4: a rewritten count was dropped in finish() with no repair; review() now reads it too."""
    box = _box(indexed_small)
    wrong = "Contoso Health sent 4 requirements; Larkspur Tech and Northwind Bank sent 4 each."
    right = "Contoso Health sent 3 requirements; Larkspur Tech and Northwind Bank sent 4 each."
    prov = _scripted({"step": "count", "query": "requirement -is:reply is:received", "group_by": "sender_domain"},
                     {"content": wrong}, {"content": right})
    final, steps = _run(box, prov, "Which vendor sent us the most requirements?")
    notes = _notes(prov)
    assert len(notes) == 1 and "4 requirement emails" in notes[0] and "contosohealth.test" in notes[0]
    assert final.text == "Contoso Health sent 3 requirement emails; Larkspur Tech and Northwind Bank sent 4 each."


def test_a_cited_email_s_openings_are_never_rewritten(indexed_small):
    """r5-merge-4: "3 openings [#55]" of a requirement-email count became "3 opening emails"."""
    c = _check("How many requirements did clients send us in 2024, and how many openings does Northwind have?",
               REQ_DOMAINS, GRACE)
    answer = "Clients sent 13 requirements in 2024. Northwind Bank has 3 openings for QA engineers [#55]."
    assert _bad(c, c.say_emails(answer)) == []
    final = _finish(indexed_small, c, answer, ids=[55])
    assert final.text == "Clients sent 13 requirement emails in 2024. Northwind Bank has 3 openings for QA engineers [1]."
