"""Downloads read straight (made-up values only): a wide answer (15 columns) never cuts a heading or a short value
in the middle of a word, long values break where they can (an email after "@" or "."), wide tables go on landscape
Letter with smaller text (never larger paper) and a table too wide even for that as records, Excel cells sit
centred with dates written out, and the web page keeps short values on one line and scrolls a wide table sideways.
A narrow table stays on portrait Letter."""
import re
import zipfile
from io import BytesIO

from pstviewer import docxdoc, pdfdoc, xlsx

COLS = ["Candidate name", "Email", "Phone", "Technology", "Job title", "Vendor", "Prime vendor",
        "Implementation partner", "End client", "Rate", "Rate terms", "Work authorization", "Location",
        "Start date", "Latest email"]
ROW = ["Kavya Raghunathan", "kavya.raghunathan@freemail.test", "(908) 555-0157", "JavaScript/TypeScript",
       "JavaScript/TypeScript Developer", "Bluepeak Systems", "Not stated", "Cobaltline Consulting",
       "Northwind Bank", "$72/hr", "C2C", "Not stated", "Not stated", "Jun 17, 2024", "Jun 3, 2024"]
ROWS = [ROW] * 40


def test_wrap_breaks_long_values_where_they_can():
    w = pdfdoc.text_width("kavya.raghunathan@")
    assert pdfdoc.wrap("kavya.raghunathan@freemail.test", w + 1) == ["kavya.raghunathan@", "freemail.test"]
    assert pdfdoc.wrap("JavaScript/TypeScript", pdfdoc.text_width("JavaScript/") + 1) == ["JavaScript/", "TypeScript"]
    # a piece with no place to break is still cut to fit (never drawn past its column)
    assert all(pdfdoc.text_width(x) <= 20 for x in pdfdoc.wrap("Raghunathan", 20))


# ten columns: landscape Letter, smaller text if need be
MID_COLS = COLS[:10]
MID_ROWS = [r[:10] for r in ROWS]


def test_wide_table_fits_landscape_letter_without_cutting_words():
    pw, ph, size, widths = pdfdoc._fit(MID_COLS, MID_ROWS)
    assert (pw, ph) == pdfdoc.LANDSCAPES[0] == (792, 612)                 # Letter: what an office printer holds
    assert pdfdoc.RECORDS_BELOW <= size <= pdfdoc.BODY_SIZE
    assert sum(widths) <= pw - 2 * pdfdoc.MARGIN + 0.01
    for col, w, val in zip(MID_COLS, widths, ROW, strict=False):
        inner = w - 2 * pdfdoc.CELL_PAD
        for word in col.split():                                   # no heading cut in a word ("Technolog y")
            assert pdfdoc.wrap(word, inner, "F2", size) == [word]
        if len(val) <= pdfdoc.SHORT_CELL:                          # short values on one line ("$72/h r")
            assert pdfdoc.wrap(val, inner, "F1", size) == [val], col


def test_narrow_tables_stay_on_letter():
    pw, ph, size, widths = pdfdoc._fit(["Candidate", "Client"], [["Ravi Kumar", "Northwind Bank"]])
    assert (pw, ph) == pdfdoc.LETTER and size == pdfdoc.BODY_SIZE


def test_never_paper_larger_than_letter():
    assert pdfdoc.PAGE_SIZES == ((792.0, 612.0),)
    cols = [f"Column number {i}" for i in range(40)]
    assert pdfdoc.page_for([pdfdoc.Grid(cols, [["(908) 555-0157"] * 40])]) == (792.0, 612.0)


