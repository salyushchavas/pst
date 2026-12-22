"""The spreadsheet formats read besides .xlsx and csv: .xls (xlrd), .xlsb and OpenDocument (.ods/.fods, read with
the standard library). Each is read by sheets.read (the index's rows) and by doctext (att_text), dates as dates,
hidden sheets kept apart, and every limit reported in a status, never quietly. Made-up data only: the files are
written byte by byte by sheet_files.py."""
from __future__ import annotations

import zipfile
from datetime import date, datetime
from io import BytesIO

import pytest

import sheet_files as sf
from pstviewer import docworker, doctext, sheets
from test_sheets import make_xlsx

HEADER = ["Name", "Start", "Rate", "Active", "Seen"]
TABS = [
    {"name": "Roster", "rows": [HEADER,
                                ["Kavya Raghunathan", date(2024, 5, 20), 72.5, True, datetime(2024, 5, 21, 9, 30)],
                                None,                                           # a blank row: row numbers jump
                                ["Ravi Kumar", date(2024, 6, 3), 65, False, None]]},
    {"name": "Closed", "rows": [["Name", "Client"], ["Rhea Castellan", "Fabrikam"]], "state": "hidden"},
    {"name": "June 2024", "rows": [["Name", "Client"], ["Dana Whitfield", "Contoso"]]},
]
ROSTER_ROWS = [(2, ["Kavya Raghunathan", "2024-05-20", "72.5", "TRUE", "2024-05-21 09:30"]),
               (4, ["Ravi Kumar", "2024-06-03", "65", "FALSE"])]


def _write(tmp_path, name: str, data: bytes):
    f = tmp_path / name
    f.write_bytes(data)
    return f


def _book(tmp_path, name: str, data: bytes) -> sheets.Workbook:
    return sheets.read(_write(tmp_path, name, data), name.rsplit(".", 1)[-1])


def _text(tmp_path, name: str, data: bytes, limit: int = 100_000) -> doctext.DocResult:
    return doctext.extract(_write(tmp_path, name, data), name.rsplit(".", 1)[-1], limit=limit, pdf_pages=1)


MAKERS = {
    "xls": lambda tabs, **kw: sf.make_xls(tabs, **kw),
    "xlsb": lambda tabs, **kw: sf.make_xlsb(tabs, **kw),
    "ods": lambda tabs, **kw: sf.make_ods(tabs),
    "fods": lambda tabs, **kw: sf.make_fods(tabs),
}


# ---------------------------------------------------------------------------------------------- every format
@pytest.mark.parametrize("ext", list(MAKERS))
def test_each_format_reads_every_tab_row_date_and_hidden_flag(tmp_path, ext):
    book = _book(tmp_path, f"roster.{ext}", MAKERS[ext](TABS))
    assert book.status == "ok" and book.n_tabs == 3
    roster, closed, june = book.tabs
    assert (roster.name, roster.index, roster.hidden, roster.header_row, roster.header) == ("Roster", 0, False, 1,
                                                                                           HEADER)
    assert roster.rows == ROSTER_ROWS
    assert (closed.name, closed.hidden, closed.rows) == ("Closed", True, [(2, ["Rhea Castellan", "Fabrikam"])])
    assert (june.name, june.index, june.rows) == ("June 2024", 2, [(2, ["Dana Whitfield", "Contoso"])])
    assert book.n_rows == 4


@pytest.mark.parametrize("ext", list(MAKERS))
def test_each_format_has_text_for_search_and_the_ai(tmp_path, ext):
    r = _text(tmp_path, f"roster.{ext}", MAKERS[ext](TABS))
    assert r.status == "ok"
    # the roster's blank row 3 is an empty line (deliberate since the stage 1 verifier fixes: a blank row is where
    # one table of a sheet may end, and units' tracker lines split tables there as the index does)
    assert r.text.split("\n") == [
        "[Sheet: Roster]", "Name | Start | Rate | Active | Seen",
        "Kavya Raghunathan | 2024-05-20 | 72.5 | TRUE | 2024-05-21 09:30", "", "Ravi Kumar | 2024-06-03 | 65 | FALSE",
        "[Sheet: June 2024]", "Name | Client", "Dana Whitfield | Contoso"]
    assert r.hidden_text                                    # the hidden sheet is left out of the text, and said so
    assert ext in doctext.READABLE and ext in sheets.EXTS


@pytest.mark.parametrize("ext", list(MAKERS))
def test_each_format_stops_at_the_character_limit_and_says_so(tmp_path, ext):
    rows = [["Name", "Client"]] + [[f"Person {i}", "Northwind"] for i in range(200)]
    r = _text(tmp_path, f"long.{ext}", MAKERS[ext]([{"name": "S", "rows": rows}]), limit=500)
    assert r.status == "truncated" and 400 <= len(r.text) <= 700


