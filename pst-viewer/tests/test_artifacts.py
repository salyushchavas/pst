"""make_file (artifacts.py): the files Ask makes from a spec. Every table's rows are all written (a workbook goes on
over more sheets, PDF and Word hold every row), computed columns are real Excel formulas, data text is never a
formula, and a bad spec comes back as a clear message, never an exception. Made-up data only."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from xml.etree import ElementTree as ET

import pypdf
import pytest

from pstviewer import artifacts, xlsx
from pstviewer.artifacts import ListSource, MadeFile, make_file

M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
C = "http://schemas.openxmlformats.org/drawingml/2006/chart"

PEOPLE = ["Kavya Raghunathan", "Ravi Kumar", "Rhea Castellan", "Dana Whitfield"]
COMPANIES = ["Northwind", "Bluepeak", "Contoso", "Fabrikam"]
CLIENTS = [f"{c} {r}" for c in COMPANIES for r in ("North", "South", "East", "West", "Central")]


# ------------------------------------------------------------------------------------------------ reading files

class Cell:
    def __init__(self, value, formula, style, kind):
        self.value, self.formula, self.style, self.kind = value, formula, style, kind

    def __repr__(self):
        return f"Cell({self.value!r}, f={self.formula!r})"


def _number(text: str):
    n = float(text)
    return int(n) if n.is_integer() and "." not in text and "E" not in text.upper() else n


def read_xlsx(data: bytes) -> dict[str, dict[str, Cell]]:
    """Each sheet (in order) as {cell ref: Cell}: its value (text, number or cached formula value), formula,
    style index and type."""
    z = zipfile.ZipFile(io.BytesIO(data))
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    out: dict[str, dict[str, Cell]] = {}
    for sh in wb.iter(f"{{{M}}}sheet"):
        root = ET.fromstring(z.read("xl/" + rels[sh.get(f"{{{R}}}id")]))
        cells = {}
        for c in root.iter(f"{{{M}}}c"):
            f, v, t = c.find(f"{{{M}}}f"), c.find(f"{{{M}}}v"), c.get("t")
            if t == "inlineStr":
                value = "".join(x.text or "" for x in c.iter(f"{{{M}}}t"))
            elif v is None:
                value = None
            elif t in ("str", "e"):
                value = v.text
            elif t == "b":
                value = v.text == "1"
            else:
                value = _number(v.text)
            cells[c.get("r")] = Cell(value, f.text if f is not None else None, int(c.get("s", "0")), t)
        out[sh.get("name")] = cells
    return out


def table_rows(cells: dict[str, Cell]) -> list[list]:
    """A sheet's cells as rows of values from row 1 (column A first)."""
    rows: dict[int, dict[int, object]] = {}
    for ref, cell in cells.items():
        m = re.fullmatch(r"([A-Z]+)(\d+)", ref)
        col = 0
        for ch in m.group(1):
            col = col * 26 + ord(ch) - 64
        rows.setdefault(int(m.group(2)), {})[col - 1] = cell.value
    width = max((max(r) for r in rows.values()), default=-1) + 1
    return [[rows.get(n, {}).get(i) for i in range(width)] for n in range(1, max(rows, default=0) + 1)]


def fills(data: bytes) -> list[str | None]:
    """Each cell style's fill colour ("FFRRGGBB") or None."""
    z = zipfile.ZipFile(io.BytesIO(data))
    st = ET.fromstring(z.read("xl/styles.xml"))
    fill_list = []
    for f in st.find(f"{{{M}}}fills"):
        fg = f.find(f".//{{{M}}}fgColor")
        fill_list.append(fg.get("rgb") if fg is not None else None)
    return [fill_list[int(xf.get("fillId", "0"))] for xf in st.find(f"{{{M}}}cellXfs")]


def docx_xml(data: bytes, part: str = "word/document.xml") -> ET.Element:
    return ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read(part))


def docx_text(root: ET.Element) -> str:
    """The words of each paragraph (a no-break space Word keeps before a dash read as a space)."""
    return "\n".join("".join(t.text or "" for t in p.iter(f"{{{W}}}t")) for p in root.iter(f"{{{W}}}p")).replace(
        "\xa0", " ")


def pdf_text(data: bytes) -> str:
    return "\n".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages)


# ------------------------------------------------------------------------------------------------ made-up data

def invoices(n: int = 300) -> ListSource:
    rows = []
    for i in range(n):
        rows.append([f"INV-{i:04d}", CLIENTS[(i * 7) % len(CLIENTS)], PEOPLE[i % len(PEOPLE)],
                     f"2024-{1 + i % 12:02d}-{1 + i % 27:02d}", 1 + i % 5,
                     round(40 + (i * 37) % 400 + 0.25 * (i % 4), 2)])
    return ListSource(["Invoice", "Client", "Owner", "Date", "Qty", "Price"], rows, [f"Mail {i}" for i in range(n)])


def by_client(src: ListSource) -> ListSource:
    totals: dict[str, list] = {}
    for r in src.data:
        t = totals.setdefault(r[1], [0, 0.0])
        t[0] += 1
        t[1] += r[4] * r[5]
    return ListSource(["Client", "Invoices", "Amount"], [[c, n, round(a, 2)] for c, (n, a) in sorted(totals.items())])


# ------------------------------------------------------------------------------------------------ workbooks

