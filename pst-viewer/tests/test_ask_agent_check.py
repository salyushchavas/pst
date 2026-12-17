"""The lookup mode's answer checker (askagent.Check) and the answer's last steps (finish, review, the cites).

The checker must be FAIR: a correct answer survives however it is written (possessives, titles, bold labels,
sentence-initial words, headings, any date format an email uses, phone formats, totals, differences and averages
that follow from shown numbers, ranges, $1.2M). And STRICT: an invented value is caught (amounts compared as
amounts, small numbers of emails against the counts shown, values typed only in the question are not evidence, a
name must be shown as a whole name, not assembled from two people's parts). Both directions are measured below
with a table of cases. Synthetic names only."""

from __future__ import annotations

import re
from datetime import date

import pytest

import fake_ai
from pstviewer import askagent, indexdb

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair

# ---------------------------------------------------------------------------------------------- what was shown
READ = (
    "#12 | 2024-03-05 10:12 | From: Ravi Kumar <ravi.kumar@bluepeak.test> | To: Dana Lee <dana@acmetalent.test> | "
    "Subject: Java Developer - Northwind Bank\n"
    "Hi Dana, our consultant Suresh Rao is available. Rate $68/hr C2C, 12 months. Cell: 408.555.0199. "
    "He can start 11-Mar-2024. Client Northwind Bank Inc. Total 1,250 hours, 160 hours a month. Sr. Java Developer.\n"
    "\n"
    "#13 | 2024-03-06 09:00 | From: Priya Shah <priya@greenfield.test> | To: Dana Lee <dana@acmetalent.test> | "
    "Subject: RE: Hotlist\n"
    "Please find our hotlist. Kavya Nair - .NET - $72/hr. DOJ 15.04.2024. Range 1,250 to 1,900. "
    "Contact +91-98450-12345. Budget $1,200,000 for the program. Backup: Arjun Mehta at 64-66/hr C2C.\n"
    "\n"
    "#14 | 2024-03-07 09:00 | From: Selma Brightman <selma@quillon.test> | To: Grace Holloway <grace@northwind.test> | "
    "Subject: Hotlist\n"
    "Name | Skill | Rate\nNikhil Varmaan | Java | 75\nIvy Chen | .NET | 81\n")
COUNT = ("Total: 1,990 emails.\nBy sender:\n412  Ravi Kumar <ravi.kumar@bluepeak.test>\n"
         "65  Priya Shah <priya@greenfield.test>\n45  Tom Fox <tom@fabrikam.test>\n"
         "8  Selma Brightman <selma@quillon.test>")
MONTHS = "Total: 45 emails.\nBy month:\n12  2024-01\n15  2024-02\n18  2024-03"
QUESTION = "Did Ravi offer $90/hr since 2024-03-01? Is his email ravi@northwind.test?"
HEAD = askagent.head(QUESTION, date(2024, 7, 1), "Dana Lee <dana@acmetalent.test>",
                     {"n_items": 2000, "date_from": "2023-01-02", "date_to": "2024-06-30"})


def _check(*results, question=QUESTION, head=HEAD):
    c = askagent.Check()
    c.add(question, asked=True)
    c.add(head, asked=True)
    for r in results or (READ, COUNT, MONTHS):
        c.add(r)
    return c


