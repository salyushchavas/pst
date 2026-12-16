"""Tracker spreadsheets are read for a table of candidates: the search takes every conversation carrying one that
fits the question and reads it first, and a question with nothing to narrow the rows sends all of them.

Found on a large real mailbox: 58 emails carried trackers (one sheet lists hundreds of candidates with client,
vendor, rate and dates), yet for "every candidate submitted or placed" only 4 of their conversations were read
and 1 row was sent, because their emails do not say the event's words and their rows hold no skill word."""
import pytest

from conftest import make_plan
from pstviewer import funnel, indexdb, units
from pstviewer.mask import Masker

HEADER = "Candidate | Skill | Client | Rate | Status"
ROWS = ["Kavya Raghunathan | Java | Northwind Bank | $66/hr | Submitted",
        "Ravi Kumar | Salesforce | Fabrikam Insurance | $70/hr | Interview",
        "Priya Sharma | Guidewire | Tailspin Retail | $80/hr | Onboarded"]


def _att():
    return units._AttInfo(blob="c" * 64, filename="Submission_Tracker.xlsx", status="ok", is_resume=False,
                          is_tracker=True, text="\n".join([HEADER, *ROWS]), reason="tracker")


def _builder(plan):
    return units._Builder(None, plan, Masker(), unit_tokens=1300, resume_tokens=1500, cpt=3.0, sent=set())


def test_every_row_goes_when_nothing_narrows_the_question():
    note, pieces, _ = _builder(make_plan(events=["submitted", "placed"])).att_content(_att(), set(), [])
    assert len(pieces) == 3 and note == "(tracker: its rows)"


def test_only_matching_rows_go_for_a_skill():
    note, pieces, _ = _builder(make_plan(skill_words=["Salesforce"])).att_content(_att(), set(), [])
    assert [p.text.split(" | ")[0] for p in pieces] == ["Candidate: Ravi Kumar"]
    assert note == "(tracker: rows that match)"


def test_a_person_question_does_not_take_every_row():
    plan = make_plan(row_kind="person_event", person="Ravi Kumar")
    _, pieces, _ = _builder(plan).att_content(_att(), set(), [])
    assert len(pieces) < 3


# ------------------------------------------------------------------------------------------------- the search
@pytest.fixture(scope="module")
def conn(indexed_large):
    c = indexdb.open_mail(indexed_large.dir)
    yield c
    c.close()


def _tracker_convs(conn, truth):
    ids = truth["cases"]["X01"]["items"]
    return {conn.execute("SELECT conv FROM ix.item_flags WHERE item_id = ?", (i,)).fetchone()[0] for i in ids}


def test_tracker_conversation_is_read_first(conn, indexed_large):
    convs = _tracker_convs(conn, indexed_large.truth)
    res = funnel.run(conn, make_plan(events=["submitted"]))
    ranked = {r.conv: r for r in res.ranked}
    assert convs <= set(ranked), "the tracker's conversation is read even though its emails say no event words"
    best = min(ranked[c].rank for c in convs)
    assert best <= len(convs) + 3, best
    assert "tracker spreadsheet" in res.stages[-1]["label"] and res.stages[-1]["count"] == len(res.ranked)


def test_tracker_must_fit_the_skill(conn, indexed_large):
    convs = _tracker_convs(conn, indexed_large.truth)
    ranked = {r.conv for r in funnel.run(conn, make_plan(skills=["salesforce"], events=["placed"])).ranked}
    assert not convs & ranked, "a Java-only tracker is not read for a Salesforce question"
    ranked = {r.conv for r in funnel.run(conn, make_plan(skills=["java"], events=["placed"])).ranked}
    assert convs <= ranked


def test_tracker_must_be_in_the_dates(conn, indexed_large):
    convs = _tracker_convs(conn, indexed_large.truth)
    plan = make_plan(events=["submitted"], date_from="2023-01-01", date_to="2023-12-31", date_meaning="email")
    assert not convs & {r.conv for r in funnel.run(conn, plan).ranked}


def test_no_trackers_for_a_table_of_job_openings(conn, indexed_large):
    convs = _tracker_convs(conn, indexed_large.truth)
    ranked = funnel.run(conn, make_plan(row_kind="requirement", events=["requirement"])).ranked
    assert not convs & {r.conv for r in ranked if r.match == funnel.TRACKER_MATCH}


# ------------------------------------------------------------------------------------- a row's own event
from pstviewer import verify  # noqa: E402
from test_ask_verify import header, make_ctx, row, run, verdicts  # noqa: E402


@pytest.mark.parametrize("text,sheet,event", [
    ("Consultant: Kavya Raghunathan | Client: Northwind Bank | Status: Active", "", "placed"),
    ("Consultant: Kavya Raghunathan | Status: Productive", "", "placed"),
    ("Consultant: Kavya Raghunathan | Current Status: Inactive", "", "end"),
    ("Consultant: Kavya Raghunathan | Status: Bench", "Placements_2024.xlsx", None),   # the status column decides
    ("Candidate: Kavya Raghunathan | Client: Northwind Bank", "Daily_Submission_Tracker.xlsx", "submitted"),
    ("Candidate: Kavya Raghunathan | Client: Northwind Bank", "Q3 Placements.xlsx", "placed"),
    ("Candidate: Kavya Raghunathan | Client: Northwind Bank", "Weekly report.xlsx", None),
])
def test_tracker_row_event(text, sheet, event):
    assert verify.tracker_row_event(text, sheet) == event