def test_split_by_client_gives_a_sheet_each_and_a_summary_sheet_with_totals():
    src = invoices()
    summary = by_client(src)
    spec = {"format": "xlsx", "title": "Invoices by client", "parts": [
        {"type": "summary", "source": "by_client", "sheet": "Summary", "totals": True},
        {"type": "table", "source": "invoices", "split_by": "Client", "totals": ["Price"],
         "columns": ["Invoice", "Client", "Owner", {"name": "Date", "format": "date"}, "Qty",
                     {"name": "Price", "format": "currency"}]}]}
    made = make_file(spec, {"invoices": src, "by_client": summary})
    assert made.ok, made.error
    name, data, media, text = made
    assert name == "Invoices by client.xlsx" and media.endswith("spreadsheetml.sheet")
    book = read_xlsx(data)
    assert list(book) == ["Summary"] + sorted(CLIENTS)
    assert "21 sheets" in text and "split by Client into 20 sheets" in text

    # every invoice is on its client's sheet, once
    seen = []
    for client in CLIENTS:
        rows = table_rows(book[client])
        head, body, foot = rows[0], rows[1:-1], rows[-1]
        assert head == ["S.No", "Invoice", "Client", "Owner", "Date", "Qty", "Price"]
        mine = [r for r in src.data if r[1] == client]
        assert len(body) == len(mine)
        assert [r[0] for r in body] == list(range(1, len(mine) + 1))
        assert all(r[2] == client for r in body)
        seen += [r[1] for r in body]
        # the total row: a SUM over this sheet's rows, with the value it gives
        last = len(body) + 1
        cell = book[client][f"G{last + 1}"]
        assert cell.formula == f"SUM(G2:G{last})"
        assert cell.value == pytest.approx(sum(r[5] for r in mine))
        assert foot[1] == "Total"
    assert sorted(seen) == sorted(r[0] for r in src.data)

    # the summary sheet: one row per client, totals as formulas
    rows = table_rows(book["Summary"])
    assert [r[1] for r in rows[1:-1]] == [r[0] for r in summary.data]
    n = len(summary.data) + 1
    assert book["Summary"][f"C{n + 1}"].formula == f"SUM(C2:C{n})"
    assert book["Summary"][f"C{n + 1}"].value == len(src.data)
    assert book["Summary"][f"D{n + 1}"].value == pytest.approx(sum(r[2] for r in summary.data))
    # a workbook with formulas is worked out again when it opens
    assert b'fullCalcOnLoad="1"' in zipfile.ZipFile(io.BytesIO(data)).read("xl/workbook.xml")


def test_computed_columns_are_excel_formulas_of_their_own_row_with_the_right_values():
    rows = [[f"Item {k}", k % 7 + 1, 12.5 * (k % 9 + 1)] for k in range(40)]
    spec = {"format": "xlsx", "title": "Lines", "parts": [{
        "type": "table", "source": "lines", "sort": "-Price",
        "computed": [{"name": "Amount", "formula": "=C{row}*D{row}", "format": "currency"},
                     {"name": "Band", "formula": '=IF([Amount]>100,"Large","Small")'},
                     {"name": "Third", "formula": "=ROUND(E{row}/3, 2)"}],
        "totals": ["Amount"]}]}
    made = make_file(spec, {"lines": ListSource(["Item", "Qty", "Price"], rows)})
    assert made.ok, made.error
    sheet = read_xlsx(made.data)["Lines"]
    body = table_rows(sheet)[1:-1]
    assert len(body) == 40
    prices = [r[3] for r in body]
    assert prices == sorted(prices, reverse=True)
    for n, row in enumerate(body, start=2):
        qty, price = row[2], row[3]
        assert sheet[f"E{n}"].formula == f"C{n}*D{n}"
        assert sheet[f"E{n}"].value == pytest.approx(qty * price)
        assert sheet[f"F{n}"].formula == f'IF(E{n}>100,"Large","Small")'
        assert sheet[f"F{n}"].kind == "str"
        assert sheet[f"F{n}"].value == ("Large" if qty * price > 100 else "Small")
        assert sheet[f"G{n}"].formula == f"ROUND(E{n}/3,2)"
        assert sheet[f"G{n}"].value == pytest.approx(round(qty * price / 3 + 1e-12, 2))
    total = sheet[f"E{len(body) + 2}"]
    assert total.formula == f"SUM(E2:E{len(body) + 1})"
    assert total.value == pytest.approx(sum(r[1] * r[2] for r in rows))
    assert "E Amount (formula =C{row}*D{row})" in made.summary


def test_duplicates_are_highlighted_in_the_workbook_word_and_pdf():
    ids = ["INV-1", "INV-2", "INV-3", "INV-2", "INV-4", "INV-5", "INV-5", "INV-5", "INV-6"]
    src = ListSource(["Invoice", "Amount"], [[v, 10 * k] for k, v in enumerate(ids)])
    spec = {"format": "xlsx", "title": "Dupes", "parts": [{
        "type": "table", "source": "t", "highlight": [{"column": "Invoice", "rule": "duplicates", "color": "yellow"},
                                                     {"column": "Amount", "rule": "greater", "value": 70,
                                                      "color": "red"}]}]}
    made = make_file(spec, {"t": src})
    assert made.ok, made.error
    sheet = read_xlsx(made.data)["Dupes"]
    fill_of = fills(made.data)
    dupes = {v for v in ids if ids.count(v) > 1}
    for n, v in enumerate(ids, start=2):
        want = "FFFFF2CC" if v in dupes else None
        assert sheet[f"B{n}"].value == v
        assert fill_of[sheet[f"B{n}"].style] == want, v
        assert fill_of[sheet[f"C{n}"].style] == ("FFFDE2E1" if 10 * (n - 2) > 70 else None)
    dup_cells = sum(1 for v in ids if v in dupes)
    assert made.details["tables"][0]["highlighted"] == dup_cells + sum(1 for k in range(len(ids)) if 10 * k > 70)
    assert f"Highlighted cells: {made.details['tables'][0]['highlighted']}" in made.summary

    word = make_file(dict(spec, format="docx"), {"t": src})
    assert word.ok, word.error
    shaded = docx_xml(word.data).findall(f".//{{{W}}}shd[@{{{W}}}fill='FFF2CC']")
    assert len(shaded) == dup_cells
    pdf = make_file(dict(spec, format="pdf"), {"t": src})
    assert pdf.ok and pdf.details["tables"][0]["highlighted"] == made.details["tables"][0]["highlighted"]


