"""Stage 8, format coverage: legacy Word, attached emails (.eml, .msg), zip archives, OpenDocument text, files whose
bytes are not what their name says, the optional OCR hook (a fake tesseract, never a real one) and the private
temporary folder of the document reader pool. Made-up data only."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

import format_files as ff
import sheet_files
import synth
from pstviewer import cfb, docworker, doctext, mailfile, ocr, worddoc


def _x(data: bytes, name: str, **kw) -> doctext.DocResult:
    return doctext.extract_bytes(data, name, limit=kw.pop("limit", 200_000), **kw)


def _file(tmp_path: Path, name: str, data: bytes, **kw) -> doctext.DocResult:
    p = tmp_path / name
    p.write_bytes(data)
    return doctext.extract(p, name.rsplit(".", 1)[-1] if "." in name else "", limit=kw.pop("limit", 200_000),
                           pdf_pages=kw.pop("pdf_pages", 6), **kw)


@pytest.fixture()
def no_tesseract(monkeypatch, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("PSTV_OCR", raising=False)


@pytest.fixture()
def fake_ocr(monkeypatch, tmp_path):
    """A fake tesseract on PATH that prints made-up text and the first two bytes of the picture it was given."""
    folder = tmp_path / "fakebin"
    ff.fake_tesseract(folder, 'h=$(head -c 2)\ncat >/dev/null\necho "Invoice 4471 for Northwind seen-$h"')
    monkeypatch.setenv("PATH", ff.path_with(folder))
    monkeypatch.delenv("PSTV_OCR", raising=False)
    return folder


# ------------------------------------------------------------------------------------------------ sniffing

def test_a_picture_named_txt_is_a_picture_not_garbage_text(no_tesseract):
    r = _x(ff.png_bytes(), "notes.txt")
    assert (r.status, r.text, r.note) == ("image", "", "no_ocr")


def test_a_web_page_named_pdf_is_read_as_a_web_page():
    r = _x(b"<html><body><p>Offer for Kavya Raghunathan at Contoso</p></body></html>", "offer.pdf")
    assert r.status == "ok" and "Kavya Raghunathan at Contoso" in r.text and r.note == "as_html"


def test_rtf_and_html_saved_as_doc_are_read():
    rtf = _x(rb"{\rtf1\ansi Rate for Ravi Kumar is 95 per hour.\par}", "rate.doc")
    assert rtf.status == "ok" and "Ravi Kumar is 95" in rtf.text and rtf.note == "as_rtf"
    page = _x(b"<html><body>Northwind timesheet</body></html>", "sheet.doc")
    assert page.status == "ok" and page.text == "Northwind timesheet"


def test_unknown_names_are_read_by_their_bytes():
    assert _x(b"Plain notes about Fabrikam\nline two\n", "notes.dat").text.startswith("Plain notes about Fabrikam")
    assert _x(ff.make_doc([("Kavya Raghunathan resume\r", True)]), "attachment").text == "Kavya Raghunathan resume"
    for data, note in ((b"MZ\x90\x00\x03\x00\x00\x00", "program"), (b"\x1f\x8b\x08\x00" + b"\x00" * 20, "gzip"),
                       (bytes(range(256)) * 4, "binary"), (b"\x78\x9f\x3e\x22\x01\x00", "tnef")):
        r = _x(data, "blob.bin")
        assert (r.status, r.note) == ("unsupported", note)


def test_magic_kinds():
    assert doctext.magic(b"%PDF-1.7") == "pdf" and doctext.magic(b"PK\x03\x04") == "zip"
    assert doctext.magic(ff.SIG) == "ole" and doctext.magic(b"GIF89a....") == "gif"
    assert doctext.magic(b"Received: from x\nFrom: a@b\n\nbody") == "email"
    assert doctext.magic(b"<?xml version='1.0'?><a/>") == "xml"
    assert doctext.magic(b"RIFF\0\0\0\0WEBPVP8 ") == "webp"


# ------------------------------------------------------------------------------------------------ compound files

def test_compound_file_reader_streams_storages_and_mini_stream():
    big = bytes(range(256)) * 40                    # 10,240 bytes: regular sectors
    data = ff.compound({"Small": b"tiny stream", "Big": big, "Box": {"Inner": b"inside a storage"}})
    doc = cfb.CompoundFile(data)
    assert doc.names() == {"small", "big", "box"}
    assert doc.stream("Small") == b"tiny stream" and doc.stream("Big") == big
    assert doc.stream("Box/Inner") == b"inside a storage" and doc.stream("Box") is None
    assert doc.stream("Missing") is None


@pytest.mark.parametrize("data", [b"", ff.SIG, ff.SIG + b"\0" * 600, b"not a compound file" * 40])
def test_compound_file_reader_refuses_damaged_files(data):
    with pytest.raises(cfb.CFBError):
        cfb.CompoundFile(data)


def test_compound_file_sector_loop_stops():
    data = bytearray(ff.compound({"Big": b"x" * 9000}))
    doc = cfb.CompoundFile(bytes(data))
    start = doc.find("Big").start
    # point the stream's second sector back at its first: a loop
    fat_off = 512 + 4 * (start + 1)
    data[fat_off:fat_off + 4] = start.to_bytes(4, "little")
    with pytest.raises(cfb.CFBError):
        cfb.CompoundFile(bytes(data)).stream("Big")


# ------------------------------------------------------------------------------------------------ legacy Word

DOC_TEXT = ("Kavya Raghunathan\rSenior analyst, Northwind\rName\x07Client\x07\x07Kavya Raghunathan\x07Contoso\x07\x07"
            "\x13 HYPERLINK \"http://contoso.example\" \x14Contoso site\x15\r")


def test_doc_text_tables_and_fields():
    r = _x(ff.make_doc([(DOC_TEXT, True), ("Résumé — Ravi Kumar, Zürich\r", False)]), "cv.doc")
    assert r.status == "ok"
    assert r.text.splitlines() == ["Kavya Raghunathan", "Senior analyst, Northwind", "Name | Client",
                                   "Kavya Raghunathan | Contoso", "Contoso site", "Résumé — Ravi Kumar, Zürich"]
    assert "HYPERLINK" not in r.text


def test_doc_saved_with_a_password_or_by_word95():
    locked = _x(ff.make_doc([("secret", True)], encrypted=True), "a.doc")
    assert (locked.status, locked.note) == ("locked", "password")
    old = _x(ff.make_doc([("old", True)], nfib=0x0065 - 1), "a.doc")
    assert (old.status, old.note) == ("unsupported", "word95")


def test_damaged_doc_fails_with_a_reason():
    assert _x(ff.SIG + b"\0" * 2000, "a.doc").status == "failed"
    no_word = ff.compound({"Other": b"x" * 100})
    assert (_x(no_word, "a.doc").status, _x(no_word, "a.doc").note) == ("unsupported", "ole")
    broken = ff.compound({"WordDocument": b"\xec\xa5\xc1\x00" + b"\0" * 900, "1Table": b"\0" * 10})
    assert _x(broken, "a.doc").status == "failed"


def test_doc_named_docx_is_read_and_encrypted_docx_is_locked():
    r = _x(ff.make_doc([("Ravi Kumar timesheet\r", True)]), "hours.docx")
    assert (r.status, r.text, r.note) == ("ok", "Ravi Kumar timesheet", "as_doc")
    enc = ff.compound({"EncryptionInfo": b"\0" * 100, "EncryptedPackage": b"\0" * 5000})
    assert (_x(enc, "hours.docx").status, _x(enc, "hours.docx").note) == ("locked", "password")
    assert (_x(enc, "hours.doc").status, _x(enc, "hours.doc").note) == ("locked", "password")


def test_worddoc_caps_the_characters():
    text = worddoc.read(ff.make_doc([("Northwind " * 5000, True)]), limit=100)
    assert 100 <= len(text) <= 200


# ------------------------------------------------------------------------------------------------ attached emails

def _msg(**over) -> bytes:
    inner = ff.msg_storage(subject="Hours for May", sender="Ravi Kumar", address="ravi@contoso.example",
                           to="Kavya Raghunathan", body="Inner message body",
                           attachments=[{"name": "hours.csv", "data": b"Name,Hours\nRavi Kumar,38\n"}], header=24)
    kw = dict(subject="Rates for Northwind", sender="Kavya Raghunathan", address="kavya@northwind.example",
              to="Ravi Kumar", body="Please see the attached rates. " + "Detail line. " * 400,
              attachments=[{"name": "rates.txt", "data": b"Kavya Raghunathan 120 per hour"},
                           {"name": "Hours for May", "msg": inner},
                           {"name": "logo.png", "data": ff.png_bytes()}])
    kw.update(over)
    return ff.make_msg(**kw)


def test_msg_headers_body_and_every_attachment(no_tesseract):
    r = _x(_msg(), "fwd.msg")
    assert r.status == "ok" and r.note == "parts_unread:1"
    t = r.text
    assert t.startswith("From: Kavya Raghunathan <kavya@northwind.example>\nTo: Ravi Kumar\nDate: ")
    assert "Subject: Rates for Northwind" in t and "Please see the attached rates." in t
    assert "[Attachment: rates.txt]\nKavya Raghunathan 120 per hour" in t
    # the attached message, and its own attachment, are reached
    assert "[Attachment: Hours for May]\nFrom: Ravi Kumar <ravi@contoso.example>" in t and "Inner message body" in t
    assert "[Attachment: hours.csv]\nName | Hours\nRavi Kumar | 38" in t
    assert "[Attachment: logo.png (not read: a picture, no text read from it)]" in t


def test_msg_with_a_link_attachment_and_8bit_strings():
    node = ff.msg_storage(subject="x", sender="Dana Whitfield", address="dana@fabrikam.example", to="Rhea",
                          body="", attachments=[])
    del node["__substg1.0_1000001F"]
    node["__substg1.0_1000001E"] = "Café menu from Fabrikam".encode("cp1252")
    node["__attach_version1.0_#00000000"] = {"__properties_version1.0": ff._props(8, {0x37050003: 2}),
                                             "__substg1.0_3707001F": ff._u("plan.xlsx")}
    r = _x(ff.compound(node), "a.msg")
    assert "Café menu from Fabrikam" in r.text
    assert "[Attachment: plan.xlsx (not read: a link to a file stored elsewhere)]" in r.text
    assert r.note == "parts_unread:1"


def test_eml_body_attachments_and_a_forwarded_email(no_tesseract):
    inner = ff.make_eml("Hours", "Forwarded body from Contoso", [("deep.txt", b"Deep note: Fabrikam 42", "text/plain")])
    import email
    import email.policy
    inner_msg = email.message_from_bytes(inner, policy=email.policy.default)
    data = ff.make_eml("Roster for June", "Hello Ravi, the roster is attached.",
                       [("roster.csv", b"Name;Client\nKavya Raghunathan;Northwind\n", "text/csv"),
                        ("scan.png", ff.png_bytes(), "image/png")], inner=inner_msg)
    r = _x(data, "roster.eml")
    assert r.status == "ok" and r.note == "parts_unread:1"
    t = r.text
    assert "From: Kavya Raghunathan <kavya@northwind.example>" in t and "Subject: Roster for June" in t
    assert "Hello Ravi, the roster is attached." in t
    assert "[Attachment: roster.csv]\nName | Client\nKavya Raghunathan | Northwind" in t
    assert "[Attachment: scan.png (not read: a picture, no text read from it)]" in t
    assert "Forwarded body from Contoso" in t and "Deep note: Fabrikam 42" in t


def test_eml_detected_without_its_name(no_tesseract):
    data = ff.make_eml("Status", "Contoso status is green.", [])
    r = _x(data, "message.dat")
    assert r.status == "ok" and "Contoso status is green." in r.text and r.note == "as_eml"
    # what was not read inside wins the note over how the file was recognised
    r = _x(ff.make_eml("Status", "body", [("p.png", ff.png_bytes(), "image/png")]), "message.dat")
    assert r.note == "parts_unread:1"


def test_not_an_email_named_eml_is_still_text():
    r = _x(b"just a note for Northwind", "a.eml")
    assert (r.status, r.text, r.note) == ("ok", "just a note for Northwind", "as_text")


# ------------------------------------------------------------------------------------------------ zip archives

def test_zip_members_and_a_nested_zip_are_read():
    inner = ff.make_zip({"deep/notes.txt": b"Fabrikam renewal is due in July"})
    docx = ff.make_docx("<w:p><w:r><w:t>Kavya Raghunathan offer letter</w:t></w:r></w:p>")
    data = ff.make_zip({"readme.txt": b"Contoso bundle", "letters/offer.docx": docx, "more.zip": inner,
                        "folder/": b""})
    r = _x(data, "bundle.zip")
    assert r.status == "ok" and r.note == ""
    assert r.text.split("\n\n") == ["[File: readme.txt]\nContoso bundle",
                                    "[File: letters/offer.docx]\nKavya Raghunathan offer letter",
                                    "[File: more.zip]\n[File: deep/notes.txt]\nFabrikam renewal is due in July"]


def test_zip_traversal_absolute_and_link_names_are_refused():
    buf = ff.make_zip({"../../etc/passwd.txt": b"no", "/abs/path.txt": b"no", "ok.txt": b"Northwind yes"})
    import io
    out = io.BytesIO(buf)
    with zipfile.ZipFile(out, "a") as z:
        link = zipfile.ZipInfo("link.txt")
        link.external_attr = (0o120777 << 16)
        z.writestr(link, "/etc/hosts")
    r = _x(out.getvalue(), "x.zip")
    assert r.status == "ok" and r.note == "parts_unread:3"
    assert "Northwind yes" in r.text and "no" not in r.text.split()
    assert r.text.count("(not read: an unsafe file name)") == 3


def test_zip_bomb_stops_at_the_budget(monkeypatch):
    monkeypatch.setattr(doctext, "MAX_PART", 1_000_000)
    data = ff.make_zip({"a.txt": b"Northwind\n", "zeros.txt": b"\0" * 5_000_000, "after.txt": b"never read"})
    assert len(data) < 100_000
    r = _x(data, "bomb.zip")
    assert r.status == "ok" and r.note == "parts_unread:2"
    assert "[File: zeros.txt (not read: too large)]" in r.text and "never read" not in r.text
    # nothing inside could be read: the text still names the file and why
    only = _x(ff.make_zip({"zeros.txt": b"\0" * 5_000_000}), "bomb.zip")
    assert (only.status, only.note, only.text) == ("ok", "parts_unread:1", "[File: zeros.txt (not read: too large)]")


def test_nested_zip_bomb_shares_one_budget(monkeypatch):
    monkeypatch.setattr(doctext, "MAX_PART", 3_000_000)
    layer = ff.make_zip({"z.txt": b"0" * 2_000_000})
    two = ff.make_zip({"a.zip": layer, "b.zip": layer})
    r = _x(ff.make_zip({"one.zip": two, "two.zip": two}), "bomb.zip", limit=10_000_000)
    # one 2 MB member fits the 3 MB budget of the whole file; the second one, at any depth, does not
    assert r.text.count("0" * 2_000_000) == 1 and "(not read: too large)" in r.text
    assert r.note.startswith("parts_unread:")


def test_zip_depth_limit():
    data = b"bottom: Contoso"
    names = ["l4.txt", "l3.zip", "l2.zip", "l1.zip"]
    data = ff.make_zip({names[0]: data})
    for n in names[1:]:
        data = ff.make_zip({n: data})
    r = _x(data, "top.zip")
    assert "bottom: Contoso" not in r.text and "(not read: inside too many other files)" in r.text
    assert r.text == ("[File: l1.zip]\n[File: l2.zip]\n[File: l3.zip]\n"
                      "[File: l4.txt (not read: inside too many other files)]")
    assert r.note == "parts_unread:1"               # counted at the top, where the report looks


def test_zip_member_limit_and_encrypted_member(monkeypatch):
    monkeypatch.setattr(doctext, "MAX_MEMBERS", 2)
    r = _x(ff.make_zip({f"{n}.txt": f"Ravi Kumar {n}".encode() for n in range(4)}), "many.zip")
    assert r.text.count("(not read: too many files inside)") == 2 and r.note == "parts_unread:2"
    raw = bytearray(ff.make_zip({"secret.txt": b"x" * 50, "open.txt": b"Northwind open"},
                                compress=zipfile.ZIP_STORED))
    raw[6] |= 1                                             # the first entry's local "encrypted" flag
    cd = raw.rfind(b"PK\x01\x02", 0, raw.rfind(b"PK\x01\x02"))
    raw[cd + 8] |= 1                                        # and in the central directory
    r = _x(bytes(raw), "locked.zip")
    assert "[File: secret.txt (not read: protected with a password)]" in r.text and "Northwind open" in r.text


def test_xls_inside_a_zip_goes_through_a_private_temp_file(monkeypatch, tmp_path):
    folder = tmp_path / "pooltmp"
    folder.mkdir()
    monkeypatch.setenv("PSTV_DOC_TMP", str(folder))
    xls = sheet_files.make_xls([{"name": "Old", "rows": [["Name", "Client"], ["Dana Whitfield", "Fabrikam"]]}])
    r = _x(ff.make_zip({"old.xls": xls}), "sheets.zip")
    assert "Dana Whitfield | Fabrikam" in r.text
    assert list(folder.iterdir()) == []                      # the temporary copy is gone


# ------------------------------------------------------------------------------------------------ OpenDocument

def test_odt_paragraphs_and_tables():
    body = ('<office:text><text:h>Offer</text:h><text:p>Kavya<text:s/>Raghunathan joins<text:tab/>Northwind'
            '<text:line-break/>on 3 June</text:p><table:table><table:table-row><table:table-cell><text:p>Name'
            '</text:p></table:table-cell><table:table-cell><text:p>Rate</text:p></table:table-cell>'
            '</table:table-row><table:table-row><table:table-cell><text:p>Ravi Kumar</text:p></table:table-cell>'
            '<table:table-cell/><table:table-cell><text:p>95</text:p></table:table-cell></table:table-row>'
            '</table:table></office:text>')
    r = _x(ff.make_odf(body), "offer.odt")
    assert r.status == "ok"
    assert r.text.splitlines() == ["Offer", "Kavya Raghunathan joins Northwind", "on 3 June", "Name | Rate",
                                   "Ravi Kumar |  | 95"]


def test_odp_slides():
    body = ('<office:presentation><draw:page draw:name="1"><text:p>Contoso plan</text:p></draw:page>'
            '<draw:page draw:name="2"><text:p>Fabrikam numbers</text:p></draw:page></office:presentation>')
    r = _x(ff.make_odf(body, "application/vnd.oasis.opendocument.presentation"), "deck.odp")
    assert r.text.splitlines() == ["[Slide 1]", "Contoso plan", "", "[Slide 2]", "Fabrikam numbers"]


def test_odt_without_content_fails():
    assert _x(ff.make_zip({"mimetype": b"application/vnd.oasis.opendocument.text"}), "x.odt").status == "failed"


# ------------------------------------------------------------------------------------------------ OCR hook

def test_picture_without_tesseract_is_reported_not_skipped(no_tesseract):
    r = _x(ff.png_bytes(), "scan.png", ocr_seconds=30)
    assert (r.status, r.note) == ("image", "no_ocr")


def test_picture_ocr_with_a_fake_tesseract(fake_ocr):
    r = _x(ff.png_bytes(), "scan.png", ocr_seconds=30)
    assert (r.status, r.note) == ("ok", "ocr") and r.text.startswith("Invoice 4471 for Northwind seen-")


def test_ocr_needs_ocr_seconds_and_can_be_turned_off(fake_ocr, monkeypatch):
    assert _x(ff.png_bytes(), "scan.png").status == "image"          # the index builder decides: off by default
    monkeypatch.setenv("PSTV_OCR", "0")
    r = _x(ff.png_bytes(), "scan.png", ocr_seconds=30)
    assert (r.status, r.note) == ("image", "ocr_off") and ocr.binary() is None


def test_ocr_time_limit_and_failure(monkeypatch, tmp_path):
    slow = tmp_path / "slow"
    ff.fake_tesseract(slow, "cat >/dev/null\nsleep 5\necho late")
    monkeypatch.setenv("PATH", ff.path_with(slow))
    monkeypatch.setattr(doctext, "OCR_IMAGE_SECONDS", 0.5)
    r = _x(ff.png_bytes(), "scan.png", ocr_seconds=30)
    assert (r.status, r.note) == ("image", "ocr_too_slow")
    bad = tmp_path / "bad"
    ff.fake_tesseract(bad, "cat >/dev/null\nexit 3")
    monkeypatch.setenv("PATH", ff.path_with(bad))
    monkeypatch.setattr(doctext, "OCR_IMAGE_SECONDS", 20)       # a new program can take a moment to start
    assert _x(ff.png_bytes(), "scan.png", ocr_seconds=30).note == "ocr_failed"


def test_ocr_size_cap(fake_ocr, monkeypatch):
    monkeypatch.setattr(ocr, "MAX_IMAGE_BYTES", 100)
    r = _x(ff.png_bytes(), "scan.png", ocr_seconds=30)
    assert (r.status, r.note) == ("image", "ocr_too_large")


def test_scanned_pdf_without_and_with_ocr(no_tesseract, monkeypatch, tmp_path):
    pdf = ff.scanned_pdf(pages=2)
    plain = _x(pdf, "scan.pdf", ocr_seconds=30)
    assert (plain.status, plain.note, plain.pages_read) == ("scanned", "scanned", 2)
    folder = tmp_path / "fakebin2"
    ff.fake_tesseract(folder, 'h=$(head -c 2)\ncat >/dev/null\necho "Page text for Contoso seen-$h"')
    monkeypatch.setenv("PATH", ff.path_with(folder))
    r = _x(pdf, "scan.pdf", ocr_seconds=30)
    assert (r.status, r.note) == ("ok", "ocr")
    # the raw gray pixels went to OCR as a PNM picture (P5), once per page
    assert r.text.split("\n\n") == ["Page text for Contoso seen-P5"] * 2


def test_pictures_only_docx(no_tesseract, monkeypatch, tmp_path):
    docx = ff.make_docx("<w:p><w:r><w:drawing/></w:r></w:p>", media={"image1.png": ff.png_bytes()})
    r = _x(docx, "scan.docx", ocr_seconds=30)
    assert (r.status, r.note) == ("scanned", "no_ocr")
    folder = tmp_path / "fakebin3"
    ff.fake_tesseract(folder, 'cat >/dev/null\necho "Kavya Raghunathan signed"')
    monkeypatch.setenv("PATH", ff.path_with(folder))
    r = _x(docx, "scan.docx", ocr_seconds=30)
    assert (r.status, r.note, r.text) == ("ok", "ocr", "Kavya Raghunathan signed")
    # a docx with no text and no pictures is still just empty
    assert _x(ff.make_docx("<w:p/>"), "blank.docx").status == "empty"


def test_ocr_environment_has_no_secrets(monkeypatch, tmp_path):
    folder = tmp_path / "envbin"
    ff.fake_tesseract(folder, 'cat >/dev/null\nenv | grep -c GROQ_API_KEY || true')
    monkeypatch.setenv("PATH", ff.path_with(folder))
    monkeypatch.setenv("GROQ_API_KEY", "not-a-real-key")
    assert _x(ff.png_bytes(), "a.png", ocr_seconds=30).text.strip() == "0"


# ------------------------------------------------------------------------------------------------ worker pool

def test_pool_passes_ocr_time_and_removes_its_temp_folder(fake_ocr, tmp_path):
    p = tmp_path / "scan.png"
    p.write_bytes(ff.png_bytes())
    pool = docworker.DocPool(1, 10, 0, lambda pgids: None)
    tmp = Path(pool._workers[0].tmp)
    try:
        assert tmp.is_dir() and oct(tmp.stat().st_mode & 0o777) == "0o700"
        r = pool.extract(p, "png", limit=1000, pdf_pages=1, ocr_seconds=20)
        assert (r.status, r.note) == ("ok", "ocr") and "Northwind" in r.text
        assert pool.extract(p, "png", limit=1000, pdf_pages=1).status == "image"
    finally:
        pool.close()
    assert not tmp.exists()


def test_pool_worker_temp_folder_holds_a_spreadsheet_part_only_while_it_is_read(tmp_path):
    xls = sheet_files.make_xls([{"name": "Old", "rows": [["Name", "Client"], ["Dana Whitfield", "Fabrikam"]]}])
    p = tmp_path / "sheets.zip"
    p.write_bytes(ff.make_zip({"old.xls": xls}))
    pool = docworker.DocPool(1, 10, 0, lambda pgids: None)
    tmp = Path(pool._workers[0].tmp)
    try:
        r = pool.extract(p, "zip", limit=10_000, pdf_pages=1)
        assert "Dana Whitfield | Fabrikam" in r.text and list(tmp.iterdir()) == []
    finally:
        pool.close()


def test_mailfile_rejects_non_mail():
    with pytest.raises(mailfile.MailError):
        mailfile.eml_text(b"no headers at all", lambda d, n: ("", ""), lambda n: None)
    assert not mailfile.is_msg(cfb.CompoundFile(ff.compound({"WordDocument": b"x"})))


def test_readable_types_include_the_new_readers():
    for ext in ("doc", "msg", "eml", "zip", "odt", "odp", "png", "jpg"):
        assert ext in doctext.READABLE
    assert "image" in doctext.MESSAGES and doctext.MESSAGES["image"].endswith(".")


def test_existing_pdf_reading_unchanged():
    r = _x(synth.make_pdf([["Kavya Raghunathan, analyst at Northwind, phone 555 0100"]]), "cv.pdf")
    assert r.status == "ok" and "Kavya Raghunathan" in r.text and r.pages_total == 1


def test_deeply_nested_emails_stop_with_a_reason():
    import email
    import email.policy
    msg = email.message_from_bytes(ff.make_eml("level 6", "bottom text from Contoso", []),
                                   policy=email.policy.default)
    for level in range(5, 0, -1):
        msg = email.message_from_bytes(ff.make_eml(f"level {level}", f"body {level}", [], inner=msg),
                                       policy=email.policy.default)
    r = _x(msg.as_bytes(), "top.eml")
    assert r.status == "ok" and "body 1" in r.text and "bottom text from Contoso" not in r.text
    assert "(not read: an email inside too many other emails)" in r.text and r.note == "parts_unread:1"


def test_compound_file_with_a_huge_declared_allocation_table_is_bounded():
    import struct
    data = bytearray(ff.compound({"Small": b"abc"}))
    struct.pack_into("<i", data, 44, 10_000_000)            # claims ten million allocation-table sectors
    try:
        doc = cfb.CompoundFile(bytes(data))
    except cfb.CFBError:
        return
    assert len(doc.fat) <= 128 * 4 and doc.stream("Small") == b"abc"


# ------------------------------------------------------------------------------------------------ verifier fixes

def test_odp_speaker_notes_stay_with_their_slide():
    """<draw:page-thumbnail/> inside a slide's notes is not a slide: numbers stay right, the notes are labelled."""
    notes = ('<presentation:notes><draw:page-thumbnail draw:page-number="{n}"/><draw:frame><draw:text-box>'
             '<text:p>{text}</text:p></draw:text-box></draw:frame></presentation:notes>')
    body = ('<office:presentation>'
            '<draw:page draw:name="1"><text:p>Contoso quarterly review</text:p>'
            + notes.format(n=1, text="Speaker note for Kavya Raghunathan") + '</draw:page>'
            '<draw:page draw:name="2"><text:p>Revenue grew 12 percent</text:p>'
            '<presentation:notes><draw:page-thumbnail draw:page-number="2"/></presentation:notes></draw:page>'
            '<draw:page draw:name="3"><text:p>Owner: Ravi Kumar</text:p></draw:page></office:presentation>')
    r = _x(ff.make_odf(body, "application/vnd.oasis.opendocument.presentation"), "deck.odp")
    assert r.text == ("[Slide 1]\nContoso quarterly review\n\n[Notes]\nSpeaker note for Kavya Raghunathan\n\n"
                      "[Slide 2]\nRevenue grew 12 percent\n\n[Slide 3]\nOwner: Ravi Kumar")


