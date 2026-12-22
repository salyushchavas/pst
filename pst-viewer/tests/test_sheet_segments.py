"""One worksheet holding several tables and other content: sheets._segments finds each table (stacked with blank
rows or a new header row between them, side by side with blank columns between them) with its own header, title
and rows; rows outside every table are kept as text; total rows are flagged, never dropped. Also the fixes to the
text path that reads trackers (units._tracker_lines, doctext.split_row, preindex._is_tracker). Made-up data only."""
from __future__ import annotations

import itertools

import pytest

import sheet_files as sf
from pstviewer import doctext, preindex, sheets, units
from test_sheets import _read, make_xlsx


def _rows(grid: list[list[str] | None]) -> list[tuple[int, list[str]]]:
    """Sheet rows from a grid (row 1 first); empty or None rows are blank rows."""
    return [(n, list(r)) for n, r in enumerate(grid, 1) if r and any(r)]


def _shape(segs: list[sheets.Segment]) -> list[tuple]:
    return [(s.kind, s.first_row, s.last_row, s.first_col, s.last_col, s.header_row, s.header) for s in segs]


def _roles(seg: sheets.Segment) -> list[tuple[int, str]]:
    return [(n, role) for n, _, role in seg.rows]


def _assert_every_cell_kept_once(grid, segs: list[sheets.Segment]) -> None:
    """Each non-empty cell of the sheet is in exactly one segment row, at its own column."""
    want = {(n, i + 1): c for n, cells in _rows(grid) for i, c in enumerate(cells) if c}
    got: dict[tuple[int, int], str] = {}
    for s in segs:
        assert s.first_row <= min(n for n, _, _ in s.rows) and max(n for n, _, _ in s.rows) <= s.last_row
        nums = [n for n, _, _ in s.rows]
        assert len(nums) == len(set(nums)), "a row twice in one segment (the index keys rows by segment and row)"
        for n, cells, role in s.rows:
            assert role in sheets.ROLES
            for i, c in enumerate(cells):
                if c:
                    key = (n, s.first_col + i)
                    assert key not in got, key
                    got[key] = c
    assert got == want


K = ["Kavya Raghunathan", "kavya@northwind.test", "Northwind"]
R = ["Ravi Kumar", "ravi@bluepeak.test", "Bluepeak"]
H = ["Rhea Castellan", "rhea@contoso.test", "Contoso"]


# ---------------------------------------------------------------------------------------------- stacked tables
def test_tables_stacked_with_a_blank_row_each_have_their_own_header():
    grid = [["Name", "Email", "Client"], K, R, None, ["Invoice", "Amount", "Date"], ["INV-101", "1200", "2024-05-01"],
            ["INV-102", "900", "2024-05-08"]]
    segs = sheets._segments(_rows(grid))
    assert _shape(segs) == [("table", 1, 3, 1, 3, 1, ["Name", "Email", "Client"]),
                            ("table", 5, 7, 1, 3, 5, ["Invoice", "Amount", "Date"])]
    assert _roles(segs[1]) == [(5, "header"), (6, "data"), (7, "data")]
    _assert_every_cell_kept_once(grid, segs)


def test_a_new_header_row_part_way_down_starts_a_new_table():
    grid = [["Name", "Start", "Rate"], ["Kavya Raghunathan", "2024-05-20", "72.5"], ["Ravi Kumar", "2024-06-03", "65"],
            ["Rhea Castellan", "2024-06-10", "70"], ["Month", "Hours", "Invoice"], ["2024-05", "160", "INV-1"],
            ["2024-06", "152", "INV-2"]]
    segs = sheets._segments(_rows(grid))
    assert [(s.header_row, s.header, s.n_rows) for s in segs] == [(1, ["Name", "Start", "Rate"], 3),
                                                                  (5, ["Month", "Hours", "Invoice"], 2)]
    _assert_every_cell_kept_once(grid, segs)


# Stage 1 verifier S1: after a blank row, a row of new column names over the same kinds of values was read as a
# data row of the table above, and every row under it got that table's header.
NAMES = [["Name", "Client", "Rate"], ["Kavya Raghunathan", "Northwind", "50"], ["Ravi Kumar", "Bluepeak", "60"]]
REGIONS = [["Region", "Owner", "Budget"], ["East", "Rhea Castellan", "1000"], ["West", "Dana Whitfield", "2000"]]


def test_a_new_header_after_a_blank_row_over_the_same_kinds_of_values_starts_a_table():
    for gap in (1, 2):                                      # one blank row, and two
        grid = NAMES + [None] * gap + REGIONS
        segs = sheets._segments(_rows(grid))
        assert _shape(segs) == [("table", 1, 3, 1, 3, 1, ["Name", "Client", "Rate"]),
                                ("table", 4 + gap, 6 + gap, 1, 3, 4 + gap, ["Region", "Owner", "Budget"])], gap
        assert _roles(segs[1]) == [(4 + gap, "header"), (5 + gap, "data"), (6 + gap, "data")]
        _assert_every_cell_kept_once(grid, segs)


