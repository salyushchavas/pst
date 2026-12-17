"""The lookup's answer checker, round 5: values of counts (askagent.Check's count pairing and its repair notes).

Both directions, each with a table of cases. A correct answer survives: each of two counts that share keys (2023
and 2024, emails received and submissions sent) said with its own period or query words, in prose or a table; a
count of a whole month its lookup covered; weekday lines read as days of the week (weekends, the busiest day);
weekend days of several counts by day added up; a two-key count's per-key months and key totals (in its new
format with a one-key block, and in its old one); "March 5" a day of a count by day; "N of them from KEY"; the
weekend's own number in "2 weekend emails", "N of them came on weekends", "Only N of the M emails …"; a namesake
named with its company; the owner's own line as "you"; how many things the answer lists. A wrong value is
caught, with a note that names the count it came from only when it can tell: another period's or another
query's number put on a key; a count of fewer days said of all of April; a weekday's or a weekend's wrong
number; a swapped per-key month; namesakes swapped; one key's number added to itself; "5 consultants" over 4.
Synthetic names only."""

from __future__ import annotations

import re
from datetime import date

import pytest

from pstviewer import askagent
from test_ask_agent_values4 import (BLUEPEAK, BP_SENDERS, BY_DOMAIN, BY_MONTH, BY_SENDER, KAVYA, OWNER, RHEA_MONTHS,
                                    SANJAY, TODAY, _box, _check, _finish, _note, _notes, _run, _scripted)

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair


def _bad(c, text):
    return askagent.review({"tool": "answer", "answer": text, "columns": None, "rows": None, "emails_query": None,
                            "file": None}, c)


def _counted(session, question: str, *steps: dict, today: date = TODAY) -> tuple[askagent.Check, list[str]]:
    """A Check as run() builds it, over the small mailbox's own count RESULTs (each step a count's arguments)."""
    box = askagent.Mailbox(_box(session).conn, askagent.sizes(True, 16000, 6000), today=today)
    c = askagent.Check()
    c.add(question, asked=True)
    c.add(askagent.head(question, today, OWNER, box.stats(), "", ""), asked=True)
    outs = []
    for st in steps:
        out = box.run({"tool": "count", "order": None, "ids": [], **st})
        c.add(out, query=st["query"])
        outs.append(out)
    return c, outs


# count RESULTs as Mailbox.count writes them, with the query each came from
Y2023 = ("Total: 146 emails, 2023-01-01 to 2023-12-31.\nBy sender domain:\n60  bluepeak.test\n58  quillonpartners.test\n"
         "28  larkspurtech.test", "is:received year:2023")
Y2024 = ("Total: 91 emails, 2024-01-01 to 2024-12-31.\nBy sender domain:\n22  bluepeak.test\n20  quillonpartners.test\n"
         "18  larkspurtech.test\n8  northwindbank.test", "is:received year:2024")
GOT = ("Total: 91 emails, 2024-01-01 to 2024-12-31.\nBy sender domain:\n22  bluepeak.test\n20  quillonpartners.test",
       "is:received year:2024")
SUBS = ("Total: 30 emails, 2024-01-01 to 2024-12-31.\nBy recipient domain:\n13  bluepeak.test\n9  quillonpartners.test",
        "subject:submission is:sent year:2024")
REQS = ("Total: 40 emails, 2024-01-01 to 2024-12-31.\nBy sender domain:\n9  bluepeak.test\n7  quillonpartners.test",
        "subject:requirement -is:reply year:2024")
# a two-key count: the shared format (a one-key block of each key's total, then each key's months) and the older
# one (the two-key block alone)
TWO_KEYS = ("Total: 60 emails, 2024-01-01 to 2024-06-30.\nBy sender domain:\n22  bluepeak.test\n20  quillonpartners.test\n"
            "18  larkspurtech.test\nBy sender domain and month:\n2  bluepeak.test  2024-01\n7  bluepeak.test  2024-02\n"
            "8  bluepeak.test  2024-03\n2  bluepeak.test  2024-04\n2  bluepeak.test  2024-05\n1  bluepeak.test  2024-06\n"
            "2  quillonpartners.test  2024-01\n4  quillonpartners.test  2024-02\n5  quillonpartners.test  2024-03\n"
            "6  quillonpartners.test  2024-04\n2  quillonpartners.test  2024-05\n1  quillonpartners.test  2024-06\n"
            "4  larkspurtech.test  2024-01\n3  larkspurtech.test  2024-02\n1  larkspurtech.test  2024-03\n"
            "6  larkspurtech.test  2024-04\n4  larkspurtech.test  2024-05", "is:received year:2024")
TWO_KEYS_OLD = (TWO_KEYS[0].replace("By sender domain:\n22  bluepeak.test\n20  quillonpartners.test\n"
                                    "18  larkspurtech.test\n", ""), TWO_KEYS[1])
WEEKDAYS = ("Total: 91 emails, 2024-01-01 to 2024-06-30.\nBy weekday:\n18  Monday\n20  Tuesday\n17  Wednesday\n"
            "16  Thursday\n14  Friday\n4  Saturday\n2  Sunday", "is:received year:2024")
NAMESAKES = ("Total: 91 emails.\nBy sender:\n7  Owen Partridge <owen@bluepeak.test>, 1 of 2 lines with this name\n"
             "6  Owen Partridge <opartridge@larkspurtech.test>, 1 of 2 lines with this name\n"
             "4  Rhea Castellan <rhea@bluepeak.test>", "is:received year:2024")