@pytest.mark.parametrize("order", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("name", ["u.txt", "u.log", "u.ics"])
def test_utf16_text_without_a_byte_order_mark_is_read(order, name):
    r = _x("Kavya Raghunathan timesheet 40 hours\r\nRavi Kumar 38\r\n".encode(order), name)
    assert (r.status, r.text) == ("ok", "Kavya Raghunathan timesheet 40 hours\nRavi Kumar 38")


def test_utf16_csv_without_a_byte_order_mark_keeps_its_rows():
    r = _x("Name,Hours\r\nKavya Raghunathan,40\r\n".encode("utf-16-le"), "hours.csv")
    assert r.status == "ok" and r.text.splitlines() == ["Name | Hours", "Kavya Raghunathan | 40"]


def test_binary_with_nuls_is_still_binary():
    assert doctext.utf16_order(bytes(range(256)) * 4) is None
    assert doctext.utf16_order(b"\x01\x00\x02\x00" * 64) is None     # NULs, but not printable text


def test_text_that_mentions_pdf_is_text_not_a_pdf():
    r = _x(b"Kavya Raghunathan: the file starts with %PDF-1.7 as usual\n", "notes.txt")
    assert (r.status, r.note, r.text) == ("ok", "", "Kavya Raghunathan: the file starts with %PDF-1.7 as usual")
    assert doctext.magic(b"junk before the header\n%PDF-1.4\n") == "pdf"    # still found for an unnamed file
    assert doctext.magic(b"\x89PNG\r\n\x1a\n...%PDF-...") == "png"          # strong magic first


def test_csv_whose_first_lines_look_like_headers_stays_a_csv():
    r = _x(b"From: Kavya\nTo: Ravi\nHours,40\n", "f.csv")
    assert (r.status, r.note) == ("ok", "")
    assert r.text.splitlines() == ["From: Kavya", "To: Ravi", "Hours | 40"]


def test_attachments_past_the_cap_are_each_counted(monkeypatch):
    monkeypatch.setattr(mailfile, "MAX_ATTACHMENTS", 3)
    data = ff.make_eml("Files", "body", [(f"f{i}.txt", b"note %d for Contoso" % i, "text/plain") for i in range(10)])
    r = _x(data, "m.eml")
    assert r.status == "ok" and r.note == "parts_unread:7"
    assert r.text.count("[Attachment: f") == 3 and "[7 more attachments not read: too many]" in r.text
    msg = _x(_msg(attachments=[{"name": f"r{i}.txt", "data": b"rate %d" % i} for i in range(5)]), "m.msg")
    assert msg.note == "parts_unread:2" and "[2 more attachments not read: too many]" in msg.text


def _png_header(w: int, h: int) -> bytes:
    import struct
    import zlib
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    chunk = struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    return b"\x89PNG\r\n\x1a\n" + chunk + b"\0" * 300


def test_a_picture_stating_huge_dimensions_is_not_sent_to_ocr(fake_ocr):
    r = _x(_png_header(100_000, 100_000), "bomb.png", ocr_seconds=5)
    assert (r.status, r.note, r.text) == ("image", "ocr_too_large", "")
    assert _x(ff.png_bytes(), "scan.png", ocr_seconds=30).note == "ocr"      # a normal picture still goes


def test_picture_dimensions_from_headers():
    import struct
    assert ocr.dimensions(ff.png_bytes(123, 45)) == (123, 45)
    assert ocr.dimensions(b"GIF89a" + struct.pack("<HH", 640, 480) + b"\0" * 8) == (640, 480)
    bmp = b"BM" + b"\0" * 12 + struct.pack("<Iii", 40, 800, -600) + b"\0" * 30
    assert ocr.dimensions(bmp) == (800, 600)
    jpeg = (b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\0" * 9
            + b"\xff\xc2" + struct.pack(">HBHH", 11, 8, 1200, 1600) + b"\x01\x01\x11\x00")
    assert ocr.dimensions(jpeg) == (1600, 1200)
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 2) + struct.pack("<HHII", 256, 3, 1, 5000) \
        + struct.pack("<HHII", 257, 4, 1, 7000) + struct.pack("<I", 0)
    assert ocr.dimensions(tiff) == (5000, 7000)
    vp8x = b"RIFF\0\0\0\0WEBPVP8X" + b"\0" * 8 + (2999).to_bytes(3, "little") + (1999).to_bytes(3, "little")
    assert ocr.dimensions(vp8x) == (3000, 2000)
    vp8l = b"RIFF\0\0\0\0WEBPVP8L\0\0\0\0\x2f" + struct.pack("<I", (99) | (49 << 14))
    assert ocr.dimensions(vp8l) == (100, 50)
    assert ocr.dimensions(b"P5\n# made up\n300 200\n255\n") == (300, 200)
    assert ocr.dimensions(b"not a picture") is None