def test_a_native_chart_part_is_valid_with_its_relationships_and_content_types():
    src = by_client(invoices())
    spec = {"format": "xlsx", "title": "Amounts", "parts": [
        "Amounts by client, largest first.",
        {"type": "chart", "source": "s", "chart": {"type": "column", "x": "Client", "y": "Amount",
                                                   "format": "currency", "sort": "-y", "top": 10,
                                                   "title": "Amount by client"}}]}
    made = make_file(spec, {"s": src})
    assert made.ok, made.error
    z = zipfile.ZipFile(io.BytesIO(made.data))
    names = z.namelist()
    for part in ("xl/charts/chart1.xml", "xl/drawings/drawing1.xml", "xl/drawings/_rels/drawing1.xml.rels",
                 "xl/worksheets/_rels/sheet1.xml.rels"):
        assert part in names
        ET.fromstring(z.read(part))                     # well-formed XML
    types = ET.fromstring(z.read("[Content_Types].xml"))
    overrides = {o.get("PartName"): o.get("ContentType") for o in types.iter(f"{{{CT}}}Override")}
    assert overrides["/xl/charts/chart1.xml"] == "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
    assert overrides["/xl/drawings/drawing1.xml"] == "application/vnd.openxmlformats-officedocument.drawing+xml"
    sheet_rels = ET.fromstring(z.read("xl/worksheets/_rels/sheet1.xml.rels"))
    (rel,) = list(sheet_rels)
    assert rel.get("Target") == "../drawings/drawing1.xml" and rel.get("Type").endswith("/drawing")
    assert b'<drawing r:id="rId1"/>' in z.read("xl/worksheets/sheet1.xml")
    (crel,) = list(ET.fromstring(z.read("xl/drawings/_rels/drawing1.xml.rels")))
    assert crel.get("Target") == "../charts/chart1.xml" and crel.get("Type").endswith("/chart")
    assert f'r:id="{crel.get("Id")}"'.encode() in z.read("xl/drawings/drawing1.xml")

    # the chart's references point at its data table on the sheet, and its caches hold the same values
    chart = ET.fromstring(z.read("xl/charts/chart1.xml"))
    assert chart.find(f".//{{{C}}}barChart/{{{C}}}barDir").get("val") == "col"
    book = read_xlsx(made.data)
    sheet = book["Overview"]
    cat_ref = chart.find(f".//{{{C}}}cat//{{{C}}}f").text
    val_ref = chart.find(f".//{{{C}}}val//{{{C}}}f").text
    name_ref = chart.find(f".//{{{C}}}ser/{{{C}}}tx//{{{C}}}f").text
    assert cat_ref.startswith("'Overview'!")
    r1, r2 = map(int, re.findall(r"\$(\d+)", cat_ref))
    cats = [sheet[f"A{n}"].value for n in range(r1, r2 + 1)]
    vals = [sheet[f"B{n}"].value for n in range(r1, r2 + 1)]
    cache_cats = [p.find(f"{{{C}}}v").text for p in chart.find(f".//{{{C}}}cat").iter(f"{{{C}}}pt")]
    cache_vals = [float(p.find(f"{{{C}}}v").text) for p in chart.find(f".//{{{C}}}val").iter(f"{{{C}}}pt")]
    assert cats == cache_cats and vals == pytest.approx(cache_vals)
    # the ten largest, largest first, then the rest folded into Other
    assert len(vals) == 11 and cats[-1] == "Other" and vals[:-1] == sorted(vals[:-1], reverse=True)
    assert val_ref == f"'Overview'!$B${r1}:$B${r2}"
    assert name_ref == f"'Overview'!$B${r1 - 1}:$B${r1 - 1}" and sheet[f"B{r1 - 1}"].value == "Amount"
    # one value axis, from zero
    assert len(chart.findall(f".//{{{C}}}valAx")) == 1
    assert chart.find(f".//{{{C}}}valAx/{{{C}}}scaling/{{{C}}}min").get("val") in ("0", "0.0")
    assert "Other" in made.summary
    assert made.details["charts"][0]["type"] == "column"


def test_a_word_file_holds_headings_words_a_table_and_a_native_chart():
    src = invoices(60)
    summary = by_client(src)
    spec = {"format": "docx", "title": "Client review", "parts": [
        {"type": "text",
         "text": "## Findings\nThe **largest** client this year is in the table below.\n- Paid on time"},
        {"type": "chart", "source": "by_client", "chart": {"type": "bar", "x": "Client", "y": "Amount",
                                                           "format": "currency", "sort": "-y", "top": 8,
                                                           "title": "Amount by client"}},
        {"type": "table", "source": "invoices", "title": "Every invoice", "columns": ["Invoice", "Client", "Qty"]}]}
    made = make_file(spec, {"invoices": src, "by_client": summary})
    assert made.ok, made.error
    assert made.name == "Client review.docx"
    doc = docx_xml(made.data)
    styles = [(p.find(f".//{{{W}}}pStyle").get(f"{{{W}}}val"), "".join(t.text or "" for t in p.iter(f"{{{W}}}t")))
              for p in doc.iter(f"{{{W}}}p") if p.find(f".//{{{W}}}pStyle") is not None]
    assert ("Title", "Client review") in styles
    assert ("Heading2", "Findings") in styles and ("Heading2", "Every invoice") in styles
    text = docx_text(doc)
    assert "The largest client this year is in the table below." in text and "Paid on time" in text
    # the invoices table: every row
    tables = doc.findall(f".//{{{W}}}tbl")
    invoice_table = next(t for t in tables if "INV-0000" in "".join(x.text or "" for x in t.iter(f"{{{W}}}t")))
    assert len(invoice_table.findall(f"{{{W}}}tr")) == 1 + len(src.data)
    for r in src.data:
        assert r[0] in text
    # a native chart: its drawing, part, relationships, content types and embedded workbook
    z = zipfile.ZipFile(io.BytesIO(made.data))
    chart_ref = doc.find(f".//{{{C}}}chart")
    rid = chart_ref.get(f"{{{R}}}id")
    rels = {r.get("Id"): r for r in ET.fromstring(z.read("word/_rels/document.xml.rels"))}
    assert rels[rid].get("Target") == "charts/chart1.xml" and rels[rid].get("Type").endswith("/chart")
    chart = ET.fromstring(z.read("word/charts/chart1.xml"))
    assert chart.find(f".//{{{C}}}barDir").get("val") == "bar"
    ext = chart.find(f"{{{C}}}externalData").get(f"{{{R}}}id")
    (emb,) = [r for r in ET.fromstring(z.read("word/charts/_rels/chart1.xml.rels")) if r.get("Id") == ext]
    target = "word/" + emb.get("Target").replace("../", "")
    book = read_xlsx(z.read(target))
    assert "Sheet1" in book
    types = ET.fromstring(z.read("[Content_Types].xml"))
    assert any(d.get("Extension") == "xlsx" for d in types.iter(f"{{{CT}}}Default"))
    assert any(o.get("PartName") == "/word/charts/chart1.xml" for o in types.iter(f"{{{CT}}}Override"))


