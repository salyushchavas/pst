"""Rows of common reports that the rule for totals read wrongly on a real mailbox: long customer names, a skill that is a total's
word, a running number that adds up by chance, a timesheet of one line, a list with no heading beside another."""
from __future__ import annotations

import pytest

from pstviewer import sheets


def _roles(rows: list[list], agg=()) -> dict[str, str]:
    """{the row's first words: its role}, blank ones by their number."""
    out = {}
    for seg in sheets._segments([(n, [str(c) for c in r]) for n, r in enumerate(rows, 1) if any(str(c) for c in r)], set(agg)):
        for n, cells, role in seg.rows:
            out[next((c for c in cells if c and not c.replace(".", "").isdigit()), "") if any(cells[:2]) else f"row {n}"] = role
    return out


HEAD = ["", "Date", "Type", "Number", "Due", "Past due", "Memo", "Amount", "Open balance"]


def test_the_total_of_a_customer_with_a_long_name_is_a_total():
    """An aging report: each customer's name alone, its invoices, "Total for <name>". The name has more than 60 letters."""
    long = "Northwind International Consulting Group Incorporated:Rhea Lakshmi Castellan"
    short = "Bluepeak Inc:Omar Haddad"
    rows = [HEAD, [long], ["", "03/18/2025", "Invoice", "7001", "04/17/2025", "42", "February", "8,000.00", "8,000.00"],
            ["", "03/18/2025", "Invoice", "7002", "04/17/2025", "42", "January", "1,500.00", "1,500.00"],
            [f"Total for {long}", "", "", "", "", "", "", "$9,500.00", "$9,500.00"],
            [short], ["", "04/14/2025", "Invoice", "7003", "05/29/2025", "0", "March", "2,000.00", "2,000.00"],
            [f"Total for {short}", "", "", "", "", "", "", "$2,000.00", "$2,000.00"],
            ["TOTAL", "", "", "", "", "", "", "$11,500.00", "$11,500.00"]]
    roles = _roles(rows)
    assert [roles[f"Total for {long}"], roles[f"Total for {short}"], roles["TOTAL"]] == ["summary"] * 3
    data = [cells for seg in sheets._segments([(n, r) for n, r in enumerate(rows, 1)]) for _n, cells, role in seg.rows if role == "data" and len(cells) > 7]
    assert sum(float(c[7].replace(",", "")) for c in data) == 11500


def test_the_total_for_a_person_stands_under_the_company_and_the_person():
    rows = [["Customer", "Date", "Number", "Amount"], ["Contoso Technologies Inc:Lena Moreau"], ["", "02/10/2025", "7101", "10,000.00"], ["Total for Lena Moreau", "", "", "$10,000.00"]]
    assert _roles(rows)["Total for Lena Moreau"] == "summary"


@pytest.mark.parametrize("skill", [".NET", "Net", "Due", "Count"])
def test_a_record_that_holds_a_totals_word_is_a_record_though_its_numbers_add_up(skill):
    """The third record: its running number is 1 + 2, its fee 0 + 120."""
    rows = [["S.No", "Date", "Name", "Skill", "Company", "City", "Fee"], ["1", "2026-02-03", "Lena Moreau", "Python", "Contoso", "Austin", "0"],
            ["2", "2026-02-05", "Kenji Sato", "DevOps", "Fabrikam", "Boston", "$120"], ["3", "2026-02-06", "Priya Nair", skill, "Northwind", "Denver", "$120"],
            ["4", "2026-02-08", "Arjun Mehta", "Java", "Bluepeak", "Dallas", "$50"]]
    assert _roles(rows)["2026-02-06"] == "data"


def test_a_running_number_is_no_sum():
    rows = [["No", "Item", "Pieces"], ["1", "Bolts", "40"], ["2", "Nuts", "25"], ["3", "Total Care Kit", "7"], ["4", "Washers", "12"]]
    assert _roles(rows)["Total Care Kit"] == "data"


def test_the_total_of_a_timesheet_with_one_line_is_a_total():
    rows = [["", "", "", "Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], ["Week 09/01 - 09/06", "", "", "", "8", "8", "8", "8", "8", "", "40"],
            ["", "", "", "", "", "", "", "", "0", "0", "0"], ["Total Billable hours/days", "", "", "0", "8", "8", "8", "8", "8", "0", "40"]]
    assert _roles(rows)["Total Billable hours/days"] == "summary"


def test_the_sum_of_one_row_after_another_total_is_a_total():
    rows = [["Name", "Person", "Kind", "Paid"], ["Lena Moreau", "Omar Haddad", "PI", "10,000.00"], ["Lena Moreau", "Kenji Sato", "PI", "2,500.00"],
            ["", "", "", "12,500.00"], ["Priya Nair", "Arjun Mehta", "MI", "15,000.00"], ["", "", "", "15,000.00"]]
    got = [role for seg in sheets._segments([(n, r) for n, r in enumerate(rows, 1)], {4}) for _n, _c, role in seg.rows]
    assert got == ["header", "data", "data", "summary", "data", "summary"]


def test_a_first_row_with_an_amount_is_a_record_and_no_heading():
    rows = [["Lena Moreau", "$34,000.00", "", "Lena Moreau"], ["Omar Haddad", "$8,000.00", "", "Omar Haddad"], ["Rhea Castellan", "0", "", "Rhea Castellan"],
            ["Kenji Sato", "$4,800.00", "", "Priya Nair"], ["Grand Total", "$46,800.00", "", "Arjun Mehta"]]
    segs = sheets._segments([(n, r) for n, r in enumerate(rows, 1)])
    roles = {c: role for seg in segs for _n, cells, role in seg.rows for c in cells if c.startswith("$")}
    assert roles["$34,000.00"] == "data" and not any("$34,000.00" in (seg.header or []) for seg in segs)
    assert roles["$46,800.00"] == "summary"
    assert not any(role in ("header", "text") for seg in segs for _n, _c, role in seg.rows)          # nor is the one with no amount


def test_an_amount_above_a_table_takes_no_heading_from_it():
    rows = [["Opening balance", "$500.00"], ["Date", "Payee", "Paid", "City"], ["2026-01-02", "Omar Haddad", "$40.00", "Austin"], ["2026-01-05", "Kenji Sato", "$60.00", "Boston"]]
    assert any(seg.header == ["Date", "Payee", "Paid", "City"] for seg in sheets._segments([(n, r) for n, r in enumerate(rows, 1)]))