@pytest.mark.parametrize("piece, text", [
    ('See \x13 HYPERLINK \x13 REF x \x14inner\x15 "http://contoso.example" \x14Contoso site\x15 now',
     "See Contoso site now"),
    ("A \x13 IF \x14shown \x13 MERGEFIELD name \x14Kavya\x15 here\x15 B", "A shown Kavya here B"),
    ("Total \x13 =SUM(A1) \x144\x15 hours", "Total 4 hours"),
    ("Page \x13 PAGE \x15end", "Page end"),
    ("cut \x13 HYPERLINK u \x14Northwind", "cut Northwind"),
])
def test_doc_nested_fields_drop_every_code(piece, text):
    assert " ".join(worddoc._clean(piece).split()) == text


def test_ask_counts_every_unreadable_status():
    from pstviewer import units
    bad = set(doctext.MESSAGES) - {"empty"}
    assert bad <= set(units.UNREADABLE)


# ------------------------------------------------------------------------------------------------ verifier fixes, round 2

@pytest.mark.parametrize("nfib", [0x0065, 0x0068, 0x0069])
def test_word6_and_word95_doc_are_unsupported_not_damaged(nfib):
    """Word 6.0 (nFib 101) and Word 95 (104, 105) are another layout: reported as such, not read as Word 97."""
    r = _x(ff.make_doc([("Kavya Raghunathan, Northwind", True)], nfib=nfib), "old.doc")
    assert (r.status, r.note, r.text) == ("unsupported", "word95", "")
    import struct
    word = bytearray(0x300)                     # a real Word 95 file has no 0Table / 1Table stream at all
    struct.pack_into("<HH", word, 0, 0xA5EC, nfib)
    only = _x(ff.compound({"WordDocument": bytes(word)}), "old.doc")
    assert (only.status, only.note) == ("unsupported", "word95")