# ---------------------------------------------------------------------------------------------- fair
FAIR = [
    # possessives (ai-pov-8, checker-3)
    ("Ravi Kumar's rate is **$68/hr** [#12].", "possessive"),
    ("Suresh Rao’s start date is March 11, 2024 [#12].", "curly possessive, a date the email writes 11-Mar-2024"),
    ("Northwind Bank's project needs a Java developer [#12].", "company possessive"),
    # month-like words are not dates (ai-pov-8, checker-5)
    ("Ravi Kumar offered 3 junior developers [#12].", "'3 junior' is not June 3"),
    ("Priya Shah declined 2 profiles [#13].", "'declined 2' is not Dec 2"),
    ("We have 2 Marketing roles open.", "'2 Marketing' is not March 2"),
    ("These 2 may join next week.", "'2 may' is the verb"),
    # phones in another format than the email's (checker-7)
    ("Contact Ravi Kumar at (408) 555-0199 [#12].", "phone, email wrote 408.555.0199"),
    ("Call Priya Shah at +91 98450 12345 [#13].", "phone, email wrote +91-98450-12345"),
    # sentence-initial words, labels, titles (ai-pov-8, checker-9)
    ("Only Suresh Rao is available [#12].", "first word of a sentence"),
    ("Reach Suresh Rao through Ravi Kumar [#12].", "an unknown ordinary first word"),
    ("**Next Steps:** Suresh Rao starts 03/11/2024 [#12].", "bold label"),
    ("**Key Takeaways:** Suresh Rao is a Senior Java Developer [#12].", "label and a title the email abbreviates"),
    ("- **Interview Panel:** Ravi Kumar [#12]", "a label's title-case words"),
    # dates as other emails write them (checker-6)
    ("Kavya Nair joins on 2024-04-15 [#13].", "email wrote 15.04.2024"),
    ("Suresh Rao starts on 2024-03-11 [#12].", "email wrote 11-Mar-2024"),
    ("Suresh Rao starts on 11/03/2024 [#12].", "day first"),
    # amounts (checker-4, checker-8, checker-21)
    ("Nikhil Varmaan's rate is $75/hr [#14].", "a rate from a table's Rate column"),
    ("Kavya Nair's rate is 72 per hr [#13].", "per hr"),
    ("The budget is $1.2M [#13].", "$1.2M is $1,200,000"),
    ("The range is 1,250-1,900 hours [#13].", "a range: each side whole"),
    ("Arjun Mehta asks $64/hr [#13].", "the low end of a rate range the email writes 64-66/hr"),
    # worked-out values from shown values (coverage-4, checker-11)
    ("At $68/hr for 160 hours that is **$10,880** [#12].", "a product"),
    ("Ravi Kumar and Priya Shah sent **477** emails together (412 + 65).", "a sum"),
    ("Rates: $68/hr and $72/hr, an average of $70/hr [#12][#13].", "an average"),
    ("We received 45 emails in Q1 2024.", "a run of months"),
    ("We received 33 emails in February and March.", "a run of months"),
    ("The contract ends on 2024-09-11, 6 months after 2024-03-11 [#12].", "a date moved by a span it writes"),
    # numbers of emails (coverage-5, checker-16)
    ("Ravi Kumar sent us 412 emails.", "a count line"),
    ("Ravi sent 2 emails about it [#12][#13].", "the emails it cites"),
    ("The 3 emails I read say Suresh Rao is available.", "the emails one read showed"),
    ("**Subject:** Rate Confirmation for Suresh Rao", "a drafted subject's title-case words"),
    # the question and the program's facts (ai-pov-7, checker-15)
    ("Since 2024-03-01, Ravi Kumar sent 412 emails.", "a period the question gives"),
    ("No, Ravi Kumar offered $68/hr, not $90/hr [#12].", "the question's value, denied"),
    ("The mailbox has 2,000 emails from 2023-01-02 to 2024-06-30.", "head's own facts"),
    ("Grace Holloway got the hotlist from Selma Brightman [#14].", "two whole names"),
    ("Holloway, Grace got it [#14].", "last, first"),
    ("Please call Mr. Suresh Rao at 408-555-0199 [#12].", "a title"),
]

