"""A row is found however its name is spelled with accents, in a hidden sheet and past the end of the file's text too, and what a word
is said to be written nowhere is written nowhere. A row shown short says what is left out, and where in its sheet it stands. Made-up data."""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import closest, doctext, indexdb, preindex, rowfind

HEAD = ["Name", "Client", "Rate"]


def _open(tmp_path, *files):
    mb = Mailbox(tmp_path / "mb")
    for k, (name, *tabs) in enumerate(files):
        mb.mail("List", "Attached.", date=f"2024-05-{k + 1:02d}T10:00:00Z", files=[(name, "xlsx", xlsx(*tabs))])
    return indexdb.open_mail(mb.build())


def _hidden(tab: dict) -> dict:
    return {**tab, "state": "hidden"}


# ------------------------------------------------------------------------------------------------------ accents
@pytest.mark.parametrize("written, words", [("José Álvarez", ["jose", "alvarez"]), ("Zoé Quimby", ["zoe", "quimby"]), ("Søren Østergård", ["søren", "østergard"]),
                                            ("Müller Straße", ["muller", "strasse"]), ("Łukasz Nowak", ["lukasz", "nowak"])])
@pytest.mark.parametrize("scan", [rowfind.SCAN_ROWS, 0])
def test_a_name_with_accents_is_found_without_them(tmp_path, monkeypatch, written, words, scan):
    monkeypatch.setattr(rowfind, "SCAN_ROWS", scan)
    conn = _open(tmp_path, ("a.xlsx", sheet("Main", [HEAD, ["Ravi Kumar", "Contoso", 60], ["Lena Moreau", "Fabrikam", 70]]),
                            _hidden(sheet("Old", [HEAD, [written, "Bluepeak", 88], ["Omar Haddad", "Contoso", 50]]))))
    assert closest.nowhere(conn, words, True) == []
    assert [r.cells[2] for r in rowfind.find(conn, words)] == ["88"]
    assert rowfind.names(conn, words) == [w for w in words if len(w) >= 4]
    # and the other way round: asked with them, written without
    assert [r.cells[2] for r in rowfind.find(conn, ["ömar", "háddad"])] == ["50"]
    assert closest.nowhere(conn, ["Quillfeather", "Haddád"], True) == ["quillfeather"]
    conn.close()


@pytest.mark.parametrize("scan", [rowfind.SCAN_ROWS, 0])
def test_a_row_past_the_end_of_the_files_text_is_found(tmp_path, monkeypatch, scan):
    monkeypatch.setattr(rowfind, "SCAN_ROWS", scan)
    monkeypatch.setattr(doctext, "MAX_SHEET_ROWS", 50)
    monkeypatch.setattr(preindex.sheets, "MAX_ROWS_PER_SHEET", 1_000_000)
    rows = [[f"Person {k}", f"Client {k % 7}", 40 + k % 30] for k in range(200)] + [["José Zimmerling", "Contoso", 91]]
    mb = Mailbox(tmp_path / "mb")
    mb.mail("List", "Attached.", files=[("long.xlsx", "xlsx", xlsx(sheet("Main", [HEAD, *rows])))])
    conn = indexdb.open_mail(mb.build())
    assert [r.cells[2] for r in rowfind.find(conn, ["zimmerling"])] == ["91"]
    assert closest.nowhere(conn, ["jose", "zimmerling"], True) == [] and rowfind.names(conn, ["zimmerling"]) == ["zimmerling"]
    conn.close()


def test_a_hundred_thousand_rows_are_looked_through_quickly(tmp_path):
    conn = _open(tmp_path, ("a.xlsx", sheet("Main", [HEAD, ["Ravi Kumar", "Contoso", 60]])))
    root = tmp_path / "mb"
    conn.close()
    db = sqlite3.connect(indexdb.db_path(root))
    blob, seg = db.execute("SELECT blob, seg FROM sheet_tables").fetchone()
    db.executemany("INSERT INTO sheet_rows VALUES(?,0,?,?,'data',?,?)", (
        (blob, seg, n, json.dumps([f"Persón {n}" if n % 5 == 0 else f"Person {n}", f"Client {n % 90}", "60"], ensure_ascii=False), str(n))
        for n in range(3, 100_003)))
    db.execute("INSERT INTO sheet_rows VALUES(?,0,?,200000,'data',?,'z')", (blob, seg, json.dumps(["Zoé Quimby", "Bluepeak", "88"], ensure_ascii=False)))
    db.commit()
    db.close()
    conn = indexdb.open_mail(root)
    started = time.process_time()
    assert [r.cells[2] for r in rowfind.find(conn, ["zoe", "quimby"])] == ["88"]
    found = time.process_time() - started
    started = time.process_time()
    assert closest.nowhere(conn, ["zoe", "quillfeather", "brackenridge", "thistlewood"], True) == ["quillfeather", "brackenridge", "thistlewood"]
    nowhere = time.process_time() - started
    assert found < 5 and nowhere < 5, (found, nowhere)         # about 0.3 seconds each on a quiet machine
    conn.close()