YOURS = ("Total: 60 emails.\nBy sender:\n31  Dana Whitfield <dana@acmetalent.test> (you)\n"
         "12  Rhea Castellan <rhea@bluepeak.test>", "year:2024")


# ------------------------------------------------- r5-ai-pov-1: two counts that share keys, each its own period or query
GREW_Q = "Which vendors grew in 2024 vs 2023?"
SENT_Q = "Compare Bluepeak: emails they sent us vs submissions we sent them in 2024"
REQS_Q = "How many emails and requirement emails did Bluepeak send us in 2024?"
SHARED_KEPT = [
    (GREW_Q, [Y2023, Y2024], "| Vendor | 2023 | 2024 |\n|---|---|---|\n| bluepeak.test | 60 | 22 |\n"
                             "| quillonpartners.test | 58 | 20 |"),
    (GREW_Q, [Y2023, Y2024], "| Vendor | 2023 emails | 2024 emails |\n|---|---|---|\n| Bluepeak | 60 | 22 |\n"
                             "| Quillon Partners | 58 | 20 |"),
    (GREW_Q, [Y2023, Y2024], "| Vendor | Emails in 2023 | Emails in 2024 |\n|---|---|---|\n| bluepeak.test | 60 | 22 |"),
    (GREW_Q, [Y2023, Y2024], "bluepeak.test sent us 60 emails in 2023 and 22 in 2024."),
    (GREW_Q, [Y2023, Y2024], "In 2024 Bluepeak sent us 22 emails, down from 60 in 2023."),
    (GREW_Q, [Y2023, Y2024], "Quillon Partners: 58 emails in 2023, 20 in 2024."),
    (GREW_Q, [Y2023, Y2024], "We received 146 emails in 2023 and 91 in 2024."),
    (GREW_Q, [Y2023, Y2024], "None of them grew: Bluepeak fell from 60 to 22 emails."),
    (SENT_Q, [GOT, SUBS], "We sent 13 submission emails to bluepeak.test in 2024."),
    (SENT_Q, [GOT, SUBS], "bluepeak.test sent us 22 emails in 2024."),
    (SENT_Q, [GOT, SUBS], "In 2024 we sent 13 submission emails to Bluepeak and got 22 emails from them."),
    (SENT_Q, [GOT, SUBS], "Bluepeak sent us 22 emails in 2024, and we sent them 13 submission emails."),
    (SENT_Q, [GOT, SUBS], "| Vendor | Emails from them | Submissions to them |\n|---|---|---|\n| bluepeak.test | 22 | 13 |"),
    (SENT_Q, [GOT, SUBS], "| Vendor | Emails | Submissions |\n|---|---|---|\n| bluepeak.test | 22 | 13 |\n"
                          "| quillonpartners.test | 20 | 9 |"),
    (SENT_Q, [GOT, SUBS], "Bluepeak: 13 emails."),                  # either count's: not told which, so not flagged
    (REQS_Q, [GOT, REQS], "Bluepeak sent us 22 emails in 2024, 9 of them requirement emails."),
    (REQS_Q, [GOT, REQS], "Bluepeak sent us 9 requirement emails in 2024."),
    (REQS_Q, [GOT, REQS], "Requirement emails from Bluepeak in 2024: 9."),
]
SHARED_CAUGHT = [
    (GREW_Q, [Y2023, Y2024], "| Vendor | 2023 | 2024 |\n|---|---|---|\n| bluepeak.test | 22 | 60 |\n"
                             "| quillonpartners.test | 22 | 58 |",
     ["22 emails (the count for bluepeak.test in 2023 is 60)", "60 emails (the count for bluepeak.test in 2024 is 22)",
      "22 emails (the count for quillonpartners.test in 2023 is 58)",
      "58 emails (the count for quillonpartners.test in 2024 is 20)"]),
    (GREW_Q, [Y2023, Y2024], "| Vendor | 2023 emails | 2024 emails |\n|---|---|---|\n| Bluepeak | 22 | 60 |",
     ["22 emails (the count for bluepeak.test in 2023 is 60)", "60 emails (the count for bluepeak.test in 2024 is 22)"]),
    (GREW_Q, [Y2023, Y2024], "bluepeak.test sent us 22 emails in 2023 and 60 in 2024.",
     ["22 emails (the count for bluepeak.test in 2023 is 60)", "60 in 2024 (the count for bluepeak.test in 2024 is 22)"]),
    # the note names the period's own count, never the other year's
    (GREW_Q, [Y2023, Y2024], "In 2024 quillonpartners.test sent us 58 emails.",
     ["58 emails (the count for quillonpartners.test in 2024 is 20)"]),
    (GREW_Q, [Y2023, Y2024], "In 2024 Quillon Partners sent us 22 emails.",
     ["22 emails (the count for quillonpartners.test in 2024 is 20)"]),
    (GREW_Q, [Y2023, Y2024], "We received 91 emails in 2023 and 146 in 2024.",
     ["91 emails (the count covered 2024-01-01 to 2024-06-30, not 2023)",
      "146 in 2024 (the count covered 2023-01-09 to 2023-12-31, not 2024)"]),
    (SENT_Q, [GOT, SUBS], "We sent 22 submission emails to bluepeak.test in 2024.",
     ["22 submission emails (the count for bluepeak.test is 13)"]),
    (SENT_Q, [GOT, SUBS], "bluepeak.test sent us 13 emails in 2024.", ["13 emails (the count for bluepeak.test is 22)"]),
    (SENT_Q, [GOT, SUBS], "| Vendor | Emails from them | Submissions to them |\n|---|---|---|\n| bluepeak.test | 13 | 22 |",
     ["22 emails (the count for bluepeak.test is 13)"]),
    (SENT_Q, [GOT, SUBS], "| Vendor | Emails | Submissions |\n|---|---|---|\n| bluepeak.test | 22 | 9 |\n"
                          "| quillonpartners.test | 20 | 13 |",
     ["9 emails (the count for bluepeak.test is 13)", "13 emails (the count for quillonpartners.test is 9)"]),
    (REQS_Q, [GOT, REQS], "Bluepeak sent us 22 requirement emails in 2024.",
     ["22 requirement emails (the count for bluepeak.test is 9)"]),
]


