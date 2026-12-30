"""A result's rows keep their emails also where the query forgot to ask for them: 11 of 26 real queries had. Made-up mailbox, no AI, no cost."""
from __future__ import annotations

import pytest

from pstviewer import workspace

from collect_mailbox import sheet
from test_ask_sql_totals import CELL, OMAR, _sql, _work

pytestmark = pytest.mark.agent
STAFF = ("Staff.xlsx", sheet("Main", [["Name", "Team", "Rate"], ["Lena Moreau", "Red", 50], ["Kenji Sato", "Blue", 60], ["Priya Nair", "Red", 70]]))
NAME, TEAM, RATE = CELL.format("Name"), CELL.format("Team"), CELL.format("Rate")


@pytest.mark.parametrize("query,rows,sources", [
    (f"SELECT {NAME} AS n FROM sheet_records", 3, 1),
    (f"SELECT {NAME} AS n FROM sheet_records WHERE {TEAM} = 'Red' ORDER BY 1 LIMIT 5;", 2, 1),
    (f"SELECT {TEAM} AS t, count(*) AS n FROM sheet_records GROUP BY t HAVING n > 1 ORDER BY n DESC", 1, 2),
    (f"SELECT {NAME} AS n, sum(num({RATE})) OVER () AS total FROM sheet_records", 3, 1),
    (f"SELECT {NAME} AS n, max(num({RATE}), 55) AS m FROM sheet_records s", 3, 1),
    ("SELECT subject, date FROM emails", 2, 1),
    (f"SELECT e.subject, {CELL.format('Name').replace('cells, header', 's.cells, s.header')} AS n FROM emails e JOIN sheet_records s ON e.id = 1", 3, 2),
    (f"WITH red AS (SELECT {NAME} AS n FROM sheet_records WHERE {TEAM} = 'Red') SELECT n FROM red", 2, 0),       # as it was: said, not guessed
    (f"SELECT DISTINCT {TEAM} AS t FROM sheet_records", 2, 0),
    ("SELECT sender_email, count(*) AS n FROM emails GROUP BY sender_email", 2, 0),
    (f"SELECT count(*) AS n FROM sheet_records WHERE {TEAM} = 'Red'", 1, 0),
    (f"SELECT max(num({RATE})) AS m, {NAME} AS n FROM sheet_records", 1, 0),
])
def test_the_rows_keep_their_sources(tmp_path, query, rows, sources):
    work = _work(tmp_path, [STAFF], [(OMAR, "One")])
    out, _ = _sql(work, query)
    got = list(work.ws.iter_rows("result"))
    assert len(got) == rows and {len(r.src) for r in got} == {sources}, out
    assert "_src" not in work.ws.info("result").columns


def test_the_query_and_its_result_are_otherwise_the_same(tmp_path):
    work = _work(tmp_path, [STAFF])
    query = f"SELECT {NAME} AS n, {RATE} AS r FROM sheet_records WHERE num({RATE}) > 55 -- the dear ones"
    _sql(work, query)
    assert [r.values for r in work.ws.iter_rows("result")] == [["Kenji Sato", "60"], ["Priya Nair", "70"]]
    assert workspace._with_sources(work.ws.conn, "SELECT 1") == "SELECT 1" and workspace._with_sources(work.ws.conn, "PRAGMA x") == "PRAGMA x"


HEAD = ["Name", "Start", "Sent on"]
YEAR = ("Starts 2025.xlsx", sheet("May2025", [HEAD, ["Lena Moreau", "06/09/2025", "2025-05-30"], ["Kenji Sato", "2025-06-16", "2025-05-30"], ["Omar Haddad", "05/05/2025", "2025-05-30"]]),
        sheet("June2025", [HEAD, ["Priya Nair", "06/23/2025", "2025-06-30"]]), sheet("Notes", [["What", "Day"], ["Party", "2025-06-20"]]))


@pytest.mark.parametrize("where, told", [("sheet LIKE '%June%'", True), ("lower(sheet) LIKE '%june%'", True), ("s.sheet = 'June2025'", True), ("sheet IN ('June2025')", True),
                                         (f"iso_month({CELL.format('Start')}) = '2025-06'", False), ("sheet LIKE '%2025%'", False), ("sheet = 'Notes'", False)])
def test_a_sheet_named_for_a_month_does_not_hold_all_of_that_month(tmp_path, where, told):
    """Four of twelve who started in two months stood in the sheets of the months before."""
    _, notes = _sql(_work(tmp_path, [YEAR]), f"SELECT {CELL.format('Name')} AS n FROM sheet_records s WHERE {where}")
    assert ('"Start" in "May2025" (2 rows). A sheet is named' in notes) is told, notes
    assert told or "takes the period from a sheet's name" not in notes


def test_nothing_is_said_where_each_sheet_holds_its_own_month(tmp_path):
    own = ("Hours.xlsx", sheet("May2025", [["Name", "Day"], ["Lena Moreau", "05/09/2025"]]), sheet("June2025", [["Name", "Day"], ["Lena Moreau", "06/09/2025"]]))
    assert "period from a sheet" not in _sql(_work(tmp_path, [own]), "SELECT cells FROM sheet_records WHERE sheet = 'June2025'")[1]