def test_a_new_header_after_a_blank_row_over_other_kinds_of_values_starts_a_table():
    hours = [["Name", "Hours"], ["Kavya Raghunathan", "40"], ["Ravi Kumar", "38"], ["Rhea Castellan", "41"]]
    months = [["Month", "Total"], ["January", "120"], ["February", "118"]]
    segs = sheets._segments(_rows(hours + [None] + months))
    assert [s.header for s in segs] == [["Name", "Hours"], ["Month", "Total"]]
    # numbers under columns that held words, below a table whose first column is mostly blank
    grid = [["S.No", "Name", "Client", "Rate"], ["", "Kavya Raghunathan", "Northwind", "50"],
            ["2", "Ravi Kumar", "", "60"], ["", "", "Bluepeak", "70"], None] + REGIONS
    assert [s.header for s in sheets._segments(_rows(grid))] == [["S.No", "Name", "Client", "Rate"],
                                                               ["Region", "Owner", "Budget"]]
    # all words, where the table above held addresses
    grid = [["Name", "Email", "Client"], K, R, None, ["Project", "Owner", "Status"], ["Apollo", "Rhea Castellan", "Open"],
            ["Zephyr", "Dana Whitfield", "Closed"]]
    assert [s.header for s in sheets._segments(_rows(grid))] == [["Name", "Email", "Client"],
                                                               ["Project", "Owner", "Status"]]


def test_after_two_blank_rows_one_row_under_a_new_header_is_enough():
    codes = [["Region", "Code"], ["12", "40"]]
    assert [s.header for s in sheets._segments(_rows(NAMES + [None, None] + codes))] == [["Name", "Client", "Rate"],
                                                                                          ["Region", "Code"]]
    # after one blank row a single row of other values is not evidence enough: both rows stay in the table
    segs = sheets._segments(_rows(NAMES + [None] + codes))
    assert len(segs) == 1 and [r for _, _, r in segs[0].rows].count("data") == 4


def test_records_after_a_blank_row_stay_rows_of_the_table():
    """When in doubt a row stays data: a record read as a header would be missing from its table's rows."""
    words = [["Name", "Client", "Status"], ["Kavya Raghunathan", "Northwind", "Open"], ["Ravi Kumar", "Bluepeak", "Won"],
             None, ["Rhea Castellan", "Fabrikam", "Pending"], ["Dana Whitfield", "Contoso", "Won"]]
    typed = [["Name", "Client", "Hours"], ["Kavya Raghunathan", "Northwind", "4"], ["Ravi Kumar", "Bluepeak", "5"],
             None, ["Rhea Castellan", "Fabrikam", "6"], ["Dana Whitfield", "Contoso", "7"]]
    seen = NAMES + [None, ["Ravi Kumar", "Bluepeak", "Rate"], ["Dana Whitfield", "Contoso", "70"]]
    for grid in (words, typed, seen):
        segs = sheets._segments(_rows(grid))
        assert len(segs) == 1 and segs[0].header == grid[0]
        assert [r for _, _, r in segs[0].rows].count("data") == 4


def test_tracker_text_splits_stacked_tables_at_the_blank_row(tmp_path):
    """doctext writes a blank row as an empty line, so the tracker lines use each table's own header."""
    f = tmp_path / "t.xlsx"
    f.write_bytes(make_xlsx([{"name": "June", "rows": NAMES + [None] + REGIONS}]))
    text = doctext.extract(f, "xlsx", limit=10_000, pdf_pages=1).text
    assert text.split("\n")[3:5] == ["Ravi Kumar | Bluepeak | 60", ""]
    assert units._tracker_lines(text)[2:] == ["Sheet: June | Region: East | Owner: Rhea Castellan | Budget: 1000",
                                              "Sheet: June | Region: West | Owner: Dana Whitfield | Budget: 2000"]
    csv_text = "\n".join(",".join(r) if r else "" for r in NAMES + [None, None] + REGIONS).encode()
    g = tmp_path / "t.csv"
    g.write_bytes(csv_text)
    text = doctext.extract(g, "csv", limit=10_000, pdf_pages=1).text
    assert text.count("\n\n") == 1 and units._tracker_lines(text)[-1] == "Region: West | Owner: Dana Whitfield | " \
        "Budget: 2000"


