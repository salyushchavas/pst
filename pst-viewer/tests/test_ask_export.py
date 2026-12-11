"""Excel and CSV downloads of an answer (spec 4.4.4 and 14): 4 sheets in order, typed dates, blank missing dates,
"Not stated" text, traceable Sources, a Status row, -partial names and safe CSV."""
import csv
import io
import re
import zipfile
from datetime import date

import pytest

import synth
from fake_ai import OracleProvider
from pstviewer import askexport, askjob, table, xlsx
from pstviewer.askstore import AskStore

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


# ---------------------------------------------------------------------------------------------- reading helpers
def sheet_names(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        wb = z.read("xl/workbook.xml").decode()
    return [re.sub("&quot;", '"', n) for n in re.findall(r'<sheet name="([^"]*)"', wb)]


def read_sheet(data: bytes, index: int) -> list[dict[str, tuple[str | None, str]]]:
    """Rows of sheet `index` (1-based) as {column letter: (type and style, text)}."""
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(z.read(f"xl/worksheets/sheet{index}.xml"))
    out = []
    for row in root.iter(f"{{{NS['m']}}}row"):
        cells = {}
        for c in row.findall("m:c", NS):
            col = re.match(r"[A-Z]+", c.get("r")).group(0)
            if c.get("t") == "inlineStr":
                text = "".join(t.text or "" for t in c.iter(f"{{{NS['m']}}}t"))
                cells[col] = ("str", text)
            else:
                v = c.find("m:v", NS)
                kind = "date" if c.get("s") == "3" else "bool" if c.get("t") == "b" else "num"
                cells[col] = (kind, v.text if v is not None else "")
        out.append(cells)
    return out


def header_index(rows, label: str) -> str:
    for col, (_, text) in rows[0].items():
        if text == label:
            return col
    raise AssertionError(f"no column {label!r} in {[t for _, t in rows[0].values()]}")


def serial_to_date(serial: str) -> date:
    return date.fromordinal(date(1899, 12, 30).toordinal() + int(float(serial)))


# ---------------------------------------------------------------------------------------------- a finished ask
@pytest.fixture(scope="module")
def done_ask(indexed_small, tmp_path_factory):
    from conftest import run_ask
    root = tmp_path_factory.mktemp("export")
    code, ask_dir = run_ask(indexed_small, synth.Q_JAVA_2024, OracleProvider(indexed_small.truth),
                            ask_root=root / "asks", ledger=root / "ledger.json")
    assert code == askjob.EXIT_DONE and AskStore.read_state(ask_dir)["state"] == "done"
    return ask_dir


@pytest.fixture(scope="module")
def workbook(done_ask):
    with AskStore(done_ask) as st:
        return st.current_v(), askexport.build_xlsx(st, st.current_v(), tz_offset_min=-300)


def test_xlsx_is_a_zip_with_four_sheets_in_order(workbook):
    _, data = workbook
    assert zipfile.is_zipfile(io.BytesIO(data))
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        assert "[Content_Types].xml" in z.namelist() and "xl/styles.xml" in z.namelist()
    assert sheet_names(data) == ["Answer", "Sources", "Needs review", "How this was made"]


def test_answer_sheet_typed_dates_and_not_stated(workbook, done_ask, indexed_small):
    _, data = workbook
    rows = read_sheet(data, 1)
    with AskStore(done_ask) as st:
        page = table.materialize(st, st.current_v(), "answer", limit=500)
    assert len(rows) == 1 + len(page["rows"])
    labels = {c["field"]: c["label"] for c in page["columns"] if not c.get("hidden")}
    date_col = header_index(rows, labels["event_date"])
    name_col = header_index(rows, labels["candidate_name"])
    assert header_index(rows, "Sources") and header_index(rows, "Row ID")
    truth = {(synth.name_key(a["candidate"]), a["event_date"])
             for a in indexed_small.truth["questions"][synth.Q_JAVA_2024]["answer"]}
    dates = 0
    for r in rows[1:]:
        if date_col in r:
            kind, serial = r[date_col]
            assert kind == "date"                                   # a real Excel date, numFmt 14
            assert (synth.name_key(r[name_col][1]), serial_to_date(serial).isoformat()) in truth
            dates += 1
    assert dates == len(rows) - 1
    # A text column with a missing value says "Not stated"; nothing is left as an empty string.
    for r in rows[1:]:
        for kind, text in r.values():
            assert kind != "str" or text != ""
    texts = [text for r in rows[1:] for kind, text in r.values() if kind == "str"]
    missing = sum(1 for row in page["rows"] for c in row["cells"].values() if c["flag"] == "missing")
    if missing:
        assert table.NOT_STATED in texts


def test_missing_date_is_blank_and_missing_text_is_not_stated(done_ask):
    cols = [{"key": "event_date", "field": "event_date", "label": "Date"},
            {"key": "vendor", "field": "vendor", "label": "Vendor"}]
    missing = {"v": None, "norm": None, "src": [], "also": [], "flag": "missing"}
    assert askexport._answer_value(cols[0], missing) is None
    assert askexport._answer_value(cols[1], missing) == table.NOT_STATED
    ok = {"v": "Mar 4, 2024", "norm": "2024-03-04", "src": [], "also": [], "flag": "ok"}
    assert askexport._answer_value(cols[0], ok) == date(2024, 3, 4)
    data = xlsx.workbook([("Answer", [["Date", "Vendor"], [None, table.NOT_STATED], [date(2024, 3, 4), "X"]])])
    rows = read_sheet(data, 1)
    assert "A" not in rows[1] and rows[1]["B"] == ("str", table.NOT_STATED)
    assert rows[2]["A"] == ("date", str((date(2024, 3, 4) - date(1899, 12, 30)).days))


def test_sources_sheet_is_traceable(workbook, done_ask):
    _, data = workbook
    rows = read_sheet(data, 2)
    header = [t for _, t in rows[0].values()]
    assert header == askexport.SOURCE_HEADER
    for label in ("To", "Folder", "Quote", "Check", "Email date", "From", "Subject", "Attachment"):
        assert label in header
    assert len(rows) > 1
    to_col, folder_col, quote_col = (header_index(rows, x) for x in ("To", "Folder", "Quote"))
    assert any(to_col in r for r in rows[1:])
    assert all(folder_col in r for r in rows[1:] if quote_col in r)
    with AskStore(done_ask) as st:
        ids = {r["id"] for r in table.materialize(st, st.current_v(), "answer", limit=500)["rows"]}
    row_col = header_index(rows, "Row ID")
    assert {r[row_col][1] for r in rows[1:]} <= {str(i) for i in ids} | ids


def test_needs_review_and_how_sheets(workbook):
    _, data = workbook
    review = read_sheet(data, 3)
    assert [t for _, t in review[0].values()] == askexport.REVIEW_HEADER
    how = read_sheet(data, 4)
    assert how[0]["A"][1] == "Item"
    assert how[1]["A"][1] == "Status"
    assert how[1]["B"][1].startswith("Complete: all ")
    items = {r["A"][1]: r.get("B", ("", ""))[1] for r in how[1:]}
    assert items["Question"] == synth.Q_JAVA_2024
    for key in ("Searched", "Conversations", "Rows", "AI service", "AI requests used", "Versions", "Note"):
        assert key in items, key
    assert "Groq" in items["AI service"]
    assert items["Made at"].endswith("-05:00")


def test_file_names(done_ask, indexed_small, new_ask):
    with AskStore(done_ask) as st:
        name = askexport.file_name(st, "xlsx", tz_offset_min=0)
        assert re.fullmatch(r"ask-\d{8}-\d{4}\.xlsx", name), name
        assert askexport.file_name(st, "csv").endswith(".csv")
    ask_dir, st = new_ask(synth.Q_JAVA_2024)
    try:
        assert askexport.is_partial(st)
        assert re.fullmatch(r"ask-\d{8}-\d{4}-partial\.xlsx", askexport.file_name(st, "xlsx"))
    finally:
        st.close()


def test_partial_ask_status_row_and_name(indexed_small, ask_runner):
    from fake_ai import fast_limits
    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, OracleProvider(indexed_small.truth),
                               limits=fast_limits(max_units=3))
    assert AskStore.read_state(ask_dir)["state"] == "partial"
    with AskStore(ask_dir) as st:
        assert askexport.file_name(st, "csv").endswith("-partial.csv")
        data = askexport.build_xlsx(st, st.current_v())
    how = read_sheet(data, 4)
    assert how[1]["A"][1] == "Status" and how[1]["B"][1].startswith("Partial: ")
    review = read_sheet(data, 3)
    assert any(r.get("A", ("", ""))[1] == "Not read yet" for r in review)


