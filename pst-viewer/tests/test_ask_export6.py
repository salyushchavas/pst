"""The answer's downloads, laid out neatly (export round 6). Every file holds what the chat shows, in its order:
the question as the title, the AI's words (headings, paragraphs, bold, lists), every table where it stands, then a
numbered Sources list. Nothing else: no status line, no "What I understood", no "How this was made", no tokens or
model, no Row ID, no per-cell sources, no "Not stated". Every table has exactly one S.No column first (the AI's own
"#", "No.", "Sr. No"... column is dropped). Excel reads like a document with real tables; CSV is data; PDF and
Word are reports with real tables; HTML, Markdown, text and JSON hold the same content; all of them spaced
neatly. The AI is always a stand-in (never Groq); names are the synthetic mailbox's."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import date

import pypdf
import pytest

import synth
from fake_ai import OracleProvider
from pstviewer import askexport, docxdoc, pdfdoc, table, xlsx
from pstviewer.askexport import Doc, Muted
from pstviewer.askstore import AskStore
from test_ask_agent_product import _Lookup, _shown, _step, _steps
from test_ask_api import H, site  # noqa: F401  (site is a fixture)
from test_ask_export import cell_styles, read_sheet, sheet_names, sheet_xml, table_rows, tables_of, texts

FORMATS = ("xlsx", "csv", "pdf", "docx", "html", "md", "txt", "json")
NEVER = ("Not stated", "Row ID", "How this was made", "What I understood", "Status", "Complete:", "Partial:",
         "tokens", "Tokens", "prompt version", "AI service", "Needs review")

SUBJECT = ("RE: Submission - Kavya Raghunathan - Senior Java Developer with Spring Boot and Kafka for the "
           "Northwind Bank payments platform rebuild")
ANSWER_MD = (
    "## Latest vendor emails\n\n"
    "Three vendors wrote this week. **Bluepeak Systems** sent the newest [1].\n\n"
    "| # | Date | Vendor | Contact | Subject | Candidate | Role | Rate |\n"
    "|---|---|---|---|---|---|---|---|\n"
    f"| 1 | 2024-06-03 | Bluepeak Systems | Rhea Castellan | {SUBJECT} | Kavya Raghunathan | Java Developer | $72/hr |\n"
    "| 2 | Jun 2, 2024 | Quillon Partners | Ivy Lockridge | Offer accepted - Felix Arkwright | Felix Arkwright | "
    "Data Engineer | $68/hr |\n"
    "| 3 | 2024-05-28 | Larkspur Tech | Selma Brightman | PO issued - Northwind Bank | Bianca Holtz | QA Lead | |\n\n"
    "What stands out:\n\n"
    "- Bluepeak is the most active [1]\n"
    "  - two submissions in a week\n"
    "- Larkspur sent a PO [2]\n\n"
    "1. Reply to Rhea first\n"
    "2. Then Ivy\n\n"
    "### Emails per vendor\n\n"
    "| Vendor | Emails |\n|---|---|\n| Bluepeak Systems | 12 |\n| Quillon Partners | 1,250 |\n| Larkspur Tech | 4 |\n\n"
    "That is all.")
SOURCES = [{"n": 1, "date": date(2024, 6, 3), "from": "Rhea Castellan", "to": "Dana Whitfield",
            "subject": "Start date confirmed - Northwind Bank via Bluepeak Systems"},
           {"n": 2, "date": date(2024, 3, 13), "from": "Selma Brightman", "to": "Dana Whitfield",
            "subject": "PO issued - Northwind Bank"}]


def _doc(md: str = ANSWER_MD, title: str = "what did the vendors send this week?", sources=None) -> Doc:
    blocks = askexport._words(md)
    askexport._name_tables(blocks)
    return Doc(title, blocks, list(SOURCES if sources is None else sources))


@pytest.fixture()
def made(monkeypatch):
    """Every builder run on a Doc given here (the document the builders lay out), as {format: bytes}."""
    def build(doc: Doc) -> dict[str, bytes]:
        monkeypatch.setattr(askexport, "document", lambda store, v, limit=None: doc)
        out = {"xlsx": askexport.build_xlsx(None, 1), "csv": askexport.build_csv(None, 1),
               "pdf": askexport.build_pdf(None, 1), "docx": askexport.build_docx(None, 1)}
        for fmt, fn in askexport.BUILDERS.items():
            out[fmt] = fn(None, 1)
        return out
    return build


def pdf_text(data: bytes) -> str:
    return "\n".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages)


def docx_xml(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return z.read("word/document.xml").decode("utf-8")


def docx_text(data: bytes) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", docx_xml(data)))


def words_of(fmt: str, data: bytes) -> str:
    """A file's words, in order."""
    if fmt == "pdf":
        return pdf_text(data)
    if fmt == "docx":
        return docx_text(data)
    if fmt == "xlsx":
        return "\n".join(t for r in read_sheet(data, 1) for t in (x for _, x in r.values()))
    return data.decode("utf-8-sig")


def _in_order(text: str, *parts: str) -> None:
    at = -1
    for p in parts:
        k = text.find(p, at + 1)
        assert k > at, f"{p!r} not after position {at} in {text[:3000]!r}"
        at = k


# ============================================================================== 1. what the chat shows, in order
@pytest.mark.parametrize("fmt", ["pdf", "docx", "html", "md", "txt", "json", "xlsx"])
def test_every_file_holds_the_answer_in_the_chats_order(made, fmt):
    out = made(_doc())
    text = words_of(fmt, out[fmt])
    _in_order(text, "what did the vendors send this week?", "Latest vendor emails", "Three vendors wrote",
              "Bluepeak Systems", "S.No", "Kavya Raghunathan", "What stands out", "most active",
              "two submissions in a week", "Reply to Rhea first", "Emails per vendor", "S.No", "Quillon Partners",
              "That is all.")
    if fmt == "json":                                       # JSON: the Sources are a list of their own
        _in_order(text, "That is all.", '"sources"', "Start date confirmed", "PO issued")
    elif fmt != "xlsx":                                     # Excel: the Sources have a sheet of their own
        _in_order(text, "That is all.", "Sources", "S.No", "Start date confirmed", "PO issued")


@pytest.mark.parametrize("fmt", FORMATS)
def test_no_file_carries_how_it_was_made(made, fmt):
    out = made(_doc())
    text = words_of(fmt, out[fmt])
    if fmt == "xlsx":
        text += "\n".join(sheet_names(out[fmt]))
    for word in NEVER:
        assert word not in text, (fmt, word)