@pytest.mark.parametrize("question, results, said", SHARED_KEPT)
def test_each_of_two_counts_that_share_keys_stands_with_its_own_period_or_words(question, results, said):
    assert _bad(_check(question, *results), said) == []


@pytest.mark.parametrize("question, results, said, bad", SHARED_CAUGHT)
def test_another_periods_or_querys_number_put_on_a_key_is_caught_and_named_rightly(question, results, said, bad):
    assert _bad(_check(question, *results), said) == bad


def test_the_repair_note_for_a_swapped_year_names_that_years_count():
    note = _note(_check(GREW_Q, Y2023, Y2024), "In 2024 quillonpartners.test sent us 58 emails.")
    assert "quillonpartners.test in 2024 (count gave 20)" in note
    assert "Copy each key's own number" not in note and "count gave 58" not in note


# ------------------------------------------------------- r5-ai-pov-3: a count of fewer days said of a whole month
def test_a_count_whose_lookup_left_out_the_months_last_day_is_not_all_of_the_month(indexed_small):
    q = "How many emails did we get in April 2024?"
    c, outs = _counted(indexed_small, q, {"query": "is:received after:2024-03-31 before:2024-04-30"})
    short = int(re.match(r"Total: (\d+) emails, 2024-04-01 to 2024-04-29\.", outs[0]).group(1))
    assert _bad(c, f"We received **{short}** emails in April 2024.") == [
        f"{short} emails (the count covered 2024-04-01 to 2024-04-29, not all of April 2024)"]
    assert _bad(c, f"From April 1 to April 29, 2024 we received {short} emails.") == []
    note = _note(c, f"We received **{short}** emails in April 2024.")
    assert "said of other days than their lookup covered" in note and "before: is the day after the last one" in note
    c, outs = _counted(indexed_small, q, {"query": "is:received after:2024-04-01 before:2024-05-01"})
    whole = int(re.match(r"Total: (\d+) emails", outs[0]).group(1))
    assert whole > short and _bad(c, f"We received **{whole}** emails in April 2024.") == []


@pytest.mark.parametrize("today, query, said", [
    # cut short by today, or by the mailbox's last day: all the month has so far
    # (after: is the first day, as SYSTEM says; after:<May 31> with no before: keeps May 31 since round 5's merge)
    (date(2024, 6, 20), "is:received after:2024-06-01", "We received {n} emails in June 2024 so far."),
    (date(2024, 6, 20), "is:received after:2024-06-01", "We received {n} emails in June 2024."),
    (date(2024, 7, 1), "is:received after:2024-05-31 before:2024-07-01", "We received {n} emails in June 2024."),
])
def test_a_count_cut_short_only_by_today_or_the_mailbox_is_all_of_the_month(indexed_small, today, query, said):
    c, outs = _counted(indexed_small, "How many emails did we get in June 2024?", {"query": query}, today=today)
    n = int(re.match(r"Total: (\d+) emails", outs[0]).group(1))
    assert _bad(c, said.format(n=n)) == []


# ------------------------------------------------------------- r5-ai-pov-9: a count by weekday, and several counts by day
WEEK_Q = "Which day of the week do we get the most email? How many came on weekends in 2024?"
WEEKDAY_KEPT = [
    "In 2024 we received 6 emails on weekends.",
    "There were 6 weekend emails in 2024.",
    "Of the 91 emails in 2024, 85 came on weekdays and 6 on weekends.",
    "We received 4 emails on Saturdays and 2 on Sundays.",
    "Tuesday was the busiest day of the week with 20 emails.",
    "The busiest day of the week had 20 emails.",
    "The quietest day of the week was Sunday, with 2 emails.",
    "- Monday: 18\n- Tuesday: 20\n- Saturday: 4",
    "| Day | Emails |\n|---|---|\n| Monday | 18 |\n| Tuesday | 20 |",
    "We received 91 emails in 2024, mostly on weekdays.",
]
WEEKDAY_CAUGHT = [
    ("In 2024 we received 91 emails on weekends.", ["91 emails (the days of weekends in 2024 add up to 6)"]),
    ("We received 9 emails on weekends in 2024.", ["9 emails (the days of weekends in 2024 add up to 6)"]),
    ("There were 85 weekend emails in 2024.", ["85 weekend emails (the days of weekend in 2024 add up to 6)"]),
    ("Saturday had 9 emails.", ["9 emails (the days of Saturday add up to 4)"]),
    ("The busiest day of the week had 91 emails.", ["91 emails (the busiest day of the week had 20)"]),
    ("- Monday: 20\n- Tuesday: 18", ["Monday: 20 (the days of Monday add up to 18)",
                                     "Tuesday: 18 (the days of Tuesday add up to 20)"]),
    ("| Day | Emails |\n|---|---|\n| Monday | 20 |\n| Tuesday | 18 |",
     ["20 emails (the days of Monday add up to 18)", "18 emails (the days of Tuesday add up to 20)"]),
]


