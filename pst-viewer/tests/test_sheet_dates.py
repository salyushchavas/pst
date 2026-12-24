"""Dates whose day and month Excel swapped (typed 07/01/2025 on a day-first computer, held as 7 January) are found by
their marks and put right when a mailbox is prepared; right dates are never touched. And the spreadsheet rows that hold
what a search asks for stand beside the emails it finds. Made-up mailbox, no AI."""
from __future__ import annotations

import json
import sqlite3

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import askagent, indexdb, rowfind, sheetdates

pytestmark = pytest.mark.agent

HEAD = ["S No", "Name", "Skill", "Partner", "Start", "Rate"]


def _tab(name, *rows):
    return sheet(name, [HEAD, *([str(k + 1), *r] for k, r in enumerate(rows))])


# typed month first on a day-first computer: a day of 12 or less became a swapped date cell, the others stayed text
JULY = _tab("July", ["Ravi Kumar", "Weaving looms", "Northwind", "2025-01-07", "61.5"],
            ["Priya Nair", "Glass blowing", "Bluepeak", "06/25/2025", "70"],
            ["Omar Haddad", "Bell casting", "Contoso", "07/14/2025", "55"],
            ["Lena Moreau", "Kite making", "Fabrikam", "2025-10-07", "58"],
            ["Kenji Sato", "Map drawing", "Northwind", "07/15/2025", "64"],
            ["Rhea Castellan", "Sail sewing", "Bluepeak", "2025-08-07", "52"])
# right dates, some after the 12th
RIGHT = _tab("Early", ["Dana Whitfield", "Rope walking", "Contoso", "2025-03-10", "40"],
             ["Arjun Mehta", "Boat building", "Bluepeak", "2025-01-22", "44"],
             ["Ines Tanaka", "Lens grinding", "Fabrikam", "02/27/2025", "47"])
# a list pasted together from both: only the same record is put right
ALL = _tab("All", ["Dana Whitfield", "Rope walking", "Contoso", "2025-03-10", "40"],
           ["Arjun Mehta", "Boat building", "Bluepeak", "2025-01-22", "44"],
           ["Ravi Kumar", "Weaving looms", "Northwind", "2025-01-07", "61.5"],
           ["Priya Nair", "Glass blowing", "Bluepeak", "06/25/2025", "70"],
           ["Somebody Else", "Clock mending", "Contoso", "2025-01-07", "30"])


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("dates") / "mb")
    mb.mail("Start list", "Attached.", date="2025-08-01T10:00:00Z", files=[("starts.xlsx", "xlsx", xlsx(RIGHT, JULY, ALL))])
    mb.mail("Start list again", "Attached, newer.", date="2025-09-01T10:00:00Z", files=[("starts2.xlsx", "xlsx", xlsx(JULY))])
    mb.mail("About Ravi Kumar", "Ravi Kumar asked for a day off.", date="2025-08-05T10:00:00Z")
    return mb.build()


@pytest.fixture()
def conn(built):
    c = indexdb.open_mail(built)
    yield c
    c.close()


def _start(conn, name, tab):
    out = set()
    for r in conn.execute("SELECT r.cells FROM ix.sheet_rows r JOIN ix.sheet_tabs b USING(blob, tab) WHERE b.name = ?", (tab,)):
        cells = json.loads(r[0])
        if name in cells:
            out.add(cells[4])
    return out


def test_swapped_dates_are_put_right_and_every_change_is_kept(conn):
    assert _start(conn, "Ravi Kumar", "July") == {"2025-07-01"} and _start(conn, "Lena Moreau", "July") == {"2025-07-10"}
    assert _start(conn, "Priya Nair", "July") == {"06/25/2025"}          # as typed
    kept = {(r[0], r[1]) for r in conn.execute("SELECT was, now FROM ix.sheet_dates")}
    assert kept == {("2025-01-07", "2025-07-01"), ("2025-10-07", "2025-07-10"), ("2025-08-07", "2025-07-08")}


def test_right_dates_stay_and_a_pasted_list_is_put_right_only_for_the_same_record(conn):
    assert _start(conn, "Dana Whitfield", "Early") == _start(conn, "Dana Whitfield", "All") == {"2025-03-10"}
    assert _start(conn, "Ravi Kumar", "All") == {"2025-07-01"}
    assert _start(conn, "Somebody Else", "All") == {"2025-01-07"}        # another person of that date: not known, not touched