def test_csv_bom_crlf_and_formula_guard(done_ask, tmp_path):
    with AskStore(done_ask) as st:
        v = st.current_v()
        data = askexport.build_csv(st, v, "answer")
        n = len(table.materialize(st, v, "answer", limit=500)["rows"])
    assert data.startswith("﻿".encode())
    text = data.decode("utf-8")[1:]
    assert "\r\n" in text and "\n" not in text.replace("\r\n", "")
    rows = list(csv.reader(io.StringIO(text)))
    assert len(rows) == 1 + n
    assert rows[0][-2:] == ["Sources", "Row ID"]
    for tab in ("review", "outside", "unread"):
        with AskStore(done_ask) as st:
            out = askexport.build_csv(st, v, tab)
        assert out.startswith("﻿".encode()) and out.decode("utf-8").count("\r\n") >= 1


@pytest.mark.parametrize("value", ["=HYPERLINK(\"http://x\")", "+1+1", "-2+3", "@SUM(A1)", "\tx", "\rx"])
def test_csv_formula_guard(value):
    from pstviewer.export import csv_cell
    assert csv_cell(value) == "'" + value
    assert csv_cell("Plain text") == "Plain text"
    assert csv_cell(None) == ""


# ---------------------------------------------------------------------------------------------- the writer
def test_xlsx_writer_cells():
    long = "x" * 40_000
    data = xlsx.workbook([("History", [["A", "B", "C", "D"], [1, 2.5, True, "=1+1"], [long, "\x01bad\ud800", None, "ok"]])])
    assert sheet_names(data) == ["History_"]
    rows = read_sheet(data, 1)
    assert rows[1]["A"] == ("num", "1") and rows[1]["B"] == ("num", "2.5") and rows[1]["C"] == ("bool", "1")
    assert rows[1]["D"] == ("str", "=1+1")                     # text, never a formula
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert "<f>" not in z.read("xl/worksheets/sheet1.xml").decode()
    cut = rows[2]["A"][1]
    assert len(cut.encode("utf-16-le")) // 2 <= xlsx.MAX_CELL_UNITS and cut.endswith(xlsx.CUT_SUFFIX)
    assert rows[2]["B"] == ("str", "bad") and "C" not in rows[2]