@pytest.mark.parametrize("said", WEEKDAY_KEPT)
def test_a_count_by_weekday_gives_weekends_weekdays_and_the_busiest_day(said):
    assert _bad(_check(WEEK_Q, WEEKDAYS), said) == []


@pytest.mark.parametrize("said, bad", WEEKDAY_CAUGHT)
def test_a_wrong_number_of_a_weekday_or_the_weekends_is_caught(said, bad):
    assert _bad(_check(WEEK_Q, WEEKDAYS), said) == bad


def test_the_weekend_days_of_several_counts_by_day_add_up(indexed_small):
    """The paid plan's path before a count by weekday: three counts by day of one query, two months each."""
    windows = [("2024-01-01", "2024-03-01"), ("2024-03-01", "2024-05-01"), ("2024-05-01", "2024-07-01")]
    c, outs = _counted(indexed_small, "How many emails came in on weekends in 2024?",
                       *({"query": f"is:received after:{a} before:{b}", "group_by": "day"} for a, b in windows))
    parts = [sum(int(n) for n in re.findall(r"(?m)^(\d+)  \d{4}-\d\d-\d\d (?:Sat|Sun)$", out)) for out in outs]
    total = sum(parts)
    assert total > 0 and all(parts)
    for said in (f"We received {total} emails on weekends in 2024.",
                 f"From January to June 2024, {total} emails came in on weekends.",
                 f"There were {total} weekend emails in 2024."):
        assert _bad(c, said) == [], said
    assert _bad(c, f"We received {total + 4} emails on weekends in 2024.") == [
        f"{total + 4} emails (the days of weekends in 2024 add up to {total})"]


# -------------------------------- r5-merge-1, owner-9, r5-fixed-b-7: a two-key count's per-key months and key totals
VENDOR_Q = "How many emails did each vendor send us per month in 2024? Who sent the most?"
TWO_KEPT = [
    "Bluepeak sent the most: 22 emails in 2024.",
    "Bluepeak sent 8 emails in March.",
    "- **Bluepeak**: Jan 2, Feb 7, Mar 8, Apr 2, May 2, Jun 1 (22 total)",
    "Bluepeak: January 2, February 7, March 8, April 2, May 2 and June 1 (22 in all).",
    "- **Bluepeak**: January (2), February (7), March (8)",
    "In March we got 14 emails.",                                   # the month's own count: 8 + 5 + 1
    "In March 2024 we received 14 emails, 8 of them from Bluepeak.",
    "| Vendor | Month | Emails |\n|---|---|---|\n| bluepeak.test | Mar | 8 |\n| quillonpartners.test | Mar | 5 |",
    "| Vendor | Jan | Feb | Mar |\n|---|---|---|---|\n| bluepeak.test | 2 | 7 | 8 |\n| larkspurtech.test | 4 | 3 | 1 |",
    "Quillon Partners sent 20 and Larkspur Tech 18.",
    "Bluepeak (bluepeak.test) sent the most: 22 emails in 2024, peaking at 8 in March.",
]
TWO_CAUGHT = [
    ("Bluepeak sent 7 emails in March.", ["7 emails (the count for bluepeak.test in March is 8)"]),
    ("- **Bluepeak**: Jan 2, Feb 8, Mar 7, Apr 2, May 2, Jun 1 (22 total)",
     ["Feb 8 (the count for bluepeak.test in Feb is 7)", "Mar 7 (the count for bluepeak.test in Mar is 8)"]),
    ("In March we got 8 emails.", ["8 emails (the count for March is 14)"]),          # one vendor's, not the month's
    ("In March 2024 we received 14 emails, 7 of them from Bluepeak.",
     ["7 of them from Bluepeak (the count for bluepeak.test in March 2024 is 8)"]),
    ("| Vendor | Month | Emails |\n|---|---|---|\n| bluepeak.test | Mar | 5 |\n| quillonpartners.test | Mar | 8 |",
     ["5 emails (the count for bluepeak.test in Mar is 8)", "8 emails (the count for quillonpartners.test in Mar is 5)"]),
    ("| Vendor | Jan | Feb | Mar |\n|---|---|---|---|\n| bluepeak.test | 2 | 8 | 7 |\n| larkspurtech.test | 4 | 3 | 1 |",
     ["8 emails (the count for bluepeak.test in Feb is 7)", "7 emails (the count for bluepeak.test in Mar is 8)"]),
    ("Quillon Partners sent 18 and Larkspur Tech 20.",
     ["Quillon Partners sent 18 (the count for quillonpartners.test is 20)",
      "Larkspur Tech 20 (the count for larkspurtech.test is 18)"]),
    ("Bluepeak (bluepeak.test) sent the most: 22 emails in 2024, peaking at 7 in March.",
     ["7 in March (the count for bluepeak.test in March is 8)"]),
]


