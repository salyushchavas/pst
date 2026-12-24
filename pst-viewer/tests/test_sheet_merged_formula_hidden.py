"""What a spreadsheet's reading must not lose: a merged cell's value belongs to every row it covers, a formula with no saved
result is no blank cell, and the file's text names the hidden sheets and the rows it leaves out. Made-up data only."""
from __future__ import annotations

import io
import json
import re
import struct
import zipfile

import sheet_files as sf
from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import doctext, indexdb, sheets, values
from test_sheets import _read, make_xlsx


def _patched(data: bytes, change, part: str = "xl/worksheets/sheet1.xml") -> bytes:
    """The same .xlsx with one part's XML changed."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in src.namelist():
            z.writestr(name, change(src.read(name).decode()) if name == part else src.read(name))
    return out.getvalue()


def _merged(data: bytes, *refs: str) -> bytes:
    cells = "".join(f'<mergeCell ref="{r}"/>' for r in refs)
    return _patched(data, lambda s: s.replace("</sheetData>", f'</sheetData><mergeCells count="{len(refs)}">{cells}</mergeCells>'))


def _text(tmp_path, name: str, data: bytes, limit: int = 200_000):
    f = tmp_path / name
    f.write_bytes(data)
    return doctext.extract(f, name.rsplit(".", 1)[-1], limit=limit, pdf_pages=10)


VENDORS = [["Vendor", "Item", "Amount"], ["Bluepeak", "Hosting", 50], [None, "Support", 100], [None, "Travel", 150],
           ["Contoso", "Paper", 70], [None, "Ink", 80]]
FILLED = [["Bluepeak", "Hosting", "50"], ["Bluepeak", "Support", "100"], ["Bluepeak", "Travel", "150"], ["Contoso", "Paper", "70"],
          ["Contoso", "Ink", "80"]]


# -------------------------------------------------------------------------------------------------- merged cells
def test_a_merged_cells_value_is_in_every_row_it_covers(tmp_path):
    data = _merged(make_xlsx([{"name": "May", "rows": VENDORS}]), "A2:A4", "A5:A6")
    tab = _read(tmp_path, "m.xlsx", data).tabs[0]
    assert [c for _n, c in tab.rows] == FILLED
    text = _text(tmp_path, "m.xlsx", data).text
    assert text.split("\n")[1:7] == ["Vendor | Item | Amount"] + [" | ".join(r) for r in FILLED]


def test_the_same_in_an_opendocument_and_a_binary_workbook(tmp_path):
    rows = [["Vendor", "Item", "Amount"], ["Bluepeak", "Hosting", 50], [None, "Support", 100], ["Contoso", "Paper", 70]]
    ods = sf.make_ods([{"name": "May", "rows": rows}])
    ods = _patched(ods, lambda s: re.sub(r"<table:table-cell(?=[^>]*>\s*<text:p>Bluepeak)", '<table:table-cell '
                                         'table:number-rows-spanned="2" table:number-columns-spanned="1"', s), "content.xml")
    want = [["Bluepeak", "Hosting", "50"], ["Bluepeak", "Support", "100"], ["Contoso", "Paper", "70"]]
    assert [c for _n, c in _read(tmp_path, "m.ods", ods).tabs[0].rows] == want
    assert "Bluepeak | Support | 100" in _text(tmp_path, "m.ods", ods).text
    xlsb = sf.make_xlsb([{"name": "May", "rows": rows}])
    part = next(n for n in zipfile.ZipFile(io.BytesIO(xlsb)).namelist() if "sheet1" in n and n.endswith(".bin"))
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(xlsb)) as src, zipfile.ZipFile(out, "w") as z:
        for name in src.namelist():
            body = src.read(name)
            if name == part:                # one merged range (rows 2-3 of column A) after the sheet's data
                body += sf._brt(0x01B1, b"\x01\0\0\0") + sf._brt(0x01B0, b"\x01\0\0\0\x02\0\0\0\0\0\0\0\0\0\0\0") + sf._brt(0x01B2)
            z.writestr(name, body)
    assert [c for _n, c in _read(tmp_path, "m.xlsb", out.getvalue()).tabs[0].rows] == want


def test_the_same_in_an_excel_97_workbook(tmp_path, monkeypatch):
    rows = [["Vendor", "Item", "Amount"], ["Bluepeak", "Hosting", 50], [None, "Support", 100], ["Contoso", "Paper", 70]]
    write, ends = sf._rec, []

    def with_merged(op: int, data: bytes = b"") -> bytes:
        if op != 0x000A or ends:
            return write(op, data)
        ends.append(1)                      # the sheet's end: its merged range (rows 2-3 of column A) stands before it
        return write(0x00E5, struct.pack("<5H", 1, 1, 2, 0, 0)) + write(op, data)

    monkeypatch.setattr(sf, "_rec", with_merged)
    data = sf.make_xls([{"name": "May", "rows": rows}])
    assert [c for _n, c in _read(tmp_path, "m.xls", data).tabs[0].rows] == [["Bluepeak", "Hosting", "50"], ["Bluepeak", "Support", "100"],
                                                                          ["Contoso", "Paper", "70"]]
    assert "Bluepeak | Support | 100" in _text(tmp_path, "m.xls", data).text


def test_a_merged_amount_is_shown_in_each_row_and_counted_once(tmp_path):
    """One amount over three rows is one amount: written into each as a number a sum would hold it three times."""
    rows = [["Order", "Item", "Agreed"], ["PO-1", "Hosting", 5000], [None, "Support", None], [None, "Travel", None], ["PO-2", "Ink", 80]]
    tab = _read(tmp_path, "a.xlsx", _merged(make_xlsx([{"name": "S", "rows": rows}]), "A2:A4", "C2:C4")).tabs[0]
    assert [r[1][0] for r in tab.rows] == ["PO-1", "PO-1", "PO-1", "PO-2"]
    assert [r[1][2] for r in tab.rows] == ["5000", "5000 (same cell as above)", "5000 (same cell as above)", "80"]
    assert sum(values.to_number(r[1][2]) or 0 for r in tab.rows) == 5080


def test_a_cell_merged_across_named_columns_and_a_title_across_the_sheet(tmp_path):
    rows = [["Attendance of May", None, None, None], ["Name", "Monday", "Tuesday", "Wednesday"], ["Ravi Kumar", "Leave", None, None],
            ["Lena Moreau", "Office", "Home", "Office"], ["Team two", None, None, None], ["Omar Haddad", "Office", "Office", "Home"]]
    data = _merged(make_xlsx([{"name": "S", "rows": rows}]), "A1:D1", "B3:D3", "A5:D5")
    seg = next(s for s in _read(tmp_path, "t.xlsx", data).tabs[0].segments if s.kind == "table")
    assert seg.title == "Attendance of May" and seg.header == ["Name", "Monday", "Tuesday", "Wednesday"]
    assert [c for _n, c, r in seg.rows if r == "data"] == [["Ravi Kumar", "Leave", "Leave", "Leave"], ["Lena Moreau", "Office", "Home", "Office"],
                                                          ["Team two"], ["Omar Haddad", "Office", "Office", "Home"]]


def test_a_heading_merged_over_two_heading_rows_names_its_column(tmp_path):
    rows = [["Name", "January", None, "February", None], [None, "Hours", "Amount", "Hours", "Amount"], ["Ravi Kumar", 160, 9600, 150, 9000],
            ["Lena Moreau", 120, 8400, 100, 7000]]
    tab = _read(tmp_path, "g.xlsx", _merged(make_xlsx([{"name": "S", "rows": rows}]), "A1:A2", "B1:C1", "D1:E1")).tabs[0]
    assert tab.header == ["Name", "January Hours", "January Amount", "February Hours", "February Amount"] and len(tab.rows) == 2


# ---------------------------------------------------------------------------------------- formulas with no result
def test_a_formula_with_no_saved_result_is_not_a_blank_cell(tmp_path):
    rows = [["Item", "Hours", "Rate", "Amount"], ["Hosting", 10, 5, 50], ["Support", 20, 5, 100], ["Travel", 30, 5, None], ["Total", "", "", 9]]
    data = make_xlsx([{"name": "S", "rows": rows}])

    def unsaved(s: str) -> str:
        s = re.sub(r'<c r="D2"><v>\d+</v>', '<c r="D2"><f>B2*C2</f>', s)
        s = re.sub(r'<c r="D3"><v>\d+</v>', '<c r="D3"><f>B3*C3</f><v></v>', s)
        return re.sub(r'<c r="D5"><v>\d+</v>', '<c r="D5" t="str"><f>IF(1,"","")</f><v></v>', s)

    data = _patched(data, unsaved)
    tab = _read(tmp_path, "f.xlsx", data).tabs[0]
    got = [(r[1] + [""] * 4)[3] for r in tab.rows]
    assert got == ["=B2*C2 (formula, no saved result)", "=B3*C3 (formula, no saved result)", "", ""]
    assert tab.header == ["Item", "Hours", "Rate", "Amount"] and values.to_number(got[0]) is None
    text = _text(tmp_path, "f.xlsx", data).whole()
    assert "Hosting | 10 | 5 | =B2*C2 (formula, no saved result)" in text and "2 cells hold a formula with no saved result" in text


# -------------------------------------------------------------------------- hidden sheets and rows past the cap
def _three(rows_hidden: int = 2) -> bytes:
    secret = [["Name", "Rate"]] + [[f"Kenji Sato {k}", 70 + k] for k in range(rows_hidden)]
    return make_xlsx([{"name": "Main", "rows": [["Name", "Rate"], ["Ravi Kumar", 60]]}, {"name": "Payroll", "state": "hidden", "rows": secret}])


def test_the_text_names_the_hidden_sheets(tmp_path):
    r = _text(tmp_path, "h.xlsx", _three())
    assert r.hidden_text and "Kenji Sato" not in r.whole()
    assert r.whole().endswith('[Also in this file: hidden sheet "Payroll" (3 rows). These rows are only in the spreadsheet tables.]')
    tabs = [{"name": "Main", "rows": [["Name"], ["Ravi Kumar"]]}, {"name": "Payroll", "state": "hidden", "rows": [["Name"], ["Kenji Sato"]]}]
    ods = _text(tmp_path, "h.ods", sf.make_ods(tabs))
    assert ods.hidden_text
    assert 'hidden sheet "Payroll" (2 rows)' in ods.whole()


def test_a_workbook_inside_an_archive_does_not_promise_its_rows_elsewhere(tmp_path):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("h.xlsx", _three())
    said = _text(tmp_path, "a.zip", out.getvalue()).whole()
    assert 'hidden sheet "Payroll" (3 rows). These rows were not read.' in said


def test_the_text_says_which_rows_are_past_its_end(tmp_path):
    rows = [["Name", "Remark"]] + [[f"Person {k}", "x" * 40] for k in range(2, 501)]
    data = make_xlsx([{"name": "Main", "rows": rows}, {"name": "Later", "rows": [["Name"], ["Omar Haddad"]]}])
    r = _text(tmp_path, "l.xlsx", data, limit=5000)
    assert r.status == "truncated" and len(r.text) <= 5000
    m = re.search(r'\[Also in this file: rows (\d+) to 500 of sheet "Main"; sheet "Later" \(2 rows\)\. ', r.whole())
    first = int(m.group(1))
    assert r.text.endswith(f"Person {first - 1} | {'x' * 40}") and f"Person {first} " not in r.whole()
    xls = _text(tmp_path, "l.xlsb", sf.make_xlsb([{"name": "Main", "rows": rows}]), limit=5000)
    assert re.search(r'\[Also in this file: rows \d+ to 500 of sheet "Main"\. ', xls.whole()) and len(xls.text) <= 5000
    csv = _text(tmp_path, "l.csv", "\n".join(",".join(r) for r in rows).encode(), limit=5000)
    assert re.search(r"\[Also in this file: rows \d+ to 500\. ", csv.whole()) and len(csv.text) <= 5000


def test_a_sheet_of_more_rows_than_the_text_takes_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(doctext, "MAX_SHEET_ROWS", 100)
    rows = [["Name"]] + [[f"Person {k}"] for k in range(2, 301)]
    r = _text(tmp_path, "c.xlsx", make_xlsx([{"name": "Main", "rows": rows}, {"name": "Later", "rows": [["Name"], ["Omar Haddad"]]}]))
    assert 'rows 101 to 300 of sheet "Main"' in r.whole() and "Omar Haddad" in r.text


def test_a_whole_file_says_nothing_of_the_kind(tmp_path):
    assert "Also in this file" not in _text(tmp_path, "w.xlsx", make_xlsx([{"name": "S", "rows": VENDORS}])).whole()


# --------------------------------------------------------------------------------------------------- the index
def test_the_index_holds_them_and_an_older_one_is_built_again(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Costs", "Attached.", files=[("m.xlsx", "xlsx", _merged(xlsx(sheet("May", VENDORS)), "A2:A4", "A5:A6")),
                                         ("h.xlsx", "xlsx", _three())])
    root = mb.build()
    conn = indexdb.open_mail(root)
    rows = [json.loads(c)[0] for (c,) in conn.execute("SELECT r.cells FROM ix.sheet_rows r JOIN ix.att_text t ON t.blob = r.blob "
                                                      "WHERE t.filename = 'm.xlsx' AND r.role = 'data' ORDER BY r.row_no")]
    assert rows == ["Bluepeak"] * 3 + ["Contoso"] * 2
    assert "hidden sheet" in conn.execute("SELECT text FROM ix.att_text WHERE filename = 'h.xlsx'").fetchone()[0]
    conn.close()
    assert indexdb.VERSION == 6 and indexdb.ready(root)
    import sqlite3
    db = sqlite3.connect(indexdb.db_path(root))
    db.execute("UPDATE meta SET value = '5' WHERE key = 'version'")
    db.commit()
    db.close()
    assert not indexdb.ready(root) and indexdb.readable(root) and indexdb.build_status(root) == {"state": "missing"}
