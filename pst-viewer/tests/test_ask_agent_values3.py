"""The lookup's answer checker, round 3: values (askagent.Check and its value readers, the repair note).

Both directions, each with a table of cases. A correct answer survives: the user's own values said as theirs (a
threshold, a what-if, a requested draft's new rate) and worked with (a margin, a difference); a rate times the
hours of a week, a month or a year; per-group averages from the cites right after each, and their difference;
"no emails on <day>" after a lookup of that day; a count of requirement emails; "2 W2 consultants". An invented or
misplaced value is caught: the user's value said as an email's ("Yes, her rate is $60/hr"); a count row of a
grouped count swapped with another key's; a run of days no one asked for; a lookup's own period bound said as an
event's date; another candidate's rate re-cited to that candidate's email. Synthetic names only."""

from __future__ import annotations

import re
from datetime import date, timedelta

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
INTERVIEW = ("#23 | 2024-05-06 15:00 | From: Ivy Lockridge <ivy@quillonpartners.test> | To: Dana Whitfield "
             "<dana@acmetalent.test> | Subject: RE: Submission - Kavya Raghunathan - Java\nHi Dana, Interview "
             "scheduled for Kavya Raghunathan with Northwind Bank on 05/09/2024 at 11 AM.")
SANJAY = ("#36 | 2024-05-21 09:00 | From: Selma Brightman <selma@larkspurtech.test> | To: Dana Whitfield "
          "<dana@acmetalent.test> | Subject: RE: Submission - Sanjay Brightwater - Java\nHi Dana, Good news: Sanjay "
          "Brightwater has joined Northwind Bank on 05/20/2024. Billing through Larkspur Tech at $69/hr C2C.")
BLUEPEAK = ("#98 | 2024-06-03 09:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield "
            "<dana@acmetalent.test> | Subject: Start date confirmed - Northwind Bank via Bluepeak Systems\n"
            "Arjun Castellano - start date confirmed for 06/10/2024 - rate $68/hr C2C.\n"
            "Sofia Delacroix - start date confirmed for 06/17/2024 - rate $72/hr C2C.")
ROHAN = ("#27 | 2024-03-19 09:10 | From: Owen Partridge <owen@bluepeak.test> | To: Dana Whitfield "
         "<dana@acmetalent.test> | Subject: Onboarding confirmation - Northwind Bank\nRohan Talwarkar has joined "
         "Northwind Bank on 03/18/2024 through Bluepeak Systems at $70/hr C2C.")
ROLES = ("#40 | 2024-04-02 10:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield "
         "<dana@acmetalent.test> | Subject: Java roles\nHi Dana, we have 2 openings for Java developers on W2 and 3 "
         "on C2C. Bill rate is $70/hr C2C, $62/hr W2. Start 2024-05-06.")
STATS = {"n_items": 216, "date_from": "2023-01-09", "date_to": "2024-06-30", "own_domains": ["acmetalent.test"],
         "tz_min": 0}

# count RESULTs as Mailbox.count writes them, with the query each came from
BY_MONTH = ("Total: 91 emails.\nBy month:\n15  2024-01\n20  2024-02\n20  2024-03\n17  2024-04\n13  2024-05\n"
            "6  2024-06", "is:received year:2024")
BY_WEEK = ("Total: 17 emails.\nBy week (each starts on the Monday shown):\n4  2024-04-01\n5  2024-04-08\n"
           "4  2024-04-15\n2  2024-04-22\n2  2024-04-29", "is:received after:2024-04-01 before:2024-05-01")
BY_DAY = ("Total: 3 emails.\nBy day:\n1  2024-06-03 Mon\n1  2024-06-04 Tue\n1  2024-06-07 Fri",
          "is:received after:2024-06-01 before:2024-06-08")
BY_SENDER = ("Total: 64 emails.\nBy sender:\n12  Priya Shah <priya@northwindbank.test>\n"
             "9  Ravi Kumar <ravi@bluepeak.test>\n4  Owen Partridge <owen@bluepeak.test>", "is:received year:2024")
BY_DOMAIN = ("Total: 13 emails.\nBy sender domain:\n4  larkspurtech.test\n4  northwindbank.test\n3  contosohealth.test\n"
             "2  quillonpartners.test", "requirement -is:reply is:received")


def _check(question: str, *results, earlier: str = "", hint: str = "") -> askagent.Check:
    """A Check as run() builds it: the question, head(), then each RESULT (a (text, query) pair: a lookup's)."""
    c = askagent.Check()
    c.add(question, asked=True)
    c.add(askagent.head(question, TODAY, "Dana Whitfield <dana@acmetalent.test>", STATS, earlier, hint), asked=True)
    for r in results:
        if isinstance(r, tuple):
            c.add(r[0], query=r[1])
        else:
            c.add(r)
    return c


def _act(answer, **kw):
    return {"tool": "answer", "answer": answer, "columns": None, "rows": None, "emails_query": None, "file": None,
            **kw}


def _box(session, paid=True):
    size = askagent.sizes(True, 16000, 6000) if paid else askagent.sizes(False, 6500, 1800)
    return askagent.Mailbox(indexdb.open_mail(session.dir), size, today=TODAY)


def _finish(session, check, answer, ids):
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


def _run(box, prov, question, steps=None):
    head = askagent.head(question, TODAY, "dana@acmetalent.test", box.stats())
    return askagent.run(prov.chat, box, question=question, head_text=head, steps=[] if steps is None else steps,
                        save=lambda st: None, label=lambda _: None, checkpoint=lambda: None)


