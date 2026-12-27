"""The tables of PDF files as records (pdfpage.py, pdftables.py, docrows.py and the doc_* tables of the index). Each case is a way real
invoices, timesheets and pay slips were misread; the files here are made up, and no AI is asked."""
from __future__ import annotations

import json
import random
import struct
from pathlib import Path

import pytest

import synth
from collect_mailbox import Mailbox
from pstviewer import docrows, doctext, indexdb, pdfpage, pdftables, workspace
from pstviewer.pdftables import NO_HEADER, TWO_IN_ONE


def words(pieces, size: float = 10) -> str:
    return "\n".join(f"BT /F1 {size} Tf 1 0 0 1 {x} {y} Tm ({synth._pdf_escape(t)}) Tj ET" for x, y, t in pieces)


def pdf(*pages: str, form: str = "", rotate: int = 0, fonts: str = "") -> bytes:
    """Pages of raw drawing operations (words() writes them). form: what /X1 draws, a picture made of text inside the page."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]

    def stream(body: str, more: str = "") -> str:
        return f"<< {more} /Length {len(body.encode('latin-1'))} >>\nstream\n{body}\nendstream"
    xobj = ""
    if form:
        objs.append(stream(form, "/Type /XObject /Subtype /Form /BBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >>"))
        xobj = f"/XObject << /X1 {len(objs)} 0 R >>"
    kids = []
    for body in pages:
        objs.append(stream(body))
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Rotate {rotate} /Resources << /Font << /F1 3 0 R {fonts} >> {xobj} >> "
                    f"/Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, at = b"%PDF-1.4\n", []
    for k, o in enumerate(objs, 1):
        at.append(len(out))
        out += f"{k} 0 obj\n".encode() + o.encode("latin-1") + b"\nendobj\n"
    xref = len(out)
    return out + (f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in at)
                  + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()


def grid(rows, xs, top=600, step=20):
    return [(xs[c], top - r * step, v) for r, row in enumerate(rows) for c, v in enumerate(row) if v]


@pytest.fixture
def read(tmp_path):
    def go(data: bytes) -> pdftables.Book:
        path = tmp_path / "a.pdf"
        path.write_bytes(data)
        return pdftables.read(path)
    return go


def data(t: pdftables.Table) -> list[list[str]]:
    return [(c + [""] * len(t.header))[:len(t.header)] for _n, c, role in t.rows if role == "data"]


def fields(b: pdftables.Book) -> dict[str, str]:
    return {f.label: f.value for f in b.fields}


HEAD = ["Date", "Description", "Hours", "Rate", "Amount"]
XS = [50, 130, 330, 400, 480]


# ------------------------------------------------------------------------------------------------- rows and columns

@pytest.mark.parametrize("seed", range(8))
def test_every_value_stays_with_its_row_and_its_column(read, seed):
    """Drawn row by row, column by column or in any order: the same table."""
    r = random.Random(seed)
    names = r.sample(["Ravi Kumar", "Rhea Castellan", "Lena Moreau", "Omar Haddad", "Kenji Sato", "Priya Nair"], 4)
    rows = []
    for k, n in enumerate(names):
        h, rate = r.randint(8, 190), r.randint(20, 99)
        rows.append([f"0{k + 1}/15/2026", n, str(h), f"${rate}.00", f"${h * rate:,}.00"])
    total = sum(float(x[4][1:].replace(",", "")) for x in rows)
    pieces = grid([HEAD, *rows], XS) + [(400, 600 - 20 * 6, "Total"), (480, 600 - 20 * 6, f"${total:,.2f}")]
    r.shuffle(pieces)
    b = read(pdf(words(pieces)))
    assert len(b.tables) == 1 and b.tables[0].header == HEAD and data(b.tables[0]) == rows
    assert '"Amount" is "Hours" x "Rate" in every row' in b.tables[0].check and "add up to the total written" in b.tables[0].check
    assert fields(b)["Total"] == f"${total:,.2f}"


def test_an_empty_cell_stays_empty_and_numbers_are_not_moved(read):
    rows = [["Worker", "Bill rate", "Pay rate"], ["Ravi Kumar", "86.00", "50.00"], ["Lena Moreau", "", "48.00"], ["Omar Haddad", "78.00", ""]]
    t = read(pdf(words(grid(rows, [60, 250, 380])))).tables[0]
    assert data(t) == rows[1:]


def test_an_invoice_of_one_line(read):
    """47 of 398 real invoices had one record under their heading, and were no table at all."""
    b = read(pdf(words([(50, 700, "Bill to"), (300, 700, "Ship to"), (50, 686, "Northwind LLC"), (300, 686, "Northwind LLC"),
                        (50, 672, "12 Harbor Road"), (300, 672, "12 Harbor Road"), (50, 658, "Austin, TX 78700"), (300, 658, "Austin, TX 78700")] +
                       grid([["#", "Product or service", "Description", "Qty", "Rate", "Amount"], ["1.", "Consulting", "Ravi Kumar - July 2026", "150", "$20.00", "$3,000.00"]],
                            [30, 60, 200, 380, 430, 490]) + [(380, 540, "Total"), (490, 540, "$3,000.00")])))
    t = b.tables[-1]
    assert data(t) == [["1.", "Consulting", "Ravi Kumar - July 2026", "150", "$20.00", "$3,000.00"]] or data(t)[0][-4:] == ["Ravi Kumar - July 2026", "150", "$20.00", "$3,000.00"]
    assert "total written" in t.check and fields(b)["Bill to"].startswith("Northwind LLC")


def test_the_lines_of_a_form_over_a_table_are_not_its_heading(read):
    """"Invoice #: | 77" stood right over the heading, was taken for it, and the total was added as a record."""
    b = read(pdf(words([(330, 660, "Invoice #:"), (480, 660, "NW776"), (330, 640, "Invoice Date:"), (480, 640, "08/31/2026")] +
                       grid([HEAD, ["08/08/2026", "Service of Omar Haddad", "40", "60", "2,400.00"], ["08/15/2026", "Service of Omar Haddad", "32", "60", "1,920.00"]], XS, 620) +
                       [(330, 560, "72"), (400, 560, "Total"), (480, 560, "$4,320.00"), (130, 540, "Payments & Credits"), (480, 540, "$0.00"),
                        (130, 520, "Balance Due"), (480, 520, "$4,320.00")])))
    t = next(t for t in b.tables if "Amount" in t.header)
    assert t.header == HEAD and [r[-1] for r in data(t)] == ["2,400.00", "1,920.00"]      # neither the total nor "Balance Due" is a record
    assert "not settled" not in t.check and "add up" in t.check
    assert fields(b)["Invoice #"] == "NW776" and fields(b)["Invoice Date"] == "08/31/2026"


def test_a_description_on_two_lines_is_one_record(read):
    b = read(pdf(words(grid([HEAD, ["08/31/2026", "Services rendered by", "160", "45.00", "7,200.00"]], XS) + [(130, 568, "Kenji Sato in August")] +
                       grid([["09/30/2026", "Travel", "1", "20.00", "20.00"]], XS, 540))))
    t = b.tables[0]
    assert [" ".join(r[1].split()) for r in data(t)] == ["Services rendered by Kenji Sato in August", "Travel"] and pdftables.JOINED in t.note


def test_sums_that_do_not_agree_are_said_never_put_right(read):
    b = read(pdf(words(grid([HEAD, ["08/08/2026", "Ravi Kumar", "40", "60.00", "2,400.00"], ["08/15/2026", "Ravi Kumar", "32", "60.00", "1,920.00"]], XS) +
                       [(400, 540, "Total"), (480, 540, "$4,500.00")])))
    t = b.tables[0]
    assert "not settled" in t.check and "4,320" in t.check and "4,500" in t.check and [r[-1] for r in data(t)] == ["2,400.00", "1,920.00"]


def test_a_heading_of_days_and_times_in_its_cells(read):
    days = [f"08/{d}" for d in range(24, 29)]
    b = read(pdf(words(grid([["", *days], ["Day In", *["8:00 AM"] * 5], ["Day Out", *["5:30 PM"] * 5], ["Hours", "8.5", "8.5", "8.5", "8.5", "8.5"]],
                            [50, 150, 230, 310, 390, 470]))))
    t = b.tables[0]
    assert t.header[1:] == days and NO_HEADER not in t.note and data(t)[0] == ["Day In", *["8:00 AM"] * 5]


def test_a_pay_slip_whose_headings_stand_close(read):
    """"rate hours/units" is one run of words over two columns: 17.00 and 50.00 stood in one cell."""
    b = read(pdf(words([(32, 600, "Earnings"), (118, 600, "rate"), (138, 600, "hours/units"), (230, 600, "this period"), (310, 600, "year to date")] +
                       [(32, 585, "Regular"), (105, 585, "17.00"), (165, 585, "50.00"), (240, 585, "850.00"), (315, 585, "9,350.00"),
                        (32, 570, "Overtime"), (105, 570, "25.50"), (165, 570, "2.00"), (240, 570, "51.00"), (315, 570, "102.00")])))
    t = b.tables[0]
    assert TWO_IN_ONE not in t.note and data(t) == [["Regular", "17.00", "50.00", "850.00", "9,350.00"], ["Overtime", "25.50", "2.00", "51.00", "102.00"]]
    assert '"this period" is "rate" x "hours/units"' in t.check


def test_one_line_of_values_under_its_names_is_what_the_document_says_once(read):
    """The number of 42 real invoices stood in such a line, and in no field."""
    b = read(pdf(words(grid([["INVOICE #", "DATE", "TOTAL DUE", "DUE DATE", "TERMS"], ["2026 03 11", "04/09/2026", "$7,200.00", "05/24/2026", "Net 45"]], [30, 130, 220, 320, 410], 680) +
                       grid([HEAD, ["05/31/2026", "Rhea Castellan", "160", "45.00", "7,200.00"]], XS, 600))))
    f = fields(b)
    assert (f["INVOICE #"], f["DATE"], f["TOTAL DUE"], f["TERMS"]) == ("2026 03 11", "04/09/2026", "$7,200.00", "Net 45")
    assert not any("TOTAL DUE" in t.check for t in b.tables)        # its own figure is no proof of it
    assert "Rate" not in f                                  # a record of the invoice is no field of it


def test_a_line_over_the_heading_inside_a_drawn_box_is_not_lost(read):
    box = "\n".join(f"{x} 540 m {x} 660 l S" for x in (40, 320, 390, 470, 560)) + "\n" + "\n".join(f"40 {y} m 560 {y} l S" for y in (540, 575, 595, 615, 660))
    b = read(pdf(words([(330, 640, "Invoice #:"), (480, 640, "NW777")] + grid([["Description", "Hours", "Rate", "Amount"], ["Lena Moreau", "40", "60.00", "2,400.00"],
                       ["Omar Haddad", "10", "60.00", "600.00"]], [50, 330, 400, 480], 600)) + "\n" + box))
    assert fields(b)["Invoice #"] == "NW777" and [r[-1] for r in data(b.tables[-1])] == ["2,400.00", "600.00"]


def test_a_total_is_named_by_the_words_beside_it(read):
    b = read(pdf(words(grid([HEAD, ["08/08/2026", "Omar Haddad", "40", "60", "2,400.00"], ["08/15/2026", "Omar Haddad", "32", "60", "1,920.00"]], XS) +
                       [(400, 550, "Total"), (480, 550, "$4,320.00"), (50, 530, "Phone #"), (130, 530, "469-555-0100"), (330, 530, "Balance Due"), (480, 530, "$4,320.00")])))
    assert fields(b).get("Phone #") in (None, "469-555-0100") and fields(b)["Balance Due"] == "$4,320.00" and len(data(b.tables[0])) == 2


def test_a_box_of_labels_beside_an_address(read):
    """The number, the day and the terms of an invoice became a table with "INVOICE" and "5521" for its heading."""
    b = read(pdf(words([(50, 700, "BILL TO"), (50, 688, "Northwind LLC"), (50, 676, "12 Harbor Road"), (50, 664, "Austin, TX 78700"),
                        (400, 700, "INVOICE"), (400, 688, "DATE"), (400, 676, "TERMS"), (400, 664, "DUE DATE"),
                        (480, 700, "5521"), (480, 688, "10/05/2026"), (480, 676, "Net 60"), (480, 664, "12/04/2026")] +
                       grid([["ACTIVITY", "QTY", "RATE", "AMOUNT"], ["Omar Haddad", "90.00", "70.00", "6,300.00"], ["Omar Haddad", "", "", "$6,300.00"]],
                            [50, 300, 370, 480], 600))))
    f = fields(b)
    assert (f["INVOICE"], f["DATE"], f["TERMS"], f["DUE DATE"]) == ("5521", "10/05/2026", "Net 60", "12/04/2026") and f["BILL TO"].startswith("Northwind LLC")
    assert len(b.tables) == 1 and [r[-1] for r in data(b.tables[0])] == ["6,300.00"]        # the last line repeats it: the total, not a second record


def test_a_week_with_a_line_across_its_days(read):
    """Close columns were one where a project's name lay across them, and a person's name was cut in two where it lay over two."""
    xs = [60, 200, 240, 280, 320, 360, 400, 440, 490]
    b = read(pdf(words(grid([["", "17", "18", "19", "20", "21", "22", "23"], ["", "Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Total"]], xs, 600, 12) +
                       [(60, 570, "Project"), (285, 570, "NORTH - 02/03/26 - W-000123 / TEAM")] +
                       grid([["Priya Nair", "", "08:00", "08:00", "08:00", "08:00", "", "", "32:00"], ["Overtime", "", "", "01:00", "", "", "", "", "01:00"]], xs, 550))))
    t = b.tables[-1]
    assert t.header[1:4] == ["17 Sun", "18 Mon", "19 Tue"] and t.header[-1] == "Total" and TWO_IN_ONE not in t.note
    assert ["Priya Nair", "", "08:00", "08:00", "08:00", "08:00", "", "", "32:00"] in data(t)


def test_times_that_stand_close_are_values_of_their_own(read):
    b = read(pdf(words([(60, 600, "Worker"), (200, 600, "Mon"), (229, 600, "Tue"), (258, 600, "Wed"), (60, 580, "Kenji Sato"), (200, 580, "12:00 12:30 11:45"),
                        (60, 560, "Priya Nair"), (200, 560, "10:00"), (229, 560, "10:30"), (258, 560, "10:15")])))
    assert data(b.tables[0]) == [["Kenji Sato", "12:00", "12:30", "11:45"], ["Priya Nair", "10:00", "10:30", "10:15"]]


def test_a_name_over_two_columns_is_not_cut(read):
    b = read(pdf(words([(60, 600, "Name"), (200, 600, "Hours"), (260, 600, "Rate"), (60, 580, "Ravi Kumar"), (200, 580, "40"), (260, 580, "50.00"),
                        (60, 560, "Lena Moreau"), (200, 560, "38"), (260, 560, "60.00"), (60, 540, "Held over"), (200, 540, "Rhea Castellan Haddad")])))
    assert all("Castellan" not in c or "Rhea Castellan Haddad" in c for t in b.tables for _n, r, _x in t.rows for c in r)


def test_a_table_that_goes_on_on_the_next_page(read):
    rows = [[f"07/{d:02d}/2026", "Lena Moreau", "8", "50.00", "400.00"] for d in range(1, 9)]
    b = read(pdf(words(grid([HEAD, *rows[:4]], XS, 200)), words(grid(rows[4:], XS, 740))))
    assert [t.page for t in b.tables] == [1, 2] and b.tables[1].header == HEAD and f"{pdftables.HEADED} 1" in b.tables[1].note
    assert data(b.tables[1]) == rows[4:]


# ------------------------------------------------------------------------------------------------- how a page draws its letters

def test_figures_a_browser_gives_only_beside_the_drawing(read):
    """Twenty weekly timesheets read "Hours: .00": the digits stand only in /ActualText."""
    marked = "/Span << /ActualText (8) >> BDC\nBT /F1 10 Tf 1 0 0 1 330 580 Tm (\\001) Tj ET\nEMC\n" + words([(336, 580, ".00")])
    page = words(grid([["Date", "Worker", "Hours"], ["08/03/2026", "Priya Nair", ""], ["08/04/2026", "Priya Nair", "7.50"]], [50, 130, 330])) + "\n" + marked
    assert data(read(pdf(page)).tables[0])[0] == ["08/03/2026", "Priya Nair", "8.00"]
    assert "8.00" in doctext.extract_bytes(pdf(page), "t.pdf", limit=100_000).text


def test_a_letter_no_font_names_is_shown_as_unknown(read):
    """It was dropped, or read as another letter: "$1�0" is a doubt, "$10" a wrong amount."""
    bare = "/F2 << /Type /Font /Subtype /Type0 /BaseFont /Made /Encoding /Identity-H /DescendantFonts [<< /Type /Font /Subtype /CIDFontType2 " \
           "/BaseFont /Made /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 600 >>] >>"
    page = words(grid([["Worker", "Hours", "Rate"], ["Omar Haddad", "40", "$1"], ["Kenji Sato", "38", "$90"]], [50, 250, 400])) + \
        "\nBT /F2 10 Tf 1 0 0 1 411.5 580 Tm <0013> Tj ET"
    got = data(read(pdf(page, fonts=bare)).tables[0])
    assert got[0] == ["Omar Haddad", "40", "$1" + pdfpage.UNKNOWN] and pdftables.number(got[0][2]) is None


def test_the_letters_of_a_font_file():
    """A font names its letters in its own table (cmap, format 4): glyph 5 is "A"."""
    seg = struct.pack(">HHHHHHH", 4, 32, 0, 4, 4, 1, 0) + struct.pack(">HH", 0x43, 0xFFFF) + struct.pack(">H", 0) + struct.pack(">HH", 0x41, 0xFFFF) + \
        struct.pack(">hh", 5 - 0x41, 1) + struct.pack(">HH", 0, 0)
    cmap = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12) + seg
    font = struct.pack(">IHHHH", 0x00010000, 1, 0, 0, 0) + b"cmap" + struct.pack(">III", 0, 28, len(cmap)) + cmap
    got = pdfpage._cmap(font)
    assert (got[5], got[6], got[7]) == ("A", "B", "C")


ROWS = [HEAD, ["08/31/2026", "Rhea Castellan", "10", "50.00", "500.00"], ["09/30/2026", "Rhea Castellan", "20", "50.00", "1,000.00"]]


def test_text_inside_a_picture_of_the_page(read):
    assert data(read(pdf("/X1 Do", form=words(grid(ROWS, XS)))).tables[0]) == ROWS[1:]


def test_bold_letters_drawn_four_times_are_one(read):
    bold = "\n".join(words([(x + d, y, t) for x, y, t in grid(ROWS, XS)]) for d in (0, 0.2, 0.4, 0.2))
    assert data(read(pdf(bold)).tables[0]) == ROWS[1:]


def test_letters_drawn_as_shapes_cut_no_word(read):
    """A logo's outlines are short upright strokes: taken for the lines of a table, they made "Bill to" into "Bi"."""
    strokes = "\n".join(f"{x} 599 m {x} 607 l S" for x in (54, 62, 135, 141, 150, 338, 405, 490))
    t = read(pdf(words(grid(ROWS, XS)) + "\n" + strokes)).tables[0]
    assert t.header == HEAD and data(t) == ROWS[1:]


