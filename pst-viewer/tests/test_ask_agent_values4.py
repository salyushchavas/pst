"""The lookup's answer checker, round 4: values (askagent.Check and its value readers, the repair note).

Both directions, each with a table of cases. A correct answer survives: a number of emails written with its key
and no "emails" ("Rhea Castellan: 18", "15 in January", a run of months' "February 20"); a count of a sender in a
month, or of a person at a company; counts by Cc; a week cut to one day; a compact range ("June 24-30, 2024") or
"the week of" a lookup's period; a rounded worked-out amount with its operands; an average over many amounts of
one RESULT; "N submission emails"; "N requirements" of a requirement-email count (said as emails); "from 4 emails"
read; a weekend's, a weekday's or the busiest day's count from a count by day. An invented or misplaced value is
caught: a count put on another key in any of those forms; a sender's yearly count said of a month; a company's
total said of its sender; the day an email was sent said as a start or interview date; another candidate's rate
with no cite; "we are paying" a premise; a period's whole count said of its weekends. Synthetic names only."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest

import fake_ai
from pstviewer import askagent, indexdb

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair

TODAY = date(2024, 7, 1)
OWNER = "Dana Whitfield <dana@acmetalent.test>"
STATS = {"n_items": 216, "date_from": "2023-01-09", "date_to": "2024-06-30", "own_domains": ["acmetalent.test"],
         "tz_min": 0}

# The synthetic mailbox's own emails (tests/synth.py), as the tools print them
KAVYA = ("#24 | 2024-06-04 09:00 | From: Ivy Lockridge <ivy@quillonpartners.test> | To: Dana Whitfield "
         "<dana@acmetalent.test> | Subject: RE: Submission - Kavya Raghunathan - Java\nHi Dana, Good news: Kavya "
         "Raghunathan has joined Northwind Bank on 06/03/2024. Billing through Quillon Partners at $66/hr C2C.")
INTERVIEW = ("#23 | 2024-05-06 15:00 | From: Ivy Lockridge <ivy@quillonpartners.test> | To: Dana Whitfield "
             "<dana@acmetalent.test> | Subject: RE: Submission - Kavya Raghunathan - Java\nHi Dana, Interview "
             "scheduled for Kavya Raghunathan with Northwind Bank on 05/09/2024 at 11 AM.\n\nFrom: Dana Whitfield\n"
             "Sent: Monday, April 22, 2024 3:10 PM\nSubject: Submission - Kavya Raghunathan - Java")
SANJAY = ("#36 | 2024-05-21 09:00 | From: Selma Brightman <selma@larkspurtech.test> | To: Dana Whitfield "
          "<dana@acmetalent.test> | Subject: RE: Submission - Sanjay Brightwater - Java\nHi Dana, Good news: Sanjay "
          "Brightwater has joined Northwind Bank on 05/20/2024. Billing through Larkspur Tech at $69/hr C2C.")
BLUEPEAK = ("#98 | 2024-06-03 09:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield "
            "<dana@acmetalent.test> | Subject: Start date confirmed - Northwind Bank via Bluepeak Systems\n"
            "Arjun Castellano - start date confirmed for 06/10/2024 - rate $68/hr C2C.\n"
            "Sofia Delacroix - start date confirmed for 06/17/2024 - rate $72/hr C2C.")
PRIYA = ("#41 | 2024-04-08 10:00 | From: Selma Brightman <selma@larkspurtech.test> | To: Dana Whitfield "
         "<dana@acmetalent.test> | Subject: Offer - Priya Natarajan - Data Engineer\nPriya Natarajan accepted the "
         "offer. Bill rate $75/hr C2C to the client; we pay her $60/hr W2.")
RAVI = ("#61 | 2024-05-13 09:00 | From: Selma Brightman <selma@larkspurtech.test> | To: Dana Whitfield "
        "<dana@acmetalent.test> | Subject: RE: Submission - Ravi Kumar - QA\nRavi Kumar joined Contoso Health "
        "today. His interview was on 05/02/2024.")
LAST = ("#142 | 2024-06-30 08:00 | From: Tech Hiring Digest <news@techdigest.test> | To: Dana Whitfield "
        "<dana@acmetalent.test> | Subject: Tech Hiring Digest #43\nThis week: cloud and data roles grew again.")

# count RESULTs as Mailbox.count writes them, with the query each came from
BY_MONTH = ("Total: 91 emails.\nBy month:\n15  2024-01\n20  2024-02\n20  2024-03\n17  2024-04\n13  2024-05\n"
            "6  2024-06", "is:received year:2024")
BY_SENDER = ("Total: 91 emails.\nBy sender:\n18  Rhea Castellan <r.castellan@bluepeak.test, rhea@bluepeak.test>\n"
             "16  Selma Brightman <selma@larkspurtech.test>\n4  Owen Partridge <owen@bluepeak.test>",
             "is:received year:2024")
BP_SENDERS = ("Total: 22 emails.\nBy sender:\n18  Rhea Castellan <r.castellan@bluepeak.test, rhea@bluepeak.test>\n"
              "4  Owen Partridge <owen@bluepeak.test>", "is:received year:2024 from:bluepeak.test")
BY_DOMAIN = ("Total: 91 emails.\nBy sender domain:\n22  bluepeak.test\n20  quillonpartners.test\n18  larkspurtech.test\n"
             "8  northwindbank.test", "is:received year:2024")
VENDORS = ("Total: 82 emails.\nBy sender domain:\n30  larkspurtech.test\n28  bluepeak.test\n24  quillonpartners.test",
           "is:received year:2024 -domain:northwindbank.test")
RHEA_MONTHS = ("Total: 18 emails.\nBy month:\n2  2024-01\n6  2024-02\n5  2024-03\n2  2024-04\n2  2024-05\n1  2024-06",
               "from:rhea year:2024")
BY_CC = ("Total: 40 emails.\nBy Cc recipient:\n7  Marcus Tillery <marcus@acmetalent.test>\n"
         "3  Fatima Zahrani <fatima.zahrani@freemail.test>", "year:2024")


def _check(question: str, *results, today: date = TODAY, stats: dict | None = None) -> askagent.Check:
    """A Check as run() builds it: the question, head(), then each RESULT (a (text, query) pair: a lookup's)."""
    c = askagent.Check()
    c.add(question, asked=True)
    c.add(askagent.head(question, today, OWNER, stats or STATS, "", ""), asked=True)
    for r in results:
        if isinstance(r, tuple):
            c.add(r[0], query=r[1])
        else:
            c.add(r)
    return c


def _act(answer, **kw):
    return {"tool": "answer", "answer": answer, "columns": None, "rows": None, "emails_query": None, "file": None,
            **kw}


def _bad(c, text):
    return askagent.review(_act(text), c)


def _note(c, text) -> str:
    return askagent._draft_lines({"draft": True, "answer": text, "bad": _bad(c, text)})[-1]


def _box(session, paid=True):
    size = askagent.sizes(True, 16000, 6000) if paid else askagent.sizes(False, 6500, 1800)
    return askagent.Mailbox(indexdb.open_mail(session.dir), size, today=TODAY)


def _finish(session, check, answer, ids=()):
    box = _box(session)
    box.ids |= set(ids)
    return askagent.finish(_act(answer), box, check, steps=2)


def _scripted(*actions):
    """Each action in turn, then the last one again (a model that repeats its answer after the repair note)."""
    last = actions[-1]

    class Again:
        def chat(self, req):
            return fake_ai.chat_result(last, req)
    return fake_ai.ScriptedProvider([lambda req, a=a: fake_ai.chat_result(a, req) for a in actions], fallback=Again())


def _run(box, prov, question):
    steps: list = []
    head = askagent.head(question, TODAY, "dana@acmetalent.test", box.stats())
    final = askagent.run(prov.chat, box, question=question, head_text=head, steps=steps, save=lambda st: None,
                         label=lambda _: None, checkpoint=lambda: None)
    return final, steps


def _notes(prov) -> list[str]:
    return [ln for r in prov.requests for ln in r.user.split("\n") if ln.startswith("APP NOTE: ")]


# ------------------------------------------------- r4-ai-pov-1, r4-ai-pov-2, owner-5: numbers of emails with no "emails"
EMAILS_Q = "How many emails did each of them send us in 2024?"
BARE_KEPT = [
    ([BP_SENDERS], "Bluepeak sent us **22 emails** in 2024:\n- Rhea Castellan: 18\n- Owen Partridge: 4"),
    ([BP_SENDERS], "Bluepeak sent us **22 emails** in 2024: Rhea Castellan (18) and Owen Partridge (4)."),
    ([BP_SENDERS], "Bluepeak sent us **22 emails** in 2024: 18 from Rhea Castellan and 4 from Owen Partridge."),
    ([BP_SENDERS], "Top senders: Rhea Castellan 18, Owen Partridge 4."),
    ([BP_SENDERS], "Rhea Castellan sent 18 and Owen Partridge sent 4."),
    ([VENDORS], "**Larkspur Tech** sent the most: 30 emails. Next: Bluepeak (28) and Quillon Partners (24)."),
    ([BY_MONTH], "In 2024 you received 91 emails: 15 in January, 20 in February, 20 in March, 17 in April, 13 in May "
                 "and 6 in June."),
    ([BY_MONTH], "- January: 15\n- February: 20\n- March: 20\n- April: 17"),
    ([BY_MONTH], "January had 15, February 20, March 20, April 17, May 13 and June 6."),
    ([BY_MONTH], "January 2024 had 15, February 20 and March 20."),
    ([BY_MONTH], "In June 2024 we got 6 emails, down from 13 in May."),
    ([BY_MONTH], "March 2024 had 20 emails, 5 more than January's 15."),
    ([BY_MONTH], "February 2024 (20 emails) was busier than January (15)."),
    ([BY_MONTH], "June was the quietest month with 6 emails, compared with 13 in May."),
    # not numbers of emails: a list's numbering, a number of something else
    ([BP_SENDERS], "Rhea Castellan: 3 placements confirmed this year."),
    ([BP_SENDERS], "The top 2 senders were Rhea Castellan and Owen Partridge."),
]
BARE_CAUGHT = [
    ([BP_SENDERS], "Bluepeak sent us **22 emails** in 2024:\n- Rhea Castellan: 4\n- Owen Partridge: 18",
     ["Rhea Castellan: 4 (the count for Rhea Castellan is 18)", "Owen Partridge: 18 (the count for Owen Partridge is 4)"]),
    ([BP_SENDERS], "Bluepeak sent us **22 emails** in 2024: Rhea Castellan (4) and Owen Partridge (18).",
     ["Rhea Castellan (4) (the count for Rhea Castellan is 18)",
      "Owen Partridge (18) (the count for Owen Partridge is 4)"]),
    ([BP_SENDERS], "Bluepeak sent us **22 emails** in 2024: 4 from Rhea Castellan and 18 from Owen Partridge.",
     ["4 from Rhea Castellan (the count for Rhea Castellan is 18)",
      "18 from Owen Partridge (the count for Owen Partridge is 4)"]),
    ([BP_SENDERS], "Top senders: Rhea Castellan 4, Owen Partridge 18.",
     ["Rhea Castellan 4 (the count for Rhea Castellan is 18)", "Owen Partridge 18 (the count for Owen Partridge is 4)"]),
    ([VENDORS], "**Bluepeak** sent the most: 30 emails. Next: Larkspur Tech (28).",
     ["30 emails (the count for bluepeak.test is 28)", "Larkspur Tech (28) (the count for larkspurtech.test is 30)"]),
    ([BY_MONTH], "In 2024 you received 91 emails: 15 in January, 17 in February, 20 in March, 20 in April.",
     ["17 in February (the count for February is 20)", "20 in April (the count for April is 17)"]),
    ([BY_MONTH], "- January: 15\n- February: 17\n- April: 20",
     ["February: 17 (the count for February is 20)", "April: 20 (the count for April is 17)"]),
    ([BY_MONTH], "January 2024 had 15, February 17, March 20, April 20, May 13 and June 6.",
     ["February 17 (the count for February is 20)", "April 20 (the count for April is 17)"]),
    ([BY_MONTH], "In June 2024 we got 6 emails, down from 15 in May.", ["15 in May (the count for May is 13)"]),
    ([BY_MONTH], "April had 17 emails, fewer than March's 17.", ["March's 17 (the count for March is 20)"]),
]


@pytest.mark.parametrize("results, said", BARE_KEPT, ids=[s[:60] for _, s in BARE_KEPT])
def test_a_number_of_emails_written_with_its_key_stands(results, said):
    """r4-ai-pov-1, r4-ai-pov-2: a run of months' "February 20" was read as a date and the answer dropped."""
    assert _bad(_check(EMAILS_Q, *results), said) == []


@pytest.mark.parametrize("results, said, bad", BARE_CAUGHT, ids=[s[:60] for _, s, _ in BARE_CAUGHT])
def test_a_number_of_emails_put_on_another_key_is_caught(results, said, bad):
    """r4-ai-pov-1: only "N emails" was paired with its key; "Rhea Castellan: 4" passed whatever the count."""
    assert _bad(_check(EMAILS_Q, *results), said) == bad


def test_a_month_and_day_is_still_a_date_where_it_is_one():
    """r4-ai-pov-2's trap: "on March 20" is a date even with March's count at 20, and a cited one too."""
    c = _check(EMAILS_Q, BY_MONTH, KAVYA)
    assert _bad(c, "Kavya Raghunathan's interview is on March 20.") == ["March 20"]
    assert _bad(c, "January had 15 emails; the offer came on February 20 [#24].") == ["February 20"]


def test_a_swapped_run_of_months_is_left_out_of_the_answer(indexed_small):
    c = _check(EMAILS_Q, BY_MONTH)
    final = _finish(indexed_small, c, "January had 15, February 17, March 20, April 20, May 13 and June 6.\n\n"
                                      "In 2024 you received 91 emails.")
    assert "February 17" not in final.text and "91 emails" in final.text
    final = _finish(indexed_small, c, "January had 15, February 20, March 20, April 17, May 13 and June 6.")
    assert final.text.startswith("January had 15, February 20") and not final.dropped


# ------------------------------------------------------------------- r4-fixed-a-1: a count of a key in a period
CROSS_Q = "Who sent us the most emails in 2024, and how many did they send each month?"
CROSS_KEPT = [
    ([BY_SENDER, RHEA_MONTHS],
     "Rhea Castellan sent the most in 2024 (**18 emails**). In March 2024 Rhea Castellan sent **5 emails**."),
    ([BY_SENDER, RHEA_MONTHS], "Rhea Castellan sent the most in 2024 (**18 emails**). Rhea Castellan sent **5 emails** "
                               "in March 2024."),
    ([BY_SENDER, RHEA_MONTHS], "Rhea Castellan sent the most in 2024 (**18 emails**), including **5 emails** in March."),
    ([BY_SENDER, RHEA_MONTHS], "| Month | Emails from Rhea Castellan |\n|---|---|\n| 2024-03 | 5 |\n| 2024-04 | 2 |"),
    ([BY_DOMAIN, BP_SENDERS], "Bluepeak sent us the most email in 2024 (**22 emails**). Its top sender is Rhea "
                              "Castellan of Bluepeak with **18 emails**."),
    ([BY_DOMAIN, BP_SENDERS], "Rhea Castellan of Bluepeak sent the most: **18 emails**."),
    ([BY_DOMAIN, BP_SENDERS], "Of the 22 emails from Bluepeak, Rhea Castellan sent 18."),
    ([BY_DOMAIN, BP_SENDERS], "Rhea Castellan sent 18 of the 22 emails from Bluepeak."),
    ([BY_DOMAIN, BP_SENDERS], "Rhea Castellan (Bluepeak) sent 18 of Bluepeak's 22 emails, and Owen Partridge sent 4."),
    ([BY_DOMAIN, BP_SENDERS], "Bluepeak (22 emails): Rhea Castellan 18, Owen Partridge 4."),
]
CROSS_CAUGHT = [
    # the sender's yearly count said of a month (what the old repair note steered the model to)
    ([BY_SENDER, RHEA_MONTHS], "Rhea Castellan sent the most in 2024 (**18 emails**). In March 2024 Rhea Castellan "
                               "sent **18 emails**.", ["18 emails (the count for Rhea Castellan in March 2024 is 5)"]),
    ([BY_SENDER, RHEA_MONTHS], "Rhea Castellan sent **6 emails** in March 2024.",
     ["6 emails (the count for Rhea Castellan in March 2024 is 5)"]),
    ([BY_SENDER, RHEA_MONTHS], "| Month | Emails from Rhea Castellan |\n|---|---|\n| 2024-03 | 2 |\n| 2024-04 | 5 |",
     ["2 emails (the count for 2024-03 is 5)", "5 emails (the count for 2024-04 is 2)"]),
    # the company's total said of its sender
    ([BY_DOMAIN, BP_SENDERS], "Bluepeak sent us the most email in 2024 (**22 emails**). Its top sender is Rhea "
                              "Castellan of Bluepeak with **22 emails**.",
     ["22 emails (the count for Rhea Castellan is 18)"]),
    ([BY_DOMAIN, BP_SENDERS], "Rhea Castellan of Bluepeak sent the most: **22 emails**.",
     ["22 emails (the count for Rhea Castellan is 18)"]),
    ([BY_DOMAIN, BP_SENDERS], "Bluepeak (22 emails): Rhea Castellan 4, Owen Partridge 18.",
     ["Rhea Castellan 4 (the count for Rhea Castellan is 18)", "Owen Partridge 18 (the count for Owen Partridge is 4)"]),
]


@pytest.mark.parametrize("results, said", CROSS_KEPT, ids=[s[:60] for _, s in CROSS_KEPT])
def test_a_count_of_a_key_in_a_period_stands(results, said):
    assert _bad(_check(CROSS_Q, *results), said) == []


@pytest.mark.parametrize("results, said, bad", CROSS_CAUGHT, ids=[s[:60] for _, s, _ in CROSS_CAUGHT])
def test_a_count_said_of_the_wrong_key_or_period_is_caught(results, said, bad):
    assert _bad(_check(CROSS_Q, *results), said) == bad


def test_a_cross_count_with_no_count_of_both_is_not_paired():
    """No lookup counted Rhea's March: a count of both is never checked against her year's or March's total."""
    c = _check(CROSS_Q, BY_SENDER, BY_MONTH)
    assert _bad(c, "In March 2024 Rhea Castellan sent 5 emails.") == ["5 emails"]      # no RESULT shows it
    assert c._paired("In March 2024 Rhea Castellan sent 5 emails.")["bad"] == {}


def test_the_repair_note_names_the_key_and_period_never_copy_the_keys_number():
    c = _check(CROSS_Q, BY_SENDER, RHEA_MONTHS)
    note = _note(c, "In March 2024 Rhea Castellan sent **18 emails**.")
    assert "count gave for that key in that period" in note and "Rhea Castellan in March 2024" in note
    assert "Copy each key's own number" not in note


def test_a_cross_count_survives_the_run_and_a_copied_yearly_count_does_not(indexed_small):
    box = _box(indexed_small)
    right = "Rhea Castellan sent the most in 2024 (**18 emails**). In March 2024 Rhea Castellan sent **5 emails**."
    prov = _scripted({"step": "count", "query": "is:received year:2024", "group_by": "sender"},
                     {"step": "count", "query": "from:rhea year:2024", "group_by": "month"}, {"content": right})
    final, _ = _run(box, prov, CROSS_Q)
    assert "**5 emails**" in final.text and not final.dropped
    wrong = "Rhea Castellan sent the most in 2024 (**18 emails**). In March 2024 Rhea Castellan sent **18 emails**."
    prov = _scripted({"step": "count", "query": "is:received year:2024", "group_by": "sender"},
                     {"step": "count", "query": "from:rhea year:2024", "group_by": "month"}, {"content": wrong})
    final, _ = _run(_box(indexed_small), prov, CROSS_Q)
    assert "In March 2024" not in final.text and final.dropped
    assert any("Rhea Castellan in March 2024" in n for n in _notes(prov))


# ----------------------------------------------------------------------- r4-merge-4, r4-merge-5: Cc, a one-day week
def test_counts_by_cc_are_paired_with_their_person():
    c = _check("Who did we cc the most in 2024?", BY_CC)
    assert _bad(c, "Marcus Tillery was cc'd on 7 emails and Fatima Zahrani on 3 emails in 2024.") == []
    assert _bad(c, "Marcus Tillery was cc'd on 3 emails and Fatima Zahrani on 7 emails in 2024.") == [
        "3 emails (the count for Marcus Tillery is 7)", "7 emails (the count for Fatima Zahrani is 3)"]


def test_a_week_cut_to_one_day_is_that_day():
    assert askagent._key_span("week", "2024-05-05") == (date(2024, 5, 5), date(2024, 5, 5))      # a Sunday
    assert askagent._key_span("week", "2024-05-06") == (date(2024, 5, 6), date(2024, 5, 12))     # a Monday: its week
    assert askagent._key_span("week", "2024-05-27 to 2024-05-31") == (date(2024, 5, 27), date(2024, 5, 31))


def test_the_week_after_a_one_day_week_is_paired(indexed_small):
    """r4-merge-5: a period starting on a Sunday; its first week line is that Sunday alone."""
    query = "after:2024-05-05 before:2024-06-01"
    res = _box(indexed_small).run({"tool": "count", "query": query, "group_by": "week", "order": None, "ids": []})
    assert re.search(r"^\d+  2024-05-05$", res, re.M), res
    week = int(re.search(r"^(\d+)  2024-05-06 to 2024-05-12$", res, re.M).group(1))
    after = int(re.search(r"^(\d+)  2024-05-13 to 2024-05-19$", res, re.M).group(1))
    assert week != after
    c = _check("How many emails did we get each week from Sunday May 5 to the end of May 2024?", (res, query))
    assert _bad(c, f"The week of May 6 had {week} emails.") == []
    assert _bad(c, f"The week of May 6 had {after} emails.") == [
        f"{after} emails (the count for May 6 is {week})"]


# -------------------------------------------------------- r4-ai-pov-3, r4-fixed-a-6: an event's date is the email's
EVENT_Q = "When did Kavya Raghunathan join Northwind Bank, and when was her interview?"
EVENT_KEPT = [
    ([KAVYA], "Kavya Raghunathan joined Northwind Bank on 06/03/2024 [#24]."),
    ([KAVYA], "Kavya Raghunathan joined Northwind Bank on June 3, 2024 [#24]."),
    ([INTERVIEW], "Kavya Raghunathan's interview with Northwind Bank is on 2024-05-09 [#23]."),
    # the email's own day, said as the email's
    ([KAVYA], "Ivy Lockridge's email of 2024-06-04 [#24] says Kavya Raghunathan joined on 06/03/2024."),
    ([KAVYA], "The email confirming she joined came on 2024-06-04 [#24]."),
    ([BLUEPEAK], "Rhea Castellan confirmed the start dates on 2024-06-03 [#98]."),
    # an email that tells the day by the day it was sent ("joined today")
    ([RAVI], "Ravi Kumar joined Contoso Health on 2024-05-13 [#61]."),
    # the mailbox's last day, said of the last email
    ([LAST], "The last email came on 2024-06-30 [#142]."),
    ([LAST], "The mailbox runs from 2023-01-09 to 2024-06-30."),
]
EVENT_CAUGHT = [
    ([KAVYA], "Kavya Raghunathan joined Northwind Bank on June 4, 2024 [#24].",
     ["June 4, 2024 (the day #24 was sent; it says 06/03/2024)"]),
    ([KAVYA], "Kavya Raghunathan started at Northwind Bank on 2024-06-04 [#24].",
     ["2024-06-04 (the day #24 was sent; it says 06/03/2024)"]),
    # a quoted reply's "Sent:" line is no date the email gives
    ([INTERVIEW], "Kavya Raghunathan's interview is on May 6, 2024 [#23].",
     ["May 6, 2024 (the day #23 was sent; it says 05/09/2024)"]),
    # r4-fixed-a-6: the mailbox's last day cited to an email that gives another
    ([KAVYA], "Kavya Raghunathan works at Northwind Bank from 2024-06-30 [#24].", ["2024-06-30 (#24 says 06/03/2024)"]),
]


@pytest.mark.parametrize("results, said", EVENT_KEPT, ids=[s[:60] for _, s in EVENT_KEPT])
def test_an_event_date_the_email_gives_stands(results, said):
    assert _bad(_check(EVENT_Q, *results), said) == []


@pytest.mark.parametrize("results, said, bad", EVENT_CAUGHT, ids=[s[:60] for _, s, _ in EVENT_CAUGHT])
def test_the_day_an_email_was_sent_said_as_an_events_date_is_caught(results, said, bad):
    assert _bad(_check(EVENT_Q, *results), said) == bad


def test_the_repair_note_names_the_emails_own_date():
    c = _check(EVENT_Q, KAVYA)
    note = _note(c, "Kavya Raghunathan joined Northwind Bank on June 4, 2024 [#24].")
    assert "never the day it was sent" in note and "06/03/2024" in note


def test_a_sent_day_said_as_a_start_date_is_left_out_of_the_run(indexed_small):
    wrong = "Kavya Raghunathan joined Northwind Bank on 2024‑06‑04 【#24】."
    prov = _scripted({"step": "search", "query": "Kavya Raghunathan", "order": "oldest"}, {"content": wrong})
    final, _ = _run(_box(indexed_small), prov, EVENT_Q)
    assert "2024-06-04" not in final.text and "2024‑06‑04" not in final.text
    right = "Kavya Raghunathan joined Northwind Bank on 06/03/2024 【#24】."
    prov = _scripted({"step": "search", "query": "Kavya Raghunathan", "order": "oldest"}, {"content": right})
    final, _ = _run(_box(indexed_small), prov, EVENT_Q)
    assert "06/03/2024" in final.text and not final.dropped


# ---------------------------------------------------------- r4-ai-pov-4: a value with no cite is its person's emails'
RATES_Q = "What are Kavya's and Sanjay's rates, and when did they start?"
UNCITED_KEPT = [
    "Kavya Raghunathan bills $66/hr C2C and Sanjay Brightwater bills $69/hr C2C.",
    "Kavya Raghunathan bills $66/hr C2C [#24] and Sanjay Brightwater bills $69/hr C2C.",
    "| Consultant | Rate |\n|---|---|\n| Kavya Raghunathan | $66/hr |\n| Sanjay Brightwater | $69/hr |",
    "Sanjay Brightwater joined Northwind Bank on 2024-05-20.",
    # one person's emails with two amounts: either one, said of that person
    "Priya Natarajan bills $75/hr C2C.",
    "We pay Priya Natarajan $60/hr W2.",
    # two people in one unit: no one person it is said of
    "Kavya Raghunathan and Sanjay Brightwater bill $66/hr and $69/hr.",
]
UNCITED_CAUGHT = [
    ("Kavya Raghunathan bills $66/hr C2C [#24] and Sanjay Brightwater bills $66/hr C2C.",
     ["$66 (the emails about Sanjay Brightwater say $69)"]),
    ("Sanjay Brightwater bills $66/hr C2C.", ["$66 (the emails about Sanjay Brightwater say $69)"]),
    ("| Consultant | Rate |\n|---|---|\n| Kavya Raghunathan | $66/hr |\n| Sanjay Brightwater | $66/hr |",
     ["$66 (the emails about Sanjay Brightwater say $69)"]),
    ("Sanjay Brightwater joined Northwind Bank on 2024-05-21.",
     ["2024-05-21 (the emails about Sanjay Brightwater say 05/20/2024)"]),
    ("Kavya Raghunathan joined Northwind Bank on 2024-06-30.",
     ["2024-06-30 (the emails about Kavya Raghunathan say 06/03/2024)"]),
]


@pytest.mark.parametrize("said", UNCITED_KEPT, ids=[s[:60] for s in UNCITED_KEPT])
def test_an_uncited_value_its_persons_emails_show_stands(said):
    assert _bad(_check(RATES_Q, KAVYA, SANJAY, PRIYA), said) == []


@pytest.mark.parametrize("said, bad", UNCITED_CAUGHT, ids=[s[:60] for s, _ in UNCITED_CAUGHT])
def test_an_uncited_value_of_another_person_is_caught(said, bad):
    assert _bad(_check(RATES_Q, KAVYA, SANJAY, PRIYA), said) == bad


def test_an_uncited_wrong_rate_is_blanked_in_the_table(indexed_small):
    c = _check(RATES_Q, KAVYA, SANJAY)
    final = _finish(indexed_small, c, "| Consultant | Rate |\n|---|---|\n| Kavya Raghunathan | $66/hr |\n"
                                      "| Sanjay Brightwater | $66/hr |")
    assert [cells for cells, _ in final.rows] == [["Kavya Raghunathan", "$66/hr"], ["Sanjay Brightwater", ""]]


# ------------------------------------------------------- r4-ai-pov-8, r4-ai-pov-9: rounded amounts, a long average
ROUND_KEPT = [
    "Kavya Raghunathan bills about $137K a year ($66/hr × 2,080 hours) [#24].",
    "That is roughly $140K a year ($66/hr × 2,080 hours) [#24].",
    "At 40 hours a week she bills about $2.6K a week ($66/hr × 40 hours) [#24].",
    "Kavya Raghunathan bills $137,280 a year ($66/hr × 2,080 hours) [#24].",
]
ROUND_CAUGHT = [
    ("Kavya Raghunathan bills about $150K a year ($66/hr × 2,080 hours) [#24].", ["$150K"]),
    ("Kavya Raghunathan bills $137,000 a year ($66/hr × 2,080 hours) [#24].", ["$137,000"]),
    ("At 40 hours a week she bills about $3.1K a week ($66/hr × 40 hours) [#24].", ["$3.1K"]),
]


@pytest.mark.parametrize("said", ROUND_KEPT, ids=[s[:60] for s in ROUND_KEPT])
def test_a_rounded_worked_out_amount_with_its_operands_stands(said):
    assert _bad(_check("What is Kavya's annual billing?", KAVYA), said) == []


@pytest.mark.parametrize("said, bad", ROUND_CAUGHT, ids=[s[:60] for s, _ in ROUND_CAUGHT])
def test_a_rounded_amount_its_operands_do_not_give_is_caught(said, bad):
    assert _bad(_check("What is Kavya's annual billing?", KAVYA), said) == bad


NAMES = ["Arjun Castellano", "Sofia Delacroix", "Lucas Ferrante", "Noor Valencia", "Fatima Zahrani", "Greta Solberg",
         "Ines Valcourt", "Wendell Abernathy", "Tomas Okafor", "Mira Lindqvist", "Hugo Brannigan", "Leila Ostrova",
         "Pavel Moretti", "Anya Fairbanks"]
RATES = [68, 72, 70, 76, 64, 69, 58, 80, 71, 66, 74, 62, 67, 73]


def _placements() -> tuple[str, str]:
    rows = []
    for n, (name, rate) in enumerate(zip(NAMES, RATES)):
        d = date(2024, 2, 5) + timedelta(days=9 * n)
        rows.append(f"#{70 + n} | {d.isoformat()} 09:00 | From: Selma Brightman <selma@larkspurtech.test> | To: Dana "
                    f"Whitfield <dana@acmetalent.test> | Subject: Start confirmed - {name}\n{name} joined Tailspin "
                    f"Retail on {d.strftime('%m/%d/%Y')} at ${rate}/hr C2C.")
    return f"{len(rows)} emails match, the oldest first.\n" + "\n".join(rows), "start confirmed year:2024"


def test_an_average_over_many_amounts_of_one_result_stands():
    """r4-ai-pov-9: only 2 to 12 amounts of one RESULT gave an average; 14 placements' mean was refused."""
    c = _check("What is the average bill rate of our 2024 placements?", _placements())
    mean = sum(RATES) / len(RATES)
    assert _bad(c, f"Across the 14 placements the average bill rate is **${mean:.2f}/hr**, ranging from $58/hr "
                   f"[#76] to $80/hr [#77].") == []
    assert _bad(c, f"Across the 14 placements the average bill rate is **${mean + 1:.2f}/hr**.") == [f"${mean + 1:.2f}"]
    other = sum(RATES[:12]) / 12
    assert _bad(c, f"Across the 14 placements the average bill rate is **${other:.2f}/hr**.") == [f"${other:.2f}"]


# --------------------------------------------------- r4-merge-2, r4-fixed-b-2: a thing sent in one email each
SUBM = ("Total: 14 emails.", "submission -is:reply is:sent after:2024-03-01 before:2024-04-01")
SUBM_ALL = ("Total: 14 emails.", "submission is:sent after:2024-03-01 before:2024-04-01")
REQ = ("Total: 8 emails.", "from:bluepeak.test -is:reply year:2024")
REQ_DOMAINS = ("Total: 13 emails.\nBy sender domain:\n4  larkspurtech.test\n4  northwindbank.test\n3  contosohealth.test\n"
               "2  quillonpartners.test", "requirement -is:reply is:received year:2024")
ONE_EACH_KEPT = [
    ([SUBM], "We sent 14 submission emails in March 2024."),
    ([SUBM], "We sent 14 Java submission emails in March 2024."),
    ([SUBM], "We sent 14 candidate submission emails in March 2024."),
    ([SUBM], "We sent **14** submissions in March 2024."),
    # r5-fixed-b-10 (updated): a count whose query names no thing is of what the question names; this question
    # asks about submissions, so the count that stands for "8 requirements" names requirements
    ([("Total: 8 emails.", "requirement from:bluepeak.test -is:reply year:2024")],
     "Bluepeak sent us **8** requirements in 2024."),
    ([REQ], "Bluepeak sent us 8 new requirement emails in 2024."),
    ([REQ_DOMAINS], "Larkspur Tech sent 4 requirements, Northwind Bank 4 and Contoso Health 3."),
]
ONE_EACH_CAUGHT = [
    ([SUBM], "We sent 15 submission emails in March 2024.", ["15 submission emails"]),
    # replies counted too: an email count, not one per submission
    ([SUBM_ALL], "We sent 14 submissions in March 2024.", ["14 submissions (an email count)"]),
]


@pytest.mark.parametrize("results, said", ONE_EACH_KEPT, ids=[s[:60] for _, s in ONE_EACH_KEPT])
def test_a_count_of_one_email_each_said_as_emails_or_things_stands(results, said):
    assert _bad(_check("How many submissions did we send in March 2024?", *results), said) == []


@pytest.mark.parametrize("results, said, bad", ONE_EACH_CAUGHT, ids=[s[:60] for _, s, _ in ONE_EACH_CAUGHT])
def test_a_count_of_one_email_each_that_count_did_not_give_is_caught(results, said, bad):
    assert _bad(_check("How many submissions did we send in March 2024?", *results), said) == bad


def test_things_counted_one_email_each_are_said_as_emails_in_the_answer(indexed_small):
    """r4-fixed-b-2: "8 requirements" of a requirement-email count was dropped; it is now said as what it is."""
    c = _check("How many requirements did Bluepeak send us this year?", REQ)
    final = _finish(indexed_small, c, "Bluepeak sent us **8** requirements in 2024.")
    assert final.text == "Bluepeak sent us **8** requirement emails in 2024." and not final.dropped
    c = _check("Which client sent the most requirements?", REQ_DOMAINS)
    final = _finish(indexed_small, c, "Larkspur Tech and Northwind Bank sent the most requirements: 4 each.")
    assert "requirement emails: 4 each" in final.text and not final.dropped
    c = _check("How many submissions did we send in March 2024?", SUBM)
    final = _finish(indexed_small, c, "We sent 14 submissions in March 2024.")
    assert final.text == "We sent 14 submission emails in March 2024."


def test_the_repair_note_says_submissions_are_one_email_each():
    """r4-merge-2: the note told the model to count submissions by reading, against SYSTEM."""
    c = _check("How many submissions did we send in March 2024?", SUBM_ALL)
    note = _note(c, "We sent 14 submissions in March 2024.")
    assert 'Say each as "N submission emails"' in note
    assert "or submissions" not in note
    c = _check("How many requirements came in?", ("Total: 8 emails.", "requirement is:received year:2024"))
    assert 'Say each as "N requirement emails"' in _note(c, "We received 8 requirements in 2024.")


# ------------------------------------------------------------------------ r4-fixed-a-5: "paying" said as what is so
PAYING_Q = "Are we paying Arjun Castellano $60/hr W2?"
PAYING_KEPT = [
    "If you are paying Arjun Castellano $60/hr W2 against his $68/hr C2C bill rate [#98], the margin is $8/hr.",
    "Paying him $60/hr W2 against $68/hr C2C [#98] leaves $8/hr.",
    "No email shows a pay rate for Arjun Castellano; his bill rate is $68/hr C2C [#98].",
]
PAYING_CAUGHT = [
    ("We are paying Arjun Castellano $60/hr W2.", ["$60 (the question's own value)"]),
    ("Arjun Castellano: we are paying him $60/hr W2; Rhea's email gives his bill rate as $68/hr C2C [#98].",
     ["$60 (the question's own value)"]),
    ("We're paying Arjun Castellano $60/hr W2.", ["$60 (the question's own value)"]),
    ("Yes, we are paying Arjun Castellano $60/hr W2.", ["$60 (the question's own value)"]),
]


@pytest.mark.parametrize("said", PAYING_KEPT, ids=[s[:60] for s in PAYING_KEPT])
def test_paying_in_a_what_if_stands(said):
    assert _bad(_check(PAYING_Q, BLUEPEAK), said) == []


@pytest.mark.parametrize("said, bad", PAYING_CAUGHT, ids=[s[:60] for s, _ in PAYING_CAUGHT])
def test_paying_said_as_what_is_so_is_caught(said, bad):
    assert _bad(_check(PAYING_Q, BLUEPEAK), said) == bad


# ------------------------------------------------------------- r4-fixed-b-3: a compact range, "the week of" a period
LAST_WEEK = ("Total: 1 emails.", "is:received after:2024-06-24 before:2024-07-01")
MARCH = ("Total: 20 emails.", "is:received after:2024-03-01 before:2024-04-01")
RANGE_KEPT = [
    ([LAST_WEEK], "We received 1 email last week (June 24 – 30, 2024)."),
    ([LAST_WEEK], "We received 1 email last week (Jun 24–30)."),
    ([LAST_WEEK], "Last week (June 24–30, 2024): **1 email**."),
    ([LAST_WEEK], "We received 1 email for the week of 2024-06-24."),
    ([LAST_WEEK], "For the week starting June 24, 2024, we received 1 email."),
    ([LAST_WEEK], "We received 1 email last week (June 24 – June 30, 2024)."),
    ([MARCH], "We received 20 emails in March 2024 (March 1–31, 2024)."),
    ([MARCH], "We received 20 emails from March 1 through 31, 2024."),
]
RANGE_CAUGHT = [
    ([LAST_WEEK], "We received 1 email last week (June 23–30, 2024).", ["June 23"]),
    ([LAST_WEEK], "We received 1 email last week (June 24–29, 2024).", ["29, 2024"]),
    ([LAST_WEEK], "We received 1 email for the week of 2024-06-17.", ["2024-06-17"]),
    ([MARCH], "We received 20 emails in March 2024 (March 2–31, 2024).", ["March 2"]),
]


@pytest.mark.parametrize("results, said", RANGE_KEPT, ids=[s[:60] for _, s in RANGE_KEPT])
def test_a_compact_range_of_the_lookups_period_stands(results, said):
    assert _bad(_check("How many emails did we get?", *results), said) == []


@pytest.mark.parametrize("results, said, bad", RANGE_CAUGHT, ids=[s[:60] for _, s, _ in RANGE_CAUGHT])
def test_a_range_the_lookup_did_not_filter_on_is_caught(results, said, bad):
    assert _bad(_check("How many emails did we get?", *results), said) == bad


def test_a_compact_range_is_two_dates():
    hits = askagent._date_hits("We received 1 email (June 24–30, 2024).")
    assert [(h[2], h[3]) for h in hits] == [("June 24", {(2024, 6, 24)}), ("30, 2024", {(2024, 6, 30)})]
    assert askagent._dates("from March 1 through 31, 2024") == {(2024, 3, 1), (2024, 3, 31)}
    assert askagent._dates("We sent 24–30 emails") == set()          # no month: no date
    assert (2024, 6, 24) not in askagent._dates("June 30–24, 2024")     # no range runs backwards


# ------------------------------------------------------------------------- r4-product-8: "from 4 emails" read
PLACED = ("Here are the confirmed placements, grouped by client.\n\n## Placements by client\n\n**Northwind Bank**\n\n"
          "| Candidate | Start date | Rate | Vendor |\n|---|---|---|---|\n"
          "| Arjun Castellano | 2024‑06‑10 | $68/hr C2C | Bluepeak Systems 【#98】 |\n"
          "| Sofia Delacroix | 2024‑06‑17 | $72/hr C2C | Bluepeak Systems 【#98】 |\n\n**Tailspin Retail**\n\n"
          "| Candidate | Start date | Rate | Vendor |\n|---|---|---|---|\n"
          "| Lucas Ferrante | 2024‑05‑06 | $70/hr | Larkspur Tech 【#100】 |\n"
          "| Noor Valencia | 2024‑05‑13 | $76/hr | Larkspur Tech 【#100】 |\n\n**Contoso Health**\n\n"
          "| Candidate | Start date | Rate | Vendor |\n|---|---|---|---|\n"
          "| Fatima Zahrani | 2024‑04‑01 | $64/hr C2C | Larkspur Tech 【#30】 |\n"
          "| Greta Solberg | 2024‑02‑12 | $69/hr C2C | Larkspur Tech 【#89】 |")
READ_STEPS = ({"step": "search", "query": "start date OR offer OR joined OR onboarding", "order": "best"},
              {"step": "read", "ids": [98, 100]}, {"step": "read", "ids": [30, 89]})


@pytest.mark.parametrize("head", ["We placed **6** consultants, from 4 emails.",
                                  "**6** consultants were confirmed (read from 4 emails).",
                                  "6 placements were confirmed across 4 emails."])
@pytest.mark.parametrize("paid", [False, True])
def test_the_number_of_emails_read_said_as_from_n_emails_stands(indexed_small, head, paid):
    text = PLACED.replace("Here are the confirmed placements, grouped by client.", head)
    final, steps = _run(_box(indexed_small, paid), _scripted(*READ_STEPS, {"content": text}),
                        "summarize the start confirmations per client")
    assert [s.get("bad") for s in steps if s.get("draft")] == [[]] or not any(
        s.get("bad") for s in steps if s.get("draft"))
    assert final.text.startswith(head) and not final.dropped


@pytest.mark.parametrize("said, bad", [("We placed 6 consultants, from 5 emails.", "5 emails"),
                                       ("Rhea Castellan sent the offer in 4 emails.", "4 emails"),
                                       ("Bluepeak sent 4 emails.", "4 emails")])
def test_a_number_of_emails_not_read_is_caught(indexed_small, said, bad):
    box = _box(indexed_small)
    box.ids |= {98, 100, 30, 89}                 # shown by a search before
    c = _check("summarize the start confirmations per client")
    for ids in ([98, 100], [30, 89]):
        out = box.run({"tool": "read", "ids": ids, "query": None, "order": None, "group_by": None})
        assert out.startswith("#"), out
        c.add(out)
    assert bad in c.unsupported(said)
    assert "4 emails" not in c.unsupported("We placed 6 consultants, from 4 emails.")


# -------------------------------------------------------------------- owner-5: weekends, weekdays, the busiest day
SEPT_Q = "How many emails did we get in September 2026, and how many on weekends?"
SEPT_TODAY = date(2026, 12, 17)
SEPT_STATS = {"n_items": 5000, "date_from": "2024-01-02", "date_to": "2026-12-16", "own_domains": ["acmetalent.test"],
              "tz_min": 0}
WEEKEND = {date(2026, 9, 5): 2, date(2026, 9, 6): 1, date(2026, 9, 12): 3, date(2026, 9, 13): 0,
           date(2026, 9, 19): 1, date(2026, 9, 20): 0, date(2026, 9, 26): 2, date(2026, 9, 27): 0}


def _september() -> tuple[tuple[str, str], dict]:
    """A count by day of the Gmail habit's September (after:2026-08-31 reads from August 31): 243 emails, 9 of them
    on the weekends."""
    days, d, n = {}, date(2026, 8, 31), 0
    while d <= date(2026, 9, 30):
        if d.month == 8:
            days[d] = 4
        elif d in WEEKEND:
            days[d] = WEEKEND[d]
        else:
            days[d] = 11 if n < 10 else 10
            n += 1
        d += timedelta(days=1)
    lines = "\n".join(f"{c}  {d.isoformat()} {d.strftime('%a')}" for d, c in days.items())
    return (f"Total: {sum(days.values())} emails.\nBy day:\n{lines}", "after:2026-08-31 before:2026-10-01"), days


def _sept_check():
    res, days = _september()
    return _check(SEPT_Q, res, today=SEPT_TODAY, stats=SEPT_STATS), days


def test_the_septembers_numbers():
    _, days = _september()
    assert sum(days.values()) == 243 and sum(WEEKEND.values()) == 9
    assert sum(c for d, c in days.items() if d.month == 9) == 239


def _sept(days, a, b, weekend=None):
    return int(sum(c for d, c in days.items() if a <= d <= b and (weekend is None or (d.weekday() >= 5) == weekend)))


PARTS_KEPT = [
    "We received 243 emails from August 31 to September 30, 2026, and 9 of them came on weekends.",
    "In September 2026 we received 239 emails; 9 came on weekends.",
    "September 2026: 239 emails, 230 on weekdays and 9 on weekends.",
    "Of the 239 emails in September 2026, 9 came on weekends and 230 on weekdays.",
    "In September 2026 we received 9 emails on weekends.",
    "Weekend emails in September 2026: 9.",
    "On Saturdays and Sundays in September 2026 we received 9 emails.",
    "The weekend of September 12–13, 2026 had 3 emails.",
    "6 emails came on September 5, 6, 12 and 13.",
    "The busiest day in September 2026 had 11 emails.",
    "The quietest day in September 2026 had 0 emails.",
    "That day, September 12, 2026, had 3 emails.",
    "The first 10 days of September 2026 had 91 emails.",
]
PARTS_CAUGHT = [
    ("In September 2026, 243 emails came on weekends.",
     ["243 emails (the days of weekends in September 2026 add up to 9)"]),
    ("In September 2026 we received 239 emails on weekends.",
     ["239 emails (the days of weekends in September 2026 add up to 9)"]),
    ("We received 243 emails on weekends.", ["243 emails (the days of weekends add up to 9)"]),
    ("In September 2026 we received 239 emails; 12 came on weekends.",
     ["12 came on weekends (the days of weekends in September 2026 add up to 9)"]),
    ("September 2026: 239 emails, 200 on weekdays and 9 on weekends.",
     ["200 on weekdays (the days of weekdays in September 2026 add up to 230)"]),
    ("The weekend of September 5–6, 2026 had 4 emails.",
     ["4 emails (the days of weekend in September 5 to 6, 2026 add up to 3)"]),
    ("9 emails came on September 5, 6, 12 and 13.", ["9 emails"]),
    ("The busiest day in September 2026 had 239 emails.", ["239 emails (the busiest day of September 2026 had 11)"]),
    ("The quietest day in September 2026 had 1 email.", ["1 email (the quietest day of September 2026 had 0)"]),
    ("The first 10 days of September 2026 had 239 emails.", ["239 emails"]),
]


@pytest.mark.parametrize("said", PARTS_KEPT, ids=[s[:60] for s in PARTS_KEPT])
def test_a_count_of_a_part_of_a_period_from_a_count_by_day_stands(said):
    c, days = _sept_check()
    assert _sept(days, date(2026, 9, 1), date(2026, 9, 10)) == 91
    assert _bad(c, said) == []


@pytest.mark.parametrize("said, bad", PARTS_CAUGHT, ids=[s[:60] for s, _ in PARTS_CAUGHT])
def test_a_periods_count_said_of_a_part_of_it_is_caught(said, bad):
    c, _ = _sept_check()
    assert _bad(c, said) == bad


def test_a_weekend_count_per_week_and_per_month_stands():
    """owner-5: weekend and weekday totals per week, per month and of the whole series are buckets of the days."""
    c, days = _sept_check()
    second = _sept(days, date(2026, 9, 7), date(2026, 9, 13), weekend=True)
    assert second == 3
    assert _bad(c, "The second weekend of September 2026 (September 12–13) brought 3 emails.") == []
    assert _bad(c, f"Weekdays in the week of September 7, 2026: "
                   f"{_sept(days, date(2026, 9, 7), date(2026, 9, 13), weekend=False)} emails.") == []


# ------------------------------------------------- merge (engine's RESULT spans): the days a lookup covered
SPAN_KEPT = ["We got {n} emails from May 1 to May 31, 2024.", "We got {n} emails in May 2024 (2024-05-01 to 2024-05-31)."]
SPAN_CAUGHT = ["Kavya Raghunathan started on 2024-05-01.", "Kavya Raghunathan's interview was on May 31, 2024."]


@pytest.mark.parametrize("said, caught", [(s, False) for s in SPAN_KEPT] + [(s, True) for s in SPAN_CAUGHT])
def test_the_days_a_count_covered_bound_its_period_only(indexed_small, said, caught):
    """The count RESULT now says its days ('Total: 21 emails, 2024-05-01 to 2024-05-31.'): a period bound of that
    count, never the day of an event no email gives."""
    box = _box(indexed_small)
    q = "after:2024-05-01 before:2024-06-01"
    out = box.run({"tool": "count", "query": q})
    assert ", 2024-05-01 to 2024-05-31." in out.split("\n")[0]
    n = out.split()[1]
    c = _check("how many emails did we get in May 2024, and when did Kavya Raghunathan start?", (out, q))
    assert bool(askagent.review(_act(said.format(n=n)), c)) is caught
