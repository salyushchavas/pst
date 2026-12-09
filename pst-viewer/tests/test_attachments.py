"""Attachment downloads: one file at a time, attached emails as .eml, and everything at once as a .zip."""
import email
import hashlib
import io
import zipfile
from email import policy
from types import SimpleNamespace

import pytest

from pstviewer import app as web
from pstviewer import emlbuild, store
from pstviewer.sessions import SessionError


def _blob(blobs, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    (blobs / digest[:2]).mkdir(parents=True, exist_ok=True)
    (blobs / digest[:2] / digest).write_bytes(data)
    return digest


@pytest.fixture()
def mailbox(tmp_path):
    """A message with two files of the same name, an attached email (which has its own attachment),
    a picture shown inside the message and an attachment that was not stored in the Outlook file."""
    blobs = tmp_path / "blobs"
    db = store.create(tmp_path / "mail.db")
    db.execute("INSERT INTO folders(id,parent_id,name,path,depth,kind,position) VALUES(1,NULL,'Inbox','Inbox',1,'mail',0)")
    add = "INSERT INTO items(id,folder_id,parent_item_id,item_type,subject,sender_name,sender_email,date,body_kind,body_text,body_html) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
    db.execute(add, (1, 1, None, "mail", "Quarterly report", "Ann", "ann@example.com", "2020-01-02T10:00:00Z", "html", "See attached", "<p>See attached</p>"))
    db.execute(add, (2, 1, 1, "mail", "Original message", "Bob", "bob@example.com", "2020-01-01T09:00:00Z", "text", "The first email", None))
    att = "INSERT INTO attachments(item_id,position,filename,ext,size,blob,method,inline,embedded_item_id,content_id) VALUES(?,?,?,?,?,?,?,?,?,?)"
    db.execute(att, (1, 0, "report.pdf", "pdf", 9, _blob(blobs, b"%PDF-1 a"), "file", 0, None, None))
    db.execute(att, (1, 1, "report.pdf", "pdf", 9, _blob(blobs, b"%PDF-1 b"), "file", 0, None, None))
    db.execute(att, (1, 2, "Original message.msg", "msg", 100, None, "email", 0, 2, None))
    db.execute(att, (1, 3, "logo.png", "png", 4, _blob(blobs, b"\x89PNG"), "file", 1, None, "logo@1"))
    db.execute(att, (1, 4, "missing.docx", "docx", 0, None, "reference", 0, None, None))
    db.execute(att, (2, 0, "notes.txt", "txt", 5, _blob(blobs, b"notes"), "file", 0, None, None))
    db.commit()
    db.close()
    return SimpleNamespace(dir=tmp_path, db_path=tmp_path / "mail.db", state="ready")


def test_zip_has_every_saved_attachment_with_unique_names(mailbox):
    path, name = web._attachments_zip(mailbox, 1)
    try:
        assert name == "Quarterly report - attachments.zip"
        with zipfile.ZipFile(path) as z:
            assert z.namelist() == ["report.pdf", "report (2).pdf", "Original message.eml"]
            assert z.read("report.pdf") == b"%PDF-1 a"
            assert z.read("report (2).pdf") == b"%PDF-1 b"
            inner = email.message_from_bytes(z.read("Original message.eml"), policy=policy.default)
            assert inner["Subject"] == "Original message"
            assert [p.get_filename() for p in inner.iter_attachments()] == ["notes.txt"]
    finally:
        path.unlink(missing_ok=True)


def test_attached_email_downloads_as_eml_with_its_own_attachments(mailbox):
    with web._db(mailbox) as db:
        data = emlbuild.build_eml(db, mailbox.dir / "blobs", 2)
    msg = email.message_from_bytes(data, policy=policy.default)
    assert msg["Subject"] == "Original message"
    assert "The first email" in msg.get_body(("plain", "html")).get_content()
    att = next(msg.iter_attachments())
    assert att.get_filename() == "notes.txt" and att.get_payload(decode=True) == b"notes"


def test_zip_refused_when_nothing_can_be_saved(mailbox):
    with pytest.raises(SessionError):
        web._attachments_zip(mailbox, 2 + 100)
    leftovers = list(mailbox.dir.glob("attachments-*.zip"))
    assert leftovers == []


def test_zip_is_removed_after_an_error(mailbox, monkeypatch):
    def boom(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(zipfile.ZipFile, "write", boom)
    with pytest.raises(OSError):
        web._attachments_zip(mailbox, 1)
    assert list(mailbox.dir.glob("attachments-*.zip")) == []


def test_text_attachments_keep_their_exact_bytes(mailbox):
    """A Windows-1252 text file must come out of the .eml exactly as it went in."""
    blobs = mailbox.dir / "blobs"
    raw = "Café;Größe\r\n".encode("cp1252")
    db = store.connect(mailbox.db_path)
    db.execute("INSERT INTO attachments(item_id,position,filename,ext,size,blob,method) VALUES(2,1,'list.csv','csv',?,?,'file')",
               (len(raw), _blob(blobs, raw)))
    db.commit()
    db.close()
    with web._db(mailbox) as conn:
        msg = email.message_from_bytes(emlbuild.build_eml(conn, blobs, 1), policy=policy.default)
    inner = next(p for p in msg.iter_attachments() if p.get_content_type() == "message/rfc822").get_content()
    files = {p.get_filename(): p.get_payload(decode=True) for p in inner.iter_attachments()}
    assert files == {"notes.txt": b"notes", "list.csv": raw}
    assert "Original message.eml" in [p.get_filename() for p in msg.iter_attachments()]