@pytest.mark.parametrize("result", [TWO_KEYS, TWO_KEYS_OLD], ids=["shared-format", "two-key-block-alone"])
@pytest.mark.parametrize("said", TWO_KEPT)
def test_a_two_key_counts_months_and_totals_stand(result, said):
    assert _bad(_check(VENDOR_Q, result), said) == []


@pytest.mark.parametrize("result", [TWO_KEYS, TWO_KEYS_OLD], ids=["shared-format", "two-key-block-alone"])
@pytest.mark.parametrize("said, bad", TWO_CAUGHT)
def test_a_two_key_counts_number_on_another_key_or_month_is_caught(result, said, bad):
    assert _bad(_check(VENDOR_Q, result), said) == bad


def test_a_sender_and_month_count_pairs_a_name_with_its_own_lines():
    """two2: an address on every sender+month line is the sender's, never one month line's."""
    res = ("Total: 22 emails, 2024-01-01 to 2024-06-30.\nBy sender and month:\n"
           "2  Rhea Castellan <rhea@bluepeak.test>  2024-01\n6  Rhea Castellan <rhea@bluepeak.test>  2024-02\n"
           "5  Rhea Castellan <rhea@bluepeak.test>  2024-03\n2  Rhea Castellan <rhea@bluepeak.test>  2024-04\n"
           "2  Rhea Castellan <rhea@bluepeak.test>  2024-05\n1  Rhea Castellan <rhea@bluepeak.test>  2024-06\n"
           "4  Owen Partridge <owen@bluepeak.test>  2024-03", "from:bluepeak.test year:2024")
    c = _check("How many emails did each Bluepeak sender send us per month in 2024?", res)
    assert _bad(c, "Rhea Castellan sent 18 emails in 2024 (from rhea@bluepeak.test).") == []
    assert _bad(c, "Rhea Castellan sent 6 emails in February and 5 in March.") == []
    assert _bad(c, "Rhea Castellan sent 5 emails in February.") == [
        "5 emails (the count for Rhea Castellan in February is 6)"]


@pytest.mark.parametrize("answer, kept", [
    ("Bluepeak (bluepeak.test) sent the most: 22 emails in 2024, peaking at 8 in March. Quillon Partners sent 20 "
     "and Larkspur Tech 18.", True),
    ("Here is each vendor's monthly count for 2024:\n- Bluepeak: January 2, February 7, March 8, April 2, May 2 and "
     "June 1 (22 in all).", True),
    ("Bluepeak (bluepeak.test) sent the most: 22 emails in 2024, peaking at 7 in March.", False),
])
def test_a_then_by_month_answer_is_kept_whole_or_its_swapped_month_left_out(indexed_small, answer, kept):
    prov = _scripted({"step": "count", "query": "is:received year:2024 -from:acmetalent.test",
                      "group_by": "sender_domain", "then_by": "month"}, {"content": answer})
    final, _ = _run(_box(indexed_small), prov, VENDOR_Q)
    if kept:
        assert final.text == answer and not final.dropped
    else:
        assert final.dropped and "7 in March" not in final.text
        assert any("bluepeak.test in March (count gave 8)" in n for n in _notes(prov))


# --------------------------------------------- r5-fixed-a-2: "March 5" of a count by day is a day, not a month's count
BUSY_Q = "What were our busiest days in 2024?"


@pytest.mark.parametrize("days", ["2024-02-01", "2024-03-01"])
@pytest.mark.parametrize("said", [
    "The busiest days were March 5 and March 12, with 3 emails each.",
    "The busiest days in 2024 were March 5 and March 12, with 3 emails each.",
    "- March 5: 3 emails\n- March 12: 3 emails",
    "The busiest day was March 5, with 3 emails.",
    "March 5 had 3 emails.",
])
def test_a_day_of_a_count_by_day_beside_a_count_by_month_stands(indexed_small, days, said):
    c, outs = _counted(indexed_small, BUSY_Q, {"query": "is:received year:2024", "group_by": "month"},
                       {"query": f"is:received after:{days} before:2024-04-01", "group_by": "day"})
    assert re.search(r"(?m)^3  2024-03-05 Tue$", outs[1]) and re.search(r"(?m)^3  2024-03-12 Tue$", outs[1])
    assert _bad(c, said) == []


def test_a_wrong_days_count_beside_a_count_by_month_is_caught_and_a_run_of_months_still_reads(indexed_small):
    c, _ = _counted(indexed_small, BUSY_Q, {"query": "is:received year:2024", "group_by": "month"},
                    {"query": "is:received after:2024-03-01 before:2024-04-01", "group_by": "day"})
    assert _bad(c, "March 5 had 2 emails.") == ["2 emails (the count for March 5 is 3)"]
    assert _bad(c, "January 15, February 20, March 20, April 17, May 13 and June 6.") == []
    assert _bad(c, "January 15, February 17, March 20, April 20, May 13 and June 6.") != []