def test_bold_and_lists_are_real_marks_in_every_document_format(made):
    out = made(_doc())
    assert "<strong>Bluepeak Systems</strong>" in out["html"].decode()
    assert "<ul>" in out["html"].decode() and "<ol>" in out["html"].decode()
    md = out["md"].decode()
    assert "**Bluepeak Systems**" in md and "\n- Bluepeak is the most active" in md and "\n1. Reply to Rhea" in md
    body = docx_xml(out["docx"])
    assert re.search(r"<w:b/>.*?Bluepeak Systems", body) and '<w:pStyle w:val="Heading2"/>' in body
    assert "•" in body and "w:hanging" in body                                   # items hang under their marker
    with zipfile.ZipFile(io.BytesIO(out["xlsx"])) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
    assert re.search(r"<b/>(?:<[^>]+>)*<t xml:space=\"preserve\">Bluepeak Systems</t>", sheet)   # a bold run
    assert "•  Bluepeak is the most active [1]" in texts(read_sheet(out["xlsx"], 1))
    txt = out["txt"].decode()
    assert "\r\n• Bluepeak is the most active" in txt and "\r\n   – two submissions in a week" in txt


def test_blank_stays_blank_and_a_value_not_read_yet_is_grey(made):
    t = askexport._make_table(["Candidate", "Visa status"],
                              [["Kavya Raghunathan", Muted(table.WAITING)], ["Felix Arkwright", ""]], own=False)
    out = made(Doc("java placements", [t], []))
    for fmt in FORMATS:
        text = words_of(fmt, out[fmt])
        assert table.WAITING in text and "Not stated" not in text, fmt
    assert '<td class="m">Waiting for Start</td>' in out["html"].decode() or 'class="s m"' in out["html"].decode()
    body = docx_xml(out["docx"])
    assert re.search(r'<w:i/><w:color w:val="[0-9A-F]{6}"/>[^/]*?(?:<[^>]+>)*Waiting for Start', body)
    rows = table_rows(read_sheet(out["xlsx"], 1))
    styles = cell_styles(out["xlsx"])
    waiting = re.search(r'<c r="C\d+" s="(\d+)" t="inlineStr"><is><t xml:space="preserve">Waiting for Start',
                        sheet_xml(out["xlsx"], 1))
    assert waiting and styles[int(waiting.group(1))]["italic"]
    assert "C" not in rows[2]                                     # Felix's blank stays an empty cell


# ============================================================================== 2. one S.No column
@pytest.mark.parametrize("head", ["#", "No", "No.", "S.No", "S. No", "Sr. No", "Sl. No", "Serial", "Sr", "sr no",
                                  "SNO", "s_no", "Sl.No.", "Serial No."])
def test_the_ais_own_row_numbers_are_dropped_for_one_s_no(head):
    t = askexport._make_table([head, "Vendor"], [["1", "Bluepeak"], ["2.", "Quillon"], ["3)", "Larkspur"]])
    assert t.columns == ["S.No", "Vendor"] and [r[0] for r in t.rows] == ["1", "2", "3"]


def test_rank_is_kept_unless_it_is_exactly_one_to_n():
    t = askexport._make_table(["Rank", "Vendor"], [["1", "Bluepeak"], ["2", "Quillon"]])
    assert t.columns == ["S.No", "Vendor"]
    tied = askexport._make_table(["Rank", "Vendor"], [["1", "Bluepeak"], ["1", "Quillon"], ["3", "Larkspur"]])
    assert tied.columns == ["S.No", "Rank", "Vendor"] and [r[1] for r in tied.rows] == ["1", "1", "3"]


def test_a_number_column_that_is_not_row_numbers_is_kept():
    t = askexport._make_table(["#", "Vendor"], [["14", "Bluepeak"], ["9", "Quillon"]])
    assert t.columns == ["S.No", "#", "Vendor"]
    other = askexport._make_table(["Emails", "Vendor"], [["1", "Bluepeak"], ["2", "Quillon"]])
    assert other.columns == ["S.No", "Emails", "Vendor"]                  # only a serial heading is a serial


def test_a_list_made_by_the_program_keeps_its_columns_and_gets_its_s_no():
    t = askexport._make_table(["No.", "Vendor"], [["1", "Bluepeak"]], own=False)
    assert t.columns == ["S.No", "No.", "Vendor"]


@pytest.mark.parametrize("fmt", ["md", "txt", "html", "json", "pdf", "docx"])
def test_every_table_in_every_format_has_one_s_no_first(made, fmt):
    out = made(_doc())
    text = words_of(fmt, out[fmt])
    assert not re.search(r"\| # \|", text) and "Sr. No" not in text
    if fmt == "txt":
        # the 8-column table is too wide for a 110-character line: one block per row, S.No first in each
        assert re.findall(r"(?m)^S\.No +(\d+)\r?$", text) == ["1", "2", "3"]
        assert len(re.findall(r"(?m)^S\.No {3}\S", text)) == 2         # the second table and the Sources
    elif fmt != "json":
        assert text.count("S.No") == 3, fmt                 # the two tables and the Sources
    else:
        data = json.loads(out[fmt])
        assert data["answer"].count("| S.No |") == 2
        for t in data["tables"]:
            assert t["columns"][0] == "S.No" and [r[0] for r in t["rows"]] == list(range(1, len(t["rows"]) + 1))


def test_excel_tables_have_one_s_no_first(made):
    out = made(_doc())
    for k in range(1, len(sheet_names(out["xlsx"])) + 1):
        for t in tables_of(read_sheet(out["xlsx"], k)):
            head = texts(t[:1])
            assert head[0] == "S.No" and head.count("S.No") == 1 and "#" not in head
            assert [r["A"] for r in t[1:]] == [("num", str(i)) for i in range(1, len(t))]


# ============================================================================== 3. Excel
def _row_of(rows: list[dict], first: str) -> int:
    return next(i for i, r in enumerate(rows) if r.get("A", ("", ""))[1].startswith(first))