def test_a_page_turned_on_its_side(read):
    turned = "\n".join(f"BT /F1 10 Tf 0 1 -1 0 {612 - y} {x} Tm ({synth._pdf_escape(t)}) Tj ET" for x, y, t in grid(ROWS, XS, 500))
    assert data(read(pdf(turned, rotate=90)).tables[0]) == ROWS[1:]


def test_prose_is_no_table_and_a_bad_file_no_error(read, tmp_path):
    prose = [(50, 700 - 14 * k, "The parties agree that the work under this order is done with care and on time, as said before.") for k in range(12)]
    assert read(pdf(words(prose))).tables == []
    assert read(b"%PDF-1.4 nothing").status == "failed" and pdftables.read(tmp_path / "none.pdf").status == "failed"


def test_it_is_carried_whole_from_the_reading_process(read):
    b = read(pdf(words(grid(ROWS, XS))))
    again = pdftables.from_json(json.loads(json.dumps(pdftables.to_json(b))))
    assert [(t.page, t.header, t.rows, t.note, t.check) for t in again.tables] == [(t.page, t.header, t.rows, t.note, t.check) for t in b.tables]
    assert again.fields == b.fields


# ------------------------------------------------------------------------------------------------- the index and the queries

def invoice(no: str, name: str, hours: int, rate: int, day: str, total: str = "") -> bytes:
    amount = f"${hours * rate:,}.00"
    return pdf(words([(50, 740, "Bluepeak Staffing Inc"), (330, 700, "Invoice No:"), (430, 700, no), (330, 685, "Invoice Date:"), (430, 685, day), (50, 700, "Bill To:"),
                      (120, 700, "Northwind LLC")] + grid([["Description", "Hours", "Rate", "Amount"], [name, str(hours), f"${rate}.00", amount]], [50, 300, 380, 470])
                     + [(380, 540, "Total"), (470, 540, total or amount)]))