# -------------------------------- r5-fixed-a-3: a key's count nested under a period, "N of them from KEY"
RHEA_Q = "Emails per month in 2024, and Rhea's per month?"
NESTED_KEPT = [
    "In 2024 we received 91 emails: 15 in January, 20 in February, 20 in March, 17 in April, 13 in May and 6 in June. "
    "Rhea Castellan sent 18 of them (6 in February).",
    "Rhea Castellan sent 6 in February and 5 in March.",
    "February: 20 emails (Rhea Castellan: 6).",
    "February had 20 emails, 6 of them from Rhea Castellan.",
    "- February: 20 (Rhea Castellan 6)\n- March: 20 (Rhea Castellan 5)",
]
NESTED_CAUGHT = [
    ("February had 20 emails, 5 of them from Rhea Castellan.",
     ["5 of them from Rhea Castellan (the count for Rhea Castellan in February is 6)"]),
    ("- February: 20 (Rhea Castellan 5)\n- March: 20 (Rhea Castellan 6)",
     ["Rhea Castellan 5 (the count for Rhea Castellan in February is 6)",
      "Rhea Castellan 6 (the count for Rhea Castellan in March is 5)"]),
    ("- February: 20 emails (Rhea Castellan: 18)", ["Rhea Castellan: 18 (the count for Rhea Castellan in February is 6)"]),
]


@pytest.mark.parametrize("said", NESTED_KEPT)
def test_a_keys_count_nested_under_a_period_stands(said):
    assert _bad(_check(RHEA_Q, BY_MONTH, RHEA_MONTHS, BY_SENDER), said) == []


@pytest.mark.parametrize("said, bad", NESTED_CAUGHT)
def test_a_keys_wrong_count_nested_under_a_period_is_caught(said, bad):
    assert _bad(_check(RHEA_Q, BY_MONTH, RHEA_MONTHS, BY_SENDER), said) == bad


def test_a_nested_count_with_no_count_of_both_is_unpaired_and_never_told_to_copy_the_yearly_number():
    c = _check(RHEA_Q, BY_MONTH, BY_SENDER)               # her year's count only
    assert _bad(c, "- February: 20 emails (Rhea Castellan: 6)\n- March: 20 emails (Rhea Castellan: 5)") == []
    bad = _bad(c, "- February: 20 emails (Rhea Castellan: 18)")
    assert all("the count for Rhea Castellan is 18" not in b for b in bad)
    note = _note(_check(RHEA_Q, BY_MONTH, RHEA_MONTHS, BY_SENDER), "- February: 20 emails (Rhea Castellan: 18)")
    assert "Copy each key's own number" not in note and "Rhea Castellan in February (count gave 6)" in note


BP_MONTHS = ("Total: 22 emails, 2024-01-01 to 2024-12-31.\nBy month:\n2  2024-01\n7  2024-02\n8  2024-03\n2  2024-04\n"
             "2  2024-05\n1  2024-06", "from:bluepeak.test year:2024")


@pytest.mark.parametrize("said, bad", [
    ("Bluepeak sent 8 emails in March and 22 in total.", []),
    ("In March 2024 we received 20 emails, and Bluepeak sent 22 in total.", []),
    ("In March 2024 we received 20 emails, 8 of them from Bluepeak, which sent 22 in all.", []),
    ("In March 2024 we received 20 emails (Bluepeak: 22).",
     ["Bluepeak: 22 (the count for bluepeak.test in March 2024 is 8)"]),
])
def test_a_total_said_in_total_is_the_wholes_not_the_period_before_it(said, bad):
    c = _check("How many emails did we get in March 2024, and from Bluepeak?", BY_MONTH, BP_MONTHS, BY_DOMAIN)
    assert _bad(c, said) == bad


# ---------------------------- r5-fixed-a-6, r5-fixed-b-1, r5-fixed-b-2, r5-fixed-b-8: a part of a period's own number
WEEKEND_Q = "How many emails did we receive on weekends in March 2024?"
PART_FORMS = [
    "In March 2024 we received 20 emails, {n} of them on weekends.",
    "In March 2024 we received 20 emails; {n} were on weekends.",
    "In March 2024 we received 20 emails, including {n} on weekends.",
    "In March 2024 we received 20 emails ({n} on weekends).",
    "Of the 20 emails we received in March 2024, {n} came on weekends.",
    "Only {n} of the 20 emails in March 2024 arrived on a weekend.",
    "We received 20 emails in March 2024, and {n} of those came in over the weekend.",
    "We received 20 emails in March 2024; {n} of them came on weekends.",
    "We received {n} weekend emails in March 2024.",
    "There were {n} weekend emails in March 2024.",
    "March 2024 had {n} weekend emails.",
    "We received {n} emails on Saturdays or Sundays in March 2024.",
]


def _march(session):
    c, outs = _counted(session, WEEKEND_Q, {"query": "is:received after:2024-03-01 before:2024-04-01",
                                            "group_by": "day"})
    weekend = sum(int(n) for n in re.findall(r"(?m)^(\d+)  2024-03-\d\d (?:Sat|Sun)$", outs[0]))
    assert outs[0].startswith("Total: 20 emails") and weekend == 2
    return c


@pytest.mark.parametrize("said", PART_FORMS)
def test_the_weekends_own_number_stands_in_each_form(indexed_small, said):
    assert _bad(_march(indexed_small), said.format(n=2)) == []


@pytest.mark.parametrize("said", PART_FORMS)
def test_a_wrong_weekend_number_is_caught_in_each_form_and_never_told_to_copy_the_months(indexed_small, said):
    c = _march(indexed_small)
    bad = _bad(c, said.format(n=5))
    assert len(bad) == 1 and "add up to 2" in bad[0], bad
    assert all("is 20" not in b for b in bad)
    assert "Copy each key's own number" not in _note(c, said.format(n=5))


