"""The rows of a PDF table drawn column by column (pdfrows.py): its plain text gives all the names, then all the rates, so two files with
their rates exchanged read the same. The rows are added under the text, for tables only, and only where the text has lost them.
Made-up files; no AI."""
from __future__ import annotations

import random

import pytest

import synth
from collect_mailbox import Mailbox
from pstviewer import doctext, indexdb, mask, pdfrows


def pdf(pieces: list[tuple[float, float, str]], size: int = 11) -> bytes:
    """One page with each piece of text at its place (points from the left and the bottom), drawn in the order given."""
    body = "\n".join(f"BT /F1 {size} Tf 1 0 0 1 {x} {y} Tm ({synth._pdf_escape(t)}) Tj ET" for x, y, t in pieces).encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>",
            b"<< /Length " + str(len(body)).encode() + b" >>\nstream\n" + body + b"\nendstream"]
    out, at = b"%PDF-1.4\n", []
    for k, o in enumerate(objs, 1):
        at.append(len(out))
        out += f"{k} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    return out + (f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in at)
                  + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()


def table(rows: list[list[str]], xs: list[int], *, by_column: bool = True, top: int = 720, step: int = 24) -> list[tuple[float, float, str]]:
    cells = [(xs[c], top - r * step, v) for r, row in enumerate(rows) for c, v in enumerate(row) if v]
    return sorted(cells, key=lambda p: (xs.index(p[0]), -p[1])) if by_column else cells


def text(data: bytes) -> str:
    d = doctext.extract_bytes(data, "sheet.pdf", limit=200_000)
    assert d.status == "ok", d
    return d.text


@pytest.mark.parametrize("seed", range(6))
def test_two_files_that_differ_only_in_whose_rate_is_whose_no_longer_read_the_same(seed):
    r = random.Random(seed)
    names = r.sample(["Ravi Kumar", "Rhea Castellan", "Lena Moreau", "Omar Haddad", "Kenji Sato", "Priya Nair"], 4 + seed % 2)
    heads, xs = [["Worker", "Client pays", "We pay"], ["Name", "Hours", "Rate", "Total"], ["Item", "Net", "Gross"]][seed % 3], [60, 230, 340, 450]
    vals = [[f"{r.randint(20, 99)}.{r.randint(10, 99)}" for _ in heads[1:]] for _ in names]
    swapped = [vals[1], vals[0], *vals[2:]]
    a = text(pdf(table([heads, *([n, *v] for n, v in zip(names, vals))], xs)))
    b = text(pdf(table([heads, *([n, *v] for n, v in zip(names, swapped))], xs)))
    assert a != b
    for said, want in ((a, vals), (b, swapped)):
        lines = said.split("\n")
        assert " | ".join(heads) in lines
        for n, v in zip(names, want):
            assert " | ".join([n, *v]) in lines


def test_an_empty_cell_keeps_its_place():
    """"Morgan 48" could be what they are paid or what the client pays."""
    said = text(pdf(table([["Worker", "Bill rate", "Pay rate"], ["Ravi Kumar", "86.00", "50.00"], ["Lena Moreau", "", "48.00"],
                           ["Omar Haddad", "78.00", ""], ["Kenji Sato", "91.00", "52.00"]], [72, 255, 380])))
    assert "Lena Moreau |  | 48.00" in said and "Omar Haddad | 78.00 |" in said
    assert doctext.split_row("Lena Moreau |  | 48.00") == ["Lena Moreau", "", "48.00"]


def test_numbers_set_to_the_right_and_a_cell_on_two_lines():
    said = text(pdf([(60, 700, "Work"), (60, 676, "Support window"), (60, 662, "on Saturday"), (60, 638, "Migration"), (60, 614, "Travel"),
                     (300, 700, "Hours"), (312, 676, "8"), (306, 638, "120"), (312, 614, "0"),
                     (420, 700, "Amount"), (430, 676, "640.00"), (418, 638, "9,600.00"), (430, 614, "212.40")]))
    lines = said.split("\n")
    assert "Support window | 8 | 640.00" in lines and "Migration | 120 | 9,600.00" in lines and "Travel | 0 | 212.40" in lines


def test_a_page_whose_text_holds_its_rows_is_left_as_it_was():
    rows = [["Worker", "Bill rate", "Pay rate"], ["Ravi Kumar", "86.00", "50.00"], ["Lena Moreau", "75.00", "48.00"], ["Omar Haddad", "78.00", "51.00"]]
    assert pdfrows.HEAD not in text(pdf(table(rows, [72, 255, 380], by_column=False)))