@pytest.mark.parametrize("ext", ["xls", "xlsb", "ods"])
def test_each_format_caps_rows_per_sheet_and_reports_it(tmp_path, monkeypatch, ext):
    monkeypatch.setattr(sheets, "MAX_ROWS_PER_SHEET", 3)
    rows = [["Name", "Client"]] + [[f"Person {i}", "Northwind"] for i in range(10)]
    book = _book(tmp_path, f"long.{ext}", MAKERS[ext]([{"name": "S", "rows": rows}, {"name": "T", "rows": rows[:2]}]))
    first, second = book.tabs
    # the 8 rows past the cap are counted and named in the note (F1)
    assert (first.status, first.note, len(first.rows)) == ("truncated", "rows:8", 2)
    assert (second.status, second.rows) == ("ok", [(2, ["Person 0", "Northwind"])])
    assert book.status == "truncated"


@pytest.mark.parametrize("ext", ["xls", "xlsb"])
def test_dates_in_the_1904_system_and_custom_date_formats(tmp_path, ext):
    tabs = [{"name": "S", "rows": [["Name", "Start", "End"],
                                   ["Kavya Raghunathan", date(2024, 5, 20), {"custom": date(2024, 7, 31)}]]}]
    for date1904 in (False, True):
        book = _book(tmp_path, f"d{int(date1904)}.{ext}", MAKERS[ext](tabs, date1904=date1904))
        assert book.tabs[0].rows == [(2, ["Kavya Raghunathan", "2024-05-20", "2024-07-31"])], date1904


# ---------------------------------------------------------------------------------------------- .xls
def test_xls_errors_inline_strings_and_numbers(tmp_path):
    rows = [["Name", "Hours", "Rate", "Note"],
            [{"label": "Rhea Castellan"}, 40, 1234567.25, {"error": 7}],
            ["Ravi Kumar", -3, 1e21, "ok"]]
    tab = _book(tmp_path, "n.xls", sf.make_xls([{"name": "S", "rows": rows}])).tabs[0]
    assert tab.rows == [(2, ["Rhea Castellan", "40", "1234567.25", "#DIV/0!"]), (3, ["Ravi Kumar", "-3", "1e+21", "ok"])]


def test_a_password_protected_xls_is_locked(tmp_path):
    data = sf.make_xls(TABS, encrypted=True)
    assert _book(tmp_path, "p.xls", data).status == "locked"
    r = _text(tmp_path, "p.xls", data)
    assert (r.status, r.note) == ("locked", "password")


def test_an_encrypted_office_file_is_locked_whatever_its_name(tmp_path):
    data = sf.ole({"EncryptionInfo": b"\x04\x00\x04\x00" + b"\0" * 100, "EncryptedPackage": b"\0" * 600})
    for name in ("e.xlsx", "e.xls", "e.xlsb"):
        assert _book(tmp_path, name, data).status == "locked", name
    assert _text(tmp_path, "e.xlsx", data).status == "locked"


def test_an_xls_with_a_book_stream_or_a_damaged_sheet(tmp_path):
    assert _book(tmp_path, "b.xls", sf.make_xls(TABS[:1], stream="Book")).tabs[0].rows == ROSTER_ROWS
    good = sf.make_xls([{"name": "S", "rows": [["Name"], ["Kavya Raghunathan"]]}])
    cut = good[:512 * 2] + b"\0" * (len(good) - 512 * 2)       # the Workbook stream's bytes zeroed
    assert _book(tmp_path, "z.xls", cut).status in ("failed", "empty")
    assert _book(tmp_path, "z.xls", cut).status != "ok"