def test_excel_answer_sheet_reads_like_a_document(made):
    out = made(_doc())
    data = out["xlsx"]
    rows = read_sheet(data, 1)
    xml = sheet_xml(data, 1)
    styles = cell_styles(data)
    # the title: bold and larger, across the width
    title = re.search(r'<c r="A1" s="(\d+)"', xml)
    assert rows[0]["A"][1] == "what did the vendors send this week?" and styles[int(title.group(1))]["bold"]
    assert styles[int(title.group(1))]["size"] >= 14
    merges = re.findall(r'<mergeCell ref="A(\d+):[A-Z]+\1"/>', xml)
    assert "1" in merges                                      # title, headings and paragraphs: merged rows
    para = _row_of(rows, "Three vendors wrote") + 1
    assert str(para) in merges and 'showGridLines="0"' in xml
    # a heading has room above it; every table has a blank row before it
    head = _row_of(rows, "Latest vendor emails")
    assert rows[head - 1] == {}
    for t in tables_of(rows):
        k = rows.index(t[0])
        assert rows[k - 1] == {} or rows[k - 1].get("A", ("", ""))[1] in ("Latest vendor emails", "Emails per vendor")


def test_excel_tables_are_real_tables(made):
    data = made(_doc())["xlsx"]
    rows = read_sheet(data, 1)
    xml = sheet_xml(data, 1)
    styles = cell_styles(data)
    first = tables_of(rows)[0]
    r0 = rows.index(first[0]) + 1
    header_cells = re.findall(rf'<c r="([A-Z]+){r0}" s="(\d+)"', xml)
    assert len(header_cells) == 8                             # S.No and the 7 columns ("#" dropped)
    for col, s in header_cells:
        st = styles[int(s)]
        assert st["bold"] and st["fill"] and st["border"] and st["v"] == "center"
    # S.No centred; text left with an indent; the AI's days as it wrote them (the chat shows them so, never a date
    # serial or "Jun 3, 2024" for its "2024-06-03"); amounts kept as words; a blank amount stays empty
    r1 = r0 + 1
    cell = dict(re.findall(rf'<c r="([A-Z]+){r1}" s="(\d+)"', xml))
    assert styles[int(cell["A"])]["h"] == "center"
    assert styles[int(cell["C"])]["indent"] == 1 and styles[int(cell["C"])]["wrap"]
    assert first[1]["B"] == ("str", "2024-06-03") and first[2]["B"] == ("str", "Jun 2, 2024")
    assert first[1]["H"] == ("str", "$72/hr") and "H" not in first[3]
    # a number column: numbers, to the right
    second = tables_of(rows)[1]
    r2 = rows.index(second[0]) + 2
    n_style = dict(re.findall(rf'<c r="([A-Z]+){r2}" s="(\d+)"', xml))["C"]
    assert [r["C"] for r in second[1:]] == [("num", "12"), ("num", "1250"), ("num", "4")]
    assert styles[int(n_style)]["h"] == "right" and styles[int(n_style)]["indent"] == 1
    # every cell of a table has its border, blank ones too
    assert all(styles[int(s)]["border"] for _, s in re.findall(rf'<c r="([A-Z]+){rows.index(first[3]) + 1}" s="(\d+)"', xml))


def test_excel_widths_heights_and_dates_format(made):
    data = made(_doc())["xlsx"]
    xml = sheet_xml(data, 2)                                   # the first table on a sheet of its own
    widths = [float(w) for w in re.findall(r'<col min="\d+" max="\d+" width="([\d.]+)"', xml)]
    assert widths[0] == xlsx.SNO_W and all(xlsx.MIN_W <= w <= xlsx.MAX_W for w in widths[1:])
    heights = {int(r): float(h) for r, h in re.findall(r'<row r="(\d+)" ht="([\d.]+)"', xml)}
    assert heights[1] >= xlsx.HEAD_H and all(h >= xlsx.ROW_H for r, h in heights.items() if r > 1)
    assert heights[2] > xlsx.ROW_H                              # the long subject wraps: its row is taller
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert 'formatCode="mmm d, yyyy"' in z.read("xl/styles.xml").decode()


def test_excel_freezes_a_header_that_starts_the_sheet_and_filters_the_main_table(made):
    data = made(_doc())["xlsx"]
    answer = sheet_xml(data, 1)
    assert "<pane " not in answer                              # words first: nothing to keep in view
    rows = read_sheet(data, 1)
    first = rows.index(tables_of(rows)[0][0]) + 1
    assert f'<autoFilter ref="A{first}:H{first + 3}"/>' in answer
    own = sheet_xml(data, 2)
    assert re.search(r'<pane ySplit="1" topLeftCell="A2"', own) and '<autoFilter ref="A1:H4"/>' in own
    alone = made(Doc("java placements", [askexport._make_table(["Vendor"], [["Bluepeak"]], own=False)], []))
    rows = read_sheet(alone["xlsx"], 1)
    k = rows.index(tables_of(rows)[0][0]) + 1
    assert f'<pane ySplit="{k}" topLeftCell="A{k + 1}"' in sheet_xml(alone["xlsx"], 1)


def test_two_or_more_tables_each_get_a_sheet_named_after_its_heading(made):
    assert sheet_names(made(_doc())["xlsx"]) == ["Answer", "Latest vendor emails", "Emails per vendor", "Sources"]
    one = _doc("Words.\n\n| Vendor | Emails |\n|---|---|\n| Bluepeak | 3 |")
    assert sheet_names(made(one)["xlsx"]) == ["Answer", "Sources"]
    long = "A heading far longer than any sheet name can be in Excel"
    same = _doc(f"## {long}\n\n| A |\n|---|\n| x |\n\n## {long}\n\n| B |\n|---|\n| y |\n\n## Sources\n\n| C |\n|---|\n| z |")
    names = sheet_names(made(same)["xlsx"])
    assert names[0] == "Answer" and names[-1] == "Sources" and len(names) == 5
    assert all(len(n) <= 31 for n in names) and len({n.casefold() for n in names}) == 5
    assert names[1] == "A heading far longer than any"                         # cut between words
    assert names[2].startswith("A heading far longer than") and names[2].endswith(" (2)")
    assert names[3] == "Sources (table)"


def test_excel_sources_sheet_lists_the_cited_emails_in_order(made):
    data = made(_doc())["xlsx"]
    rows = table_rows(read_sheet(data, 4))
    assert texts(rows[:1]) == ["S.No", "Date", "From", "To", "Subject"]
    assert [(r["A"][1], r["C"][1]) for r in rows[1:]] == [("1", "Rhea Castellan"), ("2", "Selma Brightman")]
    assert rows[1]["B"][0] == "date"