def _roster(status_row: str, filename: str = "Consultants.xlsx"):
    return make_ctx([{"e": 1, "blocks": [("header", header("Marcus <m@acmetalent.test>", "Dana", "Weekly list"))],
                      "att": [("att_header", f"Attachment: {filename} (in E1) (tracker: its rows)"),
                              ("tracker_row", status_row)]}])


def test_an_active_consultant_in_a_roster_is_placed():
    ctx = _roster("Consultant: Kavya Raghunathan | Client: Northwind Bank | Status: Active")
    facts = run(ctx, row("Kavya Raghunathan", "A1.B1", ("event", "placed", "A1.B1"),
                         ("end_client", "Northwind Bank", "A1.B1")))
    assert verdicts(facts)["event"] in verify.VERIFIED


def test_a_bench_consultant_is_not_placed():
    ctx = _roster("Consultant: Kavya Raghunathan | Client: Northwind Bank | Status: Bench")
    facts = run(ctx, row("Kavya Raghunathan", "A1.B1", ("event", "placed", "A1.B1")))
    assert verdicts(facts)["event"] not in verify.VERIFIED


def test_a_submission_tracker_row_is_a_submission():
    ctx = _roster("Candidate: Kavya Raghunathan | Client: Northwind Bank", "Daily_Submission_Tracker.xlsx")
    facts = run(ctx, row("Kavya Raghunathan", "A1.B1", ("event", "submitted", "A1.B1")))
    assert verdicts(facts)["event"] in verify.VERIFIED


def test_active_in_an_email_proves_nothing():
    ctx = make_ctx([{"e": 1, "blocks": [("header", header("Marcus <m@acmetalent.test>", "Dana", "Update")),
                                        ("text", "Kavya Raghunathan is active on LinkedIn. Status: Active")]}])
    facts = run(ctx, row("Kavya Raghunathan", "E1.B1", ("event", "placed", "E1.B1")))
    assert verdicts(facts)["event"] not in verify.VERIFIED


def test_an_active_row_with_a_start_date_is_a_start():
    ctx = _roster("Consultant: Kavya Raghunathan | Client: Northwind Bank | Start Date: 03/10/2025 | Status: Active")
    facts = run(ctx, row("Kavya Raghunathan", "A1.B1", ("event", "start", "A1.B1"),
                         ("event_date", "03/10/2025", "A1.B1")))
    assert verdicts(facts)["event"] in verify.VERIFIED and verdicts(facts)["event_date"] in verify.VERIFIED


def test_long_rosters_are_sent_whole():
    rows = [f"Person{i:03d} Example | Java | Northwind Bank | $70/hr | Active" for i in range(450)]
    att = units._AttInfo(blob="d" * 64, filename="Consultants.xlsx", status="ok", is_resume=False, is_tracker=True,
                         text="\n".join([HEADER, *rows]), reason="tracker")
    note, pieces, _ = _builder(make_plan(events=["start"])).att_content(att, set(), [])
    assert len(pieces) == 450 and "not included" not in note


# --------------------------------------------------------------------------- "who started in 2025"
from test_ask_table import Builder, cell, page  # noqa: E402


@pytest.fixture()
def start_ask(new_ask):
    _, store = new_ask("Every candidate who started a project in 2025 with client and rate")
    store.save_plan(make_plan(events=["start"], event_filter_required=True, date_from="2025-01-01",
                              date_to="2025-12-31"))
    return store, Builder(store)


def test_a_dated_placement_counts_as_a_start(start_ask):
    store, b = start_ask
    b.conv("t:roster#1", [(1, "2025-06-02")])
    b.group(1, "Kavya Raghunathan", event="placed", event_date="03/10/2025", end_client="Northwind Bank")
    b.conv("t:roster#2", [(2, "2025-06-02")])
    b.group(2, "Ravi Kumar", event="placed", end_client="Fabrikam Insurance")                # no date stated
    b.conv("t:old#1", [(3, "2025-06-02")])
    b.group(3, "Priya Sharma", event="placed", event_date="05/20/2024", end_client="Tailspin Retail")
    names = [cell(r, "candidate_name")["v"] for r in page(store)["rows"]]
    assert names == ["Kavya Raghunathan"]
    outside = {cell(r, "candidate_name")["v"]: r["reason"] for r in page(store, "outside")["rows"]}
    assert "Ravi Kumar" in outside and "outside the dates" in outside["Priya Sharma"]


@pytest.mark.parametrize("value,text,found", [
    ("65", "Consultant: Kavya Raghunathan | PO Rate: 65 | Client: Northwind Bank", "65"),
    ("$65/hr", "Consultant: Kavya Raghunathan | Billing Rate: 65.00", "65.00"),
    ("120K/PA", "Consultant: Kavya Raghunathan | Billing Rate: 120K/PA", "120K/PA"),
    ("72", "Bill rate: 72 on C2C", "72"),
    ("1200", "Consultant: Kavya Raghunathan | Amount: 1200", None),       # not under a rate heading
    ("9", "Consultant: Kavya Raghunathan | Project St Dt: 2025-03-09", None),
    ("65", "She lives at 65 Main Street", None),
])
def test_a_number_under_a_rate_heading_is_that_rate(value, text, found):
    span = verify._rate_span(value, text)
    assert (text[span[0]:span[1]] if span else None) == found