def test_titled_sections_with_the_same_columns_are_tables_with_their_titles():
    for gap in ([None], []):
        grid = [["Active"], ["Name", "Email", "Client"], K, R, *gap, ["Closed"], ["Name", "Email", "Client"], H]
        segs = sheets._segments(_rows(grid))
        tables = [s for s in segs if s.kind == "table"]
        assert [(t.title, [r[1][0] for r in t.rows if r[2] == "data"]) for t in tables] == [
            ("Active", ["Kavya Raghunathan", "Ravi Kumar"]), ("Closed", ["Rhea Castellan"])], gap
        assert [s.rows for s in segs if s.kind == "text"] == [[(1, ["Active"], "text")],
                                                              [(5 + len(gap), ["Closed"], "text")]]
        _assert_every_cell_kept_once(grid, segs)


def test_a_repeated_header_with_no_title_goes_on_with_the_table():
    grid = [["Name", "Email", "Client"], K, None, ["Name", "Email", "Client"], R, ["name", "email", "client"], H]
    segs = sheets._segments(_rows(grid))
    assert len(segs) == 1 and segs[0].repeated_headers == 2 and segs[0].n_rows == 3
    assert _roles(segs[0]) == [(1, "header"), (2, "data"), (4, "header"), (5, "data"), (6, "header"), (7, "data")]


def test_two_header_rows_give_one_table_titled_by_the_upper_one():
    grid = [["Weekly hours"], ["Person", "", "Week 1", "", "Week 2", "", "", ""],
            ["Name", "Client", "Mon", "Tue", "Mon", "Tue", "Rate", "Status"],
            ["Kavya Raghunathan", "Northwind", "8", "8", "8", "7", "72.5", "Active"],
            ["Ravi Kumar", "Bluepeak", "8", "6", "8", "8", "65", "Active"]]
    segs = sheets._segments(_rows(grid))
    tables = [s for s in segs if s.kind == "table"]
    assert [(t.header_row, t.n_rows) for t in tables] == [(3, 2)]
    assert tables[0].title == "Weekly hours\nPerson | Week 1 | Week 2"
    _assert_every_cell_kept_once(grid, segs)
    # the upper row as wide as the lower one
    grid = [["Personal", "Personal", "Contact", "Contact", "Contact", "Billing"],
            ["Name", "Client", "Email", "Phone", "City", "Rate", "Status"],
            ["Kavya Raghunathan", "Northwind", "kavya@northwind.test", "555-0101", "Pune", "72.5", "Active"],
            ["Ravi Kumar", "Bluepeak", "ravi@bluepeak.test", "555-0102", "Austin", "65", "Active"]]
    segs = sheets._segments(_rows(grid))
    assert [(s.kind, s.header_row, s.n_rows) for s in segs] == [("text", 0, 1), ("table", 2, 2)]
    assert segs[1].title == "Personal | Personal | Contact | Contact | Contact | Billing"
    _assert_every_cell_kept_once(grid, segs)


# ---------------------------------------------------------------------------------------------- side by side
def test_tables_side_by_side_with_a_blank_column_between_them():
    grid = [["Name", "Client", "", "Month", "Hours"], ["Kavya Raghunathan", "Northwind", "", "2024-05", "160"],
            ["Ravi Kumar", "Bluepeak", "", "2024-06", "152"], ["Rhea Castellan", "Contoso"]]
    segs = sheets._segments(_rows(grid))
    assert _shape(segs) == [("table", 1, 4, 1, 2, 1, ["Name", "Client"]),
                            ("table", 1, 3, 4, 5, 1, ["Month", "Hours"])]
    assert segs[1].rows[1] == (2, ["2024-05", "160"], "data")
    _assert_every_cell_kept_once(grid, segs)


def test_a_table_beside_another_further_down():
    grid = [["Name", "Client"], ["Kavya Raghunathan", "Northwind"], ["Ravi Kumar", "Bluepeak", "", "Client", "Count"],
            ["Rhea Castellan", "Contoso", "", "Northwind", "1"], ["Dana Whitfield", "Fabrikam", "", "Bluepeak", "1"]]
    segs = sheets._segments(_rows(grid))
    assert _shape(segs) == [("table", 1, 5, 1, 2, 1, ["Name", "Client"]),
                            ("table", 3, 5, 4, 5, 3, ["Client", "Count"])]
    _assert_every_cell_kept_once(grid, segs)


def test_a_blank_spacer_column_inside_one_table_does_not_split_it():
    grid = [["Name", "Client", "", "Start", "Rate"], ["Kavya Raghunathan", "Northwind", "", "2024-05-20", "72.5"],
            ["Ravi Kumar", "Bluepeak", "", "2024-06-03", "65"], ["Rhea Castellan", "Contoso", "", "2024-06-10", "70"]]
    segs = sheets._segments(_rows(grid))
    assert _shape(segs) == [("table", 1, 4, 1, 5, 1, ["Name", "Client", "Column 3", "Start", "Rate"])]
    _assert_every_cell_kept_once(grid, segs)


