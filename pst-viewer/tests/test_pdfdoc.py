"""The small PDF writer behind Ask's PDF downloads (pstviewer/pdfdoc.py)."""
import io

import pypdf

from pstviewer import pdfdoc


def _read(data: bytes) -> pypdf.PdfReader:
    assert data.startswith(b"%PDF-1.4")
    assert data.rstrip().endswith(b"%%EOF")
    return pypdf.PdfReader(io.BytesIO(data))


def test_a_table_over_several_pages_repeats_its_header():
    rows = [[f"Person {i}", "Java", "17 Jun 2024", "Northwind Bank"] for i in range(200)]
    r = _read(pdfdoc.build("Java placements", ["Mailbox: test.pst"], ["Candidate", "Technology", "Date", "Client"], rows))
    assert len(r.pages) > 3
    first, second = r.pages[0].extract_text(), r.pages[1].extract_text()
    assert "Java placements" in first and "Mailbox: test.pst" in first
    assert "Candidate" in second and "Client" in second          # the header again on page 2
    assert f"Page 1 of {len(r.pages)}" in first
    everything = "".join(p.extract_text() for p in r.pages)
    assert "Person 0" in everything and "Person 199" in everything


def test_special_characters_are_kept_or_replaced_never_break_the_file():
    rows = [["a (b) c \\ d", "déjà vu “quoted” – dash", "नमस्ते", "tab\there\nnewline"]]
    r = _read(pdfdoc.build("Odd (title) \\", [], ["One", "Two", "Three", "Four"], rows))
    text = r.pages[0].extract_text()
    assert "a (b) c \\ d" in text
    assert "déjà vu “quoted” – dash" in text                       # in Windows-1252: kept as written
    assert "??????" in text                                       # outside Windows-1252: shown as "?"
    assert "tab here newline" in text


def test_paragraphs_without_a_table():
    r = _read(pdfdoc.build("Answer", ["Made today"], paragraphs=["First paragraph. " * 60, "Second one."]))
    text = "".join(p.extract_text() for p in r.pages)
    assert "Second one." in text and "No rows." not in text


def test_an_empty_table_says_so():
    r = _read(pdfdoc.build("Nothing", [], ["Date", "Subject"], []))
    assert "No rows." in r.pages[0].extract_text()


def test_wrap_cuts_long_words_and_marks_cut_lines():
    lines = pdfdoc.wrap("x" * 300, 60)
    assert len(lines) > 1 and all(pdfdoc.text_width(ln) <= 60 for ln in lines)
    short = pdfdoc.wrap("word " * 100, 80, max_lines=2)
    assert len(short) == 2 and short[-1].endswith("...")


def test_column_widths_fit_the_page_and_keep_headings_readable():
    widths = pdfdoc.column_widths(["Name", "Notes"], [["Ann", "n" * 400]], 700)
    assert sum(widths) <= 700 + 0.01                                 # a table no wider than its words need
    assert widths[0] >= pdfdoc.text_width("Name", "F2", pdfdoc.HEAD_SIZE)
    filled = pdfdoc.column_widths(["Name", "Notes"], [["Ann", "n" * 400]], 700, fill=True)
    assert abs(sum(filled) - 700) < 0.01
