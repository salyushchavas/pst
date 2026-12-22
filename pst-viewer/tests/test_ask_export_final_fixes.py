"""Final review fixes to the downloads of an answer's saved results (F2, F4, F5, F8, F10, int-F4). The answer and
its saved result are made up here; no AI runs.

- F2: a column of slash days that could be either order ("05/03/2024") stays as written, never read month first;
  a column that shows its order ("6/30/2024") is still a column of days.
- F5: a signed number ("-5", "-0.75") is no formula: a CSV keeps it as a number; "=1+2" and "-2+3" still get the
  apostrophe.
- F8: "4.50" keeps its zero in the CSV and the JSON; a decimal of more than 15 digits stays text in Excel.
- F10: a CSV holds one table and names the others under it; the PDF and Word note names the Excel file only.
- F4 / int-F4: the cells the chat marks (a flag, the other values of a conflict, a note) are listed under their
  table in every file, with their counts, and on a sheet of their own in Excel.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import date
from pathlib import Path

from pstviewer import askexport
from pstviewer import workspace as W
from pstviewer.askstore import AskStore
from pstviewer.export import csv_cell
from test_ask_export import read_sheet, sheet_names


def _answer(tmp_path: Path, tables: dict[str, tuple[list, list]]) -> Path:
    """An ask whose answer (version 2) shows saved results: name -> (columns, rows); a row is (values, cells)."""
    (tmp_path / "asks").mkdir(exist_ok=True)
    aid = "askFINAL0001"
    d = tmp_path / "asks" / aid
    with AskStore(d, create=True) as st:
        st.put("request", "every payment")
        st.put("chat", W.chat_for_new(tmp_path / "asks", aid, None))
    ws = W.Workspace.for_ask(d)
    for name, (columns, rows) in tables.items():
        with ws.create(name, columns) as w:
            for values, cells in rows:
                w.add(values, "e:1", cells)
    ws.close()
    blocks = {name: {"name": name, "title": name.title(), "total": len(rows)} for name, (_, rows) in tables.items()}
    with AskStore(d) as st:
        st.put("answer", {"text": "Here:\n" + "\n".join(f"[[table:{n}]]" for n in tables), "agent": True,
                          "sources": [], "v": 2, "table": False, "blocks": {"tables": blocks}})
    return d


def _csv_rows(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


PAY = (["Name", "Paid on", "Amount", "Rate", "Code"],
       [(["Ana Test", "05/03/2024", "4.50", "-5", "00042"],
         {"Amount": {"flag": "conflict", "also": ["4.75"], "src": ["e:1"], "also_src": ["e:2"]}}),
        (["Bo Test", "11/04/2024", "1,250", "-0.75", "00043"],
         {"Name": {"note": "this row is equal in every cell to row 1 of the same table"}}),
        (["Cy Test", "02/01/2024", "0.10", "=1+2", "00044"], {"Name": {"flag": "by_name"}})])


def test_ambiguous_slash_days_stay_as_written_and_a_proven_order_is_still_a_day():
    assert askexport._kind(["05/03/2024", "11/04/2024", "02/01/2024"]) == "text"
    assert askexport._kind(["30/06/2024", "05/03/2024"]) == "text"               # day first: never turned around
    assert askexport._kind(["6/30/2024", "05/03/2024"]) == "date"                # shows month first
    assert askexport.typed("6/30/2024", "date") == date(2024, 6, 30)
    assert askexport._kind(["2024-06-30", "2024-03-05"]) == "date"


def test_a_signed_number_is_no_formula_in_a_csv():
    for n in ("-5", "-0.75", "+1,250.50", "-1.2E+3", "-.5"):
        assert csv_cell(n) == n
    for f in ("=1+2", "-2+3", "+A1", "-e5", "@sum", "-", "-5)"):
        assert csv_cell(f) == "'" + f


def test_numbers_keep_their_digits_in_csv_and_json_and_a_long_decimal_stays_text():
    assert askexport.as_number("0.1234567890123456789") is None
    assert askexport.as_number("12345.678") == 12345.678
    assert askexport._json_value("4.50", "number") == "4.50"
    assert askexport._json_value("4.5", "number") == 4.5
    assert askexport._csv_value("4.50", "number") == "4.50"


def test_downloads_keep_days_numbers_and_list_the_marked_cells(tmp_path):
    d = _answer(tmp_path, {"payments": PAY})
    with AskStore(d) as st:
        v = st.current_v()
        rows = _csv_rows(askexport.build_csv(st, v))
        data = json.loads(askexport.build_json(st, v))
        xl = askexport.build_xlsx(st, v)
        doc = askexport.document(st, v)
    assert rows[0] == ["S.No", "Name", "Paid on", "Amount", "Rate", "Code"]
    assert rows[1] == ["1", "Ana Test", "05/03/2024", "4.50", "-5", "00042"]       # as written, every cell
    assert rows[2][3:5] == ["1250", "-0.75"] and rows[3][3:5] == ["0.10", "'=1+2"]
    assert len(rows) == 4                                                          # one table: no note under it
    first = data["tables"][0]["rows"]
    assert first[0][2] == "05/03/2024" and first[0][3] == "4.50" and first[2][3] == "0.10"
    # the marked cells: counted under the table, and listed (row, column, value, mark, other values, note)
    words = [str(b) for b in doc.blocks if not isinstance(b, askexport.Table)]
    assert any("3 cells of this table carry a mark" in w and "1 the emails disagree" in w
               and "1 matched by name only" in w for w in words)
    check = next(t for t in doc.tables if t.aside)
    assert check.rows[0][1:] == ["1", "Amount", "4.50", "the emails disagree", "4.75", ""]
    assert check.rows[1][2] == "Name" and "equal in every cell" in check.rows[1][6]
    assert doc.primary is not check and doc.primary.title == "Payments"
    assert sheet_names(xl)[0] == "Answer" and sheet_names(xl)[1].startswith("Cells to check")
    sheet = read_sheet(xl, 2)
    texts = [x[1] for r in sheet for x in r.values()]
    assert "the emails disagree" in texts and "4.75" in texts


def test_a_csv_names_the_tables_it_leaves_out_and_the_pdf_note_names_excel_only(tmp_path, monkeypatch):
    plain = (["Month", "Emails"], [([f"M{i}", str(i)], None) for i in range(1, 7)])
    d = _answer(tmp_path, {"by_month": plain, "payments": (PAY[0], [(r, None) for r, _ in PAY[1]])})
    monkeypatch.setattr(askexport, "MAX_DOC_ROWS", 2)
    with AskStore(d) as st:
        v = st.current_v()
        rows = _csv_rows(askexport.build_csv(st, v))
        doc = askexport.document(st, v, limit=askexport.MAX_DOC_ROWS)
    assert rows[0] == ["S.No", "Month", "Emails"] and len(rows) == 1 + 6 + 2
    assert rows[-2] == [] and rows[-1][0].startswith("Not in this file: 1 more table of this answer: Payments (3 rows)")
    notes = [str(b) for b in doc.blocks if not isinstance(b, askexport.Table)]
    assert any("the Excel file has every row" in n for n in notes)
    assert not any("CSV files have every row" in n for n in notes)