# ---------------------------------------------------------------------------------------------- mixed content
def test_titles_label_value_lines_notes_and_totals_are_kept_with_a_role():
    grid = [["Weekly hours - June 2024"], ["Prepared by: Dana Whitfield"], ["Name", "Client", "Hours", "Rate"],
            ["Kavya Raghunathan", "Northwind", "40", "72.5"], ["Ravi Kumar", "Bluepeak", "38", "65"],
            ["Rhea Castellan", "Contoso", "35", "70"], ["Total", "", "113", ""], None,
            ["Note: rates are hourly and exclude tax."], ["Approved by:", "Dana Whitfield"]]
    segs = sheets._segments(_rows(grid))
    assert [s.kind for s in segs] == ["text", "table", "text"]
    assert segs[1].title == "Weekly hours - June 2024\nPrepared by: Dana Whitfield"
    assert _roles(segs[1]) == [(3, "header"), (4, "data"), (5, "data"), (6, "data"), (7, "summary")]
    assert segs[1].n_rows == 4
    assert [r[1] for r in segs[2].rows] == [["Note: rates are hourly and exclude tax."], ["Approved by:", "Dana Whitfield"]]
    _assert_every_cell_kept_once(grid, segs)
    tab = sheets._shape(sheets.RawSheet("S", 0, False, _rows(grid)))
    assert (tab.header_row, tab.n_tables, tab.n_rows, tab.title) == (3, 1, 8, segs[1].title)
    assert [n for n, _ in tab.rows] == [4, 5, 6, 7]          # the main table's rows: the total kept, flagged


def test_label_value_blocks_and_notes_inside_a_table():
    grid = [["Client:", "Northwind"], ["Period:", "June 2024"], None, ["Name", "Hours", "Rate"],
            ["Kavya Raghunathan", "40", "72.5"], ["* Ravi Kumar joined mid-month, hours are pro-rated"],
            ["Ravi Kumar", "38", "65"]]
    segs = sheets._segments(_rows(grid))
    assert [s.kind for s in segs] == ["text", "table"]
    assert segs[1].title == "Client: Northwind\nPeriod: June 2024"
    assert _roles(segs[1]) == [(4, "header"), (5, "data"), (6, "note"), (7, "data")]
    _assert_every_cell_kept_once(grid, segs)


def test_sub_headings_and_records_with_blank_cells_are_kept_as_rows():
    # a one-cell row inside a table may be a group heading or a record whose other cells are blank: it is kept as
    # a row of the table (a record is never lost)
    grid = [["Name", "Client", "Hours"], ["East"], ["Kavya Raghunathan", "Northwind", "40"],
            ["Ravi Kumar", "Bluepeak", "38"], ["West"], ["Rhea Castellan", "Contoso", "35"]]
    segs = sheets._segments(_rows(grid))
    assert len(segs) == 1 and segs[0].n_rows == 5
    _assert_every_cell_kept_once(grid, segs)


def test_totals_with_no_label_and_total_formulas_are_flagged(tmp_path):
    grid = [["Name", "Client", "Hours"], ["Kavya Raghunathan", "Northwind", "40"], ["Ravi Kumar", "Bluepeak", "38"],
            ["Rhea Castellan", "Contoso", "35"], ["", "", "113"]]
    assert _roles(sheets._segments(_rows(grid))[0])[-1] == (5, "summary")
    grid = [["Name", "Hours"], ["Kavya Raghunathan", "40"], ["Ravi Kumar", "38"], ["", "78"]]
    assert _roles(sheets._segments(_rows(grid), agg={4})[0])[-1] == (4, "summary")
    assert _roles(sheets._segments(_rows(grid))[0])[-1] == (4, "summary")
    one = [["Name", "Hours"], ["Kavya Raghunathan", "40"], ["", "78"]]
    assert _roles(sheets._segments(_rows(one))[0])[-1] == (3, "data")      # one row above: too few to call it a total
    # a total formula, as an OpenDocument file writes it, flags its row
    rows = [["Name", "Hours"], ["Kavya Raghunathan", 40], ["Ravi Kumar", 38],
            ["", {"formula": "of:=SUM([.B2:.B3])", "value": 78}]]
    f = tmp_path / "t.ods"
    f.write_bytes(sf.make_ods([{"name": "S", "rows": rows}]))
    tab = sheets.read(f, "ods").tabs[0]
    assert _roles(tab.segments[0])[-1] == (4, "summary") and tab.rows[-1] == (4, ["", "78"])
    # a column of row totals (each row sums its own cells) flags nothing
    rows = [["Name", "Mon", "Tue", "Week"]] + [
        [name, 8, 7, {"formula": f"of:=SUM([.B{n}:.C{n}])", "value": 15}]
        for n, name in enumerate(["Kavya Raghunathan", "Ravi Kumar", "Rhea Castellan"], 2)]
    f.write_bytes(sf.make_ods([{"name": "S", "rows": rows}]))
    tab = sheets.read(f, "ods").tabs[0]
    assert {role for *_, role in tab.segments[0].rows} == {"header", "data"}
    assert sheets._sums_rows("SUBTOTAL(9,$C$2:$C$40)", 41) and not sheets._sums_rows("SUM(B5:H5)", 5)
    assert not sheets._sums_rows("SUM(B$2:B5)", 5)                         # a running total down a column