def _notes(prov) -> list[str]:
    return [ln for r in prov.requests for ln in r.user.split("\n") if ln.startswith("APP NOTE: ")]


# ---------------------------------------------------------------------------------- r3-ai-pov-1: the user's values
THRESHOLD = "Is Kavya Raghunathan's rate above $60/hr?"
MARGIN = "What's our margin on Kavya Raghunathan if we pay her $55/hr?"
USERS_KEPT = [
    (THRESHOLD, "Yes. Kavya Raghunathan bills **$66/hr** C2C [#24], which is $6/hr above $60/hr."),
    (THRESHOLD, "Kavya Raghunathan bills $66/hr C2C [#24], above your $60/hr."),
    (THRESHOLD, "Yes, Kavya Raghunathan bills $66/hr C2C [#24], $6/hr over the $60/hr threshold."),
    (MARGIN, "Kavya Raghunathan bills **$66/hr** C2C [#24]; paying her $55/hr leaves a margin of **$11/hr**."),
    (MARGIN, "Bill rate $66/hr [#24] minus pay $55/hr = $11/hr margin."),
    (MARGIN, "Kavya Raghunathan bills $66/hr [#24]. If we pay her $55/hr, the margin is $11/hr."),
    ("Does anyone at Northwind Bank bill over $90/hr?", "No one in these emails bills over $90/hr."),
    ("Did Bluepeak send more than 100 emails?", "No: Bluepeak sent 63 emails, fewer than 100."),
]
USERS_CAUGHT = [
    # the user's value said as an email's: a premise confirmed, a value cited, a comparison with nothing shown
    ("Is Kavya Raghunathan's rate $60/hr?", "Yes, Kavya Raghunathan's rate is $60/hr.", ["$60"]),
    ("Is Kavya Raghunathan's rate $60/hr?", "Kavya Raghunathan's rate is $60/hr.", ["$60"]),
    ("Is Kavya Raghunathan's rate $60/hr?", "Kavya Raghunathan's rate is $60/hr [#24].", ["$60"]),
    (THRESHOLD, "Yes, Kavya Raghunathan's rate is above $60/hr.", ["$60"]),
    ("Is Arjun Castellano's rate over $90/hr?", "Arjun Castellano's rate is over $90/hr.", ["$90"]),
    # a worked-out value that does not follow from what is written
    (MARGIN, "Kavya Raghunathan bills $66/hr [#24]; paying her $55/hr leaves a margin of $13/hr.", ["$13"]),
    (THRESHOLD, "Kavya Raghunathan bills $66/hr [#24], which is $8/hr above $60/hr.", ["$8"]),
]


@pytest.mark.parametrize("question, said", USERS_KEPT, ids=[s[:50] for _, s in USERS_KEPT])
def test_the_users_own_values_said_as_theirs_stand(question, said):
    c = _check(question, KAVYA, SANJAY, BLUEPEAK, ("Total: 63 emails.", "from:bluepeak.test"))
    assert askagent.review(_act(said), c) == []


@pytest.mark.parametrize("question, said, bad", USERS_CAUGHT, ids=[s[:50] for _, s, _ in USERS_CAUGHT])
def test_the_users_value_said_as_an_emails_is_caught(question, said, bad):
    c = _check(question, KAVYA, SANJAY, BLUEPEAK)
    assert c.unsupported(said) == bad


def test_the_repair_note_says_how_to_say_the_users_value(indexed_small):
    """The note never tells the model to delete the user's own value: it says how to say it."""
    c = _check("Is Kavya Raghunathan's rate $60/hr?", KAVYA)
    bad = askagent.review(_act("Yes, Kavya Raghunathan's rate is $60/hr."), c)
    assert bad == ["$60 (the question's own value)"]
    note = askagent._draft_lines({"draft": True, "answer": "x", "bad": bad})[-1]
    assert 'no RESULT shows these values of the draft, which come from the question: "$60"' in note
    assert "Say them only as the user's" in note and "with no [#id] right after them" in note
    assert "the user's own values said as theirs" in note


@pytest.mark.parametrize("paid", [False, True])
def test_a_threshold_question_is_answered_on_both_plans(indexed_small, paid):
    """r3-ai-pov-1: both plans ended with an empty answer and failed=True."""
    said = {"content": "Yes. Kavya Raghunathan bills **$66/hr** C2C 【#24】, which is $6/hr above $60/hr."}
    prov = _scripted({"step": "search", "query": "Kavya Raghunathan", "order": "newest"}, said)
    final = _run(_box(indexed_small, paid), prov, THRESHOLD)
    assert not final.failed and final.dropped == 0 and "$6/hr above $60/hr" in final.text
    assert not [n for n in _notes(prov) if "$60" in n]


# --------------------------------------------------------------------------- r3-ai-pov-6: a draft's new values
DRAFT_Q = "Write to Rhea that Arjun Castellano will now start on June 24, 2024 at $70/hr"
DRAFTS_KEPT = [
    "Hi Rhea,\n\nA quick update on Arjun Castellano: his start date at Northwind Bank moves from 06/10/2024 to "
    "**June 24, 2024**, and his rate is now **$70/hr** C2C (was $68/hr) [#98].\n\nThanks,\nDana",
    "Hi Rhea,\n\nArjun Castellano's start date moves to **June 24, 2024** and his rate is now **$70/hr** C2C. His "
    "earlier confirmation was for 06/10/2024 at $68/hr [#98].\n\nThanks,\nDana",
]
DRAFTS_CAUGHT = [
    # the user's new rate said to be what the email confirmed (its cite right after it): #98 says $68
    ("As your email confirmed, Arjun Castellano's rate is $70/hr [#98].", ["$70 (the question's own value)"]),
    ("Arjun Castellano starts on June 24, 2024 [#98].", ["June 24, 2024 (the question's own value)"]),
]


