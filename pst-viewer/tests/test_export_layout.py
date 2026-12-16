"""Downloads read straight (made-up values only): a wide answer (15 columns) never cuts a heading or a short value
in the middle of a word, long values break where they can (an email after "@" or "."), wide tables go on wider
paper before their text gets smaller, Excel cells sit top-left with dates written out, and the web page keeps
short values on one line and scrolls a wide table sideways."""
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


def test_wide_table_fits_without_cutting_words():
    pw, ph, size, widths = pdfdoc._fit(COLS, ROWS)
    assert pw > pdfdoc.PAGE_W and size == pdfdoc.BODY_SIZE      # wider paper, same text size
    assert abs(sum(widths) - (pw - 2 * pdfdoc.MARGIN)) < 0.01
    for col, w, val in zip(COLS, widths, ROW, strict=True):
        inner = w - 2 * pdfdoc.CELL_PAD
        for word in col.split():                                   # no heading cut in a word ("Technolog y")
            assert pdfdoc.wrap(word, inner, "F2", size) == [word]
        if len(val) <= pdfdoc.SHORT_CELL:                          # short values on one line ("$72/h r")
            assert pdfdoc.wrap(val, inner, "F1", size) == [val], col


def test_narrow_tables_stay_on_letter():
    pw, ph, size, widths = pdfdoc._fit(["Candidate", "Client"], [["Ravi Kumar", "Northwind Bank"]])
    assert (pw, ph) == (pdfdoc.PAGE_W, pdfdoc.PAGE_H) and size == pdfdoc.BODY_SIZE


def test_too_wide_for_any_paper_gets_smaller_text_not_cut_words():
    cols = [f"Column number {i}" for i in range(40)]
    pw, ph, size, widths = pdfdoc._fit(cols, [["(908) 555-0157"] * 40])
    assert (pw, ph) == pdfdoc.PAGE_SIZES[-1] and pdfdoc.MIN_SIZE <= size < pdfdoc.BODY_SIZE


def test_pdf_page_size_follows_the_table():
    data = pdfdoc.build("Wide", [], COLS, ROWS)
    boxes = set(re.findall(rb"/MediaBox \[0 0 (\d+) (\d+)\]", data))
    assert len(boxes) == 1 and int(next(iter(boxes))[0]) > pdfdoc.PAGE_W
    narrow = pdfdoc.build("Narrow", [], ["A", "B"], [["1", "2"]])
    assert b"/MediaBox [0 0 792 612]" in narrow


def test_word_uses_the_same_widths_and_paper():
    data = docxdoc.build("Wide", [], COLS, ROWS)
    doc = zipfile.ZipFile(BytesIO(data)).read("word/document.xml").decode()
    page_w = int(re.search(r'<w:pgSz w:w="(\d+)"', doc).group(1))
    grid = [int(x) for x in re.findall(r'<w:gridCol w:w="(\d+)"/>', doc)]
    assert page_w > docxdoc.PAGE_W and len(grid) == len(COLS)
    assert abs(sum(grid) - (page_w - 2 * docxdoc.MARGIN)) <= len(COLS)
    assert 'w:color w:val="8C8C8C"' in doc                     # "Not stated" in grey


def test_excel_cells_top_left_and_dates_written_out():
    from datetime import date
    rows = [["Name", "Start date", "Sources"], ["Ravi Kumar", date(2024, 6, 17), "x" * 300]]
    data = xlsx.workbook([("Answer", rows)], widths={"Answer": [20, 14, 40]}, no_wrap={"Answer": {2}})
    z = zipfile.ZipFile(BytesIO(data))
    styles = z.read("xl/styles.xml").decode()
    assert 'formatCode="mmm d, yyyy"' in styles
    xfs = re.search(r"<cellXfs[^>]*>(.*)</cellXfs>", styles).group(1)
    assert xfs.count("<xf ") == xfs.count('vertical="top"')        # every style sits at the top of its cell
    sheet = z.read("xl/worksheets/sheet1.xml").decode()
    long_cell = re.search(r'<c r="C2"[^>]*>', sheet).group(0)
    assert 's="2"' not in long_cell                                # the Sources column does not wrap


def test_web_page_keeps_short_values_whole(tmp_path):
    from pstviewer import askexport
    assert 'class="s"' in askexport._td("(908) 555-0157") and 'gap' in askexport._td("Not stated")
    assert 'class=' not in askexport._td("A long note that may wrap over two or three lines in its cell")
    assert ".wrap{overflow-x:auto" in askexport._HTML_CSS