STRICT = [
    ("Ravi Kumar offered **$65/hr** [#12].", "$65", "65 is only a count, never an amount"),
    ("Kavya Nair asked for $2.9k [#13].", "$2.9k", "$2.9k is 2900, not the 2 before the point"),
    ("We received 2,045 emails in 2024.", "2,045 emails", "a number with a comma is no year"),
    ("Priya Shah sent us 56 emails.", "56 emails", "a small count"),
    ("Northwind sent us 48 emails in 2024.", "48 emails", "a small count"),
    ("Kavya Nair: 85 per hr [#13].", "85 per hr", "per hr is money"),
    ("Suresh Rao bills 55 dollars an hour [#12].", "55 dollars", "dollars is money"),
    ("Kavya Nair asks USD 55 [#13].", "USD 55", "a currency before"),
    ("Mahesh Patel sent the hotlist [#13].", "Mahesh Patel", "an invented person"),
    ("Mahesh Patel's rate is $68/hr [#12].", "Mahesh Patel", "an invented person, possessive"),
    ("The newest requirement came from Selma Holloway [#14].", "Selma Holloway", "two people's parts"),
    ("Priya Kumar sent the hotlist [#13].", "Priya Kumar", "two people's parts"),
    ("Ivy Brightman sent the Salesforce role [#14].", "Ivy Brightman", "a table's person and a sender"),
    ("Dan Lee wrote it [#12].", "Dan Lee", "'Dan' is not 'Dana'"),
    ("Suresh Rao starts on 2024-03-12 [#12].", "2024-03-12", "a wrong date"),
    ("Suresh Rao starts on 2024-05-06 [#12].", "2024-05-06", "a date nothing shows"),
    ("Call 408-555-0100 [#12].", "408-555-0100", "a wrong phone"),
    ("Kavya Nair's rate is **$95/hr** [#13].", "$95", "a wrong rate"),
    ("Nikhil Varmaan's rate is $85/hr [#14].", "$85", "a rate the table does not hold"),
    ("Yes, Ravi Kumar offered $90/hr [#12].", "$90", "the question's premise"),
    ("Ravi Kumar offered $90/hr [#12].", "$90", "the question's value, cited"),
    ("Ravi Kumar offered $90/hr, not $68/hr [#12].", "$90", "a denial elsewhere in the sentence"),
    ("Ravi Kumar offered $90/hr.", "$90", "the question's value, no cite: 'offer' is a lookup, not a draft"),
    ("His email is ravi@northwind.test [#12].", "ravi@northwind.test", "the question's address"),
    ("The average rate is $69.50/hr [#12][#13].", "$69.50", "an average of nothing shown"),
    ("Ravi Kumar sent 360 more emails than Priya Shah.", "360 more emails", "a wrong difference"),
    ("The contract ends on 2024-09-12, 6 months after 2024-03-11 [#12].", "2024-09-12", "a wrong date sum"),
    ("Arjun Mehta asks $65/hr [#13].", "$65", "inside a range is no amount"),
]


@pytest.mark.parametrize("said, why", FAIR, ids=[w for _, w in FAIR])
def test_a_correct_answer_survives(said, why):
    assert _check().unsupported(said) == []


@pytest.mark.parametrize("said, bad, why", STRICT, ids=[w for _, _, w in STRICT])
def test_an_invented_value_is_caught(said, bad, why):
    assert bad in _check().unsupported(said)


def test_both_directions_are_measured():
    """The whole table at once: every correct sentence kept, every invented value caught."""
    c = _check()
    kept = sum(1 for s, _ in FAIR if not c.unsupported(s))
    caught = sum(1 for s, b, _ in STRICT if b in c.unsupported(s))
    assert (kept, caught) == (len(FAIR), len(STRICT))


def test_a_heading_is_checked_with_title_case_words_read_loosely():
    c = _check()
    assert c.unsupported("Mahesh Patel", loose=True) == ["Mahesh Patel"]
    assert c.unsupported("Mahesh Patel — $95/hr", loose=True) == ["$95", "Mahesh Patel"]
    for heading in ("Next Steps", "Interview Panel", "Candidates Submitted by Bluepeak", "Summary of Rates"):
        assert c.unsupported(heading, loose=True) == []
    assert c.unsupported("Mahesh Kumar", loose=True) == ["Mahesh Kumar"]       # a shown surname: a person's name
    assert c.unsupported("**Mahesh Kumar:** $68/hr [#12]") == ["Mahesh Kumar"]  # a label, the same


