"""doctext hardening (spec 4.1.1): status codes, DOCX tables and hidden text, XLSX by reference with dates,
zip limits, PDF statuses."""
import io
import zipfile
from datetime import date

import pytest

import synth
from pstviewer import doctext
from pstviewer.doctext import DocResult, Unreadable, extract


def _write(tmp_path, name: str, data: bytes):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def _read(tmp_path, name, data, *, limit=200_000, pdf_pages=6) -> DocResult:
    return extract(_write(tmp_path, name, data), name.rsplit(".", 1)[1], limit=limit, pdf_pages=pdf_pages)


# ---------------------------------------------------------------------------------------------- Unreadable
@pytest.mark.parametrize("code", ["empty", "scanned", "locked", "aes_unreadable", "unsupported", "too_large", "failed"])
def test_unreadable_codes_have_plain_sentences(code):
    e = Unreadable(code)
    assert e.code == code
    assert str(e) == doctext.MESSAGES[code]
    assert str(e).endswith(".") and "_" not in str(e)


def test_unreadable_keeps_a_given_message():
    e = Unreadable("locked", "This file is protected with a password.")
    assert e.code == "locked" and "password" in str(e)


def test_text_of_raises_the_status_code(tmp_path):
    p = _write(tmp_path, "scan.pdf", synth.make_pdf([[]]))
    with pytest.raises(Unreadable) as ei:
        doctext.text_of(p, "pdf", 10_000)
    assert ei.value.code == "scanned"


def test_unknown_extension_is_unsupported(tmp_path):
    r = _read(tmp_path, "tool.exe", b"MZ\x90\x00")
    assert r.status == "unsupported" and r.text == ""


# ---------------------------------------------------------------------------------------------- DOCX
def test_docx_table_cells_joined_and_rows_on_lines(tmp_path):
    data = synth.make_docx(["Nikhil Varmaan", "Senior Java Developer"],
                           table=[["Skills", "Java, Spring Boot"], ["Client", "Northwind Bank"]], table_after=1)
    r = _read(tmp_path, "cv.docx", data)
    assert r.status == "ok" and not r.hidden_text
    lines = r.text.splitlines()
    assert "Skills | Java, Spring Boot" in lines
    assert "Client | Northwind Bank" in lines
    assert r.text.index("Senior Java Developer") < r.text.index("Skills | Java")


def test_docx_hidden_and_white_text_dropped_and_flagged(tmp_path):
    data = synth.make_docx(["Priya Kandaswamy", "Java developer"], hidden="Keywords Golang Kubernetes",
                           white="Salesforce Apex Visualforce")
    r = _read(tmp_path, "cv.docx", data)
    assert r.status == "ok"
    assert r.hidden_text is True
    assert "Golang" not in r.text and "Kubernetes" not in r.text and "Salesforce" not in r.text
    assert "Priya Kandaswamy" in r.text


def test_docx_fallback_copy_skipped(tmp_path):
    data = synth.make_docx(["Main text"], fallback="Fallback copy of the text box")
    r = _read(tmp_path, "a.docx", data)
    assert "Main text" in r.text and "Fallback copy" not in r.text


def test_r01_resume_hidden_keywords_do_not_reach_text(synth_small):
    """R01 in the synthetic mailbox: a resume with a hidden keyword block."""
    case = synth_small.truth["cases"]["R01"]
    digest = case["blob"]
    meta = synth_small.truth["blobs"][digest]
    r = extract(synth_small.blobs / digest[:2] / digest, meta["filename"].rsplit(".", 1)[1], limit=200_000,
                pdf_pages=6)
    assert r.status == "ok" and r.hidden_text
    assert case["hidden"] not in r.text
    assert case["candidate"].upper() in r.text      # the resume heading is in capitals


def test_scanned_rtr_and_long_resume_statuses(synth_small):
    """R03 (scanned RTR) and R05 (an 8-page resume read to 6 pages) give the statuses truth expects."""
    for key in ("R03", "R05"):
        case = synth_small.truth["cases"][key]
        digest = case["blob"]
        meta = synth_small.truth["blobs"][digest]
        r = extract(synth_small.blobs / digest[:2] / digest, "pdf", limit=200_000, pdf_pages=6)
        assert meta["filename"].lower().endswith(".pdf")
        assert r.status == case["status"], key
        if "pages_read" in case:
            assert r.pages_read == case["pages_read"]