def test_a_sheet_of_label_value_lines_only_is_text():
    segs = sheets._segments(_rows([["Name: Kavya Raghunathan"], ["Client: Northwind"]]))
    assert [(s.kind, _roles(s)) for s in segs] == [("text", [(1, "text"), (2, "text")])]


def test_a_one_column_cover_sheet_is_text_not_a_list_named_by_its_title():
    """Stage 1 verifier S2: a title over "Label: value" lines became a table whose column was the title."""
    grid = [["Monthly Status Report"], ["Client: Northwind"], ["Period: June 2026"], ["Prepared by: Dana Whitfield"]]
    segs = sheets._segments(_rows(grid))
    assert [(s.kind, _roles(s)) for s in segs] == [("text", [(1, "text"), (2, "text"), (3, "text"), (4, "text")])]
    assert units._tracker_lines("[Sheet: Summary]\nWeekly report\nPrepared by: Dana Whitfield") == [
        "Sheet: Summary | Weekly report", "Sheet: Summary | Prepared by: Dana Whitfield"]
    # a one-column list keeps its header
    segs = sheets._segments(_rows([["Name"], ["Kavya Raghunathan"], ["Ravi Kumar"]]))
    assert _shape(segs) == [("table", 1, 3, 1, 1, 1, ["Name"])]


def test_many_blank_columns_cost_about_as_much_as_their_cells():
    """Stage 1 verifier S5: each pair of blank-column-separated runs re-read the whole band (13-17 s of CPU for a
    crafted sheet). Now each run's rows are found once, and past MAX_COLUMN_RUNS the band is one block."""
    import time
    width, n = 255, 1000
    head = [f"Col{i}" if i % 2 == 0 else "" for i in range(width)]
    grid = [(1, head)] + [(r, [str(r * i) if i % 2 == 0 else "" for i in range(width)]) for r in range(2, n + 2)]
    dense = [(1, [f"Col{i}" for i in range(128)])] + [(r, [str(r * i) for i in range(128)]) for r in range(2, n + 2)]
    best = []
    for rows in (grid, dense):
        t = []
        for _ in range(3):
            c = time.process_time()
            segs = sheets._segments(rows)
            t.append(time.process_time() - c)
        best.append(min(t))
        assert sum(s.n_rows for s in segs) == n
    assert best[0] < 4 * best[1] + 0.2, best           # the same number of filled cells
    # side-by-side tables (fewer runs than the cap) are still found
    sides = [(1, ["Name", "Hours", "", "Project", "Owner"]), (2, ["Kavya Raghunathan", "5", "", "Apollo", "Ravi Kumar"]),
             (3, ["Ravi Kumar", "6", "", "Zephyr", "Dana Whitfield"]), (4, ["", "", "", "Orion", "Rhea Castellan"]),
             (5, ["", "", "", "Vega", "Kavya Raghunathan"])]
    assert [s.header for s in sheets._segments(sides)] == [["Name", "Hours"], ["Project", "Owner"]]


def test_a_sheet_that_is_one_table_reads_as_before(tmp_path):
    header = ["Name", "Email", "Client", "Start Date", "Rate"]
    f = make_xlsx([{"name": "S", "rows": [header, K + ["2024-05-20", 72.5], R + ["2024-06-03", 65]]}])
    tab = _read(tmp_path, "one.xlsx", f).tabs[0]
    assert (tab.header_row, tab.header, [n for n, _ in tab.rows], tab.title, tab.n_tables) == (1, header, [2, 3], "",
                                                                                              1)
    assert len(tab.segments) == 1 and tab.n_rows == 2


def test_many_sheets_keep_every_cell_once():
    """A sweep of made-up layouts mixing the cases above: whatever is found, no cell is lost or doubled."""
    blocks = [
        [["Name", "Email", "Client"], K, R],
        [["Summary"]],
        [["Invoice", "Amount", "", "Name", "Client"], ["INV-1", "10", "", "Dana Whitfield", "Fabrikam"]],
        [["Total", "10"]],
        [["", "Kavya Raghunathan", "", "Northwind"]],
        [["Note: draft figures"]],
        [["Name", "Client"], ["Ravi Kumar", "Bluepeak"], ["Name", "Client"], ["Rhea Castellan", "Contoso"]],
    ]
    for order in itertools.islice(itertools.permutations(range(len(blocks))), 0, 400, 7):
        grid: list = []
        for k in order:
            grid += blocks[k] + [None]
        _assert_every_cell_kept_once(grid, sheets._segments(_rows(grid)))