@pytest.mark.parametrize("said", DRAFTS_KEPT, ids=["cite after the old rate", "own sentence"])
def test_a_drafts_new_values_stand_beside_a_cite(indexed_small, said):
    c = _check(DRAFT_Q, BLUEPEAK)
    assert c.writes and askagent.review(_act(said), c) == []
    final = _finish(indexed_small, c, said, [98])
    assert final.dropped == 0 and "June 24, 2024" in final.text and "$70/hr" in final.text


@pytest.mark.parametrize("said, bad", DRAFTS_CAUGHT, ids=[s[:40] for s, _ in DRAFTS_CAUGHT])
def test_a_drafts_new_value_cited_to_an_email_is_caught(indexed_small, said, bad):
    c = _check(DRAFT_Q, BLUEPEAK)
    assert askagent.review(_act(said), c) == bad
    assert _finish(indexed_small, c, said, [98]).text == ""


def test_a_draft_with_the_users_values_survives_the_run(indexed_small):
    """r3-ai-pov-6: the final draft was 'Hi Rhea,\\n\\nThanks,\\nDana', shown as a success."""
    said = {"content": DRAFTS_KEPT[0].replace("[#98]", "【#98】")}
    prov = _scripted({"step": "search", "query": "Arjun Castellano", "order": "newest"}, said)
    final = _run(_box(indexed_small), prov, DRAFT_Q)
    assert final.dropped == 0 and "**$70/hr** C2C (was $68/hr)" in final.text and "June 24, 2024" in final.text


# ---------------------------------------------------------------------------------- r3-ai-pov-2: rate × hours
HOURS_KEPT = [
    ("How much does Kavya Raghunathan bill for a 40-hour week?",
     "Kavya Raghunathan bills **$66/hr** C2C [#24], so a 40-hour week comes to **$2,640**."),
    ("How much does Kavya Raghunathan bill for a 40-hour week?",
     "Kavya Raghunathan bills $66/hr [#24]. For a 40-hour week that is 40 × $66 = $2,640."),
    ("What is Kavya Raghunathan's weekly billing?", "At $66/hr [#24], a 40-hour week is $2,640."),
    ("What is the monthly billing for Kavya Raghunathan?",
     "Kavya Raghunathan bills $66/hr [#24]; at 160 hours a month that is about **$10,560** a month."),
    ("What does Kavya Raghunathan bill in a year?",
     "Kavya bills $66/hr [#24], which is roughly $137,280 a year at 2,080 hours."),
    ("What does Kavya Raghunathan bill in a year?",
     "At $66/hr [#24], a 40-hour week is $2,640, and 52 weeks of it is $137,280."),
    ("How much is 45 hours of Kavya Raghunathan's time?", "45 × $66/hr [#24] = $2,970."),
    # hours the user says were worked are theirs to multiply by
    ("Kavya worked 45 hours this week; what is the bill?",
     "Kavya worked 45 hours at $66/hr [#24], so the bill is $2,970."),
]
HOURS_CAUGHT = [
    ("How much does Kavya Raghunathan bill for a 40-hour week?",
     "Kavya Raghunathan bills $66/hr [#24], so a 40-hour week comes to $2,700.", ["$2,700"]),
    ("What is the monthly billing for Kavya Raghunathan?",
     "At $66/hr [#24], a month (160 hours) is about $11,000.", ["$11,000"]),
    # hours a timesheet logged are a fact to show, never the standard month
    ("What did Kavya Raghunathan bill in May?", "Kavya logged 172 hours in May, so $11,352.", ["$11,352", "172"]),
    ("What did Kavya Raghunathan bill in May?", "Kavya logged 160 hours in May [#24], so $10,560 [#24].",
     ["$10,560", "160"]),
    # a number the question typed for something else ("top 5") is no factor of an amount
    ("Show the top 5 rates.", "Kavya Raghunathan bills $66/hr [#24] (top 5 rates shown), so $330.", ["$330"]),
]


@pytest.mark.parametrize("question, said", HOURS_KEPT, ids=[s[:50] for _, s in HOURS_KEPT])
def test_a_rate_times_the_hours_of_a_week_month_or_year(question, said):
    assert _check(question, KAVYA).unsupported(said) == []


@pytest.mark.parametrize("question, said, bad", HOURS_CAUGHT, ids=[s[:50] for _, s, _ in HOURS_CAUGHT])
def test_a_wrong_product_or_logged_hours_are_caught(question, said, bad):
    assert _check(question, KAVYA).unsupported(said) == bad


@pytest.mark.parametrize("paid", [False, True])
def test_a_weekly_billing_question_keeps_its_total_on_both_plans(indexed_small, paid):
    said = {"content": "Kavya Raghunathan bills **$66/hr** C2C 【#24】. A 40‑hour week: 40 × $66 = **$2,640**."}
    prov = _scripted({"step": "search", "query": "Kavya Raghunathan", "order": "newest"}, said)
    final = _run(_box(indexed_small, paid), prov, "How much does Kavya Raghunathan bill for a 40-hour week?")
    assert final.dropped == 0 and "**$2,640**" in final.text