def test_values_only_the_question_holds_may_stand_in_a_draft_the_user_asked_for():
    q = "Draft an email to Ravi Kumar offering $80/hr and asking him to call 408-555-0142."
    c = _check(question=q, head=askagent.head(q, date(2024, 7, 1), "", {}))
    assert c.unsupported("Hi Ravi, we can offer $80/hr. Please call me at 408-555-0142.") == []
    assert c.unsupported("Ravi Kumar offered $80/hr [#12].") == ["$80"]        # cited as found: no


def test_an_average_of_the_rates_one_read_showed():
    """coverage-4: two emails read, $67/hr and $70/hr; 'the average is $68.50/hr' is worked out, not invented."""
    c = _check("#27 | 2024-02-01 10:00 | From: Ravi Kumar <ravi.kumar@bluepeak.test>\nRate $67/hr C2C.\n\n"
               "#53 | 2024-03-01 10:00 | From: Ravi Kumar <ravi.kumar@bluepeak.test>\nRate $70/hr C2C.")
    assert c.unsupported("The average bill rate is **$68.50/hr**.") == []
    assert c.unsupported("Together the two bill $137 an hour.") == []
    assert c.unsupported("The average bill rate is **$69.50/hr**.") == ["$69.50"]
    assert c.unsupported("The bill rate is **$68.50/hr**.") == ["$68.50"]      # no average said: not worked out


def test_dates_any_way_an_email_writes_them():
    got = askagent._dates("start 11-Mar-2024, DOJ 15.04.2024, 03-11-2024, Mar-11, the 3rd of March, 2 May 2024")
    for d in [(2024, 3, 11), (2024, 4, 15), (2024, 11, 3), (0, 3, 11), (0, 3, 3), (2024, 5, 2)]:
        assert d in got
    assert askagent._dates("3 junior, 2 separate, declined 2, 2 Marketing, Janet 7, Mayank 12, version 1.2.24") == set()
    assert askagent._dates("408-555-0199") == set()


def test_amounts_are_read_with_their_scale():
    assert askagent._numbers("$1.9k") == {1900.0}
    assert askagent._money_value("$1.2M") == 1_200_000 and askagent._money_value("12 LPA") == 1_200_000
    assert askagent._amounts("Bill Rate ($/hr): 72 | Start: ASAP\n80 C2C\nName | Skill | Rate\nIvy | Java | 81") \
        == {72, 80, 81}


# ---------------------------------------------------------------------------------------------- the answer's shape
def test_a_dropped_item_takes_its_sub_items_with_it():
    c = _check()
    text, dropped = askagent._drop_unsupported(
        "- **Suresh Rao** (Northwind Bank) [#12]\n  - Rate: $68/hr\n- **Kavya Nair** (Bluefin Systems) [#13]\n"
        "  - Rate: $72/hr\n  - Start: ASAP", c)
    assert text == "- **Suresh Rao** (Northwind Bank) [#12]\n  - Rate: $68/hr" and dropped == 3
    text, _ = askagent._drop_unsupported(
        "1. **Suresh Rao** — Northwind Bank [#12]\n   Rate $68/hr.\n2. **Kavya Nair** — Orbit Labs, via Mahesh "
        "Patel [#13]\n   Rate $72/hr, starts ASAP.", c)
    assert text == "1. **Suresh Rao** — Northwind Bank [#12]\n   Rate $68/hr."


def test_a_dropped_label_takes_its_list_with_it():
    text, dropped = askagent._drop_unsupported(
        "**Suresh Rao** (Northwind Bank):\n- Rate: $68/hr [#12]\n\n**Kavya Nair** (Bluefin Systems):\n\n"
        "- Rate: $72/hr [#13]\n- Start: ASAP\n\nThat is all.", _check())
    assert text == "**Suresh Rao** (Northwind Bank):\n- Rate: $68/hr [#12]\n\nThat is all." and dropped == 3