# ------------------------------------------------------------------------------------------------ no row lost

def _many(n: int) -> ListSource:
    return ListSource(["Ref", "Owner", "Amount"],
                      [[f"R{k:05d}", PEOPLE[k % len(PEOPLE)], k * 1.5] for k in range(n)])


def test_a_pdf_of_20000_rows_holds_every_row():
    made = make_file({"format": "pdf", "title": "Every row", "parts": [{"type": "table", "source": "t"}]},
                     {"t": _many(20_000)})
    assert made.ok, made.error
    found = set(re.findall(r"R\d{5}", pdf_text(made.data)))
    assert found == {f"R{k:05d}" for k in range(20_000)}
    assert "20,000 rows" in made.summary


def test_a_word_file_of_20000_rows_holds_every_row():
    made = make_file({"format": "docx", "title": "Every row", "parts": [{"type": "table", "source": "t"}]},
                     {"t": _many(20_000)})
    assert made.ok, made.error
    doc = docx_xml(made.data)
    (table,) = doc.findall(f".//{{{W}}}tbl")
    assert len(table.findall(f"{{{W}}}tr")) == 20_001
    found = set(re.findall(r"R\d{5}", docx_text(doc)))
    assert len(found) == 20_000


class _LongSource:
    """Rows made as they are read (never a list): a workbook past Excel's row limit."""
    columns = ["Ref", "Amount"]
    title = "Long"

    def __init__(self, n: int):
        self.n = n

    def rows(self):
        for k in range(self.n):
            yield (f"R{k:07d}", k % 1000)


@pytest.mark.slow
def test_1048600_rows_go_on_over_a_second_sheet_with_no_row_lost():
    n = 1_048_600
    made = make_file({"format": "xlsx", "title": "Long", "parts": [{"type": "table", "source": "long",
                                                                     "totals": True}]}, {"long": _LongSource(n)})
    assert made.ok, made.error
    z = zipfile.ZipFile(io.BytesIO(made.data))
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    assert [s.get("name") for s in wb.iter(f"{{{M}}}sheet")] == ["Long", "Long (2)"]
    sno = re.compile(rb'<c r="A(\d+)" s="\d+"><v>(\d+)</v>')
    numbers = []
    for part in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"):
        xml = z.read(part)
        assert xml.count(b"<row ") <= xlsx.MAX_ROWS
        numbers += [int(m.group(2)) for m in sno.finditer(xml)]
    assert numbers == list(range(1, n + 1))
    last = z.read("xl/worksheets/sheet2.xml")
    assert b"R1048599" in last and b"continued on the next sheet" in z.read("xl/worksheets/sheet1.xml")[-4000:]
    # the total covers rows on two sheets, so it is written as its value
    assert f"<v>{sum(k % 1000 for k in range(n))}</v>".encode() in last
    assert "Long (2)" in made.summary and "1,048,600 rows" in made.summary


def test_a_source_that_gives_fewer_rows_when_read_again_gives_no_file():
    class Shrinking:
        columns = ["Ref"]

        def __init__(self):
            self.passes = 0

        def rows(self):
            self.passes += 1
            n = 10 if self.passes == 1 else 9
            return iter([[f"R{k}"] for k in range(n)])

    for fmt in ("xlsx", "csv", "pdf", "docx"):
        made = make_file({"format": fmt, "title": "x", "parts": [{"type": "table", "source": "s"}]},
                         {"s": Shrinking()})
        assert not made.ok and made.data == b"", fmt
        assert "came out short" in made.error and "9 of 10 rows" in made.error, made.error


# ------------------------------------------------------------------------------------------------ text stays text

FORMULA_LIKE = ['=HYPERLINK("http://example.test","open")', "+cmd", "-1+2", "@SUM(1)", "=1+1", "\tTab"]


def test_cells_that_look_like_formulas_stay_text():
    src = ListSource(["=Name", "Note"], [[v, f"row {k}"] for k, v in enumerate(FORMULA_LIKE)])
    spec = {"format": "xlsx", "title": "Text", "parts": [{"type": "table", "source": "t"}]}
    made = make_file(spec, {"t": src})
    assert made.ok, made.error
    sheet = read_xlsx(made.data)["Text"]
    assert all(c.formula is None for c in sheet.values())
    assert sheet["B1"].value == "=Name" and sheet["B1"].kind == "inlineStr"
    for n, v in enumerate(FORMULA_LIKE, start=2):
        assert sheet[f"B{n}"].kind == "inlineStr"
        assert sheet[f"B{n}"].value == v
    # CSV: what a spreadsheet would run gets an apostrophe
    made = make_file(dict(spec, format="csv"), {"t": src})
    assert made.ok and made.name == "Text.csv"
    text = made.data.decode("utf-8")
    assert text.startswith("\ufeff") and "\r\n" in text
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    assert rows[0] == ["S.No", "'=Name", "Note"]
    assert [r[1] for r in rows[1:]] == ["'" + v for v in FORMULA_LIKE]
    # Word and PDF show them as written
    word = make_file(dict(spec, format="docx"), {"t": src})
    assert '=HYPERLINK("http://example.test","open")' in docx_text(docx_xml(word.data))
    pdf = make_file(dict(spec, format="pdf"), {"t": src})
    assert "+cmd" in pdf_text(pdf.data)


def test_unicode_and_very_long_cells():
    words = "Rhea Castellan — café, naïve; 日本語のメモ; Ελληνικά; emoji 😀 ✓"
    long_text = "Kavya " + "x" * 40_000 + " end"
    src = ListSource(["Name", "Note"], [[words, long_text], ["Ravi Kumar", "short"]])
    spec = {"format": "xlsx", "title": "Unicode", "parts": [{"type": "table", "source": "t"}]}
    made = make_file(spec, {"t": src})
    assert made.ok, made.error
    sheet = read_xlsx(made.data)["Unicode"]
    assert sheet["B2"].value == words
    cut = sheet["C2"].value
    assert cut.startswith("Kavya xxx") and len(cut.encode("utf-16-le")) // 2 <= xlsx.MAX_CELL_UNITS
    assert "longer than a cell holds" in made.summary
    assert sheet["B3"].value == "Ravi Kumar"
    # the CSV holds the long cell whole
    made = make_file(dict(spec, format="csv"), {"t": src})
    text = made.data.decode("utf-8")
    assert words in text and long_text in text
    # Word has no cell limit: the long cell is whole, and its summary says nothing was cut
    word = make_file(dict(spec, format="docx"), {"t": src})
    text = docx_text(docx_xml(word.data))
    assert words in text and long_text in text and "cut" not in word.summary
    pdf = make_file(dict(spec, format="pdf"), {"t": src})
    assert pdf.ok, pdf.error
    found = pdf_text(pdf.data)
    assert "Rhea Castellan" in found and "café" in found and "Ravi Kumar" in found
    # what its built-in font cannot draw is shown as "?", and the summary says so (offering the other files)
    assert "show as '?' in 1 table cell." in pdf.summary and "keep every character" in pdf.summary
    assert pdf.details["tables"][0]["unshown_cells"] == 1
    assert "?" not in make_file(dict(spec, format="xlsx"), {"t": src}).summary