# ---------------------------------------------------------------------------------------------- what the bytes say
def test_a_file_is_read_as_what_its_bytes_say(tmp_path):
    xlsx = make_xlsx([{"name": "S", "rows": [["Name", "Client"], ["Kavya Raghunathan", "Northwind"]]}])
    assert _book(tmp_path, "really_xlsx.xls", xlsx).tabs[0].rows == [(2, ["Kavya Raghunathan", "Northwind"])]
    assert "Kavya Raghunathan | Northwind" in _text(tmp_path, "really_xlsx.xls", xlsx).text
    xls = sf.make_xls([{"name": "S", "rows": [["Name"], ["Ravi Kumar"]]}])
    assert _book(tmp_path, "really_xls.xlsx", xls).tabs[0].rows == [(2, ["Ravi Kumar"])]
    assert "Ravi Kumar" in _text(tmp_path, "really_xls.xlsx", xls).text
    csv_text = b"Name\tClient\nDana Whitfield\tBluepeak\n"
    assert _book(tmp_path, "export.xls", csv_text).tabs[0].rows == [(2, ["Dana Whitfield", "Bluepeak"])]
    page = b"<html><body><table><tr><td>Name</td></tr></table></body></html>"
    assert _book(tmp_path, "page.xls", page).status == "unsupported"
    assert sheets.sniff(_write(tmp_path, "w.xlsx", xlsx), "xlsx") == "xlsx"
    assert sheets.sniff(_write(tmp_path, "w.xlsb", sf.make_xlsb(TABS)), "xlsx") == "xlsb"
    assert sheets.sniff(_write(tmp_path, "w.ods", sf.make_ods(TABS)), "xlsx") == "ods"


def test_the_text_and_the_index_read_a_misnamed_file_the_same_way(tmp_path):
    """Stage 1 verifier S4: an OpenDocument file named .xlsx had its rows in the index but doctext called it
    empty, and csv text named .xlsx/.ods/.xlsb failed in both. Both readers now go by sniff."""
    want = [(2, ["Kavya Raghunathan", "Northwind"])]
    ods = sf.make_ods([{"name": "S", "rows": [["Name", "Client"], ["Kavya Raghunathan", "Northwind"]]}])
    assert _book(tmp_path, "really_ods.xlsx", ods).tabs[0].rows == want
    r = _text(tmp_path, "really_ods.xlsx", ods)
    assert r.status == "ok" and "Kavya Raghunathan | Northwind" in r.text
    for ext in ("xlsx", "ods", "xlsb"):
        csv_text = b"Name,Client\nKavya Raghunathan,Northwind\n"
        assert sheets.sniff(_write(tmp_path, f"export.{ext}", csv_text), ext) == "csv", ext
        assert _book(tmp_path, f"export.{ext}", csv_text).tabs[0].rows == want, ext
        r = _text(tmp_path, f"export.{ext}", csv_text)
        assert (r.status, r.text) == ("ok", "Name | Client\nKavya Raghunathan | Northwind"), ext
    locked = sf.ole({"EncryptedPackage": b"\x00" * 64})
    assert _book(tmp_path, "locked.xlsx", locked).status == "locked"
    assert (_text(tmp_path, "locked.xlsx", locked).status, _text(tmp_path, "locked.xlsx", locked).note) == \
        ("locked", "password")


def test_garbage_and_missing_files_fail_with_a_status(tmp_path):
    for ext in ("xls", "xlsb", "ods", "fods"):
        assert _book(tmp_path, f"g.{ext}", b"\x00\x01garbage" * 10).status in ("failed", "unsupported"), ext
        assert sheets.read(tmp_path / f"missing.{ext}", ext).status == "failed"
    assert _book(tmp_path, "z.ods", b"PK\x03\x04 not a zip").status == "failed"


# ---------------------------------------------------------------------------------------------- .xlsb
def test_xlsb_numbers_errors_inline_strings_and_style_xfs(tmp_path):
    rows = [["Name", "Rate", "Hours", "Note"],
            [{"inline": "Rhea Castellan"}, {"rk100": 1234}, {"formula": 40}, {"error": 7}]]
    tab = _book(tmp_path, "n.xlsb", sf.make_xlsb([{"name": "S", "rows": rows}])).tabs[0]
    # the style XF in the file (a date format) is a cell style's, not a cell's: column 2 stays a number
    assert tab.rows == [(2, ["Rhea Castellan", "12.34", "40", "#DIV/0!"])]