# ---------------------------------------------------------------------------- r3-ai-pov-7: per-group averages
LARKSPUR = [(36, 69), (56, 70), (109, 80), (61, 66), (8, 72)]          # average 71.40
QUILLON = [(24, 66), (42, 67), (13, 65), (33, 78), (63, 66), (50, 73)]  # average 69.17 ($66 twice)


def _placements(vendor: str, rows) -> str:
    lines = [f"{len(rows)} emails match."]
    for i, rate in rows:
        lines.append(f"#{i} | 2024-03-{(i % 27) + 1:02d} 09:00 | From: Recruiter <desk@{vendor}.test> | To: Dana "
                     f"Whitfield <dana@acmetalent.test> | Subject: Candidate {i} has joined\nCandidate {i} has "
                     f"joined Northwind Bank at ${rate}/hr C2C.")
    return "\n\n".join(lines)


def _cites(rows) -> str:
    return "".join(f"[#{i}]" for i, _ in rows)


AVERAGES_KEPT = [
    "Larkspur Tech's 2024 placements average **$71.40/hr** (5 placements) " + _cites(LARKSPUR) + " and Quillon "
    "Partners' average **$69.17/hr** (6 placements) " + _cites(QUILLON) + "; Larkspur is about $2.23/hr higher.",
    "Larkspur Tech averages $71.40/hr ($69, $70, $80, $66 and $72) and Quillon Partners $69.17/hr ($66, $67, $65, "
    "$78, $66 and $73); the gap is $2.23/hr.",
    "Quillon Partners: ($66 + $67 + $65 + $78 + $66 + $73) / 6 = $69.17/hr average " + _cites(QUILLON) + ".",
]
AVERAGES_CAUGHT = [
    ("Larkspur Tech averages $72.40/hr " + _cites(LARKSPUR) + ".", ["$72.40"]),
    # Quillon's average cited to Larkspur's emails
    ("Larkspur Tech averages $69.17/hr " + _cites(LARKSPUR) + ".", ["$69.17"]),
    ("Larkspur averages $71.40/hr " + _cites(LARKSPUR) + " and Quillon $69.17/hr " + _cites(QUILLON) +
     ", so Larkspur is about $2.50/hr higher.", ["$2.50"]),
]


def _vendors(question="Compare the average rates of 2024 placements through Larkspur Tech and Quillon Partners"):
    return _check(question, _placements("larkspurtech", LARKSPUR), _placements("quillonpartners", QUILLON))


@pytest.mark.parametrize("said", AVERAGES_KEPT, ids=["cites after each", "written out", "sum over six"])
def test_per_group_averages_from_the_cites_after_each(said):
    assert _vendors().unsupported(said) == []


@pytest.mark.parametrize("said, bad", AVERAGES_CAUGHT, ids=["wrong average", "other group's", "wrong gap"])
def test_a_wrong_or_misplaced_average_is_caught(said, bad):
    assert _vendors().unsupported(said) == bad


def test_an_average_column_and_the_gap_below_the_table(indexed_small):
    """r3-ai-pov-7: both cells were emptied and the comparison sentence dropped."""
    text = ("| Vendor | Placements | Average rate |\n|---|---|---|\n"
            f"| Larkspur Tech | 5 | $71.40/hr {_cites(LARKSPUR)} |\n| Quillon Partners | 6 | $69.17/hr {_cites(QUILLON)} |"
            "\n\nLarkspur averages **$71.40/hr** and Quillon **$69.17/hr**, so Larkspur is about **$2.23/hr** higher.")
    c = _vendors()
    assert askagent.review(_act(text), c) == []
    box = _box(indexed_small)
    box.ids |= {i for i, _ in LARKSPUR + QUILLON}
    final = askagent.finish(_act(text), box, c, steps=3)
    assert final.dropped == 0 and "$2.23/hr" in final.text
    assert [cells for cells, _ in final.rows] == [["Larkspur Tech", "5", "$71.40/hr"],
                                                  ["Quillon Partners", "6", "$69.17/hr"]]
    # a wrong average in the table: its cell, and what the sentence works out from it, are caught
    wrong = text.replace("$69.17/hr [#24]", "$70.17/hr [#24]")
    assert askagent.review(_act(wrong), c) == ["$69.17", "$2.23", "$70.17"]