@pytest.fixture(scope="module")
def ws(tmp_path_factory) -> workspace.Workspace:
    root = tmp_path_factory.mktemp("pdfs")
    m = Mailbox(root)
    one = invoice("BP-101", "Ravi Kumar", 160, 50, "07/31/2026")
    files = [("July.pdf", one), ("July copy.pdf", one.replace(b"%PDF-1.4", b"%PDF-1.5")), ("August.pdf", invoice("BP-102", "Ravi Kumar", 160, 50, "08/31/2026")),
             ("September.pdf", invoice("BP-103", "Lena Moreau", 100, 60, "09/30/2026")), ("September revised.pdf", invoice("BP-103", "Lena Moreau", 120, 60, "09/30/2026")),
             ("October.pdf", invoice("BP-104", "Omar Haddad", 10, 40, "10/31/2026", "$450.00"))]
    for k, (name, body) in enumerate(files):
        m.mail(f"Invoice {name}", "See attached.", date=f"2026-1{k // 3}-0{k % 3 + 1}T10:00:00Z", sender=("Dana Whitfield", "accounts@bluepeak.test"), files=[(name, "pdf", body)])
    m.build()
    assert indexdb.VERSION == 8 and indexdb.ready(root)
    got = workspace.Workspace.open(root, "c" * 32)
    yield got
    got.close()