def test_pdf_writes_currency_signs_it_has_no_glyph_for_as_letters():
    src = ListSource(["Client", "Amount"], [["Northwind", 1200.5], ["Bluepeak", 99]])
    spec = {"format": "pdf", "title": "Fees", "parts": [{
        "type": "table", "source": "t", "totals": ["Amount"],
        "columns": ["Client", {"name": "Amount", "format": {"type": "currency", "symbol": "₹"}}]}]}
    made = make_file(spec, {"t": src})
    assert made.ok, made.error
    found = pdf_text(made.data)
    assert "Rs.1,200.50" in found and "Rs.1,299.50" in found and "?" not in found
    assert "show as '?'" not in made.summary


def test_pdf_counts_what_it_cannot_draw_in_words_and_chart_labels():
    src = ListSource(["City", "Sales"], [["Αθήνα", 10], ["Kyiv", 5], ["東京", 7]])
    spec = {"format": "pdf", "title": "Sales", "parts": [
        "Notes: Ελληνικά ✓",
        {"type": "chart", "source": "t", "chart": {"type": "column", "x": "City", "y": "Sales"}}]}
    made = make_file(spec, {"t": src})
    assert made.ok, made.error
    assert "2 chart labels" in made.summary and "8 characters of your words" in made.summary, made.summary


def test_a_lone_surrogate_never_stops_a_csv():
    """Text from a damaged source can hold half of a character (a lone surrogate): no UTF-8 file can hold it, so
    it is left out of the cell, the file is made and the summary counts the cells."""
    src = ListSource(["Name", "Note"], [["ab\ud800cd", "fine"], ["Ravi Kumar", "x\udfffy"], ["Dana Whitfield", "ok"]])
    made = make_file({"format": "csv", "parts": [{"type": "table", "source": "t"}]}, {"t": src})
    assert made.ok, made.error
    rows = list(csv.reader(io.StringIO(made.data.decode("utf-8-sig"))))
    assert rows[1][1:] == ["abcd", "fine"] and rows[2][1:] == ["Ravi Kumar", "xy"]
    assert "2 cells held half of a broken character" in made.summary
    assert made.details["tables"][0]["broken_cells"] == 2
    # a zip of CSVs: split by the damaged column, its file names cleaned too
    made = make_file({"format": "csv", "parts": [{"type": "table", "source": "t", "split_by": "Name"}]}, {"t": src})
    assert made.ok and made.name.endswith(".zip"), made.error
    names = zipfile.ZipFile(io.BytesIO(made.data)).namelist()
    assert "abcd.csv" in names and len(names) == 3
    for fmt in ("xlsx", "docx", "pdf"):
        assert make_file({"format": fmt, "parts": [{"type": "table", "source": "t"}]}, {"t": src}).ok, fmt


# ------------------------------------------------------------------------------------------------ layout

def test_filters_sort_and_renamed_columns_with_number_formats():
    src = invoices(120)
    spec = {"format": "xlsx", "title": "Big invoices", "parts": [{
        "type": "table", "source": "invoices", "sheet": "Big ones",
        "columns": [{"name": "Invoice", "as": "Invoice no."}, "Owner", {"name": "Price", "format": "currency"}],
        "filter": [{"column": "Price", "op": ">", "value": 300}, {"column": "Client", "op": "contains",
                                                                  "value": "northwind"}],
        "sort": [{"column": "Price", "desc": True}], "widths": {"Owner": 30}}]}
    made = make_file(spec, {"invoices": src})
    assert made.ok, made.error
    book = read_xlsx(made.data)
    rows = table_rows(book["Big ones"])
    assert rows[0] == ["S.No", "Invoice no.", "Owner", "Price"]
    want = sorted((r for r in src.data if r[5] > 300 and "northwind" in r[1].lower()), key=lambda r: -r[5])
    assert [r[1] for r in rows[1:]] == [r[0] for r in want]
    assert f"its filters kept {len(want)} of 120" in made.summary
    z = zipfile.ZipFile(io.BytesIO(made.data))
    assert b'formatCode="&quot;$&quot;#,##0.00;-&quot;$&quot;#,##0.00"' in z.read("xl/styles.xml")
    assert b'<col min="3" max="3" width="30.0"' in z.read("xl/worksheets/sheet1.xml")


def test_subtotals_by_a_column_and_a_grand_total():
    src = ListSource(["Client", "Amount"], [["Northwind", 10], ["Bluepeak", 5], ["Northwind", 20], ["Bluepeak", 7],
                                            ["Contoso", 1]])
    spec = {"format": "xlsx", "title": "Sub", "parts": [{"type": "table", "source": "t", "sort": "Client",
                                                         "subtotal_by": "Client", "totals": {"Amount": "sum"}}]}
    made = make_file(spec, {"t": src})
    assert made.ok, made.error
    sheet = read_xlsx(made.data)["Sub"]
    rows = table_rows(sheet)
    labels = [r[1] for r in rows[1:]]
    assert labels == ["Bluepeak", "Bluepeak", "Bluepeak subtotal", "Contoso", "Contoso subtotal", "Northwind",
                      "Northwind", "Northwind subtotal", "Total"]
    assert sheet["C4"].formula == "SUBTOTAL(9,C2:C3)" and sheet["C4"].value == 12
    assert sheet["C9"].formula == "SUBTOTAL(9,C7:C8)" and sheet["C9"].value == 30
    assert sheet["C10"].formula == "SUBTOTAL(9,C2:C9)" and sheet["C10"].value == 43