def test_a_dropped_heading_takes_its_section_with_it():
    text, dropped = askagent._drop_unsupported(
        "## Mahesh Patel — $95/hr\nRavi Kumar offered $68/hr [#12].\n### Notes\nMore.\n## Next Steps\n"
        "Call Ravi Kumar [#12].", _check())
    assert text == "## Next Steps\nCall Ravi Kumar [#12]." and dropped == 4


def test_a_cite_after_the_full_stop_belongs_to_its_sentence():
    c = _check()
    text = askagent._cites_first("Suresh Rao offered $68/hr. [#12] Kavya Nair wants $95/hr. [#13]")
    assert askagent._drop_unsupported(text, c) == ("Suresh Rao offered $68/hr [#12].", 1)
    assert askagent._drop_unsupported("Please call Mr. Mahesh Patel at 408-555-0199 [#12]. Suresh Rao is free.",
                                      c) == ("Suresh Rao is free.", 1)


def test_cites_with_several_ids_and_files():
    assert askagent._norm_cites("Ravi 【#12, #40】 and 【40†L3-L9】 (#12), a file 【@39】 (@39) 【12† L3】") == \
        "Ravi [#12, #40] and [#40] [#12], a file [@39] [@39] [#12]"
    text, order = askagent._number_cites("Ravi [#12 #40] offered [1] in [2024] and [41] [@39].",
                                         {12, 40, 41, 115}, {39: 115})
    assert text == "Ravi [1][2] offered in [2024] and [3] [4]." and order == [12, 40, 41, 115]


# ---------------------------------------------------------------------------------------------- finish and review
def _box(session):
    return askagent.Mailbox(indexdb.open_mail(session.dir), askagent.sizes(True, 6500, 6000))


def _act(answer, **kw):
    return {"tool": "answer", "answer": answer, "columns": None, "rows": None, "emails_query": None, "file": None,
            **kw}


def test_a_long_table_is_split_out_before_the_text_is_cut(indexed_small, monkeypatch):
    """integration-ui-5, checker-17: 300 rows (more than 8,000 characters) are all kept; no half row is left. (The
    old check path's own cap: a reply is never cut any more, askagent.MAX_ANSWER_CHARS is far above any.)"""
    monkeypatch.setattr(askagent, "MAX_ANSWER_CHARS", 8000)
    box = _box(indexed_small)
    box.ids.add(12)
    rows = [f"| Candidate {chr(65 + n % 26)}{chr(65 + n // 26)} Rao | $1,250/hr | 2024-03-11 [#12] |"
            for n in range(300)]
    names = "\n".join(f"Name: Candidate {chr(65 + n % 26)}{chr(65 + n // 26)} Rao, rate $1,250/hr, start 2024-03-11"
                      for n in range(300))
    c = askagent.Check()
    c.add("#12 | 2024-03-05 | From: Ravi Kumar <ravi.kumar@bluepeak.test>\n" + names)
    answer = "Here they are:\n\n| Name | Rate | Start |\n|---|---|---|\n" + "\n".join(rows) + "\n\nThat is all [#12]."
    assert len(answer) > askagent.MAX_ANSWER_CHARS
    final = askagent.finish(_act(answer), box, c, steps=1)
    assert len(final.rows) == 300 and final.dropped == 0
    # r3-product-2: the table stays where it was written (its place marked), its lead-in right above it
    assert final.text == f"Here they are:\n\n{askagent.TABLE_MARK}\n\nThat is all [1]." and "|" not in final.text


