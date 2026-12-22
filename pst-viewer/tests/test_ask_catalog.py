"""The data catalog in every full-tools request (the spreadsheet tables' file names and columns), and the turn to
another way after a repeated call. Made-up mailbox; no AI, no network."""
from __future__ import annotations

from datetime import date

from pstviewer import askagent, indexdb

from collect_mailbox import Mailbox, email_of, person, sheet, xlsx


def _box(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    head = ["S No", "Order State", "Customer Name", "Region", "Unit Price"]
    rows = [[i + 1, "Shipped" if i % 2 else "Open", person(i), "Contoso", f"${60 + i}/hr"] for i in range(30)]
    mb.mail("Monthly sheet", "attached", files=[("Northwind Orders.xlsx", "xlsx",
                                                 xlsx(sheet("August", [head, *rows])))])
    mb.mail("Hours", "attached", files=[("hours.xlsx", "xlsx", xlsx(sheet("Week", [["Date", "Hours"], ["2024-01-02", 8]])))])
    root = mb.build()
    conn = indexdb.open_mail(root)
    size = askagent.sizes(True, 16000, 4000, tpm=250000)
    return askagent.Mailbox(conn, size, tz_min=0, cpt=3.2), conn


def test_the_catalog_names_each_layout_with_a_file_and_its_columns_largest_first(tmp_path):
    box, conn = _box(tmp_path)
    try:
        cat = box.catalog()
    finally:
        conn.close()
    lines = cat.splitlines()
    assert lines[0].startswith("- 1 file(s), 1 table(s), 30 rows")
    assert 'file_name "Northwind Orders.xlsx", sheet "August"' in lines[0]
    assert "Customer Name, Region, Unit Price" in lines[0]
    assert any("hours.xlsx" in ln for ln in lines[1:])
    assert person(3) not in cat                     # columns and names of files only, never a cell value


def test_the_catalog_is_cut_with_a_line_saying_more_exist(tmp_path):
    box, conn = _box(tmp_path)
    try:
        cat = box.catalog(limit_chars=150)
    finally:
        conn.close()
    assert cat.splitlines()[-1].startswith("- … ") and "sql over sheet_tables" in cat


def test_head_shows_the_catalog_only_with_the_workspace_tools():
    stats = {"n_items": 10}
    with_tools = askagent.head("q", date(2024, 1, 1), "", stats, views="- sheet_tables: …", catalog="- 1 file(s)")
    lookup = askagent.head("q", date(2024, 1, 1), "", stats, catalog="- 1 file(s)")
    assert "Spreadsheet tables (largest first" in with_tools and "- 1 file(s)" in with_tools
    assert "Spreadsheet tables" not in lookup


def test_a_call_repeated_again_turns_the_ai_to_another_way():
    assert askagent.REPEAT_TEXT.startswith("Already done above")
    again = askagent.REPEAT_AGAIN.format(n=3)
    assert "3 repeats" in again and "other words" in again and "sheet_tables" in again