def test_explicit_sheets_and_a_provenance_column():
    src = invoices(30)
    spec = {"format": "xlsx", "title": "Pack", "sheets": [
        {"name": "Notes", "parts": ["# Read me\nMade for **Dana Whitfield**.",
                                    {"type": "chart", "source": "inv", "chart": {"type": "pie", "x": "Owner",
                                                                                 "y": "Qty", "agg": "sum"}}]},
        {"name": "Data", "parts": [{"type": "table", "source": "inv", "columns": ["Invoice", "Qty"],
                                    "source_column": "Found in"}]}]}
    made = make_file(spec, {"inv": src})
    assert made.ok, made.error
    book = read_xlsx(made.data)
    assert list(book) == ["Notes", "Data"]
    rows = table_rows(book["Data"])
    assert rows[0] == ["S.No", "Invoice", "Qty", "Found in"]
    assert [r[3] for r in rows[1:]] == src.sources
    assert any(c.value == "Read me" for c in book["Notes"].values())


def test_a_csv_of_a_split_table_is_a_zip_of_csvs_and_csv_leaves_out_words():
    src = invoices(40)
    spec = {"format": "csv", "title": "By owner", "parts": [
        "These words are not in a CSV.",
        {"type": "table", "source": "inv", "split_by": "Owner", "columns": ["Invoice", "Owner", "Qty"],
         "totals": ["Qty"]}]}
    made = make_file(spec, {"inv": src})
    assert made.ok, made.error
    assert made.name == "By owner.zip" and made.media_type == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(made.data))
    assert sorted(z.namelist()) == sorted(f"{p}.csv" for p in PEOPLE)
    total = 0
    for person in PEOPLE:
        rows = list(csv.reader(io.StringIO(z.read(f"{person}.csv").decode("utf-8-sig"))))
        assert rows[0] == ["S.No", "Invoice", "Owner", "Qty"]
        body = rows[1:-1]
        assert all(r[2] == person for r in body)
        assert rows[-1][3] == str(sum(int(r[3]) for r in body))
        total += len(body)
    assert total == 40
    assert "1 text or chart part was left out" in made.summary


def test_thousands_of_split_values_work_and_too_many_are_refused_clearly(monkeypatch):
    rows = [[f"Client {k:04d}", k] for k in range(2_000)]
    made = make_file({"format": "xlsx", "title": "Many", "parts": [{"type": "table", "source": "t",
                                                                     "split_by": "Client"}]},
                     {"t": ListSource(["Client", "N"], rows)})
    assert made.ok, made.error
    names = list(read_xlsx(made.data))
    assert len(names) == 2_000 and len(set(n.casefold() for n in names)) == 2_000
    monkeypatch.setattr(artifacts, "MAX_SPLIT", 50)
    made = make_file({"format": "pdf", "title": "Many", "parts": [{"type": "table", "source": "t",
                                                                    "split_by": "Client"}]},
                     {"t": ListSource(["Client", "N"], rows[:60])})
    assert not made.ok
    assert "split_by 'Client' has 60 different values" in made.error and "at most 50" in made.error


def test_sheet_names_are_valid_and_unique():
    bad = ["Rhea/Castellan", "Rhea\\Castellan", "Q1: plan", "a" * 40, "[Contoso]", "History", "history?", "*"]
    rows = [[v, k] for k, v in enumerate(bad)]
    made = make_file({"format": "xlsx", "title": "Names", "parts": [{"type": "table", "source": "t",
                                                                      "split_by": "Name"}]},
                     {"t": ListSource(["Name", "N"], rows)})
    assert made.ok, made.error
    names = list(read_xlsx(made.data))
    assert len(names) == len(bad) == len({n.casefold() for n in names})
    for n in names:
        assert 1 <= len(n) <= 31 and not re.search(r"[\\/?*\[\]:]", n) and n.casefold() != "history"


# ------------------------------------------------------------------------------------------------ errors

SRC = {"t": ListSource(["Client", "Amount", "Note"], [["Northwind", 5, "a"], ["Bluepeak", -2, "b"]])}
BAD = [
    ({"format": "pptx", "parts": ["x"]}, "format 'pptx' is not one of: xlsx, csv, pdf, docx"),
    ({"format": "xlsx"}, "needs parts"),
    ({"format": "xlsx", "parts": []}, "parts must be a non-empty list"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "nope"}]},
     "there is no source named 'nope'. Sources: 't'"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t", "columns": ["Clinet"]}]},
     "column 'Clinet' is not a column. The columns are: 'Client', 'Amount', 'Note'"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t", "computed": [{"name": "X", "formula": "=C5*2"}]}]},
     "'C5' is a fixed cell"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t",
                                   "computed": [{"name": "X", "formula": "=C{row-1}"}]}]}, "refers to another row"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t",
                                   "computed": [{"name": "X", "formula": "=EXEC(C{row})"}]}]}, "EXEC"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t",
                                   "computed": [{"name": "X", "formula": "=Sheet2!C{row}"}]}]}, "own sheet"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t",
                                   "computed": [{"name": "X", "formula": "=E{row}+1"}]}]}, "refers to itself"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t", "totals": {"Note": "sum"}}]},
     "column 'Note' holds text, so it has no sum"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t", "highlight": [{"column": "Note",
                                                                                 "rule": "sparkle"}]}]},
     "'sparkle' is not one of"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t", "highlight": [{"column": "Note",
                                                                                 "rule": "duplicates",
                                                                                 "color": "rainbow"}]}]},
     "color 'rainbow' is not a colour name"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t", "colour_me": 1}]}, "unknown field(s) colour_me"),
    ({"format": "xlsx", "parts": [{"type": "chart", "source": "t", "chart": {"type": "radar", "x": "Client",
                                                                             "y": "Amount"}}]}, "radar"),
    ({"format": "xlsx", "parts": [{"type": "chart", "source": "t", "chart": {"type": "pie", "x": "Client",
                                                                             "y": "Amount"}}]}, "negative"),
    ({"format": "pdf", "sheets": [{"name": "a", "parts": ["x"]}]}, "sheets are for an Excel file"),
    ({"format": "csv", "parts": ["only words"]}, "a CSV file holds tables"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t", "filter": [{"column": "Amount", "op": "between",
                                                                               "value": 3}]}]},
     "between takes two values"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t", "split_by": "Nope"}]}, "split_by column 'Nope'"),
    ({"format": "xlsx", "parts": [{"type": "table", "source": "t", "columns": ["Client", {"name": "Client"}]}]},
     "two columns are named 'Client'"),
]


