"""Review round K, group A: the J-A1 date repair (verify._stated_date) now reads a date only when nothing but
filler stands between the event's cue and the date: "for <this candidate>", "with/at <Company>", a weekday, "is",
"on", "for", "the", "set" and punctuation. Every sentence below came from the round J review: each one used to
give another event's, another person's or a misread date marked "Read by the app", and must keep the sent date."""
import pytest

from test_ask_review_j_dates import WITH_ARJUN, _date_fact
from pstviewer import table, verify


def _kept(f):
    assert f.verdict == "ok" and verify.is_sent_date(f) and f.block_id == "E16.B0", (f.value, f.verdict, f.note)
    assert table._check_of(f) == "ok"


@pytest.mark.parametrize("ev,lines", [
    # 1: another event's date after the cue (start, submission, resume, offer, PO, payroll, "from")
    ("interview", ["Nikhil Varmaan cleared the client round, start date 03/04/2024."]),
    ("interview", ["Nikhil Varmaan cleared the technical round and will start on 03/04/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan went great, he starts 03/04/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan, he was submitted on 02/09/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan, he was submitted 02/09/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan (resume received 02/09/2024)."]),
    ("interview", ["Client round for Nikhil Varmaan completed last week, offer released 02/15/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan, client's PO expires 02/29/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan, two weeks from 02/19/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan, 3 weeks after 02/19/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan the week of 02/19/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan was 02/09/2024; second round TBD."]),
    ("start", ["Nikhil Varmaan has joined Northwind Bank and his first payroll is on 03/15/2024."]),
    # 2: a call, a meeting or time off is not a start or end
    ("start", ["Nikhil Varmaan will be joining the client call on 02/19/2024."]),
    ("start", ["Nikhil Varmaan has joined the Teams call for the interview on 02/19/2024."]),
    ("start", ["Nikhil Varmaan will be joining the Zoom meeting on 02/19/2024."]),
    ("start", ["Nikhil Varmaan is joining the interview panel on 02/19/2024."]),
    ("start", ["Nikhil Varmaan has joined Northwind Bank today.\n"
               "Nikhil Varmaan will be joining the client call on 02/19/2024."]),
    ("start", ["Nikhil Varmaan has joined Northwind Bank today and will be joining the onboarding call on 02/19/2024."]),
    ("end", ["Nikhil Varmaan's last day of PTO is 02/23/2024."]),
    ("end", ["Nikhil Varmaan's last day of vacation is 02/23/2024."]),
    ("end", ["Nikhil Varmaan's project ended today.\nNikhil Varmaan's last day of PTO is 02/23/2024."]),
    # 3: someone tied to the candidate
    ("interview", ["Interview scheduled for Nikhil Varmaan's replacement on 02/19/2024."]),
    ("interview", ["Interview scheduled for the backup to Nikhil Varmaan on 02/19/2024."]),
    ("interview", ["Interview scheduled for the replacement for Nikhil Varmaan on 02/19/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan's manager on 02/19/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan's backup on 02/19/2024."]),
    ("interview", ["Nikhil Varmaan has resigned from the Northwind project.",
                   "Interview scheduled for Nikhil Varmaan's replacement on 02/19/2024."]),
    ("interview", ["Nikhil Varmaan's replacement: interview scheduled on 02/19/2024."]),
    # 4: another person whose name starts with an accented capital
    ("interview", ["Interview scheduled for Nikhil Varmaan, Élise's is on 02/19/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan, Óscar's is on 02/19/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan and Ömer on 02/19/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan and Ömer, Ömer on 02/19/2024."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan, Ángel's is on 02/19/2024."]),
    # 5: a time written with a slash
    ("interview", ["Interview scheduled for Nikhil Varmaan tomorrow at 10/15 AM."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan tomorrow at 9/30 am."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan at 11/30 AM EST tomorrow."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan on 10/15 a.m."]),
    ("interview", ["Interview scheduled for Nikhil Varmaan on 10/15 PM."]),
])
def test_round_j_review_sentences_keep_the_sent_date(ev, lines):
    _kept(_date_fact(ev, *lines))


@pytest.mark.parametrize("field,ev,lines", [
    ("start_date", "start", ["Nikhil Varmaan will be joining the client call on 02/19/2024."]),
    ("start_date", "start", ["Nikhil Varmaan has joined Northwind Bank and his first payroll is on 03/15/2024."]),
    ("end_date", "end", ["Nikhil Varmaan's last day of PTO is 02/23/2024."]),
    ("start_date", "start", ["Nikhil Varmaan's backup starts on 03/04/2024."]),
])
def test_start_and_end_fields_keep_the_sent_date(field, ev, lines):
    _kept(_date_fact(ev, *lines, field=field))


def test_an_accented_name_is_a_capitalised_run():
    assert [(s, e) for s, e in verify._cap_runs("Interview for Nikhil Varmaan, Óscar Ruiz and Élise's on 02/19")] \
        == [(0, 9), (14, 28), (30, 40), (45, 52)]


@pytest.mark.parametrize("ev,field,lines,want", [
    ("interview", "event_date", ["Interview scheduled for Nikhil Varmaan with Northwind Bank on 02/19/2024."],
     "2024-02-19"),
    ("interview", "event_date", ["Interview scheduled for Nikhil Varmaan with Northwind Bank on 02/19/2024 at 11 AM ET."],
     "2024-02-19"),
    ("interview", "event_date", ["Interview scheduled for Nikhil Varmaan on Monday, 02/19/2024."], "2024-02-19"),
    ("interview", "event_date", ["Interview scheduled for Nikhil Varmaan on Monday 2/19."], "2024-02-19"),
    ("interview", "event_date", ["Interview is scheduled for Nikhil Varmaan at Northwind Bank on 02/19/2024."],
     "2024-02-19"),
    ("interview", "event_date", ["Nikhil Varmaan's client round is set for 02/19/2024."], "2024-02-19"),
    ("interview", "event_date", ["Interview scheduled for Nikhil Varmaan with Ömer Construction on 02/19/2024."],
     "2024-02-19"),
    ("start", "start_date", ["Nikhil Varmaan's start date is 03/04/2024."], "2024-03-04"),
    ("start", "start_date", ["Nikhil Varmaan - start date confirmed: 03/04/2024."], "2024-03-04"),
    ("start", "event_date", ["Nikhil Varmaan will be joining Northwind Bank on 03/04/2024."], "2024-03-04"),
    ("end", "end_date", ["Nikhil Varmaan's last day at Northwind Bank is Friday, 06/28/2024."], "2024-06-28"),
])
def test_a_plain_sentence_is_still_read(ev, field, lines, want):
    f = _date_fact(ev, *lines, field=field)
    assert f.verdict == "ok_near" and f.value_norm == want and f.note == verify.STATED_DATE, (f.value, f.note)
    assert table._check_of(f) == "ok_read"


def test_another_candidate_in_the_gap_keeps_the_sent_date():
    _kept(_date_fact("interview", "Interview scheduled for Nikhil Varmaan and Arjun Castellano on 02/09/2024.",
                     candidates=WITH_ARJUN))