# ---------------------------------------------------------------------------------------------- the text path
def test_a_row_starting_with_empty_cells_keeps_its_columns():
    assert doctext.split_row("| Kavya R | 556 | k@x.test") == ["", "Kavya R", "556", "k@x.test"]
    assert doctext.split_row("|  | Kavya R") == ["", "", "Kavya R"]
    assert doctext.split_row("Kavya R |  | 556 |") == ["Kavya R", "", "556", ""]
    text = "No | Name | Phone\n1 | Ravi Kumar | 555\n| Kavya R | 556"
    assert units._tracker_lines(text) == ["No: 1 | Name: Ravi Kumar | Phone: 555", "Name: Kavya R | Phone: 556"]


def test_an_xlsx_row_with_an_empty_first_cell_reads_into_the_right_columns(tmp_path):
    f = tmp_path / "t.xlsx"
    f.write_bytes(make_xlsx([{"name": "June", "rows": [["No", "Name", "Phone"], [1, "Ravi Kumar", "555"],
                                                        [None, "Kavya R", "556"]]}]))
    text = doctext.extract(f, "xlsx", limit=10_000, pdf_pages=1).text
    assert units._tracker_lines(text) == ["Sheet: June | No: 1 | Name: Ravi Kumar | Phone: 555",
                                          "Sheet: June | Name: Kavya R | Phone: 556"]


def test_tracker_lines_name_their_sheet_and_use_each_tables_own_header():
    text = ("[Sheet: June 2024]\nActive placements\nName | Client | Rate\nKavya Raghunathan | Northwind | 72.5\n"
            "Ravi Kumar | Bluepeak | 65\nRhea Castellan | Contoso | 70\nMonth | Hours | Invoice\n2024-05 | 160 | INV-1\n"
            "[Sheet: July 2024]\nName | Client\nDana Whitfield | Fabrikam")
    assert units._tracker_lines(text) == [
        "Sheet: June 2024 | Active placements",
        "Sheet: June 2024 | Name: Kavya Raghunathan | Client: Northwind | Rate: 72.5",
        "Sheet: June 2024 | Name: Ravi Kumar | Client: Bluepeak | Rate: 65",
        "Sheet: June 2024 | Name: Rhea Castellan | Client: Contoso | Rate: 70",
        "Sheet: June 2024 | Month: 2024-05 | Hours: 160 | Invoice: INV-1",
        "Sheet: July 2024 | Name: Dana Whitfield | Client: Fabrikam"]


def test_tracker_header_is_the_column_name_row_not_a_two_cell_title():
    text = "Report | June\nPrepared by: Dana Whitfield\nName | Client | Start | Rate\nKavya Raghunathan | Northwind | " \
           "2024-05-20 | 72.5"
    assert units._tracker_lines(text)[-1] == "Name: Kavya Raghunathan | Client: Northwind | Start: 2024-05-20 | Rate: 72.5"


def test_a_tracker_is_found_below_a_title_or_on_a_later_sheet():
    assert preindex._is_tracker("Weekly report\nName | Client | Rate\nKavya Raghunathan | Northwind | 72.5")
    assert preindex._is_tracker("[Sheet: Summary]\nTotal | 3\n[Sheet: June]\nName | Client | Start\n"
                                "Ravi Kumar | Bluepeak | 2024-06-03")
    assert not preindex._is_tracker("[Sheet: Summary]\nTotal | 3\n[Sheet: June]\nMonth | Hours\n2024-05 | 160")
    assert preindex._is_tracker("| Name | Client\n| Ravi Kumar | Bluepeak")


# ---------------------------------------------------------------------------------------------- verifier fixes
# Stage 1 completion verifier findings F1-F4 (made-up data). F1: two blocks of one band going on with the same
# table gave it every row twice as half rows (one half overwritten in sheet_rows). F2: a first record with a word
# where a date or number goes ("TBD") was taken as the header and the real header made a title. F4: after a
# side-by-side split, a record in the left block was taken as a header because the rows under it fill only the
# left columns.
SPACED = [["Name", "Client", "Region", "", "Owner", "Team", "Mode"],
          ["Kavya Raghunathan", "Northwind", "North", "", "Dana Whitfield", "Alpha", "Remote"],
          ["Ravi Kumar", "Contoso", "South", "", "Rhea Castellan", "Beta", "Onsite"],
          None,
          ["Asha Menon", "Fabrikam", "East", "", "", "", ""],
          ["Leo Brandt", "Bluepeak", "West", "", "Dana Whitfield", "Gamma", "Hybrid"],
          ["Mira Okafor", "Northwind", "North", "", "Rhea Castellan", "Alpha", "Remote"],
          ["Theo Lang", "Contoso", "South", "", "Dana Whitfield", "Beta", "Onsite"]]


