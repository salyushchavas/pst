"""What a result rests on, said by code under it (evidence.py). Made-up files; no AI."""
from __future__ import annotations

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import evidence, workspace
from test_pdf_tables import AMOUNT, invoice, run


@pytest.fixture(scope="module")
def ws(tmp_path_factory) -> workspace.Workspace:
    root = tmp_path_factory.mktemp("evidence")
    m = Mailbox(root)
    others = ("Dana Whitfield", "accounts@bluepeak.test")
    m.mail("Invoice July", "Attached.", date="2026-08-01T10:00:00Z", sender=others, files=[("July.pdf", "pdf", invoice("BP-1", "Ravi Kumar", 160, 50, "07/31/2026"))])
    m.mail("Invoice August", "Attached.", date="2026-09-01T10:00:00Z", sender=others, files=[("August.pdf", "pdf", invoice("BP-2", "Ravi Kumar", 150, 50, "08/31/2026"))])
    m.mail("Roster", "The list.", date="2026-09-05T10:00:00Z", sender=others, files=[("Roster.xlsx", "xlsx", xlsx(sheet("Main", [
        ["Name", "Rate"], ["Ravi Kumar", "50"], ["Lena Moreau", "60"], ["Omar Haddad", "70"]])))])
    m.build()
    got = workspace.Workspace.open(root, "a" * 32)
    yield got
    got.close()


def last(r) -> str:
    return r.text.rsplit("\n", 1)[-1]


def test_rows_say_how_many_documents_they_are_of(ws):
    _rows, r = run(ws, "SELECT file_name, cells, _src FROM pdf_records")
    assert last(r).startswith(evidence.HEAD + "2 lines of 2 PDF files; they came by email from 2026-08-01 to 2026-09-01, the newest \"August.pdf\"")


def test_a_total_that_keeps_no_source_says_it_too(ws):
    rows, r = run(ws, f"SELECT SUM({AMOUNT}) AS total FROM pdf_records")
    assert rows == [[15500.0]] or [tuple(x) for x in rows] == [(15500.0,)]
    assert "2 lines of 2 PDF files" in last(r)


def test_a_count_of_lines_is_not_a_count_of_documents(ws):
    _rows, r = run(ws, "SELECT COUNT(*) AS n FROM sheet_records")
    assert "3 lines of 1 spreadsheet; it came by email on 2026-09-05" in last(r) and "counts lines, not the 1 document they stand in" in last(r)
    _rows, r = run(ws, "SELECT COUNT(DISTINCT file_id) AS n FROM sheet_records")
    assert "counts lines" not in last(r)


def test_nothing_is_said_where_it_cannot_be_told(ws):
    _rows, r = run(ws, "WITH x AS (SELECT cells FROM pdf_records) SELECT COUNT(*) AS n FROM x")
    assert evidence.HEAD not in r.text
    _rows, r = run(ws, "SELECT file_name FROM pdf_records WHERE file_name = 'none.pdf'")
    assert evidence.HEAD not in r.text


def test_ours_and_theirs_are_two_sets(ws):
    """Invoices we sent out and invoices sent to us were added into one total."""
    conn = workspace.indexdb.open_mail(ws.session_dir)
    try:
        assert evidence.label(conn, set()) == "" and evidence.label(conn, {"e:999999"}) == ""
        ids = [r[0] for r in conn.execute("SELECT id FROM items ORDER BY id")]
        one = evidence.label(conn, {f"e:{ids[0]}"})
        assert one.startswith(evidence.HEAD + "1 email; it came by email on 2026-08-01") and evidence.MIXED not in one
    finally:
        conn.close()

    class Conn:                                     # the same emails, one of them ours
        def execute(self, sql, args=()):
            class R:
                def fetchall(self):
                    return [("a", "Ours.pdf", "pdf", "2026-08-01", "sent"), ("b", "Theirs.pdf", "pdf", "2026-09-01", "external")]
            return R()
    said = evidence.label(Conn(), {"s:a:0:0:1", "s:b:0:0:1"})
    assert "1 came" + evidence.MIXED + "1 in emails of others" in said
