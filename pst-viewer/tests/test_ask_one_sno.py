"""One S.No in every table: when the AI's own SQL numbers its rows (row_number() AS "S.No"), the chat, its pages and
the files show the app's S.No only, never two side by side; a "#" column of other numbers stays as data."""
from __future__ import annotations

import csv
import io

from pstviewer import askwork, workspace
from pstviewer.artifacts import ListSource, make_file


def _ws(tmp_path):
    ws = workspace.Workspace.open(tmp_path, "chat_one_sno", create=True)
    with ws.create("numbered", ["S.No", "Label", "Amount"]) as w:
        for i in range(1, 4):
            w.add([i, f"Northwind {i}", i * 10])
    with ws.create("tickets", ["#", "Ticket"]) as w:
        w.add([3, "Bluepeak"])
        w.add([7, "Contoso"])
    with ws.create("sorted", ["S.No", "Label"]) as w:
        w.add([2, "Fabrikam"])
        w.add([1, "Contoso"])
    return ws


def test_the_ais_own_row_numbers_are_left_out_of_a_saved_table(tmp_path):
    ws = _ws(tmp_path)
    try:
        assert askwork.own_sno_column(ws, "numbered", ws.info("numbered")) == 1
        assert askwork.own_sno_column(ws, "tickets", ws.info("tickets")) == 0     # 3, 7: data, kept
        assert askwork.own_sno_column(ws, "sorted", ws.info("sorted")) == 0       # not 1, 2 …: kept as written
    finally:
        ws.close()


def test_make_file_keeps_one_s_no_when_its_source_has_its_own():
    src = ListSource(["S.No", "Label", "Amount"], [[1, "Northwind", 10], [2, "Bluepeak", 20]], ["m1", "m2"])
    for part in ({"type": "table", "source": "t"},
                 {"type": "table", "source": "t", "columns": ["S.No", "Label", "Amount"]}):
        made = make_file({"format": "csv", "title": "List", "parts": [part]}, {"t": src})
        assert made.ok, made.error
        rows = list(csv.reader(io.StringIO(made.data.decode("utf-8-sig"))))
        assert rows[0] == ["S.No", "Label", "Amount"], rows[0]
        assert rows[1] == ["1", "Northwind", "10"]
