"""SQL that names a spreadsheet file reads that file whole (filerows, the file_records view): a monthly roster repeats most
of its rows, and sheet_records keeps each row once, under the newest file. Made-up rosters, no AI, no cost."""
from __future__ import annotations

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import filerows, workspace

HEAD = ["Name", "Status", "Amount"]
RAVI, PRIYA = ["Ravi Kumar", "Active", "$1,200"], ["Priya Nair", "Active", "$900"]
OMAR, LENA = ["Omar Haddad", "Left", "$700"], ["Lena Moreau", "Active", "$1,000"]
N = "cell(cells, header, 'Name')"


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("files") / "mb")
    for day, name, rows in (("2024-03-31", "Roster_March.xlsx", [RAVI, PRIYA, OMAR]),
                            ("2024-04-30", "Roster_April.xlsx", [RAVI, PRIYA, LENA, LENA]),
                            ("2024-05-31", "Roster_May.xlsx", [RAVI, PRIYA, OMAR, LENA])):
        mb.mail(name[:-5].replace("_", " "), "See the file.", date=f"{day}T10:00:00Z",
                files=[(name, "xlsx", xlsx(sheet("Main", [HEAD, *rows])))])
    return workspace.Workspace(mb.build(), "filerecs01")


def _rows(ws, sql):
    r = workspace.run_sql(ws, sql, preview_rows=50)
    assert r.ok, r.text
    return [tuple(x) for x in r.preview], r


def _id(ws, name):
    return _rows(ws, f"SELECT DISTINCT file_id FROM sheet_tables WHERE file_name = '{name}'")[0][0][0]


def test_two_files_compared_are_each_read_whole(ws):
    for view in ("sheet_records", "file_records"):
        got, r = _rows(ws, f"SELECT {N} n FROM {view} WHERE file_name = 'Roster_April.xlsx' EXCEPT "
                           f"SELECT {N} FROM {view} WHERE file_name = 'Roster_March.xlsx'")
        assert got == [("Lena Moreau",)]
        assert (filerows.NOTE in r.notes) == (view == "sheet_records")       # said when the app read it so
        got, _ = _rows(ws, f"SELECT {N} n FROM {view} s WHERE s.file_name LIKE '%march%' AND {N} NOT IN "
                           f"(SELECT {N} FROM {view} x WHERE x.file_name LIKE '%april%')")
        assert got == [("Omar Haddad",)]


def test_one_file_is_counted_as_it_stands(ws):
    march = _id(ws, "Roster_March.xlsx")
    for where in ("file_name = 'Roster_March.xlsx'", "lower(file_name) = 'roster_march.xlsx'", f"file_id = '{march}'",
                  f"file_id IN ('{march}')", "file_name LIKE '%March%'", "sheet_records.file_name = 'Roster_March.xlsx'",
                  "file_name LIKE 'Roster%' AND file_name LIKE '%March%'",
                  "file_id = (SELECT file_id FROM files WHERE name LIKE '%March%')",
                  "file_id IN (SELECT file_id FROM files WHERE lower(name) LIKE '%march%')"):
        got, _ = _rows(ws, f"SELECT COUNT(*) FROM sheet_records WHERE {where} AND {N} <> 'File_name = ''x'''")
        assert got == [("3",)], where


def test_a_file_picked_through_another_table_is_read_whole_too(ws):
    for sql in ("SELECT COUNT(*) FROM sheet_records s JOIN files f ON f.file_id = s.file_id WHERE f.name LIKE '%March%'",
                "SELECT COUNT(*) FROM files JOIN sheet_records s USING (file_id) WHERE files.name = 'Roster_March.xlsx'",
                "WITH m AS (SELECT file_id FROM files WHERE name LIKE '%March%') SELECT COUNT(*) FROM sheet_records WHERE "
                "file_id = (SELECT file_id FROM m)"):
        assert _rows(ws, sql)[0] == [("3",)], sql
    # a column "name" of the rows' own, or of a table not joined by the file, picks no file
    got, r = _rows(ws, f"SELECT COUNT(*) FROM (SELECT {N} AS name FROM sheet_records) WHERE name LIKE '%Kumar%'")
    assert got == [("1",)] and filerows.NOTE not in r.notes


def test_files_are_kept_apart_where_the_query_keeps_them_apart(ws):
    got, _ = _rows(ws, "SELECT file_name, COUNT(*) FROM sheet_records GROUP BY file_name ORDER BY 1")
    assert got == [("Roster_April.xlsx", "4"), ("Roster_March.xlsx", "3"), ("Roster_May.xlsx", "4")]
    a, b = _id(ws, "Roster_March.xlsx"), _id(ws, "Roster_April.xlsx")
    got, _ = _rows(ws, f"SELECT file_id, {N} n FROM sheet_records WHERE file_id IN ('{a}', '{b}')")
    assert len(got) == 7