def test_a_long_text_is_cut_at_a_line_and_says_so(indexed_small, monkeypatch):
    """The old check path's own cap (askagent.MAX_ANSWER_CHARS was 8,000; a reply is never cut any more)."""
    monkeypatch.setattr(askagent, "MAX_ANSWER_CHARS", 8000)
    box = _box(indexed_small)
    c = askagent.Check()
    line = "Suresh Rao is a Java developer at Northwind Bank in the program office."
    c.add(line)
    final = askagent.finish(_act("\n".join([line] * 200)), box, c, steps=1)
    assert final.text.endswith(askagent.CUT_NOTE) and len(final.text) <= askagent.MAX_ANSWER_CHARS + 80
    assert all(ln in (line, "", askagent.CUT_NOTE) for ln in final.text.split("\n"))


def test_a_source_column_of_cites_only_is_left_out(indexed_small):
    """checker-19: the row's cites are its emails; an empty 'Source' column is not shown as missing data."""
    box = _box(indexed_small)
    box.ids |= {12, 13}
    final = askagent.finish(_act("| Candidate | Rate | Source |\n|---|---|---|\n| Suresh Rao | $68/hr | [#12] |\n"
                                 "| Kavya Nair | $72/hr | [#13] |"), box, _check(), steps=1)
    assert final.columns == ["Candidate", "Rate"]
    assert final.rows == [(["Suresh Rao", "$68/hr"], [12]), (["Kavya Nair", "$72/hr"], [13])]


def test_a_bare_number_under_a_rate_column_is_an_amount(indexed_small):
    """checker-4: '| 55 |' under 'Rate ($/hr)' is checked as $55; a years column is not."""
    box = _box(indexed_small)
    box.ids |= {12, 13}
    final = askagent.finish(_act("| Candidate | Rate ($/hr) | Experience (yrs) |\n|---|---|---|\n"
                                 "| Suresh Rao [#12] | 68 | 14 |\n| Kavya Nair [#13] | 85 | 9 |"),
                            box, _check(), steps=1)
    assert final.rows == [(["Suresh Rao", "68", "14"], [12]), (["Kavya Nair", "", "9"], [13])]
    assert final.dropped == 1


def test_a_total_row_follows_from_its_column(indexed_small):
    box = _box(indexed_small)
    box.ids |= {12, 13}
    final = askagent.finish(_act("| Candidate | Rate |\n|---|---|\n| Suresh Rao [#12] | $68/hr |\n"
                                 "| Kavya Nair [#13] | $72/hr |\n| Average | $70/hr |"), box, _check(), steps=1)
    assert final.rows[-1] == (["Average", "$70/hr"], []) and final.dropped == 0


def test_a_heading_over_the_table_moves_with_it(indexed_small):
    """integration-ui-14: its heading is never left empty above the next one. r3-product-2: the table is shown
    where it was written, so its heading stays right above it."""
    box = _box(indexed_small)
    box.ids |= {12, 13}
    final = askagent.finish(_act("## Submissions\n| Candidate | Rate |\n|---|---|\n| Suresh Rao [#12] | $68/hr |\n"
                                 "\n## Follow-ups\nRavi Kumar wrote back [#12]."), box, _check(), steps=1)
    assert final.text == f"## Submissions\n\n{askagent.TABLE_MARK}\n\n## Follow-ups\nRavi Kumar wrote back [1]."
    assert final.rows == [(["Suresh Rao", "$68/hr"], [12])]


def test_an_answer_from_a_file_cites_the_email_it_came_in(indexed_small):
    """ai-pov-16: [@39] is the email the file is attached to; a file read is the answer's Source."""
    box = _box(indexed_small)
    listing = box.run({"tool": "files", "query": ""})
    att, item = map(int, re.search(r"^@(\d+) \|.*?\| in #(\d+) ", listing, re.M).groups())
    box.run({"tool": "read_file", "ids": [att]})
    assert item in box.opened
    c = askagent.Check()
    c.add(listing)
    final = askagent.finish(_act(f"See the file [@{att}]. Also 【@{att}】."), box, c, steps=2)
    assert final.text == "See the file [1]. Also [1]." and final.sources == [item]