@pytest.mark.parametrize("said, bad", [
    ("We received 20 emails in March 2024, mostly on weekdays.", []),
    ("We received 20 emails in March 2024, almost all on weekdays.", []),
    ("We received 20 emails in March 2024, mostly on weekdays, and 2 on weekends.", []),
    ("We received 20 emails in March 2024 (18 on weekdays, 2 on weekends).", []),
    ("We received 20 emails in March 2024, 6 emails a week on average.", []),
    ("We received 18 emails in March 2024, mostly on weekdays.", ["18 emails"]),
    ("We received 20 emails in March 2024 (15 on weekdays, 5 on weekends).",
     ["15 on weekdays (the days of weekdays in March 2024 add up to 18)",
      "5 on weekends (the days of weekends in March 2024 add up to 2)"]),
])
def test_a_quantifier_never_binds_a_part_to_the_months_total(indexed_small, said, bad):
    assert _bad(_march(indexed_small), said) == bad


@pytest.mark.parametrize("said, bad", [
    ("We received 31 emails in March 2024, mostly on weekdays.", []),
    ("We received 30 emails in March 2024, mostly on weekdays.", ["30 emails (the count for March 2024 is 31)"]),
    ("We received 30 emails in March 2024.", ["30 emails (the count for March 2024 is 31)"]),
])
def test_with_no_count_by_day_a_part_falls_through_to_the_periods_count(said, bad):
    by_month = ("Total: 115 emails, 2024-01-01 to 2024-06-30.\nBy month:\n15  2024-01\n30  2024-02\n31  2024-03\n"
                "17  2024-04\n16  2024-05\n6  2024-06", "is:received year:2024")
    assert _bad(_check("How many emails did we get in March 2024? Mostly on weekdays?", by_month), said) == bad


# ------------------------------------------------------------- r5-fixed-a-7: namesakes named with their company
NAMESAKE_Q = "How many emails did Owen Partridge send us in 2024?"
NAMESAKE_KEPT = [
    "Owen Partridge (Bluepeak) sent 7 emails and Owen Partridge (Larkspur Tech) sent 6.",
    "Owen Partridge at bluepeak.test sent **7 emails** and Owen Partridge at larkspurtech.test sent **6 emails**.",
    "Owen Partridge <owen@bluepeak.test> sent **7 emails** and Owen Partridge <opartridge@larkspurtech.test> sent "
    "**6 emails**.",
    "| Sender | Emails |\n|---|---|\n| Owen Partridge (Bluepeak) | 7 |\n| Owen Partridge (Larkspur Tech) | 6 |",
    "Bluepeak's Owen Partridge sent 7 emails; Larkspur Tech's Owen Partridge sent 6.",
    "Owen Partridge sent 13 emails (7 from owen@bluepeak.test and 6 from opartridge@larkspurtech.test).",
]
NAMESAKE_CAUGHT = [
    ("Owen Partridge (Bluepeak) sent 6 emails and Owen Partridge (Larkspur Tech) sent 7.",
     ["6 emails (the count for Owen Partridge is 7)", "Owen Partridge (Larkspur Tech) sent 7 (the count for Owen "
                                                       "Partridge is 6)"]),
    ("Owen Partridge at bluepeak.test sent **6 emails** and Owen Partridge at larkspurtech.test sent **7 emails**.",
     ["6 emails (the count for Owen Partridge is 7)", "7 emails (the count for Owen Partridge is 6)"]),
    ("| Sender | Emails |\n|---|---|\n| Owen Partridge (Bluepeak) | 6 |\n| Owen Partridge (Larkspur Tech) | 7 |",
     ["6 emails (the count for Owen Partridge is 7)", "7 emails (the count for Owen Partridge is 6)"]),
    ("Owen Partridge sent 13 emails.", ["13 emails"]),             # two lines of one name: never added up
]


@pytest.mark.parametrize("said", NAMESAKE_KEPT)
def test_a_namesake_named_with_its_company_or_domain_stands(said):
    assert _bad(_check(NAMESAKE_Q, NAMESAKES), said) == []


@pytest.mark.parametrize("said, bad", NAMESAKE_CAUGHT)
def test_namesakes_swapped_by_company_or_domain_are_caught(said, bad):
    assert _bad(_check(NAMESAKE_Q, NAMESAKES), said) == bad


# -------------------------------------------------------------- owner-10: one key's number never added to itself
@pytest.mark.parametrize("results, said, bad", [
    ([BY_DOMAIN], "Bluepeak, bluepeak.test, sent 44 emails.", ["44 emails"]),
    ([BY_DOMAIN], "bluepeak.test sent us 44 emails in 2024.", ["44 emails"]),
    ([BY_DOMAIN], "Bluepeak (bluepeak.test) sent us 44 emails in 2024.", ["44 emails"]),
    ([BY_DOMAIN], "Bluepeak (bluepeak.test) sent us 22 emails in 2024.", []),
    ([BY_DOMAIN], "Bluepeak and Quillon Partners sent 42 emails together.", []),
    ([NAMESAKES], "Owen Partridge (owen@bluepeak.test) sent 13 emails.", ["13 emails"]),
    ([GOT, SUBS], "bluepeak.test sent us 13 emails in 2024.", ["13 emails (the count for bluepeak.test is 22)"]),
])
def test_one_keys_mentions_are_one_place_and_never_summed(results, said, bad):
    assert _bad(_check("How many emails did each vendor send us in 2024?", *results), said) == bad


