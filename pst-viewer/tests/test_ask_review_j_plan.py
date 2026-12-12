"""Review round J, group B: dates, the rules fallback and the made-up note in askplan."""

from datetime import date

import pytest

from pstviewer import askplan

TODAY = date(2026, 12, 11)
TO_JUNE = {"date_from": "2022-01-03", "date_to": "2024-06-28", "companies": ["Larkspur Tech", "Northwind Bank"]}
TO_2025 = {"date_from": "2023-01-03", "date_to": "2025-06-28", "companies": []}


def _fix(request, a, b, stats):
    d1, d2, note = askplan.fix_dates(date.fromisoformat(a), date.fromisoformat(b), request, stats)
    return (d1.isoformat() if d1 else None, d2.isoformat() if d2 else None), note


@pytest.mark.parametrize("request_text,ai", [
    # J-B1: a relative year, the verb "may" or a first name is not a month named without a year
    ("Java placements last year who may have moved", ("2023-01-01", "2023-12-31")),
    ("interviews in March of last year", ("2023-03-01", "2023-03-31")),
    ("placements since March last year", ("2023-03-01", "2024-06-28")),
    ("what did Jan Novak do last year", ("2023-01-01", "2023-12-31")),
    ("interviews last week, who may be placed?", ("2024-06-17", "2024-06-23")),
    ("submissions in the past 3 months that may need follow up", ("2024-03-28", "2024-06-28")),
    ("Who joined between 03/05/2024 and 03/20/2024? Some may be Java", ("2024-03-05", "2024-03-20")),
    ("Java placements in the first two weeks of March", ("2024-03-01", "2024-03-14")),
])
def test_dates_the_request_already_fixes_are_kept(request_text, ai):
    assert _fix(request_text, *ai, TO_JUNE) == (ai, None)


@pytest.mark.parametrize("request_text", ["interviews in March '24", "interviews Mar-24", "interviews Mar2024",
                                          "interviews in March FY24", "interviews in March 2024"])
def test_a_year_written_short_is_a_year(request_text):
    # J-B2: the user wrote the year; it is never moved to a later one
    assert _fix(request_text, "2024-03-01", "2024-03-31", TO_2025) == (("2024-03-01", "2024-03-31"), None)


def test_a_day_number_is_not_a_year():
    span, note = _fix("interviews Mar 24", "2024-03-24", "2024-03-24", TO_2025)
    assert span == ("2025-03-24", "2025-03-24") and "latest such dates" in note


@pytest.mark.parametrize("request_text,ai,last,want", [
    # J-B3: the latest year the mailbox holds, not one that only touches its end
    ("Nov to Feb interviews", ("2023-11-01", "2024-02-29"), "2024-12-05", ("2023-11-01", "2024-02-29")),
    ("interviews in June", ("2023-06-01", "2023-06-30"), "2024-06-02", ("2023-06-01", "2023-06-30")),
    ("interviews in December", ("2023-12-01", "2023-12-31"), "2024-12-05", ("2023-12-01", "2023-12-31")),
    # the live I4 case still moves, also when the mailbox ends before the month does
    ("Java placements Jan to Jun", ("2023-01-09", "2023-06-30"), "2024-06-28", ("2024-01-01", "2024-06-30")),
    ("Java placements Jan to Jun", ("2023-01-09", "2023-06-30"), "2024-06-10", ("2024-01-01", "2024-06-30")),
    ("interviews in March", ("2023-03-01", "2023-03-31"), "2024-06-28", ("2024-03-01", "2024-03-31")),
])
def test_months_without_a_year_take_the_latest_year_the_mailbox_holds(request_text, ai, last, want):
    span, note = _fix(request_text, *ai, {"date_from": "2022-01-10", "date_to": last})
    assert span == want
    assert (note is None) == (span == ai)


def test_a_relative_year_outside_the_mailbox_still_moves_into_it():
    # "last year" counted from today (2025) in a mailbox that ends June 2024: the latest whole year it holds
    span, note = _fix("Java placements last year", "2025-01-01", "2025-12-31", TO_JUNE)
    assert span == ("2023-01-01", "2023-12-31") and note