def test_word97_nfib_variants_still_read():
    for nfib in (0x00C0, 0x00C1, 0x00C2, 0x0101, 0x0112):
        assert _x(ff.make_doc([("Ravi Kumar, Contoso", True)], nfib=nfib), "a.doc").text == "Ravi Kumar, Contoso"


def _gif(w: int = 40, h: int = 40) -> bytes:
    import struct
    return b"GIF89a" + struct.pack("<HH", w, h) + b"\0" * 64


@pytest.mark.parametrize("script, note", [
    ("cat >/dev/null; sleep 30", "ocr_too_slow"),
    ("cat >/dev/null; exit 3", "ocr_failed"),
])
def test_pictures_only_docx_that_ocr_cannot_read_is_scanned_not_empty(monkeypatch, tmp_path, script, note):
    folder = tmp_path / "fakebin-bad"
    ff.fake_tesseract(folder, script)
    monkeypatch.setenv("PATH", ff.path_with(folder))
    monkeypatch.delenv("PSTV_OCR", raising=False)
    docx = ff.make_docx("<w:p/>", media={"image1.png": ff.png_bytes(), "image2.png": ff.png_bytes()})
    r = _x(docx, "scan.docx", ocr_seconds=1.5)
    assert (r.status, r.note, r.text) == ("scanned", note, "")


