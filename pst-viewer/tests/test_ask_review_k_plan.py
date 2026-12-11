"""Review round K, group C: dates and the rules fallback in askplan (findings 9 to 13)."""

from datetime import date

import pytest

from pstviewer import askplan
from pstviewer.aitypes import ChatResult

TODAY = date(2026, 12, 11)
TO_JUNE = {"date_from": "2022-01-03", "date_to": "2024-06-28", "companies": []}


def _fix(request, a, b, stats=TO_JUNE):
    d1, d2, note = askplan.fix_dates(date.fromisoformat(a) if a else None, date.fromisoformat(b) if b else None,
                                     request, stats)
    return (d1.isoformat() if d1 else None, d2.isoformat() if d2 else None), note


def _plan(request, a, b, stats=TO_JUNE):
    data = {"route": "table", "row_kind": "placement", "skills": ["Java"], "events": ["placed"],
            "date_from": a, "date_to": b, "date_meaning": "event", "columns": [], "assumptions": []}
    return askplan.validate(data, request, stats, TODAY)


# K-C1: open-ended and relative ranges are never moved back a year by the half-of-the-days test

@pytest.mark.parametrize("request_text,a,b", [
    ("Java placements since March", "2024-03-01", "2024-12-31"),
    ("Java placements since March", "2024-03-01", "2026-12-11"),
    ("Java placements since March", "2024-03-01", None),
    ("Java placements since March", "2023-03-01", "2023-12-31"),
    ("Java placements from March onwards", "2024-03-01", "2024-12-31"),
])
def test_since_a_month_is_the_latest_such_month_with_no_end(request_text, a, b):
    plan = _plan(request_text, a, b)
    assert (plan.date_from, plan.date_to) == ("2024-03-01", None)
    assert not any("2023" in x or "2022" in x for x in plan.assumptions)


def test_since_a_month_after_the_mailbox_ends_is_the_year_before():
    assert _fix("placements since July", "2024-07-01", "2024-12-31")[0] == ("2023-07-01", None)


def test_from_a_month_to_another_is_still_a_closed_range():
    assert _fix("placements from Jan to Jun", "2023-01-01", "2023-06-30")[0] == ("2024-01-01", "2024-06-30")


@pytest.mark.parametrize("request_text,a,b,want", [
    ("Java placements this year", "2026-01-01", "2026-12-31", ("2024-01-01", "2024-12-31")),
    ("Java placements this year", "2025-01-01", "2025-12-31", ("2024-01-01", "2024-12-31")),
    ("Java placements last year", "2025-01-01", "2025-12-31", ("2023-01-01", "2023-12-31")),
])
def test_a_relative_year_is_counted_from_the_mailbox_end(request_text, a, b, want):
    plan = _plan(request_text, a, b)
    assert (plan.date_from, plan.date_to[:4]) == (want[0], want[1][:4])


@pytest.mark.parametrize("request_text,ai,last,want", [
    # J-B3's closed-month examples still hold
    ("Nov to Feb interviews", ("2023-11-01", "2024-02-29"), "2024-12-05", ("2023-11-01", "2024-02-29")),
    ("interviews in June", ("2023-06-01", "2023-06-30"), "2024-06-02", ("2023-06-01", "2023-06-30")),
    ("Java placements Jan to Jun", ("2023-01-09", "2023-06-30"), "2024-06-28", ("2024-01-01", "2024-06-30")),
])
def test_closed_months_keep_the_half_of_the_days_rule(request_text, ai, last, want):
    assert _fix(request_text, *ai, {"date_from": "2022-01-10", "date_to": last})[0] == want


# K-C2: a hyphenated month-day is not a year

@pytest.mark.parametrize("request_text", ["Java placements from Mar-1 to Mar-15", "Java placements Mar-01 to Mar-15",
                                          "Java placements from Mar 1 to Mar 15"])
def test_a_month_day_range_moves_into_the_mailbox(request_text):
    span, note = _fix(request_text, "2026-03-01", "2026-03-15")
    assert span == ("2024-03-01", "2024-03-15") and "latest such dates" in note


@pytest.mark.parametrize("request_text", ["Java placements from Mar-1 to Mar-15", "Java placements Mar-01 to Mar-15",
                                          "submissions on Mar-15"])
def test_rules_read_a_month_day_in_the_mailbox(request_text):
    plan = askplan.rules_plan(request_text, TODAY, TO_JUNE)
    assert plan.date_from == "2024-03-01" and plan.date_to == "2024-03-31"


def test_jun_30_is_a_day_not_1930():
    assert askplan._long_years("starts on Jun-30", 2024, range(2021, 2026)) == "starts on Jun-30"
    assert askplan.rules_plan("starts on Jun-30", TODAY, TO_JUNE).date_from == "2024-06-01"


