"""Review round J, group A: the I1 date repair (verify._stated_date). When the AI cites an email's sent time for a
date, code may put the email's own date in its place only when one plain sentence about this candidate gives the
interview, start or end exactly one date. Every distractor below keeps the sent date (marked SENT_DATE); a
repaired date is labelled apart from a value the AI cited."""
from datetime import date

import pytest

from conftest import make_plan
from test_ask_verify import header, make_ctx, row, run
from pstviewer import table, verify

NIKHIL = {1: {"name": "Nikhil Varmaan", "name_key": "nikhil varmaan", "emails": [], "phones": [], "blob": None}}
WITH_ARJUN = dict(NIKHIL)
WITH_ARJUN[2] = {"name": "Arjun Castellano", "name_key": "arjun castellano", "emails": [], "phones": [], "blob": None}
SENT = "2024-02-16 14:30"


def _date_fact(ev: str, *lines: str, field: str = "event_date", candidates=None):
    ctx = make_ctx([{"e": 16, "date": date(2024, 2, 16), "doc_type": "other", "blocks": [
        ("header", header("Rhea Castellan <rhea@bluepeak.test>", "Dana Whitfield <dana@acmetalent.test>",
                          "RE: Submission - Nikhil Varmaan - Java", when=SENT)),
        *[("text", line) for line in lines],
        ("signature", "Rhea Castellan\nAccount Manager, Bluepeak Systems"),
    ]}], candidates=candidates or NIKHIL, plan=make_plan(skills=["java"], events=[ev]))
    facts = run(ctx, row("Nikhil Varmaan", "E16.B0", ("event", ev, "E16.B1"), (field, SENT, "E16.B0")))
    return next(f for f in facts if f.field == field)


def test_the_live_interview_line_is_still_read_and_labelled_apart():
    f = _date_fact("interview", "Interview scheduled for Nikhil Varmaan with Northwind Bank on 02/19/2024.")
    assert f.verdict == "ok_near" and f.value_norm == "2024-02-19" and f.block_id == "E16.B1"
    assert f.note == verify.STATED_DATE and not verify.is_sent_date(f)
    assert table._check_of(f) == "ok_read"
    assert table.CHECK_LABELS["ok_read"] == "Read by the app from the email's sentence"