def test_a_list_downloads_as_one_clean_sheet(made):
    t = askexport._make_table(["Date", "From", "Subject"], [["Jun 3, 2024", "Rhea Castellan", "PO issued"]],
                              own=False, main=True)
    data = made(Doc("emails from rhea", [askexport.Block("21 emails we received from Rhea Castellan."), t], []))["xlsx"]
    assert sheet_names(data) == ["Answer"]
    assert texts(table_rows(read_sheet(data, 1))[:1]) == ["S.No", "Date", "From", "Subject"]


# ============================================================================== 4. CSV
def test_csv_is_the_main_table_as_data(made):
    data = made(_doc())["csv"]
    assert data.startswith("﻿".encode())
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    assert rows[0] == ["S.No", "Date", "Vendor", "Contact", "Subject", "Candidate", "Role", "Rate"]
    # the AI's days as it wrote them, as the chat and every other file show them (qspace-files-rewrite-ai-dates)
    assert rows[1][:3] == ["1", "2024-06-03", "Bluepeak Systems"] and rows[2][1] == "Jun 2, 2024"
    assert not any("Sources" in r or "Row ID" in r for r in rows)
    # the answer's other table is named under the data, never left out without a word (final review F10)
    assert len(rows) == 6 and rows[4] == [] and rows[5][0].startswith("Not in this file: 1 more table")


def test_csv_takes_the_largest_table_when_the_first_is_tiny(made):
    md = ("| Total |\n|---|\n| 3 |\n\nBy vendor:\n\n| Vendor | Emails |\n|---|---|\n| Bluepeak | 1,250 |\n"
          "| Quillon | 2 |\n| Larkspur | 9 |")
    rows = list(csv.reader(io.StringIO(made(_doc(md))["csv"].decode("utf-8-sig"))))
    assert rows[0] == ["S.No", "Vendor", "Emails"] and rows[1] == ["1", "Bluepeak", "1250"] and len(rows) == 6
    assert rows[5][0].startswith("Not in this file: 1 more table of this answer: Table (1 row).")


def test_csv_of_words_is_one_line_per_paragraph_or_item(made):
    """The CSV has no Sources list, so the [1] [2] that would point to it are left out ("[2024]" is no cite)."""
    md = ("Rhea wrote twice [1].\n\n- the PO **arrived** [1][2]\n- the start date moved\n\n"
          "The [2024] budget is set [3].")
    rows = list(csv.reader(io.StringIO(made(_doc(md))["csv"].decode("utf-8-sig"))))
    assert rows == [["Rhea wrote twice."], ["• the PO arrived"], ["• the start date moved"],
                    ["The [2024] budget is set [3]."]]                  # only 2 sources: [3] is not one of them


# ============================================================================== 5. PDF and Word
def test_pdf_and_word_hold_every_table_as_a_real_table(made):
    out = made(_doc())
    text = pdf_text(out["pdf"])
    for words in ("S.No Date Vendor Contact Subject Candidate Role Rate", "S.No Vendor Emails",
                  "S.No Date From To Subject"):
        assert words in text, words
    for word in SUBJECT.split():                               # a long value wraps whole in its cell: nothing cut
        assert word in text
    assert "..." not in text
    body = docx_xml(out["docx"])
    assert body.count("<w:tbl>") == 3 and body.count("<w:tblHeader/>") == 3


def test_a_wide_table_is_set_on_landscape_paper_a_narrow_one_on_portrait(made):
    wide = made(_doc())
    box = re.search(rb"/MediaBox \[0 0 (\d+) (\d+)\]", wide["pdf"])
    assert int(box.group(1)) > int(box.group(2))
    assert 'w:orient="landscape"' in docx_xml(wide["docx"])
    narrow = made(_doc("Words.\n\n| Vendor | Emails |\n|---|---|\n| Bluepeak | 3 |"))
    assert b"/MediaBox [0 0 612 792]" in narrow["pdf"]
    assert 'w:orient="landscape"' not in docx_xml(narrow["docx"])


def test_a_long_table_repeats_its_header_on_every_page(made):
    rows = [[f"Jun {1 + k % 28}, 2024", f"Vendor desk {k:02d}", f"Weekly update {k}"] for k in range(150)]
    t = askexport._make_table(["Date", "From", "Subject"], rows, own=False, main=True)
    out = made(Doc("emails from the vendor desks", [t], []))
    pages = [p.extract_text() for p in pypdf.PdfReader(io.BytesIO(out["pdf"])).pages]
    assert len(pages) > 2 and all(p.lstrip().startswith("S.No Date From Subject") for p in pages[1:])
    assert all(f"Page {k} of {len(pages)}" in p for k, p in enumerate(pages, 1))
    assert "<w:tblHeader/>" in docx_xml(out["docx"])


def test_pdf_and_word_say_when_they_hold_only_the_first_rows(indexed_small, ask_runner, monkeypatch):
    code, ask_dir = ask_runner(indexed_small, synth.Q_DIRECTORY, None, kind="directory")
    monkeypatch.setattr(askexport, "MAX_DOC_ROWS", 5)
    with AskStore(ask_dir) as st:
        text = pdf_text(askexport.build_pdf(st, st.current_v()))
        n = len(table.materialize(st, st.current_v(), "answer", limit=500)["rows"])
    assert f"The first 5 of {n} rows are shown here; the Excel and CSV files have every row." in text


# ============================================================================== 6. HTML, Markdown, text, JSON
def test_markdown_has_pipe_tables_with_s_no(made):
    md = made(_doc())["md"].decode()
    assert md.startswith("# what did the vendors send this week?\n")
    assert "| S.No | Date | Vendor | Contact | Subject | Candidate | Role | Rate |\n|:---:|---|---|---|---|---|---|---|" in md
    assert "| S.No | Vendor | Emails |\n|:---:|---|---:|" in md                    # numbers to the right
    assert "\n## Sources\n\n| S.No | Date | From | To | Subject |" in md


def test_text_file_lines_its_columns_up(made):
    txt = made(_doc())["txt"].decode()
    lines = txt.split("\r\n")
    head = next(i for i, ln in enumerate(lines) if ln.startswith("S.No   Vendor"))
    dashes = lines[head + 1]
    assert re.fullmatch(r"-{4}(   -+)+", dashes)
    starts = [m.start() for m in re.finditer(r"-+", dashes)]
    assert [m.start() for m in re.finditer(r"\S+", lines[head])] == starts           # headings over their columns
    body = [ln for ln in lines[head + 2:head + 7] if ln]
    assert body[0].endswith("12") and body[1].endswith("1,250")                      # numbers to the right
    assert lines[head - 1] == ""                                                     # a blank line before a table
    assert "|" not in txt