@pytest.mark.parametrize("spec,message", BAD, ids=[m[:30] for _, m in BAD])
def test_an_invalid_spec_gives_a_clear_message_and_no_file(spec, message):
    made = make_file(spec, SRC)
    assert isinstance(made, MadeFile) and not made.ok
    assert made.data == b"" and made.name == ""
    assert message.lower() in made.error.lower(), made.error
    assert made.error.startswith("The file was not made: ")


@pytest.mark.parametrize("spec,sources", [(None, SRC), ("xlsx", SRC), ({"format": "xlsx", "parts": [1]}, SRC),
                                          ({"format": "xlsx", "parts": [{"type": "table", "source": "t"}]}, None),
                                          ({"format": "xlsx", "parts": [{"type": "table", "source": "t"}]},
                                           {"t": 42})])
def test_make_file_never_raises(spec, sources):
    made = make_file(spec, sources)
    assert not made.ok and made.error


def test_a_source_that_fails_while_read_gives_a_message_not_an_exception():
    class Broken:
        columns = ["A"]

        def rows(self):
            yield ["fine"]
            raise RuntimeError("disk went away")

    made = make_file({"format": "xlsx", "parts": [{"type": "table", "source": "b"}]}, {"b": Broken()})
    assert not made.ok and "RuntimeError" in made.error and "disk went away" not in made.error



# ------------------------------------------------------------------------------------------------ verifier fixes

def test_split_groups_numbers_however_typed_but_never_true_with_one():
    src = ListSource(["K", "V"], [[3, 1], [3.0, 2], ["Acme", 3], ["ACME", 4], [True, 5], [1, 6]])
    made = make_file({"format": "xlsx", "parts": [{"type": "table", "source": "t", "split_by": "K"}]}, {"t": src})
    assert made.ok, made.error
    t = made.details["tables"][0]
    assert t["groups"] == ["1", "3", "Acme", "True"] and t["rows"] == [1, 2, 2, 1]
    assert "differ only in capitals or spaces are one group (1 group holds" in made.summary
    sheets = read_xlsx(made.data)
    assert table_rows(sheets["True"])[1][1] is True and table_rows(sheets["1"])[1][1] == 1


def test_duplicates_treat_3_and_3_0_alike_and_true_apart_from_1():
    src = ListSource(["K"], [[3], [3.0], [True], [1]])
    spec = {"format": "pdf", "parts": [{"type": "table", "source": "t",
                                        "highlight": [{"column": "K", "rule": "duplicates"}]}]}
    made = make_file(spec, {"t": src})
    assert made.ok and made.details["tables"][0]["highlighted"] == 2, made.summary


def test_a_chart_with_no_room_left_on_its_sheet_goes_on_a_sheet_of_its_own(monkeypatch):
    monkeypatch.setattr(xlsx, "MAX_ROWS", 40)
    src = ListSource(["Client", "Revenue"], [[c, (i + 1) * 100] for i, c in enumerate(CLIENTS[:10])])
    spec = {"format": "xlsx", "sheets": [{"name": "Data", "parts": [
        {"type": "table", "source": "t"},
        {"type": "chart", "source": "t", "chart": {"type": "bar", "x": "Client", "y": "Revenue",
                                                    "title": "Revenue by client"}}]}]}
    made = make_file(spec, {"t": src})
    assert made.ok, made.error
    z = zipfile.ZipFile(io.BytesIO(made.data))
    assert "xl/charts/chart1.xml" in z.namelist()
    assert list(read_xlsx(made.data)) == ["Data", "Data chart"]
    assert "no room left under the rows of sheet 'Data'" in made.summary and "'Data chart'" in made.summary
    assert made.details["sheets"][-1]["chart_of"] == "Data"


def test_word_and_pdf_keep_seconds_and_word_one_break_per_line_end():
    from datetime import datetime
    src = ListSource(["When", "Text"], [[datetime(2024, 6, 17, 13, 45, 7), "line1\nline2\r\nline3\rline4"],
                                        [datetime(2024, 6, 17, 13, 45), "x"]])
    spec = {"format": "docx", "parts": [{"type": "table", "source": "t"}]}
    xml = zipfile.ZipFile(io.BytesIO(make_file(spec, {"t": src}).data)).read("word/document.xml").decode()
    assert "Jun 17, 2024 13:45:07" in xml and "Jun 17, 2024 13:45<" in xml
    assert xml.count("<w:br/>") == 3 and "\r" not in xml
    found = pdf_text(make_file(dict(spec, format="pdf"), {"t": src}).data)
    assert "13:45:07" in found


def formulas_general(v) -> str:
    from pstviewer import formulas
    return formulas.general(v)


class _Counted:
    """A long table made as it is read (never a list), wide (twenty long fields: a PDF shows it as records) or
    not."""
    columns = ["Ref", "Client", "Amount"] + [f"Field {k}" for k in range(20)]

    def __init__(self, n: int, wide: bool):
        self.n, self.wide = n, wide

    def rows(self):
        for k in range(self.n):
            row = [f"R{k}", CLIENTS[k % len(CLIENTS)], k * 1.5]
            yield row + ([f"Raghunathanfield{j}-{k}" for j in range(20)] if self.wide else [""] * 20)