def test_a_spacer_column_table_after_a_blank_row_and_a_partial_row_stays_one_table_with_whole_rows():
    segs = sheets._segments(_rows(SPACED))
    assert [(s.kind, s.header_row, s.first_col, s.last_col) for s in segs] == [("table", 1, 1, 7)]
    rows = {n: (cells, role) for n, cells, role in segs[0].rows}
    assert rows[6] == (["Leo Brandt", "Bluepeak", "West", "", "Dana Whitfield", "Gamma", "Hybrid"], "data")
    assert rows[5] == (["Asha Menon", "Fabrikam", "East"], "data")
    _assert_every_cell_kept_once(SPACED, segs)


def test_two_blocks_of_one_band_never_give_a_table_the_same_row_twice():
    # the band under the blank row splits at the spacer column (its two sides look like tables) and both sides
    # go on with the table above
    grid = [["Account", "Stage", "Owner", "Due", "", "Region", "Lead"],
            ["Northwind", "Open", "Dana Whitfield", "2025-06-11", "", "North", "Ravi Kumar"],
            ["Contoso", "Closed", "Rhea Castellan", "2025-09-28", "", "South", "Kavya Raghunathan"],
            ["Bluepeak", "Open", "Ravi Kumar", "2025-05-05", "", "East", "Dana Whitfield"],
            None,
            ["Fabrikam", "Closed", "Kavya Raghunathan", "2025-08-20", "", "West", "Rhea Castellan"],
            ["Bluepeak", "Open", "Dana Whitfield", "2025-05-15", "", "North", "Ravi Kumar"],
            ["", "", "", "", "", "South", "Kavya Raghunathan"],
            ["Northwind", "Closed", "Rhea Castellan", "2025-08-22", "", "East", "Dana Whitfield"]]
    segs = sheets._segments(_rows(grid))
    _assert_every_cell_kept_once(grid, segs)
    table = segs[0]
    assert table.header_row == 1 and [n for n, _, r in table.rows if r == "data"] == [2, 3, 4, 6, 7, 8, 9]
    assert dict((n, c) for n, c, _ in table.rows)[6] == ["Fabrikam", "Closed", "Kavya Raghunathan", "2025-08-20", "",
                                                         "West", "Rhea Castellan"]


def test_a_table_merges_parts_of_one_row_into_one_row():
    t = sheets._Table((1, ["Name", "Client", "", "Owner", "Team"]), "", set())
    t.add(2, ["Kavya Raghunathan", "Northwind"])
    t.add(2, ["", "", "", "Dana Whitfield", "Alpha"], lo=3)
    t.add(3, ["Total", "", "", "", "12"], lo=3)
    t.add(3, ["Total"])
    seg = t.segment()
    assert seg.rows == [(1, ["Name", "Client", "", "Owner", "Team"], "header"),
                        (2, ["Kavya Raghunathan", "Northwind", "", "Dana Whitfield", "Alpha"], "data"),
                        (3, ["Total", "", "", "", "12"], "summary")]
    assert t.data_rows == 1


def test_random_spacer_column_tables_keep_every_cell_once_in_whole_rows():
    """A seeded sweep of one table with a blank spacer column, blank rows and rows filled on one side only."""
    import random
    words = ["Kavya Raghunathan", "Ravi Kumar", "Rhea Castellan", "Dana Whitfield", "Northwind", "Bluepeak",
             "Contoso", "Fabrikam", "North", "South", "Open", "Closed"]
    for seed in range(400):
        r = random.Random(seed)
        nl, nr = r.randint(2, 4), r.randint(2, 4)
        kinds = [r.choice("wwnd") for _ in range(nl + nr)]
        header = [f"Field {chr(65 + i)}" for i in range(nl + nr)]
        grid: list = [header[:nl] + [""] + header[nl:]]
        for _ in range(r.randint(4, 10)):
            x = r.random()
            if x < 0.15:
                grid.append(None)
                continue
            row = [r.choice(words) if k == "w" else str(r.randint(1, 900)) if k == "n"
                   else f"2025-{r.randint(1, 12):02d}-{r.randint(1, 28):02d}" for k in kinds]
            if x < 0.3:
                row = row[:nl] + [""] * nr
            elif x < 0.45:
                row = [""] * nl + row[nl:]
            grid.append(row[:nl] + [""] + row[nl:])
        _assert_every_cell_kept_once(grid, sheets._segments(_rows(grid)))


@pytest.mark.parametrize("word,typed", [("TBD", ["2025-03-01", "2025-04-11", "2025-05-20"]),
                                        ("Pending", ["1200", "950.50", "300"]),
                                        ("N/A", ["72.5", "65", "70"])])
