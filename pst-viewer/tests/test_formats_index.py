"""Stage 8: the index reads the new formats and records every attachment file, and readability.unreadable() says
what could not be read, by reason, with counts and ids. Made-up data on a copy of the small synthetic mailbox."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from types import SimpleNamespace

import pytest

import fake_ai
import format_files as ff
from pstviewer import indexdb, readability


def _add(con: sqlite3.Connection, dest, item_id: int, filename: str, ext: str, data: bytes | None, position: int,
         *, inline: int = 0, method: str = "file") -> int:
    digest = hashlib.sha256(data).hexdigest() if data is not None else None
    if data is not None:
        p = dest / "blobs" / digest[:2] / digest
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    cur = con.execute("INSERT INTO attachments(item_id, position, filename, ext, size, blob, method, inline) "
                      "VALUES(?,?,?,?,?,?,?,?)", (item_id, position, filename, ext, len(data or b""), digest,
                                                  method, inline))
    return int(cur.lastrowid)


@pytest.fixture(scope="module")
def fmt_index(synth_small, tmp_path_factory):
    dest = tmp_path_factory.mktemp("formats") / "s"
    shutil.copytree(synth_small.dir, dest, ignore=shutil.ignore_patterns("asks", "index"))
    con = sqlite3.connect(dest / "mail.db")
    first, second = [r[0] for r in con.execute(
        f"SELECT id FROM items WHERE {indexdb.ELIGIBLE_SQL} ORDER BY id LIMIT 2")]
    ids = {
        "doc": _add(con, dest, first, "cv.doc", "doc",
                    ff.make_doc([("Rhea Castellan quokkaplanner certified\r", True)]), 80),
        "msg": _add(con, dest, first, "fwd.msg", "msg", ff.make_msg(
            subject="Hours", sender="Ravi Kumar", address="ravi@contoso.example", to="Kavya", body="See attached",
            attachments=[{"name": "h.txt", "data": b"wombatledger 38 hours"},
                         {"name": "p.png", "data": ff.png_bytes()}]), 81),
        "eml": _add(con, dest, second, "note.eml", "eml",
                    ff.make_eml("Note", "Numbat roster note for Fabrikam", []), 82),
        "png": _add(con, dest, second, "scan.png", "png", ff.png_bytes(30, 30), 83),
        "fake_txt": _add(con, dest, second, "readme.txt", "txt", ff.png_bytes(20, 20), 84),
        "inline": _add(con, dest, second, "logo.png", "png", ff.png_bytes(10, 10), 85, inline=1),
        "outlook_item": _add(con, dest, second, "Attached item", "", None, 86, method="email"),
        "link": _add(con, dest, second, "plan.xlsx", "xlsx", None, 87, method="web"),
        "exe": _add(con, dest, second, "tool.exe", "exe", b"MZ\x90\x00" + b"\0" * 60, 88),
        "zip": _add(con, dest, second, "bundle.zip", "zip",
                    ff.make_zip({"a.txt": b"potoroo bundle text", "b.png": ff.png_bytes()}), 89),
        "scan_pdf": _add(con, dest, first, "scan.pdf", "pdf", ff.scanned_pdf(), 90),
    }
    con.commit()
    con.close()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PSTV_OCR", "0")              # deterministic: OCR turned off (the OCR hook has its own tests)
        assert fake_ai.run_preindex(dest, {"ocr_seconds": 30}) == 0
    conn = indexdb.open_mail(dest)
    yield SimpleNamespace(dir=dest, conn=conn, ids=ids, items=(first, second))
    conn.close()


def _status(conn, att_id: int) -> tuple:
    return tuple(conn.execute("SELECT t.status, t.note FROM attachments a JOIN ix.att_text t ON t.blob = a.blob "
                              "WHERE a.id = ?", (att_id,)).fetchone())


def test_new_formats_are_read_into_the_index(fmt_index):
    c, ids = fmt_index.conn, fmt_index.ids
    assert _status(c, ids["doc"]) == ("ok", None)
    assert _status(c, ids["msg"]) == ("ok", "parts_unread:1")
    assert _status(c, ids["eml"]) == ("ok", None)
    assert _status(c, ids["zip"]) == ("ok", "parts_unread:1")
    for word in ("quokkaplanner", "wombatledger", "numbat", "potoroo"):
        hits = c.execute("SELECT count(*) FROM ix.fts_att WHERE fts_att MATCH ?", (word,)).fetchone()[0]
        assert hits == 1, word


def test_files_with_no_reader_are_recorded_not_skipped(fmt_index):
    c, ids = fmt_index.conn, fmt_index.ids
    assert _status(c, ids["png"]) == ("image", "ocr_off")
    assert _status(c, ids["fake_txt"]) == ("image", "ocr_off")       # a picture named .txt: no garbage text
    assert _status(c, ids["exe"]) == ("unsupported", "program")
    assert _status(c, ids["scan_pdf"]) == ("scanned", "scanned")
    # pictures shown inside an email body stay out of att_text (the report counts them)
    assert c.execute("SELECT count(*) FROM attachments a JOIN ix.att_text t ON t.blob = a.blob WHERE a.id = ?",
                     (ids["inline"],)).fetchone()[0] == 0


def test_unreadable_report_counts_reasons_and_ids(fmt_index):
    rep = readability.unreadable(fmt_index.conn)
    by = {r["reason"]: r for r in rep["reasons"]}
    ids = fmt_index.ids
    assert ids["msg"] in by["partly_read"]["attachment_ids"] and ids["zip"] in by["partly_read"]["attachment_ids"]
    assert {ids["png"], ids["fake_txt"]} <= set(by["image"]["attachment_ids"])
    assert by["image"]["types"]["png"] >= 1 and by["image"]["types"]["txt"] == 1
    assert ids["scan_pdf"] in by["scanned"]["attachment_ids"]
    assert by["attached_item"]["attachment_ids"] == [ids["outlook_item"]]
    assert by["linked_file"]["attachment_ids"] == [ids["link"]]
    assert ids["exe"] in by["unsupported"]["attachment_ids"]
    assert fmt_index.items[1] in by["attached_item"]["item_ids"]
    for r in rep["reasons"]:
        assert r["label"] == readability.REASONS[r["reason"]]
        assert r["attachments"] == len(r["attachment_ids"]) and r["emails"] == len(r["item_ids"])
        assert sum(r["types"].values()) == r["attachments"]
    assert rep["inline_images"]["attachments"] >= 1
    assert rep["unread_attachments"] == sum(r["attachments"] for r in rep["reasons"])
    assert rep["read_attachments"] + rep["unread_attachments"] == rep["attachments"]
    read_ids = {ids["doc"], ids["eml"]}
    assert not any(read_ids & set(r["attachment_ids"]) for r in rep["reasons"])


def test_report_caps_ids_but_not_counts(fmt_index):
    full = readability.unreadable(fmt_index.conn)
    capped = readability.unreadable(fmt_index.conn, max_ids=0)
    assert [r["attachments"] for r in capped["reasons"]] == [r["attachments"] for r in full["reasons"]]
    assert all(r["attachment_ids"] == [] and r["item_ids"] == [] for r in capped["reasons"])
    text = readability.summary(full)
    assert text.startswith(f"Of {full['attachments']} attachments, {full['unread_attachments']} were not read")
    assert readability.REASONS["attached_item"] in text


def test_report_without_an_index_says_not_indexed(synth_small):
    conn = sqlite3.connect(indexdb.ro_uri(synth_small.dir / "mail.db"), uri=True)
    try:
        rep = readability.unreadable(conn)
    finally:
        conn.close()
    reasons = {r["reason"] for r in rep["reasons"]}
    assert reasons <= {"not_indexed", "attached_item", "linked_file", "no_data"}
    assert rep["attachments"] == 0 or "not_indexed" in reasons


def test_report_of_a_session_folder(fmt_index):
    rep = readability.report(fmt_index.dir, max_ids=5)
    assert rep["attachments"] == readability.unreadable(fmt_index.conn)["attachments"]
    assert readability.summary({"attachments": 3, "reasons": []}) == "Every one of the 3 attachments was read."


def test_report_types_of_attached_items_are_email(fmt_index):
    by = {r["reason"]: r for r in readability.unreadable(fmt_index.conn)["reasons"]}
    assert by["attached_item"]["types"] == {"email": 1}