def run(ws, sql: str):
    r = workspace.run_sql(ws, sql)
    assert r.ok, r.text
    return [x.values for x in ws.iter_rows(r.info.name)], r


AMOUNT = "num(cell(cells, header, 'Amount'))"


def test_equal_lines_of_two_months_both_count_and_a_copy_does_not(ws):
    rows, r = run(ws, f"SELECT file_name, page, {AMOUNT} AS amount, _src FROM pdf_records ORDER BY file_name")
    assert sorted((x[0], x[2]) for x in rows if "copy" not in x[0] and x[0] != "July.pdf") == [("August.pdf", 8000.0), ("October.pdf", 400.0), ("September revised.pdf", 7200.0),
                                                                                              ("September.pdf", 6000.0)]
    assert sum(x[0].startswith("July") for x in rows) == 1 and all(x[1] == 1 for x in rows)
    src = next(ws.iter_rows(r.info.name)).src
    assert len(src) == 1 and src[0].startswith("s:") and workspace.REF_RE.fullmatch(src[0])
    conn = indexdb.open_mail(ws.session_dir)
    assert len(workspace.source_emails(conn, src)) == 1
    conn.close()


def test_a_total_says_which_figures_are_not_sure(ws):
    _rows, r = run(ws, f"SELECT SUM({AMOUNT}) AS total FROM pdf_records")
    said = " ".join(r.notes)
    assert "do not add up to the total written" in said and '"October.pdf"' in said
    assert "bp-103" in said and '"September revised.pdf"' in said and "tell the user which was counted" in said
    assert "page 1" in r.text                                       # what was added up, with its page
    _rows, r = run(ws, f"SELECT SUM({AMOUNT}) AS total FROM pdf_records WHERE file_name = 'August.pdf'")
    assert "October" not in " ".join(r.notes) and "bp-103" not in " ".join(r.notes)