# ------------------------------------------------------------------------ r3-ai-pov-3: a count bound to its key
PAIRS = [
    # (the count RESULTs, what the answer says, what is caught)
    ([BY_MONTH], "| Month | Emails |\n|---|---|\n| 2024-01 | 15 |\n| 2024-02 | 20 |\n| 2024-03 | 20 |", []),
    ([BY_MONTH], "| Month | Count |\n|---|---|\n| January 2024 | 15 |\n| May 2024 | 13 |", []),
    ([BY_MONTH], "March 2024 had 20 emails.", []),
    ([BY_MONTH], "In March 2024 we got 20 emails, up from 15 emails in January.", []),
    ([BY_MONTH], "Q1 2024 brought 55 emails.", []),
    ([BY_MONTH], "From January to March 2024 we received 55 emails.", []),
    ([BY_MONTH], "In the first quarter we got 55 emails.", []),
    ([BY_MONTH], "In 2024 we received 91 emails, the most (20 emails) in February.", []),
    ([BY_MONTH], "March and April 2024 together: 37 emails.", []),
    ([BY_MONTH], "| Month | Emails |\n|---|---|\n| 2024-01 | 13 |", ["13 emails (the count for 2024-01 is 15)"]),
    ([BY_MONTH], "| Month | Count |\n|---|---|\n| May 2024 | 15 |", ["15 emails (the count for May 2024 is 13)"]),
    ([BY_MONTH], "March 2024 had 17 emails.", ["17 emails (the count for March 2024 is 20)"]),
    ([BY_MONTH], "January had 20 emails and February had 15 emails.",
     ["20 emails (the count for January is 15)", "15 emails (the count for February is 20)"]),
    ([BY_MONTH], "Q1 2024 brought 50 emails.", ["50 emails"]),
    ([BY_WEEK], "| Week starting | Emails |\n|---|---|\n| 2024-04-01 | 4 |\n| 2024-04-08 | 5 |\n| 2024-04-15 | 4 |", []),
    ([BY_WEEK], "The busiest week was the week of April 8, 2024, with 5 emails.", []),
    ([BY_WEEK], "The first two weeks of April brought 9 emails.", []),
    ([BY_WEEK], "| Week starting | Emails |\n|---|---|\n| 2024-04-01 | 5 |\n| 2024-04-08 | 4 |",
     ["5 emails (the count for 2024-04-01 is 4)", "4 emails (the count for 2024-04-08 is 5)"]),
    ([BY_WEEK], "| Week starting | Emails |\n|---|---|\n| 2024-04-01 | 6 |", ["6"]),
    ([BY_SENDER], "Priya Shah sent us 12 emails and Ravi Kumar 9 emails.", []),
    ([BY_SENDER], "Priya Shah sent us 9 emails.", ["9 emails (the count for Priya Shah is 12)"]),
    ([BY_DOMAIN], "Larkspur Tech and Northwind Bank sent 4 requirement emails each; Contoso Health sent 3 "
                  "requirement emails.", []),
    ([BY_DOMAIN], "Contoso Health sent 4 requirement emails.",
     ["4 requirement emails (the count for contosohealth.test is 3)"]),
]


def _rows_bad(c, text):
    return askagent.review(_act(text), c)


@pytest.mark.parametrize("results, said, bad", PAIRS, ids=[s[:60] for _, s, _ in PAIRS])
def test_a_grouped_count_is_said_of_its_own_key(results, said, bad):
    c = _check("How many emails did we get?", *results)
    assert _rows_bad(c, said) == bad


def test_a_swapped_row_is_left_out_and_the_note_names_its_key(indexed_small):
    c = _check("How many emails did we get each week in April 2024?", BY_WEEK)
    text = "| Week starting | Emails |\n|---|---|\n| 2024-04-01 | 5 |\n| 2024-04-08 | 4 |\n| 2024-04-15 | 4 |"
    final = _finish(indexed_small, c, text, [])
    assert [cells for cells, _ in final.rows] == [["2024-04-01", ""], ["2024-04-08", ""], ["2024-04-15", "4"]]
    note = askagent._draft_lines({"draft": True, "answer": "x", "bad": askagent.review(_act(text), c)})[-1]
    assert '"5 emails" for 2024-04-01 (count gave 4)' in note and "Copy each key's own number" in note


# ------------------------------------------------------------------------- r3-fixed-a-4: runs of days and weeks
def _march_days() -> tuple[str, str]:
    counts = [2, 1, 0, 3, 1, 2, 1, 0, 0, 2, 1, 3, 1, 1, 0, 2, 1, 2, 3, 1, 0, 1, 2, 1, 1, 2, 0, 1, 3, 1, 2]
    lines = [f"{c}  2024-03-{d:02d} {date(2024, 3, d).strftime('%a')}" for d, c in enumerate(counts, 1) if c]
    return f"Total: {sum(counts)} emails.\nBy day:\n" + "\n".join(lines), "is:received after:2024-03-01 before:2024-04-01"


def test_a_run_of_days_is_a_total_only_for_a_span_it_names():
    """r3-fixed-a-4: every run of up to 24 day lines was a shown total, so almost any number passed."""
    days = _march_days()
    c = _check("How many emails did we get in the week of March 11, 2024?", days)
    week = sum(int(n) for n, d in re.findall(r"^(\d+)  (2024-03-\d\d)", days[0], re.M) if "2024-03-11" <= d <= "2024-03-17")
    assert c.unsupported(f"We got **{week} emails** in the week of March 11, 2024.") == []
    assert c.unsupported(f"We got **{week + 5} emails** in the week of March 11, 2024.") != []
    assert c.unsupported("We got 33 emails in the week of March 11, 2024.") == ["33 emails"]
    total = int(re.match(r"Total: (\d+)", days[0]).group(1))
    covered = [n for n in range(1, total + 1) if n in c.count_sums]
    assert len(covered) <= 8, covered            # whole weeks and the month: not every number up to the total
    assert c.unsupported(f"The last 3 days of March brought "
                         f"{sum(int(n) for n, d in re.findall(r'^(\d+)  2024-03-(\d\d)', days[0], re.M) if int(d) >= 29)}"
                         f" emails.") == []