def test_too_wide_for_letter_is_laid_out_as_records_not_tiny_or_cut():
    """15 columns would need text under 7 pt (or words cut) even on landscape Letter: one block of rows per row,
    S.No first, each column's name beside its value; a blank value is left out."""
    g = pdfdoc.Grid(["S.No"] + COLS, [[str(k + 1)] + ROW for k in range(3)], ["center"] + ["left"] * len(COLS))
    assert pdfdoc.too_wide(g)
    (rec,) = pdfdoc.prepare([g])
    assert rec.columns == ["S.No", "Field", "Value"] and rec.groups == [0, 15, 30]
    assert rec.rows[0] == ["1", "Candidate name", "Kavya Raghunathan"] and rec.rows[1][0] == ""
    assert rec.rows[15][:2] == ["2", "Candidate name"]
    data = pdfdoc.render("Wide", [g])
    assert set(re.findall(rb"/MediaBox \[0 0 (\d+) (\d+)\]", data)) == {(b"612", b"792")}   # portrait Letter
    from pypdf import PdfReader
    text = "".join(p.extract_text() for p in PdfReader(BytesIO(data)).pages)
    for value in ROW:
        assert value in text                                       # every value whole, never cut
    blank = pdfdoc.records(pdfdoc.Grid(["S.No", "A", "B"], [["1", "", ""]], ["center", "left", "left"]))
    assert blank.rows == [["1", "", ""]]


def test_pdf_page_size_follows_the_table():
    data = pdfdoc.build("Wide", [], MID_COLS, MID_ROWS)
    boxes = set(re.findall(rb"/MediaBox \[0 0 (\d+) (\d+)\]", data))
    assert boxes == {(b"792", b"612")}                             # landscape Letter
    narrow = pdfdoc.build("Narrow", [], ["A", "B"], [["1", "2"]])
    assert b"/MediaBox [0 0 612 792]" in narrow                # portrait Letter


def test_word_uses_the_same_widths_and_paper():
    data = docxdoc.build("Wide", [], MID_COLS, MID_ROWS)
    doc = zipfile.ZipFile(BytesIO(data)).read("word/document.xml").decode()
    page_w = int(re.search(r'<w:pgSz w:w="(\d+)"', doc).group(1))
    grid = [int(x) for x in re.findall(r'<w:gridCol w:w="(\d+)"/>', doc)]
    assert page_w == docxdoc.PAGE_W == 15840 and len(grid) == len(MID_COLS)   # landscape Letter, never Legal
    assert sum(grid) <= page_w - 2 * docxdoc.MARGIN + len(MID_COLS)
    assert "<w:tblHeader/>" in doc and 'w:orient="landscape"' in doc   # the header again on each page
    rec = zipfile.ZipFile(BytesIO(docxdoc.build("Wider", [], COLS, ROWS[:2]))).read("word/document.xml").decode()
    assert '<w:pgSz w:w="12240" w:h="15840"/>' in rec and "<w:t xml:space=\"preserve\">Field</w:t>" in rec


def test_excel_cells_centred_in_their_rows_and_dates_written_out():
    from datetime import date
    rows = [["Name", "Start date", "Notes"], ["Ravi Kumar", date(2024, 6, 17), "x " * 150]]
    data = xlsx.workbook([("Answer", rows)])
    z = zipfile.ZipFile(BytesIO(data))
    styles = z.read("xl/styles.xml").decode()
    assert 'formatCode="mmm d, yyyy"' in styles
    xfs = re.findall(r"<xf [^>]*>(?:<alignment[^>]*/>)?", re.search(r"<cellXfs[^>]*>(.*)</cellXfs>", styles).group(1))
    aligned = [x for x in xfs if "<alignment" in x]
    assert aligned and all('vertical="center"' in x for x in aligned)  # every cell sits in the middle of its row
    # the cells' text sits clear of the border (the first style is the sheet's default, for empty cells)
    assert all('indent="1"' in x for x in aligned[1:] if 'horizontal="left"' in x)
    sheet = z.read("xl/worksheets/sheet1.xml").decode()
    long_row = re.search(r'<row r="2" ht="([\d.]+)"', sheet)
    assert float(long_row.group(1)) > xlsx.ROW_H                    # a long value wraps and its row grows


def test_web_page_keeps_short_values_whole(tmp_path):
    from pstviewer import askexport
    assert 'class="s"' in askexport._td("(908) 555-0157")
    assert 'class="s m"' in askexport._td("Reading…", muted=True)      # a value not read yet, in grey
    assert 'class=' not in askexport._td("A long note that may wrap over two or three lines in its cell")
    assert ".wrap{overflow-x:auto" in askexport._HTML_CSS