def test_json_has_the_answer_its_tables_and_sources(made):
    data = json.loads(made(_doc())["json"])
    assert set(data) == {"question", "answer", "tables", "sources"}
    assert data["question"] == "what did the vendors send this week?"
    assert data["answer"].count("| S.No |") == 2 and data["answer"].index("Three vendors") < data["answer"].index("| S.No |")
    assert [t["title"] for t in data["tables"]] == ["Latest vendor emails", "Emails per vendor"]
    assert all(set(t) == {"title", "columns", "rows"} for t in data["tables"])
    assert data["tables"][0]["rows"][0][1] == "2024-06-03" and data["tables"][1]["rows"][1][2] == 1250
    assert data["sources"][0] == {"n": 1, "date": "2024-06-03", "from": "Rhea Castellan", "to": "Dana Whitfield",
                                  "subject": "Start date confirmed - Northwind Bank via Bluepeak Systems"}


def test_web_page_has_real_tables_and_works_offline(made):
    html = made(_doc())["html"].decode()
    assert html.startswith("<!DOCTYPE html>") and "<script" not in html and "Content-Security-Policy" in html
    assert html.count("<table>") == 3 and html.count('<th class="c">S.No</th>') == 3
    assert "<thead>" in html and '<td class="n">1,250</td>' in html
    assert "@page{size:letter landscape}" in html                 # an 8-column table prints across
    assert "thead{display:table-header-group}" in html            # its header again on each printed page


# ============================================================================== 8. neat spacing
def test_pdf_and_word_spacing():
    assert pdfdoc.MARGIN == 54 and docxdoc.MARGIN == 1080                       # 0.75 in
    assert (pdfdoc.CELL_PAD, pdfdoc.CELL_PAD_Y) == (6, 4)
    assert pdfdoc.LEADING == 1.35 and pdfdoc.PARA_AFTER == 8 and pdfdoc.HEAD_BEFORE == 16 and pdfdoc.TABLE_GAP == 12
    t = askexport._make_table(["Vendor"], [["Bluepeak"]], own=False)
    body = docxdoc.render("T", [askexport._grid(t)])
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        doc, styles = z.read("word/document.xml").decode(), z.read("word/styles.xml").decode()
    assert '<w:left w:w="120" w:type="dxa"/>' in doc and '<w:top w:w="80" w:type="dxa"/>' in doc
    assert 'w:after="160"' in styles and 'w:line="324"' in styles                 # 8 pt after, 1.35 lines


def test_text_and_web_page_spacing(made):
    out = made(_doc())
    txt = out["txt"].decode()
    assert "\r\n\r\nLatest vendor emails\r\n" in txt and askexport.TXT_GAP == "   "
    assert "padding:6px 12px" in askexport._HTML_CSS and "li{margin:5px 0}" in askexport._HTML_CSS


def test_excel_spacing(made):
    data = made(_doc())["xlsx"]
    xml = sheet_xml(data, 1)
    rows = read_sheet(data, 1)
    heights = {int(r): float(h) for r, h in re.findall(r'<row r="(\d+)" ht="([\d.]+)"', xml)}
    for t in tables_of(rows):
        k = rows.index(t[0]) + 1
        assert heights[k] >= xlsx.HEAD_H and all(heights[k + i] >= xlsx.ROW_H for i in range(1, len(t)))
    styles = cell_styles(data)
    used = {int(s) for s in re.findall(r' s="(\d+)"', xml)}
    assert all(styles[s]["v"] in ("center", "bottom") for s in used)
    assert all(styles[s]["indent"] >= 1 for s in used if styles[s]["h"] in ("left", "right"))


# ============================================================================== 7. the real flows
def _vendor_answer(req):
    """Search java, then an answer like the AI's: a heading, words, a table with its own "#" column, a list, a
    second table."""
    if not _steps(req):
        return _step("search", query="java", order="newest")
    (a, fa, sa), (b, fb, sb), (c, fc, sc) = _shown(req)[:3]
    return {"content": (
        f"## Newest java emails\n\nThe newest came from **{fa}** [#{a}].\n\n"
        f"| # | From | Subject |\n|---|---|---|\n| 1 | {fa} | {sa} [#{a}] |\n| 2 | {fb} | {sb} [#{b}] |\n\n"
        f"- {fb} wrote next [#{b}]\n- {fc} wrote before that [#{c}]\n\n"
        f"### Older\n\n| Sr. No | From |\n|---|---|\n| 1 | {fc} [#{c}] |")}


@pytest.mark.agent
@pytest.mark.ai_first
def test_an_ai_answer_downloads_in_every_format(indexed_small, ask_runner):
    _, ask_dir = ask_runner(indexed_small, "what are the newest java emails?",
                            _Lookup(indexed_small.truth, agent=_vendor_answer))
    with AskStore(ask_dir) as st:
        v = st.current_v()
        ans = st.get("answer")
        assert ans["agent"] and ans["table"]
        doc = askexport.document(st, v)
        assert [t.columns for t in doc.tables] == [["S.No", "From", "Subject"], ["S.No", "From"]]
        assert [x["n"] for x in doc.sources] == list(range(1, len(doc.sources) + 1)) and len(doc.sources) == 3
        files = {"xlsx": askexport.build_xlsx(st, v), "csv": askexport.build_csv(st, v),
                 "pdf": askexport.build_pdf(st, v), "docx": askexport.build_docx(st, v),
                 **{fmt: fn(st, v) for fmt, fn in askexport.BUILDERS.items()}}
    for fmt, data in files.items():
        text = words_of(fmt, data)
        assert "| # |" not in text and "Sr. No" not in text, fmt
        for word in NEVER:
            assert word not in text, (fmt, word)
    assert sheet_names(files["xlsx"]) == ["Answer", "Newest java emails", "Older", "Sources"]
    _in_order(words_of("pdf", files["pdf"]), "Newest java emails", "The newest came from", "S.No From Subject",
              "wrote next", "Older", "S.No From", "Sources", "S.No Date From To Subject")
    data = json.loads(files["json"])
    keys = {k for s in data["sources"] for k in s} | {k for t in data["tables"] for k in t} | set(data)
    assert not keys & {"id", "item_id", "row_id", "src", "fact_id", "rows_rev"}      # nothing hidden


