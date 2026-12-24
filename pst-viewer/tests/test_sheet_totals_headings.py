"""Which rows of a sheet are totals and which row is the heading. A total is a row whose label says so and whose number is the
sum of the rows it stands under; a record whose name only begins with such a word ("Total Quality Logistics") is a record. A
row of years, dates or months over columns of amounts is the heading. Made-up data only."""
from __future__ import annotations

import pytest

from pstviewer import sheets


def _segs(grid, agg=()):
    return sheets._segments([(n, [str(c) for c in r]) for n, r in enumerate(grid, 1) if r and any(str(c) for c in r)], set(agg))


def _tables(grid, agg=()):
    return [s for s in _segs(grid, agg) if s.kind == "table"]


def _role(grid, agg=()) -> dict[int, str]:
    return {n: role for s in _segs(grid, agg) for n, _c, role in s.rows}


# ------------------------------------------------------------------------------------------------------- totals
def test_a_record_whose_name_begins_with_a_total_word_is_a_record():
    grid = [["Vendor", "Invoice", "Amount"], ["Bluepeak", "INV-1", 1000], ["Total Quality Logistics", "INV-2", 7000],
            ["Overall Services Inc", "INV-3", 900], ["Contoso", "INV-4", 500], ["Total", "", 9400]]
    assert _role(grid) == {1: "header", 2: "data", 3: "data", 4: "data", 5: "data", 6: "summary"}


def test_such_a_record_stays_one_with_nothing_but_a_name_and_an_amount():
    grid = [["Vendor", "Amount"], ["Bluepeak", 1000], ["Total Quality Logistics", 7000], ["Sum Holdings", 20],
            ["Average Joe Coffee", 30], ["Count Basket Ltd", 40], ["Contoso", 500]]
    assert set(list(_role(grid).values())[1:]) == {"data"}


def test_a_record_that_happens_to_equal_the_rows_above_is_kept_when_the_total_below_counts_it():
    grid = [["Vendor", "Amount"], ["Bluepeak", 100], ["Contoso", 200], ["Total Quality Logistics", 300],
            ["Fabrikam", 50], ["Total", 650]]
    assert _role(grid)[4] == "data" and _role(grid)[6] == "summary"


@pytest.mark.parametrize("label", ["Total", "TOTAL:", "Grand Total", "Sub-total", "Totals", "Net payable", "Balance", "Balance due",
                                   "Amount due", "Overall", "Gesamt", "Summe", "Gesamtbetrag", "Total général", "Somme", "Totale",
                                   "Suma", "Total (USD)", "Total hours", "Total amount", "Total for May", "Total 2024"])
def test_a_total_by_its_label_and_its_sum(label):
    grid = [["Item", "Amount"], ["Hosting", 100], ["Support", 250.5], ["Travel", 49.5], [label, 400]]
    assert _role(grid)[5] == "summary"


def test_the_words_that_can_be_a_records_own_need_the_sum():
    """An account's rows "Balance", "Count" and "Average" are values like the others unless they add up what is above."""
    for word in ("Balance", "Net payable", "Average", "Count", "Overall", "Mean"):
        assert _role([["Measure", "Value"], ["Open", 40], ["Paid", 25], [word, 777], ["Late", 9]])[4] == "data", word
    assert _role([["Name", "Rate"], ["Ravi Kumar", 60], ["Lena Moreau", 80], ["Average", 70]])[4] == "summary"
    assert _role([["Name", "Rate"], ["Ravi Kumar", 60], ["Lena Moreau", 80], ["Kenji Sato", 85], ["Count", 3]])[5] == "summary"


def test_a_row_called_total_that_says_more_and_adds_nothing_up_is_a_record():
    grid = [["Vendor", "Invoice", "Amount"], ["Bluepeak", "INV-1", 1000], ["Total", "INV-2", 300], ["Contoso", "INV-3", 500]]
    assert _role(grid)[3] == "data"


def test_a_total_that_does_not_add_up():
    """The word alone, in the last row and with nothing beside it, is a total however it was typed; a line that says of what it is one
    ("Total hours" of a form) stays among the rows, where it is seen."""
    assert _role([["Item", "Amount"], ["Hosting", 100], ["Support", 250], ["Total", 360]])[4] == "summary"
    assert _role([["Item", "Amount"], ["Hosting", 100], ["Total", 360], ["Support", 250]])[3] == "data"
    # the next group's name alone in its row ends the group as well
    assert _role([["Item", "Amount"], ["East", ""], ["Hosting", 100], ["Support", 250], ["Total", 360], ["West", ""],
                  ["Licences", 40], ["Travel", 75], ["Total", 115]])[5] == "summary"
    assert _role([["Field", "Value"], ["Overtime hours", 5], ["Days away", 2], ["Total hours", 40]])[4] == "data"