def test_the_files_text_and_the_search_say_the_same_date_and_the_ai_is_told_once(conn):
    text = conn.execute("SELECT text FROM ix.att_text WHERE filename = 'starts2.xlsx'").fetchone()[0]
    assert "2025-07-01" in text and "2025-01-07" not in text
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    out = box.run(askagent._normal({"step": "search", "query": "Ravi Kumar"}))
    assert "Start: 2025-07-01" in out and "swapped" in " ".join(box.app)
    box.run(askagent._normal({"step": "search", "query": "Ravi Kumar weaving"}))
    assert "swapped" not in " ".join(box.app)


@pytest.mark.parametrize("cells, texts", [
    (["2025-01-07"], ["07/14/2025", "07/15/2025"]),                     # too few marks to tell from chance
    (["2025-01-07", "2025-02-09", "2025-03-04", "2025-01-22"], ["07/14/2025", "07/15/2025", "07/16/2025"]),   # a 22nd
    (["2025-01-07", "2025-02-07", "2025-03-07"], ["07/14/2025", "07/09/2025", "07/15/2025"]),       # a text that is both
    (["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-08"], ["01/14/2025", "01/15/2025"]),     # right: near each other
])
def test_a_column_without_all_the_marks_is_never_touched(cells, texts):
    c = sqlite3.connect(":memory:")
    c.executescript(indexdb.SCHEMA)
    c.execute("INSERT INTO sheet_tables(blob, tab, seg, kind, header) VALUES('b', 0, 0, 'table', '[\"Name\",\"Start\"]')")
    for n, v in enumerate([*cells, *texts]):
        c.execute("INSERT INTO sheet_rows VALUES('b', 0, 0, ?, 'data', ?, '')", (n, json.dumps([f"Person {n} abc", v])))
    assert sheetdates.put_right(c) == 0 and c.execute("SELECT COUNT(*) FROM sheet_dates").fetchone()[0] == 0


def test_day_first_dates_typed_on_a_month_first_computer_are_told_too():
    c = sqlite3.connect(":memory:")
    c.executescript(indexdb.SCHEMA)
    c.execute("INSERT INTO sheet_tables(blob, tab, seg, kind, header) VALUES('b', 0, 0, 'table', '[\"Item\",\"Paid\"]')")
    for n, v in enumerate(["2026-08-04", "2026-06-04", "2026-09-04", "16/04/2026", "15/04/2026", "24/04/2026"]):
        c.execute("INSERT INTO sheet_rows VALUES('b', 0, 0, ?, 'data', ?, '')", (n, json.dumps([f"Thing {n} abc", v])))
    assert sheetdates.put_right(c) == 3
    assert {r[0] for r in c.execute("SELECT now FROM sheet_dates")} == {"2026-04-08", "2026-04-06", "2026-04-09"}


# ------------------------------------------------------------------------------------- the rows that hold it
def test_a_search_shows_the_rows_that_hold_it_from_the_newest_file(conn):
    found = rowfind.find(conn, ["ravi", "kumar", "rate"])
    assert found[0].cells[1] == "Ravi Kumar" and found[0].file == "starts2.xlsx" and found[0].older == 2
    line = rowfind.lines(found, lambda s: s, lambda d: d)[0]
    assert "Name: Ravi Kumar" in line and "Partner: Northwind" in line and "Rate: 61.5" in line and "row 2" in line


def test_words_no_row_holds_or_too_many_hold_show_none(conn, monkeypatch):
    assert rowfind.find(conn, ["lighthouse"]) == [] and rowfind.find(conn, []) == []
    monkeypatch.setattr(rowfind, "MAX_HELD", 1)
    assert rowfind.find(conn, ["2025"]) == []


def test_a_large_mailbox_finds_the_same_rows_through_the_files_text_index(conn, monkeypatch):
    whole = [(r.att, r.row_no) for r in rowfind.find(conn, ["ravi", "kumar"])]
    monkeypatch.setattr(rowfind, "SCAN_ROWS", 0)
    assert whole and [(r.att, r.row_no) for r in rowfind.find(conn, ["ravi", "kumar"])] == whole


def test_the_free_plan_is_not_given_rows(conn):
    box = askagent.Mailbox(conn, askagent.sizes(False, 8_000, 1_000))
    assert "Spreadsheet rows" not in box.run(askagent._normal({"step": "search", "query": "Ravi Kumar"}))