def test_the_site_names_each_download_and_sends_it_as_an_attachment(site):
    s = site()
    aid = s.ask("emails from rhea").json()["id"]
    a = s.wait(aid)
    assert a["state"] == "done"
    types = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "csv": "text/csv",
             "pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "html": "text/html", "md": "text/markdown", "txt": "text/plain", "json": "application/json"}
    for fmt, ctype in types.items():
        r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": fmt})
        assert r.status_code == 200 and r.headers["content-type"].startswith(ctype), (fmt, r.headers)
        cd = r.headers["content-disposition"]
        assert re.fullmatch(rf'attachment; filename="ask-\d{{8}}-\d{{4}}\.{fmt}"; filename\*=UTF-8\'\'ask-\d{{8}}-\d{{4}}\.{fmt}',
                            cd), cd
    r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "emails"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"


def test_a_table_read_from_the_emails_shows_values_not_read_yet_in_grey(indexed_small, ask_runner, monkeypatch):
    """The table engine with a column held for Start: its cells say "Waiting for Start" (or "Reading…") in grey in
    every file, never "Not stated"; a value no email showed is blank."""
    from pstviewer import askjob, refine
    prov = OracleProvider(indexed_small.truth)
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov)
    with AskStore(ask_dir) as st:
        cur = st.current_v()
        ops = table.validate_ops([{"op": "add_field", "field": "work_authorization", "label": "Visa status"}],
                                 table.columns(st, cur))
        local, _ = table.split_ops(ops)
        if local:
            table.apply_local(st, cur, local, origin="user")
        for t in refine.followup(ops, st.plan(), st.get("searched") or {}):
            st.add_task(t["kind"], [], [], t.get("payload") or {}, int(t.get("priority") or 0))
    monkeypatch.setattr(askjob, "BIG_READ_MIN", 1)
    monkeypatch.setattr(askjob, "BIG_READ_CONVS", 1)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    with AskStore(ask_dir) as st:
        v = st.current_v()
        page = table.materialize(st, v, "answer", limit=500)
        doc = askexport.document(st, v)
        files = {fmt: fn(st, v) for fmt, fn in askexport.BUILDERS.items()}
        files.update(xlsx=askexport.build_xlsx(st, v), pdf=askexport.build_pdf(st, v), docx=askexport.build_docx(st, v),
                     csv=askexport.build_csv(st, v))
    assert "pending" in {c["flag"] for r in page["rows"] for c in r["cells"].values()}
    for fmt, data in files.items():
        text = words_of(fmt, data)
        assert "Not stated" not in text and "Visa status" in text, fmt
    (t,) = doc.tables
    k = t.columns.index("Visa status")
    shown = {str(r[k]) for r in t.rows}
    assert shown <= {table.WAITING, table.READING, table.NOT_READ_YET, ""} and table.WAITING in shown
    assert all(isinstance(r[k], Muted) for r in t.rows if r[k])
    html = files["html"].decode()
    assert '<td class="s m">Waiting for Start</td>' in html or '<td class="m">Waiting for Start</td>' in html
    styles = cell_styles(files["xlsx"])
    grey = re.findall(r'<c r="[A-Z]+\d+" s="(\d+)" t="inlineStr"><is><t xml:space="preserve">Waiting for Start',
                      sheet_xml(files["xlsx"], 1))
    assert grey and all(styles[int(x)]["italic"] for x in grey)


def test_an_unfinished_answer_with_nothing_yet_says_so(new_ask):
    ask_dir, st = new_ask(synth.Q_JAVA_2024)
    try:
        doc = askexport.document(st, st.current_v())
        assert askexport.is_partial(st)
        assert [str(b) for b in doc.blocks] == ["The answer was not finished when this file was made. Download it "
                                                "again once it is."]
        assert askexport.file_name(st, "pdf").endswith("-partial.pdf")
    finally:
        st.close()


def test_numbers_dates_and_amounts_keep_their_kind():
    assert askexport.as_date("2024-06-30") == date(2024, 6, 30) == askexport.as_date("Jun 30, 2024")
    assert askexport.as_date("30 June 2024") == date(2024, 6, 30) == askexport.as_date("6/30/2024")
    assert askexport.as_number("1,250") == 1250 and askexport.as_number("4.5") == 4.5
    for text in ("$66/hr", "45%", "07030", "1234567890123456"):
        assert askexport.as_number(text) is None, text
    assert askexport._kind(["12", "4", "0 (mentioned in 2 emails)", "3", "9"]) == "number"
    assert askexport._kind(["$66/hr", "$70/hr"]) == "text"
    assert askexport.typed("0 (mentioned in 2 emails)", "number") == "0 (mentioned in 2 emails)"


def test_what_the_reading_left_out_is_a_grey_note_and_never_csv_data(made):
    """"3 attachments could not be read" shows in grey under the answer, as in the chat; the CSV stays data."""
    note = "3 attachments could not be read (too large, scanned or locked)."
    doc = Doc("what does the resume say?", [askexport.Block("Rhea sent it [1]."), askexport.Block(note, "note")],
              list(SOURCES[:1]))
    out = made(doc)
    assert f'<p class="note">{note}</p>' in out["html"].decode()
    assert f"_{note}_" in out["md"].decode() or note in out["md"].decode()
    assert note in pdf_text(out["pdf"]) and note in docx_text(out["docx"])
    rows = list(csv.reader(io.StringIO(out["csv"].decode("utf-8-sig"))))
    assert rows == [["Rhea sent it."]]


# ============================================================================== review of round 6: what it found
def _list_doc(rows: int = 300, intro: str = "Here is how many emails came in on **each day**:") -> Doc:
    t = askexport._make_table(["Day", "Emails"], [[f"Jun {1 + k % 28}, 2024", str(k % 40)] for k in range(rows)],
                              own=False, main=True)
    return Doc("how many emails did we get each day?", [askexport.Block("Emails per day", "h", level=2),
                                                        *askexport._words(intro), t], [])


def test_one_table_under_words_keeps_its_header_in_view_and_on_every_printed_page(made):
    """r6-review: a single table with a heading or a sentence above it scrolled its header away and printed it on
    page 1 only."""
    data = made(_list_doc())["xlsx"]
    rows = read_sheet(data, 1)
    k = rows.index(tables_of(rows)[0][0]) + 1
    assert k > 1 and f'<pane ySplit="{k}" topLeftCell="A{k + 1}"' in sheet_xml(data, 1)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        wb = z.read("xl/workbook.xml").decode()
    assert f"'Answer'!${k}:${k}</definedName>" in wb and "_xlnm.Print_Titles" in wb
    assert sheet_names(data) == ["Answer"]                              # one table: no sheet of its own