def test_the_repair_reads_the_answer_as_finish_will():
    """checker-9, checker-14, checker-10: a table's header line is no value; a heading is; a value taken from
    another email than the one cited is named for the repair (not dropped)."""
    c = _check()
    assert askagent.review(_act("| Candidate | Hourly Rate | Start Date |\n|---|---|---|\n"
                                "| Suresh Rao [#12] | $68/hr | 2024-03-11 |"), c) == []
    # a heading of a name no email shows, over a section about it (r3-fixed-a-7: one over a section about someone
    # shown, "## Game Plan\nRavi Kumar wrote [#12].", is plain words: see test_ask_agent_text3.py)
    assert askagent.review(_act("## Mahesh Patel\nHe wrote [#12]."), c) == ["Mahesh Patel"]
    hint = askagent.review(_act("Suresh Rao can start on 2024-03-06 [#12]."), c)
    assert hint == ["2024-03-06 (in #13, not in #12)"]
    assert askagent.review(_act("The hotlist came from priya@greenfield.test [#12]."), c) == \
        ["priya@greenfield.test (in #13, not in #12)"]
    text, dropped = askagent._drop_unsupported("Suresh Rao can start on 2024-03-06 [#12].", c)
    assert dropped == 0


# ---------------------------------------------------------------------------------------------- the loop
def _run(box, provider, question, steps=None):
    return askagent.run(provider.chat, box, question=question,
                        head_text=askagent.head(question, date(2024, 7, 1), "", {}),
                        steps=steps if steps is not None else [], save=lambda st: None, label=lambda _: None,
                        checkpoint=lambda: None)


def _scripted(*actions):
    return fake_ai.ScriptedProvider([lambda req, a=a: fake_ai.chat_result(a, req) for a in actions])


def test_a_value_typed_only_in_the_question_is_not_evidence(indexed_small):
    """ai-pov-7, checker-15: 'Did Ravi offer $9,876/hr?' does not make '$9,876/hr' true."""
    box = _box(indexed_small)
    prov = _scripted({"tool": "count", "query": ""}, _act("Yes, the offer was $9,876/hr."),
                     _act("Yes, the offer was $9,876/hr."))
    final = _run(box, prov, "Did Ravi Kumar offer $9,876/hr?")
    assert "no RESULT shows these values of the draft" in prov.requests[2].user
    assert "$9,876" in prov.requests[2].user.split("APP NOTE")[-1]
    assert final.text == "" and final.dropped == 1


def test_a_correct_table_costs_no_repair_round(indexed_small):
    """checker-9: the header line ('Hourly Rate', 'Start Date') was checked as names and sent a correct table back."""
    box = _box(indexed_small)
    out = box.run({"tool": "search", "query": "java"})
    m = re.search(r"^#(\d+) \| [\d-]+ \| From: ([^|<]+?)\s*(?:<[^>]*>)?\s*\|", out, re.M)
    one, sender = int(m.group(1)), m.group(2).strip()
    prov = _scripted({"tool": "search", "query": "java"},
                     _act(f"| Sender | Hourly Rate | Start Date |\n|---|---|---|\n| {sender} [#{one}] | | |"))
    final = _run(_box(indexed_small), prov, "who sent java?")
    assert len(prov.requests) == 2 and final.rows == [([sender, "", ""], [one])]


def test_a_repair_note_is_never_evidence_when_a_round_resumes(indexed_small):
    """The note quotes the AI's own draft: on resume its invented values must not become support."""
    box = _box(indexed_small)
    first = box.run({"tool": "count", "query": ""})
    steps = [{"action": {"tool": "count", "query": "", "order": None, "group_by": None, "ids": []}, "result": first},
             {"action": {"tool": "answer"}, "result": "Your answer has values that no RESULT shows: Zed Quorrel. "
              "Your answer was:\nZed Quorrel sent it.", "draft": True}]
    prov = _scripted(_act("Zed Quorrel sent it. The mailbox is busy."),
                     _act("Zed Quorrel sent it. The mailbox is busy."))
    final = _run(_box(indexed_small), prov, "who sent it?", steps=steps)
    assert final.text == "The mailbox is busy." and final.dropped == 1