def test_whole_month_widening_says_so():
    span, note = _fix("starts in Feb", "2024-02-03", "2024-02-20", TO_JUNE)
    assert span == ("2024-02-01", "2024-02-29") and note == "Read the dates as Feb 2024."


@pytest.mark.parametrize("request_text,want", [
    ("placements in March last year", ("2023-03-01", "2023-03-31")),
    ("Java placements last year that may matter", ("2023-01-01", "2023-12-31")),
    ("interviews in March '23", ("2023-03-01", "2023-03-31")),
    ("interviews Mar-23", ("2023-03-01", "2023-03-31")),
    ("placements since March last year", ("2023-03-01", None)),
    ("what did Jan Novak submit in 2023", ("2023-01-01", "2023-12-31")),
])
def test_rules_read_the_same_dates(request_text, want):
    plan = askplan.rules_plan(request_text, TODAY, TO_JUNE)
    assert (plan.date_from, plan.date_to) == want
    assert not any(a.startswith("Read the dates as") for a in plan.assumptions)


def test_rules_plan_reads_an_email_address_as_a_person():
    # J-B4: PLAN failed and quick_route passed the question over (too many other words)
    plan = askplan.rules_plan("what do we have on Priya.Sharma@acme.com", TODAY, TO_JUNE)
    assert plan.route == "person" and plan.person == "priya.sharma@acme.com"


@pytest.mark.parametrize("request_text", ["anything on northwind bank?", "what's new with LARKSPUR"])
def test_rules_plan_finds_a_known_company_in_any_case(request_text):
    plan = askplan.rules_plan(request_text, TODAY, TO_JUNE)
    assert plan.route == "table" and plan.company in ("Northwind Bank", "Larkspur Tech")


def test_rules_plan_lists_emails_about_a_word():
    # "emails about X" is a list of the emails that mention X, made without the AI
    plan = askplan.rules_plan("emails about the northwind project", TODAY, TO_JUNE)
    assert plan.route == "mails" and "northwind" in plan.extra_terms


def test_rules_plan_searches_a_phone_number():
    plan = askplan.rules_plan("who has the number 214-555-0142", TODAY, TO_JUNE)
    assert plan.route == "table" and plan.extra_terms == ["214-555-0142"]


@pytest.mark.parametrize("request_text", ["w2 folks", "folks we sent out", "anyone relocating?", "guys on bench"])
def test_people_words_keep_a_listing_question(request_text):
    assert askplan.rules_plan(request_text, TODAY, TO_JUNE).route == "table"


@pytest.mark.parametrize("request_text", ["write an email to my boss", "what is the capital of the moon?",
                                          "status of priya"])
def test_rules_plan_answers_a_question_with_nothing_to_list(request_text):
    # nothing is refused: a question that is not a table is answered in words from the best-matching emails
    plan = askplan.rules_plan(request_text, TODAY, TO_JUNE)
    assert plan.route == "answer" and plan.row_kind == "mail" and plan.extra_terms


@pytest.mark.parametrize("request_text,assumption", [
    ("SAP inventory management consultants placed in 2024", "Read 'inventory management' as SAP MM"),
    ("Java developers at Inventure Labs", "Inventure Labs read as the client"),
    ("Java developers", "Inventory analysts counted as Java roles"),
])
def test_inventory_is_not_invented(request_text, assumption):
    # J-B5: "invent" is a whole word ("invented", "invents"), never "inventory" or "Inventure"
    data = {"route": "table", "row_kind": "candidate", "skills": ["java"], "events": [], "assumptions": [assumption]}
    plan = askplan.validate(data, request_text, TO_JUNE, TODAY)
    assert plan.assumptions == [assumption]


def test_an_invented_row_still_gets_the_note():
    data = {"route": "table", "row_kind": "candidate", "skills": ["java"], "events": [],
            "assumptions": ["Invented five sample candidates"]}
    plan = askplan.validate(data, "Java developers", TO_JUNE, TODAY)
    assert plan.assumptions == [askplan.NOTHING_MADE_UP]
    plan = askplan.validate({**data, "assumptions": []}, "invent some Java developers", TO_JUNE, TODAY)
    assert plan.assumptions == [askplan.NOTHING_MADE_UP]