def test_a_long_table_under_too_many_words_to_keep_in_view_also_gets_a_sheet_of_its_own(made):
    intro = "\n\n".join(f"Point {k}: the vendors wrote about the start dates and the rates this week." for k in range(14))
    data = made(_list_doc(intro=intro + "\n\nThe days:"))["xlsx"]
    assert "<pane " not in sheet_xml(data, 1)                           # the window would be all words
    assert sheet_names(data) == ["Answer", "Table"] or sheet_names(data)[1] in ("The days", "Emails per day")
    own = sheet_xml(data, 2)
    assert '<pane ySplit="1" topLeftCell="A2"' in own and "Jun 1, 2024" not in own   # a real table, from A1
    assert len(tables_of(read_sheet(data, 2))[0]) == 301


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_column_the_check_left_blank_everywhere_stays_as_the_chat_shows_it(made, fmt):
    """r6-review: the AI's "To" column, blank in every row, was left out of every file while the chat showed it."""
    md = "| # | From | To | Subject |\n|---|---|---|---|\n| 1 | Rhea Castellan |  | PO issued |\n| 2 | Ivy Lockridge |  | Offer |"
    doc = _doc(md)
    assert doc.tables[0].columns == ["S.No", "From", "To", "Subject"]
    text = words_of(fmt, made(doc)[fmt])
    _in_order(text, "From", "To", "Subject")


def test_a_count_column_with_notes_stays_numbers(made):
    """r6-review: "Emails exchanged" was all text because a third of its cells read "0 (mentioned in 2 emails)"."""
    rows = [[f"Person {k}", str(k) if k % 3 else "0 (mentioned in 2 emails)"] for k in range(1, 31)]
    t = askexport._make_table(["Person", "Emails exchanged"], rows, own=False, main=True)
    assert t.kinds == ["sno", "text", "number"]
    out = made(Doc("everyone in this mailbox", [t], []))
    data = json.loads(out["json"])["tables"][0]["rows"]
    assert data[0][2] == 1 and data[2][2] == "0 (mentioned in 2 emails)"
    sheet = table_rows(read_sheet(out["xlsx"], 1))
    assert sheet[1]["C"] == ("num", "1") and sheet[3]["C"] == ("str", "0 (mentioned in 2 emails)")
    html = out["html"].decode()
    assert '<td class="n">1</td>' in html and '<td class="n">0 (mentioned in 2 emails)</td>' in html
    assert list(csv.reader(io.StringIO(out["csv"].decode("utf-8-sig"))))[1] == ["1", "Person 1", "1"]


def test_number_cells_keep_their_commas_and_decimals_in_excel(made):
    md = "| Vendor | Emails | Hours |\n|---|---|---|\n| Bluepeak | 1,250 | 4.50 |\n| Quillon | 980 | 12.25 |"
    data = made(_doc(md))["xlsx"]
    styles = cell_styles(data)
    xml = sheet_xml(data, 1)
    rows = read_sheet(data, 1)
    k = rows.index(tables_of(rows)[0][0]) + 2
    cells = dict(re.findall(rf'<c r="([A-Z]+){k}" s="(\d+)"', xml))
    assert styles[int(cells["C"])]["fmt"] == 3                          # "#,##0": 1,250
    assert styles[int(cells["D"])]["fmt"] == 2                          # "0.00": 4.50
    assert tables_of(rows)[0][1]["C"] == ("num", "1250")


def test_plain_text_tables_fit_a_110_character_line(made):
    """r6-review: an 8-column table made lines of 170-190 characters that Notepad and printers wrap into a jumble;
    a table too wide for 110 characters is one block per row."""
    out = made(_doc())
    lines = out["txt"].decode().split("\r\n")
    assert max(len(x) for x in lines if not x.startswith("Three vendors")) <= askexport.TXT_WIDTH
    i = lines.index("S.No        1")
    assert lines[i + 1:i + 3] == ["Date        2024-06-03", "Vendor      Bluepeak Systems"]
    assert lines[i + 4].startswith("Subject     RE: Submission - Kavya") and lines[i + 5].startswith("            ")
    rate = [x for x in lines if x.startswith("Rate")]
    assert rate == ["Rate        $72/hr", "Rate        $68/hr"]                # the blank rate is left out


def test_plain_text_title_underline_and_even_spacing(made):
    title = "what were the latest emails from vendors? show who it is about and the role for each one"
    md = ("| Vendor | Emails |\n|---|---|\n| Bluepeak | 3 |\n| Quillon | 2 |\n\n"
          "| Subject |\n|---|\n| " + "word " * 30 + "|")
    lines = made(_doc(md, title=title))["txt"].decode().split("\r\n")
    assert lines[0] == title and lines[1] == "=" * len(title)
    head = lines.index("S.No   Vendor     Emails")
    assert lines[head + 2:head + 5] == ["   1   Bluepeak        3", "", "   2   Quillon         2"]   # as spaced as the rest
    long = "a question far longer than any line of a plain text file should be, " * 3
    lines = made(_doc(md, title=long.strip()))["txt"].decode().split("\r\n")
    k = next(i for i, x in enumerate(lines) if x.startswith("="))
    assert all(len(x) <= askexport.TXT_WIDTH for x in lines[:k + 1]) and len(lines[k]) == max(len(x) for x in lines[:k])


def test_markdown_and_json_keep_cites_and_addresses_as_written(made):
    """r6-review: "\\[1\\]" and "\\<rhea@bluepeak.test\\>" in the Markdown file and in the JSON answer."""
    md = ("Rhea Castellan <rhea@bluepeak.test> wrote [1]. See [the PO](https://x.test/po) and <img src=x>.\n\n"
          "| From | Note |\n|---|---|\n| Rhea Castellan <rhea@bluepeak.test> | a\\|b [2] |")
    out = made(_doc(md))
    text = out["md"].decode()
    assert "Rhea Castellan <rhea@bluepeak.test> wrote [1]." in text and "| a\\|b [2] |" in text
    assert "\\<img" in text                                            # HTML still never reaches a viewer
    answer = json.loads(out["json"])["answer"]
    assert "Rhea Castellan <rhea@bluepeak.test> wrote [1]." in answer and "\\[" not in answer
    assert "\\<" not in answer and "<img src=x>" in answer