def test_pictures_only_docx_partly_read_by_ocr_counts_the_rest(monkeypatch, tmp_path):
    folder = tmp_path / "fakebin-half"
    ff.fake_tesseract(folder, 'h=$(head -c 2)\ncat >/dev/null\n[ "$h" = "GI" ] && exit 3\necho "Signed by Ravi Kumar"')
    monkeypatch.setenv("PATH", ff.path_with(folder))
    monkeypatch.delenv("PSTV_OCR", raising=False)
    docx = ff.make_docx("<w:p/>", media={"image1.png": ff.png_bytes(), "image2.gif": _gif()})
    r = _x(docx, "scan.docx", ocr_seconds=30)
    assert (r.status, r.note, r.text) == ("ok", "parts_unread:1", "Signed by Ravi Kumar")


def test_files_that_may_use_ocr(tmp_path):
    def may(name: str, data: bytes) -> bool:
        p = tmp_path / name
        p.write_bytes(data)
        return doctext.may_use_ocr(p, name.rsplit(".", 1)[-1] if "." in name else "")

    assert may("scan.png", ff.png_bytes()) and may("notes.txt", ff.png_bytes())    # a picture by its bytes
    assert may("scan.pdf", ff.scanned_pdf()) and may("cv.docx", ff.make_docx("<w:p/>"))
    assert may("files.zip", ff.make_zip({"a.txt": b"x"})) and may("fwd.eml", ff.make_eml("Hi", "body", []))
    assert may("m.msg", _msg())
    assert not may("notes.txt", b"Kavya Raghunathan, Northwind\n")
    assert not may("page.htm", b"<html><body>Contoso</body></html>")
    assert not may("hours.csv", b"From: Kavya\nTo: Ravi\nHours,40\n")
    assert not may("rates.xlsx", ff.make_zip({"xl/workbook.xml": b"<w/>"}))
    assert not may("rates.xls", sheet_files.make_xls([{"name": "Rates", "rows": [["Name"], ["Ravi Kumar"]]}]))
    assert not may("old.doc", ff.make_doc([("text", True)]))
    assert not doctext.may_use_ocr(tmp_path / "missing.pdf", "pdf")