@pytest.mark.parametrize("request_text,want", [("interviews Mar-24", ("2024-03-01", "2024-03-31")),
                                               ("interviews Mar-23", ("2023-03-01", "2023-03-31")),
                                               ("interviews Mar/23", ("2023-03-01", "2023-03-31"))])
def test_a_month_dash_year_alone_is_still_a_year(request_text, want):
    # J-B2: a year the mailbox holds
    plan = askplan.rules_plan(request_text, TODAY, TO_JUNE)
    assert (plan.date_from, plan.date_to) == want
    assert _fix(request_text, *want)[0] == want


# K-C3: an AI date out of any range never crashes the ask

@pytest.mark.parametrize("request_text", ["Java placements since May", "Java placements in May",
                                          "Java placements Jan to Jun", "Java placements since May 2024"])
def test_a_far_open_end_is_clamped(request_text):
    (d1, d2), _ = _fix(request_text, "2024-05-01" if "Jan" not in request_text else "2024-01-01", "9999-12-31")
    assert d1.startswith("202") and (d2 is None or d2 <= "2025-06-30")


def test_far_dates_on_both_ends_do_not_crash():
    _fix("Java placements in May", "0001-01-01", "9999-12-31")
    _fix("Java placements in May", "9999-05-01", "9999-12-31")
    _fix("Java placements this year", "9999-01-01", "9999-12-31")


def test_make_plan_falls_back_to_rules_on_a_date_overflow():
    def call(req):
        return ChatResult(data={"route": "table", "row_kind": "placement", "skills": ["Java"], "events": ["placed"],
                                "date_from": "2024-05-01", "date_to": "9999-12-31", "date_meaning": "event",
                                "columns": [], "assumptions": []})
    plan = askplan.make_plan("Java placements since May", TO_JUNE, call, TODAY)
    assert plan.date_from == "2024-05-01" and plan.date_to is None


def test_make_plan_catches_arithmetic_errors(monkeypatch):
    def boom(*a, **k):
        raise OverflowError("date value out of range")
    monkeypatch.setattr(askplan, "validate", boom)
    plan = askplan.make_plan("Java placements since May", TO_JUNE, lambda req: ChatResult(data={}), TODAY)
    assert plan.source == "rules"


# K-C4: a lower-case first name is not a company's first word

COMPANIES = {**TO_JUNE, "companies": ["Robert Half", "Kelly Services", "Northwind Bank", "Larkspur Tech"]}


@pytest.mark.parametrize("request_text", ["status of robert", "is robert still on the project",
                                          "what did kelly say", "any update from kelly?"])
def test_a_first_name_is_not_a_company(request_text):
    plan = askplan.rules_plan(request_text, TODAY, COMPANIES)
    assert plan.route == "unsupported" and plan.company is None


@pytest.mark.parametrize("request_text,want", [
    ("robert half status", "Robert Half"), ("anything from kelly services", "Kelly Services"),
    ("emails about the northwind project", "Northwind Bank"), ("news on the northwind account", "Northwind Bank"),
    ("anything on northwind bank?", "Northwind Bank"),
])
def test_a_company_named_in_full_or_with_a_company_word(request_text, want):
    plan = askplan.rules_plan(request_text, TODAY, COMPANIES)
    assert plan.route == "table" and plan.company == want


# K-C5: a quoted count is not a year; "since YEAR" is open-ended

@pytest.mark.parametrize("request_text", ["Java candidates with '10+ years' experience",
                                          "Java developers with '12 years' of experience",
                                          "Java rates up '15%", "Java devs with '20 yrs"])
def test_a_quoted_count_is_not_a_year(request_text):
    plan = askplan.rules_plan(request_text, TODAY, TO_JUNE)
    assert (plan.date_from, plan.date_to) == (None, None)


def test_a_quoted_count_does_not_stop_the_year_shift():
    span, note = _fix("Java candidates with '10+ years' interviewed Jan to Jun", "2025-01-01", "2025-06-30")
    assert span == ("2024-01-01", "2024-06-30") and note


def test_a_quoted_year_is_still_a_year():
    plan = askplan.rules_plan("interviews in March '23", TODAY, TO_JUNE)
    assert (plan.date_from, plan.date_to) == ("2023-03-01", "2023-03-31")


@pytest.mark.parametrize("request_text,want", [
    ("Java placements since 2023", ("2023-01-01", None)),
    ("Java placements from 2023", ("2023-01-01", None)),
    ("Java placements from 2023 to 2024", ("2023-01-01", "2024-12-31")),
    ("Java placements in 2023", ("2023-01-01", "2023-12-31")),
])
def test_rules_read_since_a_year_as_open_ended(request_text, want):
    plan = askplan.rules_plan(request_text, TODAY, TO_JUNE)
    assert (plan.date_from, plan.date_to) == want