@pytest.mark.parametrize("fmt", ["csv", "md", "txt", "json"])
def test_a_value_not_read_yet_is_marked_in_plain_files(made, fmt):
    """r6-review: "Waiting for Start" read like a real visa status in the files with no grey."""
    t = askexport._make_table(["Candidate", "Visa status"], [["Kavya Raghunathan", Muted(table.WAITING)],
                                                             ["Felix Arkwright", "H1B"]], own=False, main=True)
    text = words_of(fmt, made(Doc("java placements", [t], []))[fmt])
    marked = {"md": "*Waiting for Start*"}.get(fmt, "(Waiting for Start)")
    assert marked in text and "H1B" in text and "(H1B)" not in text


def test_why_a_row_is_outside_the_dates_never_says_not_stated():
    assert askexport._why("Java not stated for this job") == "Java not mentioned for this job"
    assert askexport._why("Not stated in the email") == "Not mentioned in the email"


def test_web_page_prints_small_tables_at_their_own_width():
    css = askexport._HTML_CSS
    printed = css[css.index("@media print"):]
    assert ";width:100%" not in printed and "table{font-size:11px;width:auto" in printed


def test_pdf_and_word_widths_are_shared_by_content():
    """r6-review: "Email subject" wrapped to four short lines beside a File column with room to spare."""
    cols = ["S.No", "File", "Type", "Size", "Date", "Sent or received", "From", "To", "Email subject"]
    row = ["1", "Kenji_Halvorsen_Resume.docx", "Word", "1.2 KB", "May 29, 2024", "Received",
           "Tariq Benhamou <tariq@quillonpartners.test>", "Dana Whitfield <dana@acmetalent.test>",
           "RE: Submission - Bianca Holtz - Java"]
    g = pdfdoc.Grid(cols, [row] * 4, ["center"] + ["left"] * 8)
    size, widths = pdfdoc.grid_layout(g, pdfdoc.PAGE_W - 2 * pdfdoc.MARGIN)
    lines = [len(pdfdoc.wrap(v, w - 2 * pdfdoc.CELL_PAD, "F1", size)) for v, w in zip(row, widths, strict=True)]
    assert max(lines) <= 2, dict(zip(cols, lines, strict=True))


def test_pdf_never_starts_a_line_with_a_dash_and_bullets_are_full_size():
    subject = "RE: Submission - Sanjay Brightwater - Java"
    for width in (pdfdoc.text_width("RE: Submission") + 1, pdfdoc.text_width("RE: Submission - Sanjay B")):
        lines = pdfdoc.wrap(subject, width)
        assert len(lines) > 1 and not any(x.lstrip().startswith("-") for x in lines), lines
    assert "\u00a0" not in pdf_text(pdfdoc.render("T", [pdfdoc.Grid(["Subject"], [[subject]])]))   # copies as spaces
    data = pdfdoc.render("T", [pdfdoc.Para([("Bluepeak is the most active", False)], "li", marker="-")])
    stream = zlib_pages(data)
    size = float(re.search(r"/F1 ([\d.]+) Tf [\d. ]+rg [\d. ]+Td \(\x95\)", stream).group(1))
    assert size >= pdfdoc.TEXT_SIZE * 1.4
    words = docx_xml(docxdoc.render("T", [pdfdoc.Grid(["Subject"], [["Submission - Bianca Holtz - Java"]])]))
    assert "Submission - Bianca Holtz - Java" in words


def zlib_pages(data: bytes) -> str:
    import zlib
    out = []
    for m in re.finditer(rb"stream\n(.*?)\nendstream", data, re.S):
        try:
            out.append(zlib.decompress(m.group(1)).decode("latin-1"))
        except zlib.error:
            pass
    return "".join(out)


def test_excel_rows_never_pass_409_points_and_a_long_paragraph_takes_several_rows(made):
    """r6-review: a 4,000-character paragraph made a 576-point row (Excel allows 409)."""
    para = " ".join(f"Sentence {k} is about the vendor's start date, the rate and the paperwork for the client."
                    for k in range(60))
    t = askexport._make_table(["Notes"], [["word " * 400]], own=False)
    data = made(Doc("notes", [askexport.Block(para), t], []))["xlsx"]
    xml = sheet_xml(data, 1)
    heights = [float(h) for h in re.findall(r'<row r="\d+" ht="([\d.]+)"', xml)]
    assert max(heights) <= xlsx.MAX_ROW_H
    rows = read_sheet(data, 1)
    pieces = [r["A"][1] for r in rows if r.get("A", ("", ""))[1].startswith("Sentence")]
    assert len(pieces) >= 2 and " ".join(pieces) == para                 # nothing lost between the rows
    assert all(p.endswith(".") for p in pieces)                           # cut between sentences
    merged = re.findall(r'<mergeCell ref="A(\d+):[A-Z]+\1"/>', xml)
    assert all(str(rows.index(r) + 1) in merged for r in rows if r.get("A", ("", ""))[1].startswith("Sentence"))


def test_excel_words_span_the_widest_table_and_blocks_are_evenly_spaced(made):
    data = made(_doc())["xlsx"]
    xml = sheet_xml(data, 1)
    widest = max(len(t.columns) for t in _doc().tables)
    ends = set(re.findall(r'<mergeCell ref="A\d+:([A-Z]+)\d+"/>', xml))
    assert ends == {xlsx._col(widest - 1)}                               # title, headings, words: A:H
    heights = {int(r): float(h) for r, h in re.findall(r'<row r="(\d+)" ht="([\d.]+)"', xml)}
    rows = read_sheet(data, 1)
    blank = {heights[i + 1] for i, r in enumerate(rows) if not r}
    assert blank == {xlsx.SPACE_H}                                        # one spacer height, everywhere
    one_line = heights[_row_of(rows, "That is all.") + 1]
    assert one_line == xlsx.ROW_H + 1                                     # one line of words: no extra room


def test_excel_row_height_follows_the_words():
    # Calibri 11 in Windows Excel: a column 100 wide is 700 pixels; these words are 706 pixels wide
    draft = ("Here is a draft reply to Rhea Castellan about her last email [1]. You can copy it and change "
             "anything before you send it.")
    assert xlsx._lines(draft, 100) == 2 and xlsx._lines(draft[:66], 100) == 1
    assert xlsx._lines("word " * 15, 100) == 1 and xlsx._lines("word " * 30, 100) == 2
    assert xlsx._lines("W" * 30, 10) >= 3                                 # wide letters take more room