def test_a_page_of_prose_in_two_columns_is_left_as_it_was():
    left = ["The board met on Monday and agreed", "to look at the lease again before", "the summer, because the offer that", "came in March was withdrawn by the",
            "owner a week later without a word", "about why it was not kept up."]
    right = ["Omar asked for the minutes of the", "last three meetings, and Lena will", "send them once they are signed by", "everybody who was in the room when",
             "the vote was taken, which was not", "the case for the one in January."]
    data = pdf([(50, 720 - 14 * k, t) for k, t in enumerate(left)] + [(320, 720 - 14 * k, t) for k, t in enumerate(right)])
    assert pdfrows.HEAD not in text(data)


def test_a_sentence_set_wide_is_no_row_of_a_table():
    words = "Each party shall keep the terms of this order to itself and shall tell no other person of them unless the law asks it to do so".split()
    lines, at = [], 0
    for n in (8, 9, 8):
        lines.append([(50 + int(500 * i / n) + (i * 7) % 5, 700 - 16 * len(lines), w) for i, w in enumerate(words[at:at + n])])
        at += n
    assert pdfrows.HEAD not in text(pdf([p for x in lines for p in reversed(x)]))


def test_a_page_that_cannot_be_laid_out_keeps_its_plain_text(monkeypatch):
    from pypdf import PageObject
    monkeypatch.setattr(PageObject, "_layout_mode_text", lambda *a, **k: 1 / 0)
    said = text(pdf(table([["Worker", "Rate"], ["Ravi Kumar", "86"], ["Lena Moreau", "75"], ["Omar Haddad", "78"]], [72, 255])))
    assert "Ravi Kumar" in said and "86" in said and pdfrows.HEAD not in said


def test_a_number_of_identity_is_masked_in_the_rows_as_well():
    said = text(pdf(table([["Worker", "SSN", "Rate"], ["Ravi Kumar", "512-48-7730", "86.00"], ["Lena Moreau", "498-22-1906", "75.00"],
                           ["Omar Haddad", "467-90-3318", "78.00"]], [72, 255, 380])))
    assert "Ravi Kumar | 512-48-7730 | 86.00" in said
    seen = mask.Masker().mask(said)
    assert "7730" not in seen and "1906" not in seen and "86.00" in seen


@pytest.mark.agent
def test_the_ai_is_shown_whose_rate_is_whose_in_each_of_two_files(tmp_path):
    from pstviewer import askagent
    heads, xs = ["Consultant", "Bill rate", "Pay rate"], [72, 255, 380]
    mb = Mailbox(tmp_path / "mb")
    want = {}
    for month, (ravi, lena) in {"April": ("USD 75/hr", "USD 95/hr"), "May": ("USD 95/hr", "USD 75/hr")}.items():
        rows = [heads, ["Ravi Kumar", ravi, "USD 48/hr"], ["Lena Moreau", lena, "USD 52/hr"], ["Omar Haddad", "USD 78/hr", "USD 51/hr"]]
        mb.mail(f"Rates for {month}", "The rates are in the file.", date="2025-04-01T10:00:00Z",
                files=[(f"rates {month}.pdf", "pdf", pdf(table(rows, xs)))])
        want[f"rates {month}.pdf"] = [f"Ravi Kumar | {ravi} | USD 48/hr", f"Lena Moreau | {lena} | USD 52/hr"]
    conn = indexdb.open_mail(mb.build())
    try:
        box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
        ids = {r[1]: r[0] for r in conn.execute("SELECT id, filename FROM attachments")}
        box.run({"tool": "files", "query": "rates"})
        for name, lines in want.items():
            shown = box.run({"tool": "read_file", "ids": [ids[name]]})
            assert all(x in shown for x in ["Consultant | Bill rate | Pay rate", *lines]), shown
            assert not any(x in shown for other, xs_ in want.items() if other != name for x in xs_)
    finally:
        conn.close()


@pytest.mark.agent
def test_the_ai_is_told_that_a_page_is_a_picture_it_was_not_shown(tmp_path, monkeypatch):
    """A letterhead typed over a scanned invoice was read as one short line, with nothing said."""
    import format_files as ff
    from pstviewer import askagent
    monkeypatch.setenv("PSTV_OCR", "0")
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Invoice for April", "Here is our invoice.", files=[("april.pdf", "pdf", ff.mixed_pdf([("Bluepeak Services, 12 Mill Road",)]))])
    conn = indexdb.open_mail(mb.build())
    try:
        box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
        box.run({"tool": "files", "query": "april"})
        shown = box.run({"tool": "read_file", "ids": [conn.execute("SELECT id FROM attachments").fetchone()[0]]})
        assert "1 page of it is a picture whose words could not be read" in shown and "Bluepeak Services" in shown
    finally:
        conn.close()