def test_what_a_document_says_once_joins_its_rows(ws):
    rows, _ = run(ws, "SELECT n.value, cell(r.cells, r.header, 'Description') FROM pdf_records r JOIN pdf_fields n ON n.file_id = r.file_id AND "
                      "n.label = 'Invoice No' ORDER BY 1")
    assert [tuple(x) for x in rows] == [("BP-101", "Ravi Kumar"), ("BP-102", "Ravi Kumar"), ("BP-103", "Lena Moreau"), ("BP-103", "Lena Moreau"), ("BP-104", "Omar Haddad")]
    text = ws.schema_text()
    for _what, sql in workspace.PDF_EXAMPLES:
        assert sql in text
        rows, _ = run(ws, sql)
        assert sorted((x[2], x[4]) for x in rows)[:2] == [("BP-101", 8000.0), ("BP-102", 8000.0)]


def test_a_search_for_a_name_shows_the_document_and_its_row(ws):
    conn = indexdb.open_mail(ws.session_dir)
    try:
        found = docrows.find(conn, ["ravi", "kumar"])
        said = docrows.shown(found, str)
        assert len(found) == 1 and found[0].more == 1 and "August.pdf" in said and "page 1" in said
        assert "Hours: 160; Rate: $50.00; Amount: $8,000.00" in said and "Invoice No: BP-102" in said
        assert "NOT SURE" in docrows.shown(docrows.find(conn, ["omar"]), str)
        assert docrows.find(conn, ["nobody"]) == []
        assert "5 tables" in docrows.catalog(conn, lambda s, n: s[:n]) and "Invoice No (5)" in docrows.catalog(conn, lambda s, n: s[:n])
    finally:
        conn.close()