# ------------------------------------------------------------------------ the owner's own line: "(you)"
@pytest.mark.parametrize("said, bad", [
    ("You sent the most: 31 emails, then Rhea Castellan with 12.", []),
    ("Most came from you (31), then Rhea Castellan (12).", []),
    ("Dana Whitfield sent 31 emails.", []),
    ("You received 60 emails in 2024.", []),
    ("You sent 12 emails in 2024, the most.", ["12 emails (the count for Dana Whitfield is 31)"]),
    ("Most came from you (12), then Rhea Castellan (31).",
     ["you (12) (the count for Dana Whitfield is 31)", "Rhea Castellan (31) (the count for Rhea Castellan is 12)"]),
])
def test_the_owners_own_line_is_read_as_you(said, bad):
    assert _bad(_check("Who sent the most emails in 2024?", YOURS), said) == bad


def test_the_owners_own_lines_of_a_two_key_count_are_read_as_theirs():
    res = ("Total: 43 emails, 2024-01-01 to 2024-06-30.\nBy sender:\n31  Dana Whitfield <dana@acmetalent.test> (you)\n"
           "12  Rhea Castellan <rhea@bluepeak.test>\nBy sender and month:\n"
           "6  Dana Whitfield <dana@acmetalent.test> (you)  2024-01\n25  Dana Whitfield <dana@acmetalent.test> (you)  2024-02\n"
           "12  Rhea Castellan <rhea@bluepeak.test>  2024-01", "year:2024")
    c = _check("Who sent the most emails in 2024, by month?", res)
    assert _bad(c, "Dana Whitfield sent 25 emails in February and 31 in all.") == []
    assert _bad(c, "You sent 25 emails in February.") == []
    assert _bad(c, "Dana Whitfield sent 6 emails in February.") == [
        "6 emails (the count for Dana Whitfield in February is 25)"]


# ------------------------------------------------------ owner-8: a count of the answer's own rows or items
PLACED_Q = "Who did we place in 2024?"
LIST4 = ":\n- Kavya Raghunathan [#24]\n- Sanjay Brightwater [#36]\n- Arjun Castellano [#98]\n- Sofia Delacroix [#98]"
ROWS2 = ("\n\n| Consultant | Client |\n|---|---|\n| Kavya Raghunathan [#24] | Northwind Bank |\n"
         "| Sanjay Brightwater [#36] | Northwind Bank |")


@pytest.mark.parametrize("said, bad", [
    ("We placed 4 consultants in 2024" + LIST4, []),
    ("## Placements in 2024 (2 consultants)" + ROWS2, []),
    ("Of the 4 consultants we placed, these joined Northwind Bank:\n- Kavya Raghunathan [#24]\n"
     "- Sanjay Brightwater [#36]", []),
    ("We placed 4 consultants in 2024. Two joined Northwind Bank:\n- Kavya Raghunathan [#24]\n"
     "- Sanjay Brightwater [#36]", []),
    ("We placed 5 consultants in 2024" + LIST4, ["5 consultants (the answer lists 4)"]),
    ("## Placements in 2024 (5 consultants)" + ROWS2, ["5 consultants (the answer lists 2)"]),
    ("These 3 vendors placed people:\n- Quillon Partners [#24]\n- Larkspur Tech [#36]",
     ["3 vendors (the answer lists 2)"]),
    # a year or a determiner after the number is no count of things (merge of round 5: "In 2024 these vendors"
    # was read as 2,024 vendors and the whole answer dropped)
    ("In 2024 these consultants joined:\n- Kavya Raghunathan [#24]\n- Sanjay Brightwater [#36]", []),
    ("In 2024 the vendors who placed people:\n- Quillon Partners [#24]\n- Larkspur Tech [#36]", []),
])
def test_a_count_of_the_answers_own_items_is_how_many_it_lists(said, bad):
    assert _bad(_check(PLACED_Q, KAVYA, SANJAY, BLUEPEAK), said) == bad


def test_the_repair_note_says_how_many_the_answer_lists():
    note = _note(_check(PLACED_Q, KAVYA, SANJAY, BLUEPEAK), "We placed 5 consultants in 2024" + LIST4)
    assert "not how many the answer lists under them" in note and '"5 consultants" (it lists 4)' in note


def test_a_count_of_emails_still_pairs_with_the_lookups_count():
    c = _check("How many emails did Bluepeak send us in 2024?", BP_SENDERS)
    assert _bad(c, "## Bluepeak in 2024 (22 emails)\n\n- Rhea Castellan: 18\n- Owen Partridge: 4") == []
    assert _bad(c, "## Bluepeak in 2024 (2 emails)\n\n- Rhea Castellan: 18\n- Owen Partridge: 4") != []


def test_finish_keeps_a_right_count_of_listed_items(indexed_small):
    final = _finish(indexed_small, _check(PLACED_Q, KAVYA, SANJAY, BLUEPEAK),
                    "We placed 4 consultants in 2024" + LIST4, ids=(24, 36, 98))
    assert "4 consultants" in final.text and not final.dropped