# --------------------------------------------------------------------------- r3-ai-pov-9: no emails on a day
ZERO = ("Total: 0 emails.", "is:received after:2024-06-05 before:2024-06-06")
ZERO_KEPT = [
    ("Did we get any emails on June 5, 2024?", [ZERO], "No. We received **0 emails** on June 5, 2024."),
    ("Did we get any emails on June 5, 2024?", [ZERO], "No - no emails were received on 2024-06-05."),
    ("Did we get any emails on June 5, 2024?", [ZERO], "No emails arrived on Wednesday, June 5, 2024 (count: 0)."),
    ("How many emails did we get each day last week?", [BY_DAY], "No emails came in on 2024-06-05."),
    ("How many emails did we get each day last week?", [BY_DAY],
     "| Day | Emails |\n|---|---|\n| Sat 2024-06-01 | 0 |\n| Mon 2024-06-03 | 1 |\n| Wed 2024-06-05 | 0 |"),
    ("How many emails did we get each day last week?", [BY_DAY],
     "We got 0 emails on Wednesday, 2024-06-05, and 1 email on Friday, 2024-06-07."),
]
ZERO_CAUGHT = [
    # a day the lookup shows nothing on is no event's date
    ("Did we get any emails on June 5, 2024?", [ZERO, KAVYA],
     "Kavya Raghunathan joined Northwind Bank on 2024-06-05.", ["2024-06-05 (the question's own value)"]),
    ("How many emails did we get each day last week?", [BY_DAY, KAVYA],
     "Kavya Raghunathan joined Northwind Bank on 2024-06-05.", ["2024-06-05"]),
    ("How many emails did we get each day last week?", [BY_DAY], "| Day | Emails |\n|---|---|\n| Wed 2024-06-05 | 2 |",
     ["2"]),
    ("How many emails did we get each day last week?", [BY_DAY], "| Day | Emails |\n|---|---|\n| Mon 2024-06-10 | 0 |",
     ["2024-06-10"]),
]


@pytest.mark.parametrize("question, results, said", ZERO_KEPT, ids=[s[:50] for _, _, s in ZERO_KEPT])
def test_no_emails_on_a_day_the_lookup_searched(question, results, said):
    assert askagent.review(_act(said), _check(question, *results)) == []


@pytest.mark.parametrize("question, results, said, bad", ZERO_CAUGHT, ids=[s[:50] for _, _, s, _ in ZERO_CAUGHT])
def test_a_day_with_no_emails_is_no_event_date(question, results, said, bad):
    assert askagent.review(_act(said), _check(question, *results)) == bad


def test_a_day_with_no_emails_is_answered(indexed_small):
    """r3-ai-pov-9: 'No - no emails were received on 2024-06-05' ended empty, failed=True."""
    said = {"content": "No — no emails were received on 2024‑06‑05."}
    prov = _scripted({"step": "count", "query": "is:received after:2024-06-05 before:2024-06-06"}, said)
    final = _run(_box(indexed_small, False), prov, "Did we get any emails on June 5, 2024?")
    assert not final.failed and final.text == "No — no emails were received on 2024-06-05."


# ------------------------------------------- r3-merge-3, r3-fixed-a-3, r3-fixed-b-1: the lookup's own period
MARCH = "joined Northwind after:2024-03-01 before:2024-04-01"
PERIOD_CAUGHT = [
    (MARCH, "Rohan Talwarkar joined Northwind Bank from Bluepeak Systems on 2024-03-31 [#27].", ["2024-03-31"]),
    (MARCH, "Rohan Talwarkar joined Northwind Bank through Bluepeak Systems on 2024-03-01 [#27].", ["2024-03-01"]),
    (MARCH, "Rohan Talwarkar, from Bluepeak Systems, joined Northwind Bank on March 31, 2024 [#27].",
     ["March 31, 2024"]),
    ("rohan joined northwind after:2024-03-15", "Rohan Talwarkar has been at Northwind Bank since 2024-03-15 [#27].",
     ["2024-03-15"]),
    ("rohan joined northwind after:2024-03-15", "Since 2024-03-15, Rohan Talwarkar has worked at Northwind Bank.",
     ["2024-03-15"]),
    ("kavya after:2024-06-01 before:2024-07-01", "Kavya Raghunathan is starting at Northwind Bank on 2024-06-01 [#24].",
     ["2024-06-01"]),
    ("kavya after:2024-06-01 before:2024-07-01", "Kavya Raghunathan works at Northwind Bank from 2024-06-01 [#24].",
     ["2024-06-01"]),
]
PERIOD_KEPT = [
    ("is:received after:2024-03-01 before:2024-04-01", "Total: 20 emails.",
     "We received **20** emails from 2024-03-01 to 2024-03-31."),
    ("is:received after:2024-03-01 before:2024-04-01", "Total: 20 emails.",
     "Between March 1 and March 31, 2024 we received **20** emails."),
    ("is:received after:2024-03-15", "Total: 12 emails.", "Since 2024-03-15 we received 12 emails."),
    ("is:received after:2024-03-15", "Total: 12 emails.", "We have received 12 emails since March 15, 2024."),
]


@pytest.mark.parametrize("query, said, bad", PERIOD_CAUGHT, ids=[s[:50] for _, s, _ in PERIOD_CAUGHT])
def test_the_lookups_own_period_is_no_event_date(query, said, bad):
    c = _check("Who joined Northwind Bank, and when?", (ROHAN, query), KAVYA)
    assert askagent.review(_act(said), c) == bad