class _FakePool:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def extract(self, path, ext, *, limit, pdf_pages, ocr_seconds=0.0):
        self.calls.append((pdf_pages, ocr_seconds))
        return self.answers.pop(0)


def _read_blob(tmp_path, name: str, data: bytes, answers, *, ocr_seconds=60.0):
    import hashlib
    from types import SimpleNamespace
    from pstviewer import preindex
    digest = hashlib.sha256(data).hexdigest()
    (tmp_path / digest[:2]).mkdir(parents=True, exist_ok=True)
    (tmp_path / digest[:2] / digest).write_bytes(data)
    opts = preindex.PreindexOptions(workers=1, doc_seconds=20, doc_memory_gb=0, pdf_pages=6, pdf_pages_max=60)
    me = SimpleNamespace(session_dir=tmp_path, blobs_dir=tmp_path, opts=opts, ocr_seconds=ocr_seconds)
    blob = preindex._Blob(blob=digest, ext=name.rsplit(".", 1)[-1], filename=name, size=len(data), items=[1])
    pool = _FakePool(answers)
    result = preindex._Builder._read_blob(me, pool, blob)
    return result, pool.calls


def test_ocr_time_only_for_files_that_may_use_it_and_one_ocr_pass_per_pdf(tmp_path):
    ok = doctext.DocResult("ok", "Kavya Raghunathan notes", 0, False, "")
    _, calls = _read_blob(tmp_path, "notes.txt", b"Kavya Raghunathan notes\n", [ok])
    assert calls == [(6, 0.0)]                                  # an ordinary file keeps the plain time limit
    _, calls = _read_blob(tmp_path, "scan.png", ff.png_bytes(), [ok])
    assert calls == [(6, 60.0)]
    # a scanned PDF: read once without OCR, then once with it (all its pages, it is small)
    scanned = doctext.DocResult("scanned", "", 6, False, "scanned")
    ocred = doctext.DocResult("truncated", "Page text", 60, False, "ocr")
    result, calls = _read_blob(tmp_path, "scan.pdf", ff.scanned_pdf(8), [scanned, ocred])
    assert calls == [(6, 0.0), (60, 60.0)] and result is ocred
    # a long text PDF read again for more pages: OCR only in that second read
    long = doctext.DocResult("truncated", "Northwind report " * 50, 6, False, "")
    result, calls = _read_blob(tmp_path, "report.pdf", ff.scanned_pdf(8), [long, ok])
    assert calls == [(6, 0.0), (60, 60.0)]
    # a PDF whose pages all had text and that is fully read: one read, no OCR
    _, calls = _read_blob(tmp_path, "short.pdf", ff.scanned_pdf(2), [doctext.DocResult("ok", "x", 2, False, "")])
    assert calls == [(6, 0.0)]
    # OCR failing on the second read keeps the first answer (scanned, counted)
    result, calls = _read_blob(tmp_path, "scan2.pdf", ff.scanned_pdf(3) + b" ",
                               [doctext.DocResult("scanned", "", 3, False, "scanned"),
                                doctext.DocResult("too_slow", "", 0, False, "deadline")])
    assert calls == [(6, 0.0), (6, 60.0)] and result.status == "scanned"
    # without OCR nothing changes: one read, no OCR time
    _, calls = _read_blob(tmp_path, "scan3.pdf", ff.scanned_pdf(1), [scanned], ocr_seconds=0.0)
    assert calls == [(6, 0.0)]