# -------------------------------------------------------------------------------------------- what a row shows of itself
def _line(conn, *words) -> tuple[rowfind.Row, str]:
    found = rowfind.find(conn, list(words))
    return found[0], rowfind.lines(found, str, lambda d: d)[0]


def test_a_row_cut_short_says_how_many_columns_are_left_out(tmp_path):
    head = ["Name"] + [f"Measure number {k}" for k in range(1, 42)]
    conn = _open(tmp_path, ("wide.xlsx", sheet("Main", [head, ["Ravi Kumar", *[f"value {k}" for k in range(1, 42)]], ["Lena Moreau", *["x"] * 41]])))
    row, line = _line(conn, "ravi", "kumar")
    shown = line.count("Measure number")
    assert 5 < shown < 41 and f"{41 - shown} more columns of this row are not shown" in line and "row_no 2" in line and "sheet_records" in line
    assert "Measure number 1: value 1;" in line and f"Measure number {shown}: value {shown} […" in line.replace("; […", " […")
    assert not rowfind.whole(row)
    conn.close()


def test_a_cell_cut_short_is_marked_and_a_short_row_is_whole(tmp_path):
    remark = "The rate was agreed by phone and " + "so on and " * 12 + "therefore the approval of the client is open"
    conn = _open(tmp_path, ("n.xlsx", sheet("Main", [["Name", "Remark"], ["Ravi Kumar", remark], ["Lena Moreau", "None"]])))
    row, line = _line(conn, "ravi", "kumar")
    assert "[…]" in line and "approval of the client is open" not in line and "1 long cell of this row is cut" in line and not rowfind.whole(row)
    row, line = _line(conn, "lena", "moreau")
    assert rowfind.whole(row) and "[…" not in line
    conn.close()


def test_the_title_of_a_table_and_the_line_above_a_row_are_shown(tmp_path):
    conn = _open(tmp_path, ("s.xlsx", sheet("Main", [["Active"], HEAD, ["Lena Moreau", "Contoso", 80], ["Priya Nair", "Fabrikam", 81], None, ["Terminated"], HEAD,
                                                     ["Ravi Kumar", "Contoso", 60], ["Kenji Sato", "Contoso", 61]])))
    assert 'under "Terminated"' in _line(conn, "ravi", "kumar")[1] and 'under "Active"' in _line(conn, "lena", "moreau")[1]
    conn.close()
    (tmp_path / "two").mkdir()
    rows = [HEAD, ["Active"], ["Lena Moreau", "Contoso", 80], ["Priya Nair", "Fabrikam", 81], ["Omar Haddad", "Fabrikam", 82], ["Terminated"],
            ["Ravi Kumar", "Contoso", 60], ["Kenji Sato", "Contoso", 61], ["Arjun Mehta", "Contoso", 62]]
    conn = _open(tmp_path / "two", ("s.xlsx", sheet("Main", rows)))
    assert 'below the line "Terminated"' in _line(conn, "kenji", "sato")[1] and 'below the line "Active"' in _line(conn, "priya", "nair")[1]
    conn.close()


def test_the_group_names_of_two_heading_rows_stand_in_the_columns(tmp_path):
    rows = [["Name", "January", None, "February", None], [None, "Hours", "Amount", "Hours", "Amount"], ["Ravi Kumar", 160, 9600, 150, 9000],
            ["Lena Moreau", 120, 8400, 100, 7000]]
    conn = _open(tmp_path, ("g.xlsx", sheet("Main", rows)))
    line = _line(conn, "ravi", "kumar")[1]
    assert "Name: Ravi Kumar; January Hours: 160; January Amount: 9600; February Hours: 150; February Amount: 9000" in line
    conn.close()