def test_several_files_together_hold_each_row_once_among_them(ws):
    """March and April, not May: a row May repeats is theirs too, and is counted once."""
    got, _ = _rows(ws, f"SELECT {N} n, copies FROM sheet_records WHERE file_name LIKE '%March%' OR file_name LIKE '%April%' "
                       "ORDER BY n")
    assert [n for n, _c in got] == ["Lena Moreau", "Lena Moreau", "Omar Haddad", "Priya Nair", "Ravi Kumar"]
    got, _ = _rows(ws, "SELECT SUM(num(cell(cells, header, 'Amount'))) FROM sheet_records r WHERE r.file_name LIKE 'Roster%'")
    assert float(got[0][0]) == 1200 + 900 + 700 + 1000 + 1000


def test_the_whole_dataset_and_files_left_out_are_as_before(ws):
    everything = "SELECT COUNT(*) FROM sheet_records"
    got, r = _rows(ws, everything)
    assert got == [("5",)] and filerows.NOTE not in r.notes
    for sql in (everything, "SELECT COUNT(*) FROM sheet_records WHERE file_name <> 'Roster_May.xlsx'",
                "SELECT COUNT(*) FROM sheet_records WHERE file_name NOT LIKE '%May%'",
                "SELECT 'sheet_records WHERE file_name = ''Roster_May.xlsx''' FROM emails",
                "SELECT COUNT(*) FROM sheet_records s JOIN files f ON s.file_id = f.file_id -- file_name = 'x'"):
        conn, _v = workspace.open_query_connection(ws, workspace._Guard(1e12, None))
        try:
            assert filerows.read_whole(conn, sql) == (sql, ""), sql
        finally:
            conn.close()


def test_each_table_of_a_join_is_kept_to_its_own_files(ws):
    got, _ = _rows(ws, f"SELECT cell(a.cells, a.header, 'Name') n FROM sheet_records a JOIN sheet_records b ON "
                       "cell(a.cells, a.header, 'Name') = cell(b.cells, b.header, 'Name') "
                       "WHERE a.file_name = 'Roster_March.xlsx' AND b.file_name = 'Roster_April.xlsx' ORDER BY n")
    assert got == [("Priya Nair",), ("Ravi Kumar",)]
    got, _ = _rows(ws, f"WITH m AS (SELECT {N} n FROM sheet_records WHERE file_name = 'Roster_March.xlsx'), "
                       f"a AS (SELECT {N} n FROM sheet_records WHERE file_name = 'Roster_April.xlsx') "
                       "SELECT n FROM m WHERE n NOT IN (SELECT n FROM a)")
    assert got == [("Omar Haddad",)]


def test_a_count_over_one_file_is_not_sent_to_the_table_that_would_be_wrong(ws):
    one = _rows(ws, "SELECT COUNT(*) FROM sheet_rows WHERE role = 'data' AND file_name = 'Roster_March.xlsx'")[1]
    every = _rows(ws, "SELECT COUNT(*) FROM sheet_rows WHERE role = 'data'")[1]
    assert "WARNING" not in one.text and "more than one file" in every.text


def test_the_examples_the_ai_is_given_work_as_they_stand(ws):
    text = ws.schema_text()
    want = {0: [("Lena Moreau", 2000.0, "2"), ("Priya Nair", 900.0, "1"), ("Ravi Kumar", 1200.0, "1")],      # one file: no other sheet's rows
            1: [("Lena Moreau", "Active"), ("Omar Haddad", "Left"), ("Priya Nair", "Active"), ("Ravi Kumar", "Active")]}
    assert len(workspace.SQL_EXAMPLES) == len(want)
    for k, (_what, sql) in enumerate(workspace.SQL_EXAMPLES):
        assert sql in text
        got, _ = _rows(ws, sql.replace("1234", f"'{_id(ws, 'Roster_April.xlsx')}'"))
        assert sorted((r[0], float(r[1]), r[2]) if k == 0 else tuple(r[:2]) for r in got) == want[k]


def test_a_total_says_which_sheets_it_adds_up(ws):
    """Asked for a vendor's invoices, the AI added the Amount column of another sheet and called it the invoices."""
    _got, r = _rows(ws, "SELECT sum(num(cell(cells, header, 'Amount'))) t FROM sheet_records WHERE cell(cells, header, 'Status') = 'Active'")
    assert "What this adds up: 4 rows of 2 sheets:\n- Roster_May.xlsx, sheet Main: 3 rows, such as Name: " in r.text
    assert "such as Name: " in r.text and "Status: Active; Amount: $" in r.text and workspace.ADDED_NOTE in r.notes
    _got, r = _rows(ws, "SELECT coalesce(sum(num(cell(cells, header, 'Amount'))), 0) t FROM file_records GROUP BY file_name ORDER BY 1 LIMIT 1")
    assert "11 rows of 3 sheets" in r.text
    for q in ("SELECT count(*) FROM sheet_records", "SELECT 'sum' FROM sheet_records", "SELECT sum(1) FROM files",
              "WITH a AS (SELECT 1 x) SELECT sum(x) FROM a", "SELECT sum(1) FROM sheet_records UNION SELECT 1"):
        assert "What this adds up" not in _rows(ws, q)[1].text, q