@pytest.mark.parametrize("query, result, said", PERIOD_KEPT, ids=[s[:50] for _, _, s in PERIOD_KEPT])
def test_the_lookups_own_period_bounds_a_count(query, result, said):
    assert askagent.review(_act(said), _check("How many emails did we get?", (result, query))) == []


def test_the_questions_own_date_bounds_a_period_only_where_a_period_word_is_right_before_it():
    """The question's dates had the same whole-sentence weakness: 'through Quillon' made any of them pass."""
    c = _check("Did Kavya Raghunathan start after June 1, 2024?", KAVYA)
    assert c.unsupported("Kavya Raghunathan joined Northwind Bank on 06/03/2024 [#24], after June 1, 2024.") == []
    assert c.unsupported("Kavya Raghunathan joined Northwind Bank on June 1, 2024 through Quillon Partners "
                         "[#24].") == ["June 1, 2024"]


def test_a_resumed_round_takes_a_query_only_from_a_search_count_or_files_step(indexed_small):
    """r3-merge-3: the resume loop passed the query of any stored step."""
    steps = [{"action": {"tool": "count", "query": "is:received after:2024-03-01 before:2024-04-01"},
              "result": "Total: 20 emails.", "shown": [], "atts": [], "opened": []},
             {"action": {"tool": "read", "ids": [27], "query": "after:2024-05-01 before:2024-06-01"},
              "result": ROHAN, "shown": [], "atts": [], "opened": [27]}]
    said = "We received 20 emails from 2024-05-01 to 2024-05-31."
    prov = _scripted({"content": said})
    final = _run(_box(indexed_small), prov, "How many emails did we get?", steps=[dict(s) for s in steps])
    assert "2024-05-01" not in final.text
    prov = _scripted({"content": "We received 20 emails from 2024-03-01 to 2024-03-31."})
    final = _run(_box(indexed_small), prov, "How many emails did we get?", steps=[dict(s) for s in steps])
    assert final.text == "We received 20 emails from 2024-03-01 to 2024-03-31." and final.dropped == 0


# ------------------------------------------------------------------- r3-fixed-a-1: never another candidate's email
def test_a_rate_is_never_recited_to_another_candidates_email(indexed_small):
    """r3-fixed-a-1: '$69' cited to Kavya's interview email got Sanjay's #36 added as its source."""
    c = _check("What was Kavya Raghunathan's rate and when was her interview?", INTERVIEW, KAVYA, SANJAY)
    for said in ("Kavya Raghunathan's rate is **$69/hr C2C** [#23].",
                 "Kavya Raghunathan interviewed on 05/09/2024 [#23] at a rate of $69/hr [#23]."):
        assert askagent.review(_act(said), c) == ["$69 (in #36, not in #23)"]
        assert c.recite(said) is None
        final = _finish(indexed_small, c, said, [23, 24, 36])
        assert "$69" not in final.text and 36 not in final.sources
    # the model following the note to the letter: #36 shows $69, but is Sanjay's
    said = "Kavya Raghunathan's rate is $69/hr C2C [#36]."
    assert askagent.review(_act(said), c) == ["$69 (#36 is not about Kavya Raghunathan)"]
    assert _finish(indexed_small, c, said, [23, 24, 36]).text == ""
    note = askagent._draft_lines({"draft": True, "answer": "x", "bad": ["$69 (#36 is not about Kavya Raghunathan)"]})
    assert "cited to an email about someone else" in note[-1]
    # still kept: each person's own value, with or without the other's in the sentence
    for said in ("Sanjay Brightwater bills $69/hr C2C [#36].",
                 "Kavya Raghunathan bills $66/hr [#24] and Sanjay Brightwater $69/hr [#36]."):
        assert askagent.review(_act(said), c) == [] and _finish(indexed_small, c, said, [23, 24, 36]).dropped == 0


def test_a_table_row_never_takes_another_candidates_email(indexed_small):
    c = _check("Rates of Kavya and Sanjay?", INTERVIEW, KAVYA, SANJAY)
    act = _act("", columns=["Candidate", "Rate"], rows=[{"cells": ["Kavya Raghunathan", "$69/hr C2C"], "ids": [23]},
                                                         {"cells": ["Sanjay Brightwater", "$69/hr C2C"], "ids": [36]}])
    box = _box(indexed_small)
    box.ids |= {23, 24, 36}
    final = askagent.finish(act, box, c, steps=2)
    assert final.rows == [(["Kavya Raghunathan", ""], [23]), (["Sanjay Brightwater", "$69/hr C2C"], [36])]


def test_a_value_from_the_same_conversation_is_recited(indexed_small):
    """A unit naming nobody gets the cite of an email in the cited one's conversation, never of another's."""
    reply = ("#25 | 2024-06-05 09:00 | From: Ivy Lockridge <ivy@quillonpartners.test> | To: Dana Whitfield "
             "<dana@acmetalent.test> | Subject: RE: Submission - Kavya Raghunathan - Java\nThanks, noted.")
    phone = ("#22 | 2024-05-02 09:00 | From: Ivy Lockridge <ivy@quillonpartners.test> | To: Dana Whitfield "
             "<dana@acmetalent.test> | Subject: Submission - Kavya Raghunathan - Java\nHer cell: (732) 555-0136.")
    other = ("#31 | 2024-05-03 09:00 | From: Selma Brightman <selma@larkspurtech.test> | To: Dana Whitfield "
             "<dana@acmetalent.test> | Subject: Submission - Sanjay Brightwater - Java\nHis cell: (732) 555-0199.")
    c = _check("What is her cell?", reply, phone, other)
    assert c.recite("Her cell is (732) 555-0136 [#25].") == "Her cell is (732) 555-0136 [#22][#25]."
    assert c.recite("Her cell is (732) 555-0199 [#25].") is None