MONTH_NAMES = "January February March April May June July August September October November December".split()


def test_correct_sentences_built_from_real_results_are_kept(indexed_small):
    """Fair on what the tools really print: for every email read, its sender (possessive, after a verb, as a
    label), its date in another format, its amounts, its phones in another format and its address are kept;
    the same with an amount or an address changed are caught."""
    kept = caught = 0
    for q in ("java", "rate", "resume", "invoice", "start date", "offer", "c2c", ""):
        box = askagent.Mailbox(indexdb.open_mail(indexed_small.dir), askagent.sizes(True, 16000, 4000))
        c = askagent.Check()
        c.add(f"What about {q}?", asked=True)
        found = box.run({"tool": "search", "query": q})
        c.add(found)
        ids = [int(x) for x in re.findall(r"^#(\d+) \|", found, re.M)]
        read = box.run({"tool": "read", "ids": ids[:8]})
        c.add(read)
        for block in re.split(r"\n\n(?=#\d+ \|)", read):
            m = re.match(r"#(\d+) \| (\d{4})-(\d\d)-(\d\d)[^|]*\| From: ([^<|]+?)\s*(?:<([^>]+)>)?\s*\|", block)
            if not m:
                continue
            i, y, mo, d, name, addr = m.groups()
            good = [f"{name}'s email came on {MONTH_NAMES[int(mo) - 1]} {int(d)}, {y} [#{i}].",
                    f"Contact {name} [#{i}].", f"**Next Steps:** reply to {name} [#{i}]."]
            bad = []
            if addr:
                good.append(f"Write to {addr} [#{i}].")
                bad.append(f"Write to zz{addr} [#{i}].")
            for mm in askagent._MONEY.finditer(block):
                v = askagent._money_value(mm.group(0))
                if v and v < 100000:
                    good.append(f"The amount is ${v:,.2f} [#{i}].")
                    if v + 7 not in c.money and v + 7 not in c.numbers:
                        bad.append(f"The amount is ${v + 7:,.2f} [#{i}].")
            for p in askagent.textutil.phones_in(block):
                good.append(f"Call ({p[-10:-7]}) {p[-7:-4]}-{p[-4:]} [#{i}].")
            assert [g for g in good if c.unsupported(g)] == []
            assert [b for b in bad if not c.unsupported(b)] == []
            kept, caught = kept + len(good), caught + len(bad)
    assert kept > 50 and caught > 10


# ------------------------------------------------------------------------- what the real model writes (live run)
def test_dates_written_with_non_breaking_hyphens_are_checked():
    """gpt-oss writes 2026‑10‑03 (U+2011) and September 2026 with U+202F: such a date was never read, so a wrong
    one went through unchecked."""
    check = askagent.Check()
    check.add("#12 | 2024-03-11 | From: Ravi Kumar <ravi.kumar@bluepeak.test> | Subject: rate $64-66/hr")
    right = askagent._norm_cites("Ravi Kumar wrote on 2024‑03‑11 about $64–66/hr [#12].")
    wrong = askagent._norm_cites("Ravi Kumar wrote on 2024‑03‑12 [#12].")
    assert "‑" not in right and "–" not in right
    assert check.unsupported(right) == [] and check.unsupported(wrong) == ["2024-03-12"]
    assert askagent._norm_cites("In March 2024 we got **8** emails.") == "In March 2024 we got **8** emails."


def test_a_bracket_cite_with_no_email_in_it_is_left_out():
    """The model cites a function (【count】) or nothing (【#】): shown raw in the chat before."""
    assert askagent._norm_cites("We got **243** emails 【count】.") == "We got **243** emails."
    assert askagent._norm_cites("Top sender: Ravi 【#】 with 8.") == "Top sender: Ravi with 8."
    assert askagent._norm_cites("Rate $68/hr 【#12†L3-L9】.") == "Rate $68/hr [#12]."