# ---------------------------------------------------------------------------------------------- XLSX
def test_xlsx_cells_placed_by_reference_and_dates_converted(tmp_path):
    data = synth.make_xlsx([("Week 23", [
        ["Candidate", "Skill", "Client", "Vendor", "Start Date", "Rate"],
        ["Sanjay Brightwater", "Java", "Northwind Bank", None, date(2024, 5, 20), "$69/hr"],
        ["Kavya Raghunathan", None, "Northwind Bank", "Quillon Partners", date(2024, 6, 3), "$66/hr"],
    ])])
    r = _read(tmp_path, "tracker.xlsx", data)
    assert r.status == "ok"
    lines = [ln for ln in r.text.splitlines() if ln.strip()]
    assert lines[0].startswith("[Sheet") or lines[0].startswith("Candidate")
    header = next(ln for ln in lines if ln.startswith("Candidate"))
    assert header == "Candidate | Skill | Client | Vendor | Start Date | Rate"
    sanjay = next(ln for ln in lines if ln.startswith("Sanjay"))
    cells = [c.strip() for c in sanjay.split("|")]
    assert cells == ["Sanjay Brightwater", "Java", "Northwind Bank", "", "2024-05-20", "$69/hr"]
    kavya = [c.strip() for c in next(ln for ln in lines if ln.startswith("Kavya")).split("|")]
    assert kavya[1] == "" and kavya[3] == "Quillon Partners" and kavya[4] == "2024-06-03"
    assert str(synth.excel_serial(date(2024, 5, 20))) not in r.text


def test_xlsx_limit_stops_reading(tmp_path):
    rows = [["Name", "Value"]] + [[f"Person {i:04d}", f"value {i}"] for i in range(3000)]
    r = _read(tmp_path, "big.xlsx", synth.make_xlsx([("S", rows)]), limit=2000)
    assert r.status == "truncated"
    assert len(r.text) <= 2000
    assert "Person 0000" in r.text and "Person 2999" not in r.text


# ---------------------------------------------------------------------------------------------- zip limits
def _docx_with_document(xml: bytes, compression=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def test_zip_bomb_part_stops_at_max_part(tmp_path, monkeypatch):
    """A ~1 KB entry that expands past MAX_PART is refused; the size in the zip header is never trusted."""
    monkeypatch.setattr(doctext, "MAX_PART", 200_000)
    body = b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>' \
        + b"A" * 2_000_000 + b"</w:t></w:r></w:p></w:body></w:document>"
    data = _docx_with_document(body)
    assert len(data) < 10_000
    r = _read(tmp_path, "bomb.docx", data)
    assert r.status in ("too_large", "failed")
    assert len(r.text) < 200_000


def test_non_deflate_compression_refused(tmp_path):
    xml = b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r>' \
          b"<w:t>Hello</w:t></w:r></w:p></w:body></w:document>"
    r = _read(tmp_path, "odd.docx", _docx_with_document(xml, zipfile.ZIP_BZIP2))
    assert r.status == "unsupported"


def test_too_many_zip_entries_refused(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for i in range(doctext.MAX_ENTRIES + 5):
            z.writestr(f"x/{i}.xml", "")
    r = _read(tmp_path, "many.docx", buf.getvalue())
    assert r.status in ("unsupported", "too_large", "failed")
    assert r.text == ""


# ---------------------------------------------------------------------------------------------- text cleaning
def test_surrogates_and_controls_cleaned(tmp_path):
    raw = "Name,Note\nRavi Kumar,ok\x00\x07 done\ud800\n".encode("utf-8", "surrogatepass")
    r = _read(tmp_path, "list.csv", raw)
    assert r.status == "ok"
    assert "Ravi Kumar" in r.text
    assert not any(0xD800 <= ord(c) <= 0xDFFF for c in r.text)
    assert "\x00" not in r.text and "\x07" not in r.text


# ---------------------------------------------------------------------------------------------- PDF
def test_pdf_text_ok(tmp_path):
    r = _read(tmp_path, "cv.pdf", synth.make_pdf([["Tomas Reyler", "Spring Boot developer, 9 years"]]))
    assert r.status == "ok" and r.pages_read == 1
    assert "Tomas Reyler" in r.text and "Spring Boot" in r.text


def test_pdf_scanned(tmp_path):
    r = _read(tmp_path, "scan.pdf", synth.make_pdf([[], []]))
    assert r.status == "scanned" and r.text == ""
    assert r.pages_read == 2


def test_pdf_page_limit_gives_truncated_with_text(tmp_path):
    pages = [[f"Page {i} of the Northwind master agreement"] for i in range(1, 9)]
    r = _read(tmp_path, "msa.pdf", synth.make_pdf(pages), pdf_pages=6)
    assert r.status == "truncated"
    assert r.pages_read == 6
    assert "Page 6 of" in r.text and "Page 7 of" not in r.text
    full = _read(tmp_path, "msa2.pdf", synth.make_pdf(pages), pdf_pages=60)
    assert full.status == "ok" and full.pages_read == 8 and "Page 8 of" in full.text


def test_extract_limit_cuts_text(tmp_path):
    r = _read(tmp_path, "long.pdf", synth.make_pdf([["word " * 200]]), limit=100)
    assert r.status == "truncated" and len(r.text) <= 100


def test_damaged_pdf_is_failed_not_raised(tmp_path):
    r = _read(tmp_path, "bad.pdf", b"%PDF-1.4\nthis is not really a pdf")
    assert r.status in ("failed", "empty")
    assert r.text == ""