def test_a_first_record_with_a_word_in_a_typed_column_is_a_record(word, typed):
    grid = [["Name", "Client", "Value"], ["Kavya Raghunathan", "Northwind", word],
            ["Ravi Kumar", "Contoso", typed[0]], ["Rhea Castellan", "Fabrikam", typed[1]],
            ["Dana Whitfield", "Bluepeak", typed[2]]]
    segs = sheets._segments(_rows(grid))
    assert [(s.kind, s.header_row, s.header, s.n_rows) for s in segs] == [("table", 1, ["Name", "Client", "Value"],
                                                                            4)]
    assert _roles(segs[0])[1] == (2, "data")
    text = "[Sheet: Roster]\n" + "\n".join(" | ".join(r) for r in grid)
    assert units._tracker_lines(text)[0] == f"Sheet: Roster | Name: Kavya Raghunathan | Client: Northwind | Value: {word}"


def test_a_record_starting_with_a_serial_number_is_not_a_second_header_row():
    # the header repeats a name ("Date" twice), so it could pass for group names; the row under it holds a number
    # over a column of numbers: a record
    grid = [["No", "Name", "Date", "Client", "Date", "Status"],
            ["1", "Kavya Raghunathan", "Joined", "Northwind", "Left", "Open"],
            ["2", "Ravi Kumar", "2025-03-01", "Contoso", "2025-06-01", "Closed"],
            ["3", "Rhea Castellan", "2025-04-11", "Fabrikam", "2025-07-01", "Open"]]
    segs = sheets._segments(_rows(grid))
    assert [(s.kind, s.header_row, s.n_rows) for s in segs] == [("table", 1, 3)]


def test_a_record_holding_a_number_where_the_table_holds_numbers_is_not_a_new_header():
    grid = [["Field A", "Field B", "Field C", "Field D", "", "Field E", "Field F", "Field G"],
            ["253", "Remote", "2025-09-04", "Fabrikam", "", "Kavya Raghunathan", "Contoso", "Onsite"],
            ["889", "Remote", "2025-03-25", "Rhea Castellan", "", "", "", ""],
            None,
            ["6", "Contoso", "2025-04-06", "Bluepeak", "", "South", "Alpha", "Contoso"],
            ["695", "Contoso", "2025-03-23", "Contoso", "", "Remote", "South", "Kavya Raghunathan"],
            ["", "", "", "", "", "South", "Kavya Raghunathan", "Alpha"]]
    segs = sheets._segments(_rows(grid))
    _assert_every_cell_kept_once(grid, segs)
    assert not [n for s in segs for n, _, role in s.rows if role == "header" and n > 1]


@pytest.mark.parametrize("header,right", [
    (["Hours", "Rate"], [["40", "50"], ["38", "45"], ["55", "65"], ["35", "60"]]),
    (["Team", "Mode"], [["Alpha", "Onsite"], ["Gamma", "Hybrid"], ["Alpha", "Remote"], ["Beta", "Onsite"]])])
def test_a_record_in_a_block_cut_from_a_wider_table_is_not_a_header(header, right):
    # under the blank row the band splits at the spacer column (its left side runs longer than its right side);
    # the left block's rows fill only its columns, so its first record lined up with them better than with the
    # table's whole header
    grid = [["Name", "Region", "", *header],
            ["Kavya Raghunathan", "Northwind", "", *right[0]],
            ["Ravi Kumar", "Contoso", "", *right[1]],
            None,
            ["Rhea Castellan", "North", "", *right[2]],
            ["Dana Whitfield", "East", "", *right[3]],
            ["Asha Menon", "West"],
            ["Leo Brandt", "South"]]
    segs = sheets._segments(_rows(grid))
    _assert_every_cell_kept_once(grid, segs)
    assert [(s.kind, s.header_row) for s in segs] == [("table", 1)]
    assert _roles(segs[0]) == [(1, "header")] + [(n, "data") for n in (2, 3, 5, 6, 7, 8)]


def test_records_with_their_right_cells_blank_at_the_end_of_a_table_stay_records():
    grid = [["Name", "Region", "Hours", "Rate"],
            ["Kavya Raghunathan", "Northwind", "40", "50"],
            ["Ravi Kumar", "Contoso", "38", "45"],
            ["Rhea Castellan", "North", "55", "65"],
            ["Dana Whitfield", "East", "35", "60"],
            ["Asha Menon", "West"],
            ["Leo Brandt", "South"]]
    segs = sheets._segments(_rows(grid))
    assert [(s.kind, s.header_row, s.n_rows) for s in segs] == [("table", 1, 6)]
    # a narrower table with column names of its own right under one is still found
    grid = [["Name", "Start", "Rate"], ["Kavya Raghunathan", "2024-05-20", "72.5"], ["Ravi Kumar", "2024-06-03", "65"],
            ["Month", "Hours"], ["2024-05", "160"], ["2024-06", "152"]]
    assert [s.header_row for s in sheets._segments(_rows(grid))] == [1, 4]
