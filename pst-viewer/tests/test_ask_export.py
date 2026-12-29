"""Excel and CSV downloads of an answer: the Answer sheet holds what the chat shows (title, words, every table with
one S.No column), then a numbered Sources sheet; typed dates and numbers, blanks left blank, -partial names and safe
CSV. (Rewritten for the document-style downloads: the old Status line, How sheet, Row ID, Notes and "Not stated"
are gone.)"""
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
DATE_FORMATS = {14, 15, 16, 17, 22, xlsx.DATE_FMT, xlsx.DATETIME_FMT}


# ---------------------------------------------------------------------------------------------- reading helpers
def sheet_names(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        wb = z.read("xl/workbook.xml").decode()
    return [re.sub("&quot;", '"', re.sub("&amp;", "&", n)) for n in re.findall(r'<sheet name="([^"]*)"', wb)]


def cell_styles(data: bytes) -> list[dict]:
    """Every cell style of the workbook: number format, bold, fill, border, alignment, indent, wrap, italic."""
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(z.read("xl/styles.xml"))
    m = f"{{{NS['m']}}}"
    fonts = [{"bold": f.find(f"{m}b") is not None, "italic": f.find(f"{m}i") is not None,
              "size": float(f.find(f"{m}sz").get("val")) if f.find(f"{m}sz") is not None else 11.0}
             for f in root.find(f"{m}fonts")]
    fills = [f.find(f"{m}patternFill") for f in root.find(f"{m}fills")]
    borders = [b for b in root.find(f"{m}borders")]
    out = []
    for xf in root.find(f"{m}cellXfs"):
        al = xf.find(f"{m}alignment")
        fill = fills[int(xf.get("fillId", 0))]
        border = borders[int(xf.get("borderId", 0))]
        out.append({"fmt": int(xf.get("numFmtId", 0)), **fonts[int(xf.get("fontId", 0))],
                    "fill": fill is not None and fill.get("patternType") == "solid",
                    "border": any(e.get("style") for e in border),
                    "h": al.get("horizontal") if al is not None else None,
                    "v": al.get("vertical") if al is not None else None,
                    "indent": int(al.get("indent", 0)) if al is not None else 0,
                    "wrap": al is not None and al.get("wrapText") == "1"})
    return out


def read_sheet(data: bytes, index: int) -> list[dict[str, tuple[str, str]]]:
    """Every row of sheet `index` (1-based), blank rows included, as {column letter: (kind, text)}; kind is "str",
    "num", "date" (a number in a date format) or "bool"."""
    import xml.etree.ElementTree as ET
    styles = cell_styles(data)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(z.read(f"xl/worksheets/sheet{index}.xml"))
    out = []
    for row in root.iter(f"{{{NS['m']}}}row"):
        cells = {}
        for c in row.findall("m:c", NS):
            col = re.match(r"[A-Z]+", c.get("r")).group(0)
            if c.get("t") == "inlineStr":
                cells[col] = ("str", "".join(t.text or "" for t in c.iter(f"{{{NS['m']}}}t")))
                continue
            v = c.find("m:v", NS)
            if v is None:
                continue                                       # a styled empty cell (a border, a merged row)
            fmt = styles[int(c.get("s", 0))]["fmt"]
            kind = "bool" if c.get("t") == "b" else "date" if fmt in DATE_FORMATS else "num"
            cells[col] = (kind, v.text or "")
        out.append(cells)
    return out


def sheet_xml(data: bytes, index: int) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return z.read(f"xl/worksheets/sheet{index}.xml").decode()


def tables_of(rows: list[dict]) -> list[list[dict]]:
    """The tables of a sheet: each starts at a header row whose first cell is "S.No" and runs to the next blank
    row."""
    out, cur = [], None
    for r in rows:
        if r.get("A") == ("str", askexport.SNO):
            cur = [r]
            out.append(cur)
        elif cur is not None and r:
            cur.append(r)
        else:
            cur = None
    return out


def table_rows(rows: list[dict], n: int = 0) -> list[dict]:
    """The n-th table of a sheet, header first."""
    found = tables_of(rows)
    assert len(found) > n, f"no table {n} in the sheet: {rows[:5]}"
    return found[n]


def texts(rows: list[dict]) -> list[str]:
    return [t for r in rows for _, t in r.values()]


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
    # the whole answer, as conftest sets it for each test (this fixture is made before that)
    with pytest.MonkeyPatch.context() as mp, AskStore(done_ask) as st:
        mp.setattr(askexport.config, "FILES_DATA_ONLY", False)
        return st.current_v(), askexport.build_xlsx(st, st.current_v(), tz_offset_min=-300)


def test_xlsx_is_a_zip_with_the_answer_first_and_sources_last(workbook):
    _, data = workbook
    assert zipfile.is_zipfile(io.BytesIO(data))
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        assert "[Content_Types].xml" in z.namelist() and "xl/styles.xml" in z.namelist()
    names = sheet_names(data)
    assert names[0] == "Answer" and names[-1] == "Sources"
    assert "How this was made" not in names and "Needs review" not in names
    assert set(names[1:-1]) <= {"Needs a look", "Outside the dates"}


def test_answer_sheet_starts_with_the_question_and_types_its_dates(workbook, done_ask, indexed_small):
    _, data = workbook
    sheet = read_sheet(data, 1)
    with AskStore(done_ask) as st:
        page = table.materialize(st, st.current_v(), "answer", limit=500)
        title = st.get("shown") or st.get("request")
    assert sheet[0]["A"] == ("str", title)
    rows = table_rows(sheet)
    assert len(rows) == 1 + len(page["rows"])
    labels = {c["field"]: c["label"] for c in page["columns"] if not c.get("hidden")}
    assert rows[0]["A"][1] == "S.No" and [r["A"] for r in rows[1:]] == [("num", str(i))
                                                                        for i in range(1, len(rows))]
    head = texts(rows[:1])
    assert "Sources" not in head and "Row ID" not in head and "Notes" not in head
    date_col = header_index(rows, labels["event_date"])
    name_col = header_index(rows, labels["candidate_name"])
    truth = {(synth.name_key(a["candidate"]), a["event_date"])
             for a in indexed_small.truth["questions"][synth.Q_JAVA_2024]["answer"]}
    dates = 0
    for r in rows[1:]:
        if date_col in r:
            kind, serial = r[date_col]
            assert kind == "date"                                   # a real Excel date
            assert (synth.name_key(r[name_col][1]), serial_to_date(serial).isoformat()) in truth
            dates += 1
    assert dates == len(rows) - 1
    # a value no email showed stays blank: nothing says "Not stated"
    assert table.NOT_STATED not in texts(sheet)


def test_missing_values_are_blank_and_values_not_read_yet_are_grey_words():
    cols = [{"key": "event_date", "field": "event_date", "label": "Date"},
            {"key": "vendor", "field": "vendor", "label": "Vendor"}]
    missing = {"v": None, "norm": None, "src": [], "also": [], "flag": "missing"}
    assert askexport._cell_text(cols[0], missing) == ""
    assert askexport._cell_text(cols[1], missing) == ""
    stated = {"v": table.NOT_STATED, "norm": None, "src": [], "also": [], "flag": "missing"}
    assert askexport._cell_text(cols[1], stated) == ""
    pending = {"v": table.WAITING, "norm": None, "src": [], "also": [], "flag": "pending"}
    shown = askexport._cell_text(cols[1], pending)
    assert shown == table.WAITING and isinstance(shown, askexport.Muted)
    ok = {"v": "Mar 4, 2024", "norm": "2024-03-04", "src": [], "also": [], "flag": "ok"}
    assert askexport._cell_text(cols[0], ok) == "Mar 4, 2024"
    data = xlsx.workbook([("Answer", [["Date", "Vendor"], [None, ""], [date(2024, 3, 4), "X"]])])
    rows = read_sheet(data, 1)
    assert "A" not in rows[1] and "B" not in rows[1]
    assert rows[2]["A"] == ("date", str((date(2024, 3, 4) - date(1899, 12, 30)).days))


def test_sources_sheet_lists_each_cited_email_once(workbook, done_ask):
    _, data = workbook
    rows = table_rows(read_sheet(data, len(sheet_names(data))))
    assert texts(rows[:1]) == ["S.No", "Date", "From", "To", "Subject"]
    with AskStore(done_ask) as st:
        doc = askexport.document(st, st.current_v())
    assert len(rows) == 1 + len(doc.sources) and len(doc.sources) > 1
    assert [r["A"][1] for r in rows[1:]] == [str(i) for i in range(1, len(rows))]
    assert all(r["B"][0] == "date" for r in rows[1:] if "B" in r)
    assert any("D" in r for r in rows[1:])                         # who it went to
    with AskStore(done_ask) as st:
        ids = {str(r["id"]) for r in table.materialize(st, st.current_v(), "answer", limit=500)["rows"]}
    # nothing hidden: no row ids or email ids in the file
    assert not ({t for r in rows[1:] for _, t in r.values()} & ids - {str(i) for i in range(1, len(rows))})


def test_needs_a_look_sheet_only_when_it_has_rows(workbook, done_ask):
    _, data = workbook
    with AskStore(done_ask) as st:
        review = table.materialize(st, st.current_v(), "review", limit=500)["rows"]
        outside = table.materialize(st, st.current_v(), "outside", limit=500)["rows"]
    names = sheet_names(data)
    assert ("Needs a look" in names) == bool(review)
    assert ("Outside the dates" in names) == bool(outside)
    if outside:
        rows = table_rows(read_sheet(data, names.index("Outside the dates") + 1))
        assert texts(rows[:1])[0] == "S.No" and texts(rows[:1])[-1] == "Why" and len(rows) == 1 + len(outside)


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


def test_partial_ask_is_named_so_and_holds_the_rows_read_with_no_status_line(indexed_small, ask_runner):
    from fake_ai import fast_limits
    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, OracleProvider(indexed_small.truth),
                               limits=fast_limits(max_units=3))
    assert AskStore.read_state(ask_dir)["state"] == "partial"
    with AskStore(ask_dir) as st:
        assert askexport.file_name(st, "csv").endswith("-partial.csv")
        data = askexport.build_xlsx(st, st.current_v())
        page = table.materialize(st, st.current_v(), "answer", limit=500)
    words = " ".join(texts(read_sheet(data, 1)))
    assert "Partial:" not in words and "Status" not in words and "How this was made" not in sheet_names(data)
    if page["rows"]:
        assert len(table_rows(read_sheet(data, 1))) == 1 + len(page["rows"])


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
    assert rows[0][0] == "S.No" and "Sources" not in rows[0] and "Row ID" not in rows[0]
    assert [r[0] for r in rows[1:]] == [str(i) for i in range(1, n + 1)]
    for tab in ("review", "outside", "unread"):
        with AskStore(done_ask) as st:
            out = askexport.build_csv(st, v, tab)
        assert out.startswith("﻿".encode()) and out.decode("utf-8").count("\r\n") >= 1
        assert out.decode("utf-8")[1:].startswith("S.No,")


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


def test_directory_export_is_one_clean_sheet(indexed_small, ask_runner):
    code, ask_dir = ask_runner(indexed_small, synth.Q_DIRECTORY, None, kind="directory")
    with AskStore(ask_dir) as st:
        assert not askexport.is_partial(st)
        data = askexport.build_xlsx(st, st.current_v())
    assert sheet_names(data) == ["Answer"]
    rows = table_rows(read_sheet(data, 1))
    assert len(rows) == 1 + len(indexed_small.truth["people"])
    assert askexport.DIRECTORY_NOTE not in texts(read_sheet(data, 1))


def test_an_edited_cell_shows_the_edit_and_no_notes_column(done_ask, tmp_path):
    """A cell the person edited is shown as edited, in the Excel and CSV files alike; the files carry no Notes
    column (the chat shows none)."""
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
    assert "Notes" not in rows[0] and "$99/hr" in rows[1]
    answer = table_rows(read_sheet(book, 1))
    assert "Notes" not in texts(answer[:1])
    assert answer[1][header_index(answer, "Rate")] == ("str", "$99/hr")


def test_reading_all_counts_conversations():
    assert askjob.read_all(3) == "all 3 matching conversations"