@pytest.mark.parametrize("ev,lines", [
    # the email itself is the event: a submission, offer, rejection, acceptance, requirement or withdrawal
    ("submitted", ["Please find the resume of Nikhil Varmaan for the Java role, available to start 03/01/2024."]),
    ("submitted", ["Submitted Nikhil Varmaan for Java; he can start 03/01/2024."]),
    ("submitted", ["Submitted Nikhil Varmaan to Northwind. Please respond by 02/20/2024."]),
    ("submitted", ["Thanks for the submission. Position closes 02/29/2024."]),
    ("offer", ["Offer letter for Nikhil Varmaan is attached; project start 04/15/2024."]),
    ("rejected", ["Client rejected Nikhil Varmaan, whom you submitted on 02/10/2024."]),
    ("offer_accepted", ["Nikhil Varmaan accepted the offer; joining 04/15/2024."]),
    ("requirement", ["Requirement for Java developer, closes 01/31/2024. Nikhil Varmaan fits."]),
    ("withdrawn", ["Nikhil Varmaan withdrew; he was submitted 02/10/2024."]),
    ("placed", ["PO issued for Nikhil Varmaan, start 03/04/2024."]),
    # deadlines, availability, feedback, conditions, negations, questions
    ("interview", ["Client wants to interview Nikhil Varmaan. Please share his availability before 02/14/2024."]),
    ("interview", ["Client wants to interview Nikhil Varmaan. Please send his availability by 02/20/2024."]),
    ("interview", ["Please confirm Nikhil Varmaan's interview availability by 02/14/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan; please send the signed RTR by 02/14/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan; the panel will confirm the slot.",
                   "Please send interview availability before 02/14/2024."]),
    ("interview", ["Nikhil Varmaan's interview went well; feedback expected by 02/22/2024."]),
    ("interview", ["Interview went well for Nikhil Varmaan; client feedback expected by 02/20/2024."]),
    ("interview", ["Interview feedback for Nikhil Varmaan: client will decide by Feb 23, 2024."]),
    ("interview", ["Nikhil Varmaan's interview held on 02/14/2024 was positive."]),
    ("interview", ["Interview for Nikhil Varmaan not yet scheduled; we will confirm after 02/26/2024."]),
    ("interview", ["Can we do Nikhil Varmaan's interview on 02/19/2024?"]),
    ("interview", ["For the interview, please share Nikhil Varmaan's availability after 02/20/2024."]),
    ("interview", ["Nikhil Varmaan's interview is on hold until 03/01/2024."]),
    ("interview", ["The client cannot interview Nikhil Varmaan before 02/26/2024."]),
    ("interview", ["Nikhil Varmaan's interview went well on 02/14/2024."]),
    ("interview", ["If Nikhil Varmaan clears the screening, the client interview will be 02/26/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan on 02/19/2024 if the panel is free."]),
    ("interview", ["Interview for Nikhil Varmaan is due 02/19/2024, reply EOD."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan, cancelled for 02/19/2024."]),
    ("start", ["Nikhil Varmaan is not joining on 03/04/2024 after all."]),
    ("start", ["Nikhil Varmaan's start date is pending background check, expected by 03/01/2024."]),
    ("start", ["Nikhil Varmaan: start date for the Java project is 03/04/2024 once the client finishes interviews."]),
    ("start", ["Please confirm Nikhil Varmaan's joining by 03/01/2024 so we can raise the PO."]),
    ("start", ["Nikhil Varmaan offer accepted. Joining 03/04/2024 pending background check."]),
    ("start", ["Nikhil Varmaan will be joining; he hasn't signed, deadline 03/04/2024."]),
    ("start", ["Nikhil Varmaan will be joining on 03/04/2024, no longer 03/01."]),
    # another person's date, named in full, by first name only, or with no candidate record
    ("interview", ["Nikhil Varmaan: client will interview him next, waiting on panel.",
                   "Separately, interview scheduled for Priya Sharma on 02/09/2024."]),
    ("interview", ["Nikhil Varmaan looks good, client will set up time with him soon.",
                   "Also, Priya's interview is scheduled on 02/09/2024 at 10 AM."]),
    ("interview", ["Thanks for sending Nikhil Varmaan.",
                   "Interview scheduled for Priya Sharma with Northwind Bank on 02/09/2024."]),
    ("interview", ["Interview scheduled for Priya Sharma on 02/09/2024."]),
    ("interview", ["Nikhil Varmaan: feedback was positive, next round to be scheduled.",
                   "Also, interview scheduled for Meera Iyer on 02/09/2024 at 10 AM."]),
    ("interview", ["Hi Dana,\nNikhil Varmaan cleared screening; the client will interview him next.\n"
                   "Also, interview scheduled for Priya Sharma on 02/09/2024.\nThanks"]),
    ("interview", ["Interview scheduled for Priya Sharma on 02/09/2024, Nikhil Varmaan is next."]),
    ("interview", ["Interview scheduled on 02/09/2024 at 10 AM."]),
    # a weak cue only, or the date before the cue
    ("interview", ["Second interview round for Nikhil Varmaan on 02/23/2024."]),
    ("interview", ["02/19/2024 - interview scheduled for Nikhil Varmaan."]),
])
def test_distractors_keep_the_sent_date(ev, lines):
    f = _date_fact(ev, *lines)
    assert f.verdict == "ok" and verify.is_sent_date(f) and f.block_id == "E16.B0", (f.value, f.verdict, f.note)
    assert table._check_of(f) == "ok"


@pytest.mark.parametrize("lines", [
    ["Nikhil Varmaan cleared the screening; client interview to follow.", "Arjun: interview scheduled on 02/09/2024."],
    ["Nikhil Varmaan: feedback was positive, next round to be scheduled.",
     "Also, Arjun's interview is scheduled on 02/09/2024 at 10 AM."],
    ["Interview scheduled for Nikhil Varmaan and Arjun on 02/09/2024."],
])
def test_another_candidates_first_name_keeps_the_sent_date(lines):
    f = _date_fact("interview", *lines, candidates=WITH_ARJUN)
    assert f.verdict == "ok" and verify.is_sent_date(f)


@pytest.mark.parametrize("field,lines,want", [
    ("start_date", ["Nikhil Varmaan: start date 03/04/2024."], "2024-03-04"),
    ("event_date", ["Good news: Nikhil Varmaan has joined Northwind Bank on 03/11/2024."], "2024-03-11"),
    ("end_date", ["Nikhil Varmaan's last day at Northwind Bank is 06/28/2024."], "2024-06-28"),
])
def test_a_plain_start_or_end_sentence_is_still_read(field, lines, want):
    f = _date_fact("start" if field != "end_date" else "end", *lines, field=field)
    assert f.verdict == "ok_near" and f.value_norm == want and f.note == verify.STATED_DATE


def test_a_start_date_field_keeps_the_sent_date_for_a_submission_line():
    """The start_date field may use the weak "start date" cue, but never an availability date."""
    f = _date_fact("submitted", "Nikhil Varmaan is available to start date 03/01/2024.", field="start_date")
    assert f.verdict == "ok" and verify.is_sent_date(f)