def test_the_total_of_each_group_in_the_middle_and_the_grand_total():
    grid = [["Client", "Month", "Amount"], ["Contoso", "January", 100], ["Contoso", "February", 200], ["Contoso Total", "", 300],
            ["Fabrikam", "January", 400], ["Total Fabrikam", "", 400], ["Northwind", "January", 10], ["Northwind", "March", 20],
            ["Total for Northwind", "", 30], ["Grand Total", "", 730]]
    assert [n for n, r in _role(grid).items() if r == "summary"] == [4, 6, 9, 10]


def test_a_total_beside_a_group_name_repeated_from_above():
    grid = [["Client", "Month", "Amount"], ["Contoso", "January", 100], ["Contoso", "February", 200], ["Contoso", "Total", 300],
            ["Fabrikam", "January", 400], ["Fabrikam", "May", 5], ["Fabrikam", "Total", 405]]
    assert [n for n, r in _role(grid).items() if r == "summary"] == [4, 7]


def test_a_total_of_written_amounts():
    grid = [["Item", "Amount"], ["Hosting", "$1,000.00"], ["Refund", "($250.00)"], ["Support", "$49.99"], ["Net payable", "$799.99"]]
    assert _role(grid)[5] == "summary"


def test_a_last_row_with_no_label_is_a_total_only_when_it_adds_up():
    grid = [["Name", "Hours", "Rate"], ["Ravi Kumar", 40, 60], ["Lena Moreau", 38, 70], ["Omar Haddad", 35, 65], ["", 113, ""]]
    assert _role(grid)[5] == "summary"
    grid[-1] = ["", 40, 55]                 # a record whose name is missing
    assert _role(grid)[5] == "data"


def test_a_sum_over_another_sheet_is_no_total():
    assert not sheets._sums_rows("SUM(May!C2:C40)", 5) and not sheets._sums_rows("SUM('May 24'!$C$2:$C$40)", 5)
    assert not sheets._sums_rows("of:=SUM([$May.C2:.C40])", 5)
    assert sheets._sums_rows("of:=SUM([.C2:.C4])", 5) and sheets._sums_rows("SUM(C2:C4)", 5)


def test_a_long_list_with_many_totals_stays_quick():
    import time
    grid = [["Client", "Month", "Amount"]]
    for k in range(20_000):
        grid += [[f"Client {k}", "January", k + 1], [f"Client {k}", "February", k + 2], [f"Client {k} Total", "", 2 * k + 3]]
    started = time.process_time()
    roles = _role(grid)
    assert time.process_time() - started < 30          # a look back at all rows above for each total would take minutes
    assert sum(r == "summary" for r in roles.values()) == 20_000


# ------------------------------------------------------------------------------------------------------- headings
AMOUNTS = [["Quimby", 100, 200, 300], ["Westfold", 110, 210, 310], ["Harrow", 120, 220, 320]]


@pytest.mark.parametrize("names", [
    [2022, 2023, 2024], ["FY2022", "FY2023", "FY2024"], ["2024-01-07", "2024-01-14", "2024-01-21"], ["Jan 2024", "Feb 2024", "Mar 2024"],
    ["2024-01", "2024-02", "2024-03"], ["Q1 2024", "Q2 2024", "Q3 2024"], ["01/07/2024", "01/14/2024", "01/21/2024"],
    ["6/3 - 6/9", "6/10 - 6/16", "6/17 - 6/23"], ["6/3", "6/10", "6/17"], ["2023", "2024", "Total"], ["Januar 2024", "Februar 2024", "März 2024"]])
def test_a_row_of_years_dates_or_months_over_amounts_is_the_heading(names):
    grid = [["Region", *names], *AMOUNTS]
    (table,) = _tables(grid)
    assert table.header_row == 1 and table.header == ["Region", *map(str, names)]
    assert [r for _n, _c, r in table.rows] == ["header", "data", "data", "data"]