def test_a_cut_xlsb_keeps_the_rows_before_the_cut(tmp_path):
    rows = [["Name", "Client"]] + [[f"Person {i}", "Northwind"] for i in range(50)]
    data = sf.make_xlsb([{"name": "S", "rows": rows}])
    src = zipfile.ZipFile(BytesIO(data))
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for info in src.infolist():
            part = src.read(info)
            if info.filename.endswith("sheet1.bin"):
                part = part[: len(part) // 2] + b"\x07\xff"         # a record cut short
            z.writestr(info.filename, part)
    tab = _book(tmp_path, "cut.xlsb", buf.getvalue()).tabs[0]
    assert tab.status == "truncated" and 5 < len(tab.rows) < 50
    assert tab.rows[0] == (2, ["Person 0", "Northwind"])


def test_xlsb_stops_at_its_byte_budget(tmp_path, monkeypatch):
    rows = [["Hours", "Rate"]] + [[i, i * 2] for i in range(4000)]          # about 180 KB of records
    data = sf.make_xlsb([{"name": "S", "rows": rows}])
    monkeypatch.setattr(sheets, "MAX_SHEET_BYTES", 100_000)                # read 64 KB at a time
    tab = _book(tmp_path, "big.xlsb", data).tabs[0]
    assert (tab.status, tab.note) == ("truncated", "size") and 0 < len(tab.rows) < 4000
    monkeypatch.setattr(sheets, "MAX_SHEET_BYTES", 1_000)                  # not even one chunk: the tab says so
    book = _book(tmp_path, "big.xlsb", data)
    assert book.status == "truncated" and [(t.status, t.rows) for t in book.tabs] == [("too_large", [])]


# ---------------------------------------------------------------------------------------------- OpenDocument
def test_ods_cell_kinds_comments_spaces_and_line_breaks(tmp_path):
    rows = [["Name", "Share", "Hours", "Start", "Note"],
            ["Kavya Raghunathan", {"pct": 0.25}, {"time": (7, 30)}, date(2024, 5, 20),
             {"note": "checked by Dana Whitfield", "text": "on time"}],
            [{"xml": "<text:p>Ravi<text:s text:c=\"2\"/>Kumar</text:p><text:p>Bluepeak</text:p>"},
             {"formula": "of:=SUM([.B2])", "value": 0.25}, None, datetime(2024, 6, 3, 0, 0), None]]
    tab = _book(tmp_path, "k.ods", sf.make_ods([{"name": "S", "rows": rows}])).tabs[0]
    # a percentage cell shows as a percent (F7); two spaces and two paragraphs stay as written (F11)
    assert tab.rows == [(2, ["Kavya Raghunathan", "25%", "07:30", "2024-05-20", "on time"]),
                        (3, ["Ravi  Kumar\nBluepeak", "0.25", "", "2024-06-03"])]


def test_an_ods_string_held_only_in_its_attribute_is_kept(tmp_path):
    """Stage 1 verifier S3: a string cell with office:string-value and no <text:p> was dropped quietly."""
    head = sf.ods_row(["Name", "Share"])
    xml = head + ('<table:table-row><table:table-cell office:value-type="string" '
                                 'office:string-value="Dana Whitfield &amp; Co"/>' + sf.ods_cell({"pct": 0.25})
                                 + "</table:table-row>")
    data = sf.make_ods([{"name": "S", "xml": xml}])
    assert _book(tmp_path, "a.ods", data).tabs[0].rows == [(2, ["Dana Whitfield & Co", "25%"])]
    assert "Dana Whitfield & Co | 25%" in _text(tmp_path, "a.ods", data).text
    # text in <text:p> wins over the attribute, as LibreOffice shows it
    both = head + ('<table:table-row><table:table-cell office:value-type="string" '
                                  'office:string-value="old"><text:p>Ravi Kumar</text:p></table:table-cell>'
                                  "</table:table-row>")
    assert _book(tmp_path, "b.ods", sf.make_ods([{"name": "S", "xml": both}])).tabs[0].rows == [(2, ["Ravi Kumar"])]


def test_ods_repeated_rows_and_cells_are_made_within_the_caps(tmp_path, monkeypatch):
    head = sf.ods_row(["Name", "Client", "Code"])
    same = ("<table:table-row table:number-rows-repeated=\"3\">" + sf.ods_cell("Kavya Raghunathan")
            + sf.ods_cell("Northwind", repeat=2) + "</table:table-row>")
    blank = ("<table:table-row table:number-rows-repeated=\"4\"><table:table-cell "
             "table:number-columns-repeated=\"1024\"/></table:table-row>")
    last = sf.ods_row(["Ravi Kumar", "Bluepeak"])
    tail = ("<table:table-row table:number-rows-repeated=\"1048000\"><table:table-cell "
            "table:number-columns-repeated=\"16384\"/></table:table-row>")    # what a spreadsheet program writes
    tab = _book(tmp_path, "r.ods", sf.make_ods([{"name": "S", "xml": head + same + blank + last + tail}])).tabs[0]
    assert (tab.status, tab.note) == ("ok", "")
    kavya = ["Kavya Raghunathan", "Northwind", "Northwind"]
    assert tab.rows == [(2, kavya), (3, kavya), (4, kavya), (9, ["Ravi Kumar", "Bluepeak"])]
    # a filled row "repeated" a billion times, or a cell across a million columns: made up to the caps, and said
    monkeypatch.setattr(sheets, "MAX_REPEAT", 50)
    huge = ("<table:table-row table:number-rows-repeated=\"1000000000\">" + sf.ods_cell("Rhea Castellan")
            + "</table:table-row>")
    tab = _book(tmp_path, "h.ods", sf.make_ods([{"name": "S", "xml": head + huge}])).tabs[0]
    assert (tab.status, tab.note, len(tab.rows)) == ("truncated", "repeat", 50)
    wide = "<table:table-row>" + sf.ods_cell("x", repeat=1_000_000) + "</table:table-row>"
    tab = _book(tmp_path, "w.ods", sf.make_ods([{"name": "S", "xml": wide}])).tabs[0]
    assert (tab.status, tab.note) == ("truncated", "columns")
    assert max(len(c) for _, c, _ in tab.segments[0].rows) == sheets.MAX_CELLS_PER_ROW


def test_ods_repeats_share_one_budget_for_the_whole_file(tmp_path, monkeypatch):
    """Stage 1 verifier F3: the repeat caps were per sheet only, so a 1 KB .ods of many sheets, each one filled row
    of 256 cells repeated a million times, made 4 million cells a sheet. Now every sheet of the file draws on one
    budget (MAX_REPEAT_CELLS); a sheet that reaches it stops with status truncated, note repeat."""
    bomb = ('<table:table-row table:number-rows-repeated="1000000">' + sf.ods_cell("Kavya Raghunathan", repeat=256)
            + "</table:table-row>")
    data = sf.make_ods([{"name": f"S{i}", "xml": bomb} for i in range(8)])
    assert len(data) < 2000
    f = _write(tmp_path, "bomb.ods", data)
    raws = []
    book = sheets.read_rows(f, "ods", raws.append)
    made = sum(len(cells) for r in raws for _, cells in r.rows)
    assert book.status == "truncated" and len(raws) == 8
    assert sheets.MAX_REPEAT_CELLS // 2 < made <= sheets.MAX_REPEAT_CELLS + 8
    assert all(r.note == "repeat" for r in raws)
    # the index reader and the text reader stop the same way (a smaller budget keeps the test quick)
    monkeypatch.setattr(sheets, "MAX_REPEAT_CELLS", 5000)
    tabs = sheets.read(f, "ods").tabs
    assert [(t.status, t.note) for t in tabs] == [("truncated", "repeat")] * 8
    assert sum(len(c) for t in tabs for s in t.segments for _, c, _ in s.rows) <= 5000 + 8
    assert _text(tmp_path, "bomb.ods", data).status == "truncated"
    # rows written out in full are not repeats: a sheet after the budget is spent still reads them
    plain = sf.ods_row(["Name", "Client"]) + sf.ods_row(["Ravi Kumar", "Bluepeak"])
    f2 = _write(tmp_path, "mixed.ods", sf.make_ods([{"name": "A", "xml": bomb}, {"name": "B", "xml": plain}]))
    tabs = sheets.read(f2, "ods").tabs
    assert (tabs[0].status, tabs[0].note) == ("truncated", "repeat")
    assert (tabs[1].status, tabs[1].rows) == ("ok", [(2, ["Ravi Kumar", "Bluepeak"])])


def test_a_password_protected_ods_is_locked(tmp_path):
    data = sf.make_ods(TABS, encrypted=True)
    assert _book(tmp_path, "p.ods", data).status == "locked"
    assert _text(tmp_path, "p.ods", data).status == "locked"


def test_ods_byte_budget(tmp_path, monkeypatch):
    rows = [["Name", "Client"]] + [[f"Person {i}", "Northwind"] for i in range(2000)]
    data = sf.make_ods([{"name": "S", "rows": rows}])
    monkeypatch.setattr(sheets, "MAX_SHEET_BYTES", 40_000)
    book = _book(tmp_path, "big.ods", data)
    assert book.status == "too_large" or book.tabs[0].status == "truncated"


# ---------------------------------------------------------------------------------------------- the reader process
def test_docpool_reads_each_format_in_a_worker(tmp_path):
    pool = docworker.DocPool(1, 20.0, 1.0, on_change=lambda pgids: None)
    try:
        for ext in MAKERS:
            f = _write(tmp_path, f"w.{ext}", MAKERS[ext](TABS))
            got: list[sheets.Tab] = []
            book = pool.sheets(f, ext, got.append, seconds=60)
            assert book.status == "ok" and [t.name for t in got] == ["Roster", "Closed", "June 2024"], ext
            assert got[0].rows == ROSTER_ROWS, ext
            r = pool.extract(f, ext, limit=10_000, pdf_pages=1)
            assert r.status == "ok" and "Kavya Raghunathan | 2024-05-20" in r.text, ext
    finally:
        pool.close()