# ------------------------------------------------------------- r3-fixed-a-5, r3-fixed-b-2: requirement emails
REQ_Q = "How many requirements did Bluepeak send us this year?"
REQ = ("Total: 8 emails.", "from:bluepeak.test -is:reply year:2024")
REQS = [
    ("Bluepeak sent us **8** requirement emails in 2024.", []),
    ("Bluepeak sent us 8 new requirement emails in 2024.", []),
    ("Bluepeak sent us 8 Java requirement emails in 2024.", []),
    # r4-fixed-b-2 (updated): of a count of requirement emails with -is:reply, "8 requirements" stands and
    # finish() says it as "8 requirement emails" (Check.say_emails); never so of a count with the replies in
    ("Bluepeak sent us **8** requirements in 2024.", []),
    ("Bluepeak sent us 8 new requirements in 2024.", []),
    ("Bluepeak sent us 9 requirement emails in 2024.", ["9 requirement emails"]),
]


@pytest.mark.parametrize("said, bad", REQS, ids=[s for s, _ in REQS])
def test_requirements_are_counted_as_requirement_emails(said, bad):
    assert _check(REQ_Q, REQ).unsupported(said) == bad


def test_the_repair_note_says_requirement_emails_never_read_and_count():
    note = askagent._draft_lines({"draft": True, "answer": "x", "bad": ["8 requirements (an email count)",
                                                                       "26 candidates (an email count)"]})[-1]
    assert 'these are numbers of emails: "8 requirements". Say each as "N requirement emails"' in note
    assert '"26 candidates". count counts emails: count candidates' in note
    note = askagent._draft_lines({"draft": True, "answer": "x", "bad": ["8 requirements (an email count)"]})[-1]
    assert "by reading the emails" not in note


# ----------------------------------------------------------------------------- r3-fixed-b-7: "2 W2 consultants"
TAX = [
    ("Bluepeak has 2 W2 and 3 C2C openings; the bill rate is $70/hr C2C [#40].", []),
    ("Bluepeak needs 2 W2 consultants at a rate of $62/hr [#40].", []),
    ("Rhea wants 3 C2C profiles, rate $70/hr [#40].", []),
    ("They pay 70 C2C [#40].", []),
    ("They pay 95 C2C [#40].", ["95 C2C"]),
    ("Bill rate: 95 W2 [#40].", ["95 W2"]),
    ("The Java role pays at 95 C2C [#40].", ["95 C2C"]),
]


@pytest.mark.parametrize("said, bad", TAX, ids=[s[:45] for s, _ in TAX])
def test_a_tax_term_is_an_amount_only_after_a_rate_word(said, bad):
    assert _check("What did Bluepeak say about the Java roles?", ROLES).unsupported(said) == bad


# ------------------------------------------------------------------------------------- both directions, measured
def test_both_directions_are_measured():
    """Every table above, counted: each correct value kept, each invented or misplaced one caught."""
    kept = len(USERS_KEPT) + len(DRAFTS_KEPT) + len(HOURS_KEPT) + len(AVERAGES_KEPT) + len(ZERO_KEPT) + \
        len(PERIOD_KEPT) + sum(1 for _, _, b in PAIRS if not b) + sum(1 for _, b in REQS + TAX if not b)
    caught = len(USERS_CAUGHT) + len(DRAFTS_CAUGHT) + len(HOURS_CAUGHT) + len(AVERAGES_CAUGHT) + \
        len(ZERO_CAUGHT) + len(PERIOD_CAUGHT) + sum(1 for _, _, b in PAIRS if b) + sum(1 for _, b in REQS + TAX if b)
    assert kept >= 40 and caught >= 35


# --------------------------------------------------- merge check (r3-fixed-a-9 + r3-ai-pov-6): a follow-up draft
FOLLOW_EARLIER = ("Q: What rate does Kavya Raghunathan bill?\n"
                  "A: Kavya Raghunathan bills $66/hr C2C through Quillon Partners [#24].")


@pytest.mark.parametrize("said", [
    "Hi Ivy,\n\nWe can offer $70/hr C2C for Kavya Raghunathan's extension, up from $66/hr [#24].\n\nThanks,\nDana",
    "Hi Ivy,\n\nFor Kavya Raghunathan's extension we can offer $70/hr C2C.\n\nThanks,\nDana",
], ids=["cite after the old rate", "no cite"])
def test_a_follow_up_drafts_offer_stands(indexed_small, said):
    c = _check("draft a reply to Ivy offering $70/hr for her extension", KAVYA, earlier=FOLLOW_EARLIER)
    assert c.writes and askagent.review(_act(said), c) == []
    final = _finish(indexed_small, c, said, [24])
    assert final.dropped == 0 and "$70/hr" in final.text


def test_a_follow_up_drafts_offer_said_as_the_emails_is_caught(indexed_small):
    c = _check("draft a reply to Ivy offering $70/hr for her extension", KAVYA, earlier=FOLLOW_EARLIER)
    assert askagent.review(_act("Hi Ivy,\n\nAs agreed, Kavya Raghunathan bills $70/hr [#24].\n\nDana"), c)