def test_the_same_under_a_title_and_with_a_blank_first_cell():
    (table,) = _tables([["Revenue by region"], None, ["", 2022, 2023, 2024], *AMOUNTS])
    assert table.header == ["Column 1", "2022", "2023", "2024"] and table.title == "Revenue by region"


def test_days_of_a_month_across_the_top_are_the_heading():
    (table,) = _tables([["Name", *range(1, 11)], ["Ravi Kumar", *[8] * 10], ["Lena Moreau", *[7] * 10]])
    assert table.header == ["Name", *map(str, range(1, 11))]


def test_a_second_table_with_such_a_heading_starts_there():
    grid = [["Name", "Client", "Rate"], ["Ravi Kumar", "Contoso", 60], ["Lena Moreau", "Fabrikam", 70], None,
            ["Region", 2022, 2023, 2024], *AMOUNTS]
    first, second = _tables(grid)
    assert first.header == ["Name", "Client", "Rate"] and second.header == ["Region", "2022", "2023", "2024"]
    assert second.n_rows == 3


@pytest.mark.parametrize("grid", [
    # a list with no heading: its first row holds what the others hold
    [["Quimby", 100, 200, 300], ["Westfold", 110, 210, 310], ["Harrow", 120, 220, 320]],
    [["Ravi Kumar", "2024-01-07", "2024-03-07"], ["Lena Moreau", "2024-02-01", "2024-05-01"], ["Omar Haddad", "2024-02-09", "2024-06-01"]],
    [["Ravi Kumar", 2019, 2020], ["Lena Moreau", 2020, 2022], ["Omar Haddad", 2018, 2021]],
    [["Rent", 2000, 2050], ["Power", 300, 310], ["Water", 90, 95]],
    [["Rent", 10.5, 11.25], ["Power", 300, 310], ["Water", 90, 95]]])
def test_a_first_record_is_not_taken_for_a_heading(grid):
    (table,) = _tables(grid)
    assert table.header_row == 0 and table.n_rows == 3


@pytest.mark.parametrize("grid", [
    [["Ravi Kumar", "2024-01-07"], ["Lena Moreau", "N/A"], ["Omar Haddad", "TBD"]],
    [["Ravi Kumar", "2024-01-07", "2024-03-07"], ["Lena Moreau", "TBD", "TBD"], ["Omar Haddad", "TBD", "TBD"]]])
def test_a_record_with_one_date_or_two_over_words_is_no_heading(grid):
    """Its dates are not a heading of dates because the rows under it have none yet. (That the second row, all words, is then read
    as the heading is an old limit of a list without one.)"""
    assert _role(grid)[1] != "header"


def test_a_heading_of_words_stays_the_heading_over_a_first_record_with_years():
    (table,) = _tables([["Name", "First year", "Last year"], ["Ravi Kumar", 2021, 2022], ["Lena Moreau", 40, 50], ["Omar Haddad", 9, 7]])
    assert table.header_row == 1 and table.n_rows == 3


def test_group_names_over_repeated_column_names_go_into_them():
    grid = [["Name", "January", "", "February", ""], ["", "Hours", "Amount", "Hours", "Amount"], ["Ravi Kumar", 160, 9600, 150, 9000],
            ["Lena Moreau", 120, 8400, 100, 7000]]
    (table,) = _tables(grid)
    assert table.header == ["Name", "January Hours", "January Amount", "February Hours", "February Amount"]
    assert table.header_row == 2 and table.n_rows == 2
    # three groups: the upper row has far fewer cells than the lower one
    grid = [["Name", "2022", "", "2023", "", "2024", ""], ["", *["Hours", "Amount"] * 3], ["Ravi Kumar", 1, 2, 3, 4, 5, 6],
            ["Lena Moreau", 1, 2, 3, 4, 5, 6]]
    (table,) = _tables(grid)
    assert table.header == ["Name", "2022 Hours", "2022 Amount", "2023 Hours", "2023 Amount", "2024 Hours", "2024 Amount"]


def test_group_names_over_names_that_are_each_their_own_change_nothing():
    grid = [["Person", "", "Billing", ""], ["Name", "Email", "Rate", "City"], ["Ravi Kumar", "ravi@contoso.test", 60, "Austin"],
            ["Lena Moreau", "lena@contoso.test", 70, "Lyon"]]
    (table,) = _tables(grid)
    assert table.header == ["Name", "Email", "Rate", "City"]