def test_xlsx_sheet_names_are_safe_and_unique():
    data = xlsx.workbook([("a/b:c", [["x"]]), ("A/B:C", [["y"]]), ("n" * 40, [["z"]])])
    names = sheet_names(data)
    assert len(names) == 3 and len({n.casefold() for n in names}) == 3
    assert all(len(n) <= 31 and not re.search(r"[\[\]:*?/\\]", n) for n in names)


def test_directory_export(indexed_small, ask_runner):
    code, ask_dir = ask_runner(indexed_small, synth.Q_DIRECTORY, None, kind="directory")
    with AskStore(ask_dir) as st:
        assert not askexport.is_partial(st)
        data = askexport.build_xlsx(st, st.current_v())
    how = {r["A"][1]: r.get("B", ("", ""))[1] for r in read_sheet(data, 4)[1:]}
    assert how["Status"].startswith("Complete") and how["Note"] == askexport.DIRECTORY_NOTE
    assert "AI service" not in how
    assert len(read_sheet(data, 1)) == 1 + len(indexed_small.truth["people"])


def test_flagged_cells_are_explained_in_a_notes_column(done_ask, tmp_path):
    """A cell edited by the person (or taken from another email, or changed between emails) is marked on the
    screen; the download says so in a Notes column before Sources."""
    import shutil
    ask_dir = tmp_path / done_ask.name
    shutil.copytree(done_ask, ask_dir)
    with AskStore(ask_dir) as st:
        rid = table.materialize(st, st.current_v(), "answer")["rows"][0]["id"]
        v = table.apply_local(st, st.current_v(),
                              [{"op": "edit_cell", "row": rid, "column": "rate", "value": "$99/hr"}])
        data = askexport.build_csv(st, v, "answer")
        book = askexport.build_xlsx(st, v, tz_offset_min=0)
    rows = list(csv.reader(io.StringIO(data.decode("utf-8")[1:])))
    head = rows[0]
    assert head.index("Notes") == head.index("Sources") - 1
    mine = next(r for r in rows[1:] if r[head.index("Row ID")] == str(rid))
    assert "Rate: edited by you" in mine[head.index("Notes")]
    answer = read_sheet(book, 1)
    col = header_index(answer, "Notes")
    assert any("edited by you" in r.get(col, ("", ""))[1] for r in answer[1:])


@pytest.mark.parametrize("label,why", [
    ("Read 0 of 1 matching conversation. Stopped by you.", "Stopped by you."),
    ("Read 3 of 1,200 matching conversations. This mailbox session is ending.", "This mailbox session is ending."),
    ("Stopped by you.", "Stopped by you."),
])
def test_partial_status_keeps_only_the_why(done_ask, tmp_path, label, why):
    """The Excel status line takes the why from the partial label, whether it says "conversation" or
    "conversations" (askjob and sessions build it plural-aware)."""
    import json
    import shutil
    ask_dir = tmp_path / "ask"
    shutil.copytree(done_ask, ask_dir)
    st = AskStore.read_state(ask_dir)
    (ask_dir / "state.json").write_text(json.dumps(dict(st, state="partial", label=label)))
    with AskStore(ask_dir) as s:
        status = askexport._status(s)
    assert status.startswith("Partial: ") and status.endswith(f"({why})"), status


def test_status_line_counts_one_conversation_in_the_singular(done_ask, tmp_path, monkeypatch):
    """Extra round G #6: an ask that matched one conversation says so in the singular, like the ask label."""
    import shutil
    from pstviewer import askjob
    ask_dir = tmp_path / "ask"
    shutil.copytree(done_ask, ask_dir)
    with AskStore(ask_dir) as s:
        monkeypatch.setattr(askexport, "_progress",
                            lambda store: {"total": 1, "read": 1, "failed": 0, "over_cap": 0, "unread": 0})
        assert askexport._status(s) == "Complete: the 1 matching conversation read"
        monkeypatch.setattr(askexport, "_progress",
                            lambda store: {"total": 1, "read": 0, "failed": 0, "over_cap": 1, "unread": 1})
        assert askexport._status(s) == ("Partial: 0 of 1 matching conversation read "
                                        "(1 more matched conversation is beyond the limit)")
    assert askjob.read_all(3) == "all 3 matching conversations"