_MHT = (b"From: <Saved by a web browser>\r\nSubject: Northwind price list\r\nMIME-Version: 1.0\r\n"
        b"Content-Type: multipart/related; boundary=\"page-1\"; type=\"text/html\"\r\n\r\n"
        b"--page-1\r\nContent-Type: text/html; charset=\"utf-8\"\r\nContent-Transfer-Encoding: quoted-printable\r\n"
        b"Content-Location: file:///C:/prices.htm\r\n\r\n<html><body><p>Price list for Contoso, prepared by Kavya =\r\n"
        b"Raghunathan</p><img src=3D\"logo.png\"></body></html>\r\n"
        b"--page-1\r\nContent-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n"
        b"Content-Location: file:///C:/logo.png\r\n\r\niVBORw0KGgo=\r\n"
        b"--page-1\r\nContent-Type: text/css\r\nContent-Location: file:///C:/style.css\r\n\r\np { color: red }\r\n"
        b"--page-1--\r\n")


@pytest.mark.parametrize("name", ["prices.mht", "prices.mhtml", "prices.htm", "saved-page"])
def test_web_page_saved_as_one_file_reads_its_html(name, no_tesseract):
    r = _x(_MHT, name)
    assert r.status == "ok" and r.note in ("", "as_eml")
    assert "Price list for Contoso, prepared by Kavya Raghunathan" in r.text
    for noise in ("MIME-Version", "boundary", "quoted-printable", "iVBORw0KGgo", "color: red", "=3D"):
        assert noise not in r.text
    assert "[1 picture shown inside the message (logos, signatures) and 1 style or script file of the page not read]" \
        in r.text


def test_mht_is_a_readable_type():
    assert doctext.READABLE["mht"] == "web page" and doctext.magic(_MHT[_MHT.index(b"MIME-Version"):]) == "email"


def test_pdf_with_some_scanned_pages_is_counted_as_partly_scanned(no_tesseract):
    text = "Northwind invoice 4471 for Contoso, total due 1200"
    r = _x(ff.mixed_pdf([text, None, text, None]), "mixed.pdf")
    assert (r.status, r.note, r.pages_read) == ("ok", "scanned_pages:2", 4) and text in r.text
    blank = _x(ff.mixed_pdf([text, ""]), "blank-page.pdf")       # a blank page is not a scan
    assert (blank.status, blank.note) == ("ok", "")
    small = _x(ff.mixed_pdf([text, None], w=64, h=64), "logo-page.pdf")   # nor a page with only a small picture
    assert (small.status, small.note) == ("ok", "")
    assert _x(ff.mixed_pdf([None, None]), "all.pdf").status == "scanned"   # unchanged


def test_pdf_scanned_pages_read_by_ocr_leave_no_mark(fake_ocr):
    text = "Northwind invoice 4471 for Contoso, total due 1200"
    r = _x(ff.mixed_pdf([text, None]), "mixed.pdf", ocr_seconds=30)
    assert (r.status, r.note) == ("ok", "ocr") and "Invoice 4471 for Northwind seen-P5" in r.text