@pytest.mark.parametrize("fmt,wide", [("pdf", False), ("pdf", True), ("docx", False), ("docx", True)])
def test_page_tables_are_made_as_they_are_drawn(fmt, wide, monkeypatch):
    """PDF and Word never hold a long table's rows as text: each is made as it is drawn (a window of rows at a
    time), records too (a table too wide for the page), highlights included, and every row is still counted."""
    from pstviewer import pdfdoc
    seen = []
    real = pdfdoc.LazyRows._item
    as_records = []
    real_records = pdfdoc._lazy_records
    monkeypatch.setattr(pdfdoc, "_lazy_records", lambda *a: as_records.append(1) or real_records(*a))

    def watch(self, r):
        got = real(self, r)
        seen.append(len(self._kept))
        return got

    monkeypatch.setattr(pdfdoc.LazyRows, "_item", watch)
    monkeypatch.setattr(pdfdoc.LazyRows, "WINDOW", 64)
    n = 400 if wide else 3_000
    cols = ["Ref", "Client", "Amount"] + ([f"Field {k}" for k in range(20)] if wide else [])
    spec = {"format": fmt, "title": "Long", "parts": [{
        "type": "table", "source": "t", "columns": cols, "totals": ["Amount"],
        "highlight": [{"column": "Amount", "rule": "greater", "value": 4000}]}]}
    made = make_file(spec, {"t": _Counted(n, wide)})
    assert made.ok, made.error
    assert seen and max(seen) <= 64
    assert bool(as_records) == wide
    assert made.details["tables"][0]["rows"] == [n]
    assert made.details["tables"][0]["highlighted"] == sum(1 for k in range(n) if k * 1.5 > 4000)
    text = re.sub(r"[\s,]", "", pdf_text(made.data) if fmt == "pdf" else docx_text(docx_xml(made.data)))
    total = sum(k * 1.5 for k in range(n))
    assert "1R0" in text or "1RefR0" in text
    assert f"{n}R{n - 1}" in text or f"{n}RefR{n - 1}" in text
    assert formulas_general(total) in text


def test_lazy_rows_read_forward_keep_a_window_and_mark_a_short_pass():
    from pstviewer import pdfdoc
    passes = []

    def make():
        passes.append(1)
        size = 10 if len(passes) == 1 else 8
        return (([f"r{k}"], {0: (1, 0, 0)} if k % 2 else None) for k in range(size))

    rows = pdfdoc.LazyRows(make, 10)
    assert len(rows) == 10 and rows[:3] == [["r0"], ["r1"], ["r2"]]          # the head, kept once read
    assert rows[:2] == [["r0"], ["r1"]] and len(passes) == 1
    assert rows.made is None
    got = [rows[k] for k in range(10)]                    # a second pass: it gives 8 rows, so 2 come out blank
    assert got[7] == ["r7"] and got[8] == [] and got[9] == [] and rows.made == 8
    assert rows.shade(1, 0) == (1, 0, 0) and rows.shade(2, 0) is None


# ------------------------------------------------------------------------------------------------ edge values

@pytest.mark.parametrize("formula,a,b", [("=YEAR([a])", 1.7e12, 0), ("=SUM([a],[b])", 1e308, 1e308),
                                         ("=MOD([a],[b])", 1e308, 0.12)])
def test_a_cell_error_gives_num_in_its_cell_never_fails_the_file(formula, a, b):
    src = {"t": ListSource(["a", "b"], [[a, b], [2.0, 1.0]])}
    table = {"type": "table", "source": "t", "sno": False, "computed": [{"name": "Z", "formula": formula}]}
    for fmt in ("xlsx", "csv", "pdf", "docx"):
        made = make_file({"format": fmt, "title": "Edge", "parts": [table]}, src)
        assert made.ok, (fmt, made.error)
        if fmt == "xlsx":
            cells = read_xlsx(made.data)["Edge"]
            assert cells["C2"].value == "#NUM!" and cells["C2"].kind == "e" and cells["C2"].formula
        elif fmt == "csv":
            assert list(csv.reader(io.StringIO(made.data.decode("utf-8-sig"))))[1][2] == "#NUM!"


def test_a_csv_keeps_every_digit_of_floats_and_decimals():
    from decimal import Decimal
    values = [1234567.891234567, 123456789012.345678, Decimal("12345678901234567890.12"), 0.1 + 0.2,
              12345678901234567, 1e20, 2.5, Decimal("1.5"), Decimal("NaN")]
    src = {"t": ListSource(["v"], [[v] for v in values])}
    made = make_file({"format": "csv", "parts": [{"type": "table", "source": "t", "sno": False}]}, src)
    assert made.ok, made.error
    got = [r[0] for r in csv.reader(io.StringIO(made.data.decode("utf-8-sig")))][1:]
    assert got == ["1234567.891234567", "123456789012.34567", "12345678901234567890.12", "0.30000000000000004",
                   "12345678901234567", "1e+20", "2.5", "1.5", "NaN"]
    assert [float(g) for g in got[:2]] == values[:2]        # the shortest text that reads back as the same float
    # Word and PDF show a decimal's own digits too; the workbook holds it as a number
    made = make_file({"format": "docx", "parts": [{"type": "table", "source": "t", "sno": False}]}, src)
    assert "12345678901234567890.12" in docx_text(docx_xml(made.data))
    made = make_file({"format": "xlsx", "title": "D", "parts": [{"type": "table", "source": "t", "sno": False}]}, src)
    assert read_xlsx(made.data)["D"]["A4"].value == pytest.approx(1.2345678901234567e19)


def test_continuation_sheets_never_take_a_split_groups_name(monkeypatch):
    monkeypatch.setattr(xlsx, "MAX_ROWS", 30)
    rows = [["T", k] for k in range(40)] + [["T (2)", k] for k in range(5)]
    made = make_file({"format": "xlsx", "title": "Split", "parts": [{"type": "table", "source": "t",
                                                                      "split_by": "K", "sno": False}]},
                     {"t": ListSource(["K", "N"], rows)})
    assert made.ok, made.error
    book = read_xlsx(made.data)
    assert list(book) == ["T", "T (3)", "T (2)"]
    keys = {name: {c.value for ref, c in cells.items() if ref.startswith("A") and ref != "A1"}
            for name, cells in book.items()}
    assert "T (2)" in keys["T (2)"] and "T" not in keys["T (2)"]
    assert "T" in keys["T (3)"] and "T (2)" not in keys["T (3)"]
    assert "goes on over 1 more sheet: T (3)." in made.summary


def test_a_source_that_gives_more_rows_when_read_again_gives_no_file():
    class Growing:
        columns = ["Ref"]

        def __init__(self):
            self.passes = 0

        def rows(self):
            self.passes += 1
            return iter([[f"R{k}"] for k in range(10 + self.passes)])

    for fmt in ("xlsx", "csv", "pdf", "docx"):
        made = make_file({"format": fmt, "title": "x", "parts": [{"type": "table", "source": "s"}]},
                         {"s": Growing()})
        assert not made.ok and made.data == b"", fmt
        assert "changed while the file was built" in made.error and "short" not in made.error, made.error