def test_a_line_typed_over_a_scanned_page_does_not_pass_for_the_page(no_tesseract):
    head = "Bluepeak Services, 12 Mill Road. Invoice enclosed."
    r = _x(ff.mixed_pdf([(head,)]), "invoice.pdf")
    assert (r.status, r.note) == ("ok", "scanned_pages:1") and head in r.text
    assert _x(ff.mixed_pdf([(head,)], shown=0.4), "logo.pdf").note == ""             # a picture on a typed page
    assert _x(ff.mixed_pdf([(head + " All of it is typed here." * 20,)]), "paper.pdf").note == ""      # a page with a picture behind its text


def test_a_scanned_page_under_a_typed_line_is_read_by_ocr_and_keeps_the_line(fake_ocr):
    head = "Bluepeak Services, 12 Mill Road. Invoice enclosed."
    r = _x(ff.mixed_pdf([(head,)]), "invoice.pdf", ocr_seconds=30)
    assert (r.status, r.note) == ("ok", "ocr") and head in r.text and "Invoice 4471 for Northwind seen-P5" in r.text


def test_unread_report_counts_partly_scanned_pdfs():
    from pstviewer import readability

    def row(status, note):
        return {"embedded_item_id": None, "blob": "b" * 64, "method": "file", "status": status, "note": note}

    assert readability._reason(row("ok", "scanned_pages:3"), True, set()) == "partly_scanned"
    assert readability._reason(row("truncated", "scanned_pages:1"), True, set()) == "partly_scanned"
    assert readability._reason(row("ok", "ocr"), True, set()) is None
    assert "partly_scanned" in readability.REASONS


def test_eml_with_too_many_parts_is_cut_before_parsing_and_counted(monkeypatch):
    monkeypatch.setattr(mailfile, "MAX_ATTACHMENTS", 3)
    monkeypatch.setattr(mailfile, "MAX_PARTS", 6)
    data = ff.make_eml("Files", "body for Kavya", [(f"f{i}.txt", b"note %d for Contoso" % i, "text/plain")
                                                  for i in range(10)])
    cut, left = mailfile._cut_parts(data)
    assert left == 5 and len(cut) < len(data)          # body + 10 files = 11 parts; 6 parsed
    r = _x(data, "m.eml")
    assert r.status == "ok" and r.note == "parts_unread:7"   # 10 files, 3 read: every other one counted
    assert r.text.count("[Attachment: f") == 3 and "body for Kavya" in r.text
    assert "[5 more parts of this email not read: too many]" in r.text


def test_eml_with_twenty_thousand_parts_is_fast():
    import time
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"], m["Subject"] = "Ravi Kumar <ravi@contoso.example>", "many notes"
    m.set_content("Covering note from Ravi Kumar")
    for i in range(20_000):
        m.add_attachment(b"x\n", maintype="text", subtype="plain", filename=f"n{i}.txt")
    data = m.as_bytes()
    t = time.monotonic()
    r = _x(data, "many.eml")
    assert time.monotonic() - t < 10            # was about 27 s: the email package parsed every part first
    assert r.note == f"parts_unread:{20_000 - mailfile.MAX_ATTACHMENTS}"


def test_long_text_is_cut_before_it_is_tidied(monkeypatch):
    seen = []
    tidy = doctext._tidy
    monkeypatch.setattr(doctext, "_tidy", lambda text: seen.append(len(text)) or tidy(text))
    big = ("Northwind line of text for Contoso\n" * 200_000).encode()
    r = _x(ff.make_eml("Big", "body", [("big.txt", big, "text/plain")]), "m.eml", limit=1000)
    assert r.status == "truncated" and len(r.text) <= 1000
    assert max(seen) <= doctext.TIDY_FACTOR * 1000 + 65536
    whole = _x(b"short text for Ravi Kumar\n", "a.txt", limit=1000)
    assert (whole.status, whole.text) == ("ok", "short text for Ravi Kumar")


def test_inline_pictures_in_an_eml_are_counted_not_unread(no_tesseract):
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "kavya@northwind.example", "ravi@contoso.example", "Rates"
    m.set_content("Rates attached, Kavya")
    m.add_alternative('<p>Rates attached, Kavya</p><img src="cid:logo1">', subtype="html")
    m.get_payload()[1].add_related(ff.png_bytes(), maintype="image", subtype="png", cid="<logo1>")
    m.add_attachment(ff.png_bytes(), maintype="image", subtype="png", filename="scan.png")
    m.add_attachment(ff.png_bytes(), maintype="image", subtype="png", cid="<sig2>", disposition="inline")
    r = _x(m.as_bytes(), "m.eml")
    # the attached picture (disposition attachment) is still read and counted; the inline one is only named
    assert r.note == "parts_unread:1" and "[Attachment: scan.png (not read:" in r.text
    assert "[1 picture shown inside the message (logos, signatures) not read]" in r.text


def test_hidden_and_content_id_pictures_in_a_msg_are_not_unread_attachments(no_tesseract):
    node = ff.msg_storage(subject="Rates", sender="Kavya Raghunathan", address="kavya@northwind.example",
                          to="Ravi Kumar", body="Rates below.",
                          attachments=[{"name": "image001.png", "data": ff.png_bytes()},
                                       {"name": "image002.jpg", "data": ff.png_bytes()},
                                       {"name": "unnamed", "data": ff.png_bytes()},
                                       {"name": "rates.txt", "data": b"Ravi Kumar 95 per hour"},
                                       {"name": "photo.png", "data": ff.png_bytes()}])
    node["__attach_version1.0_#00000000"]["__properties_version1.0"] = \
        ff._props(8, {0x37050003: 1, 0x7FFE000B: 1})                            # hidden by Outlook
    node["__attach_version1.0_#00000001"]["__substg1.0_3712001F"] = ff._u("image002.jpg@01DA")  # content id
    node["__attach_version1.0_#00000002"]["__substg1.0_3712001F"] = ff._u("x@01DA")  # no picture name: by bytes
    r = _x(ff.compound(node), "rates.msg")
    assert r.status == "ok" and "Ravi Kumar 95 per hour" in r.text
    assert r.note == "parts_unread:1" and "[Attachment: photo.png (not read:" in r.text     # a real picture
    assert "[3 pictures shown inside the message (logos, signatures) not read]" in r.text
    assert "image001" not in r.text and "image002" not in r.text
