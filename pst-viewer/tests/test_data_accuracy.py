"""Data accuracy: nothing readable is dropped or shown wrong.

Tests marked with a sample file skip when the public samples are not present. Point PSTV_SAMPLES at
the folder that holds enron.pst, mtnman.ost and dist-list.pst to run them."""
import email
import hashlib
import json
import os
import sqlite3
import zipfile
import zlib
from email import policy
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from pstviewer import emlbuild, export, extract, search, store
from pstviewer.mapi import NamedMap, Recurrence, TimeZone, date_only

SAMPLES = Path(os.environ.get("PSTV_SAMPLES", Path(__file__).parent / "samples"))


def _sample(name):
    p = SAMPLES / name
    if not p.is_file():
        pytest.skip(f"sample {name} not available")
    return p


_cache: dict = {}


def _extracted(name, tmp_path_factory):
    if name not in _cache:
        out = tmp_path_factory.mktemp(name.replace(".", "_"))
        stats = extract.Extractor(_sample(name), out).run()
        db = sqlite3.connect(out / "mail.db")
        db.row_factory = sqlite3.Row
        _cache[name] = (db, out, stats)
    return _cache[name]


# ---------------------------------------------------------------------- fakes for pypff objects
class _Entry:
    def __init__(self, entry_type, value_type, data):
        self.entry_type, self.value_type, self.data = entry_type, value_type, data


class _RecordSet:
    def __init__(self, entries):
        self.entries = entries


def _u(s):
    return s.encode("utf-16-le")


class _BrokenRecipients:
    """A message whose recipient table is damaged: pypff raises OSError, not AttributeError."""
    identifier = 42
    number_of_record_sets = 1

    def __init__(self, entries):
        self._rs = _RecordSet(entries)

    def get_record_set(self, i):
        return self._rs

    @property
    def recipients(self):
        raise OSError("pypff_message_get_recipients: unable to retrieve recipients.")


def _bare_extractor(tmp_path):
    ex = extract.Extractor.__new__(extract.Extractor)
    ex.named = NamedMap.__new__(NamedMap)
    ex.named.by_key = {}
    ex.np = ex._named_ids()
    ex.file_codepage = "cp1252"
    ex.blobs = tmp_path / "blobs"
    (ex.blobs / "tmp").mkdir(parents=True, exist_ok=True)
    return ex


# ---------------------------------------------------------------------- 1, 2: items are not dropped
def test_damaged_recipient_table_keeps_the_email(tmp_path):
    item = _BrokenRecipients([
        _Entry(0x001A, 0x1F, _u("IPM.Note")), _Entry(0x0037, 0x1F, _u("Expense Report")),
        _Entry(0x0E04, 0x1F, _u("Ann Smith; bob@example.com")), _Entry(0x0E03, 0x1F, _u("All Enron Worldwide@ENRON")),
        _Entry(0x1000, 0x1F, _u("Body text")),
    ])
    assert extract._has(item, "recipients")  # checked without reading the broken value
    rec = _bare_extractor(tmp_path)._build(item, 0)
    assert rec is not None and rec["subject"] == "Expense Report"
    assert rec["recipients"] == [("to", "Ann Smith", ""), ("to", "bob@example.com", "bob@example.com"),
                                 ("cc", "All Enron Worldwide@ENRON", "")]
    assert "damaged" in rec["details"]["note"]
    assert rec["text"] == "Body text"


class _Folder:
    def __init__(self, items, folders=0):
        self._items = items
        self.number_of_sub_folders = folders

    @property
    def number_of_sub_messages(self):
        raise OSError("unable to retrieve number of sub messages")

    @property
    def number_of_sub_items(self):
        return len(self._items)

    def get_sub_item(self, i):
        return self._items[i]


def test_folder_with_damaged_message_list_is_read_item_by_item(tmp_path):
    ex = _bare_extractor(tmp_path)
    ex.db = store.create(tmp_path / "mail.db")
    ex.errors = 0
    n, get, via_items = ex._folder_items(1, _Folder(["a", "b", "c"]))
    assert (n, via_items) == (3, True) and get(1) == "b"
    assert ex.db.execute("SELECT COUNT(*) FROM errors WHERE folder_id=1").fetchone()[0] == 1


# ---------------------------------------------------------------------- 3: duplicates
def _rec(**kw):
    base = {"message_id": "<a@x>", "subject": "Hi", "text": "Full text of the message", "sent_at": "2001-01-01T10:00:00Z",
            "sender_email": "a@x.com", "sender_name": "A", "attachments": [], "recipients": [("to", "B", "b@x.com")],
            "headers": None, "html_raw": "", "real_att_count": 0}
    base.update(kw)
    return base


def test_duplicates_need_the_same_text_sender_time_and_attachments():
    key, _ = extract._dup_signature(_rec())
    assert extract._dup_signature(_rec(text="Full  text of\r\nthe message"))[0] == key  # only spacing differs
    assert extract._dup_signature(_rec(text="footer only"))[0] != key
    assert extract._dup_signature(_rec(sent_at="2001-01-02T10:00:00Z"))[0] != key
    assert extract._dup_signature(_rec(sender_email="c@x.com"))[0] != key
    assert extract._dup_signature(_rec(attachments=[{"blob": "ab" * 32}]))[0] != key
    # the more complete copy (with headers and recipient addresses) is preferred as the original
    assert extract._dup_signature(_rec(headers="X: y"))[1] > extract._dup_signature(_rec())[1]
    assert extract._dup_signature(_rec())[1] > extract._dup_signature(_rec(recipients=[]))[1]


# ---------------------------------------------------------------------- 4, 5: date-only values
def test_date_only_values():
    berlin = TimeZone([{"year": 0, "bias": -60, "std_bias": 0, "dst_bias": -60,
                        "std": [0, 10, 0, 5, 3, 0, 0, 0], "dst": [0, 3, 0, 5, 2, 0, 0, 0]}], "W. Europe")
    assert date_only("2012-12-24T23:00:00Z", berlin) == "2012-12-25T00:00:00Z"
    assert date_only("2012-01-01T07:00:00Z") == "2012-01-01T00:00:00Z"   # nearest midnight without a zone
    assert date_only("2018-04-01T00:00:00Z") == "2018-04-01T00:00:00Z"   # task dates are stored as the day
    assert TimeZone.from_description("(UTC+13:00) Samoa").utc_offset(
        __import__("datetime").datetime(2020, 1, 1)) == 13 * 60


def test_all_day_event_and_task_dates_from_sample(tmp_path_factory):
    db, _, _ = _extracted("mtnman.ost", tmp_path_factory)
    r = db.execute("SELECT * FROM items WHERE subject=\"New Year's Day\" ORDER BY id LIMIT 1").fetchone()
    assert r["all_day"] == 1 and r["start_at"] == "2012-01-01T00:00:00Z" and r["end_at"] == "2012-01-02T00:00:00Z"
    ics = emlbuild.build_ics(r).decode()
    assert "DTSTART;VALUE=DATE:20120101" in ics and "DTEND;VALUE=DATE:20120102" in ics
    t = db.execute("SELECT details FROM items WHERE subject='fully loaded task'").fetchone()
    d = json.loads(t["details"])
    assert d["due"] == "2018-04-01T00:00:00Z" and d["percent"] == 75 and d["status"] == "In progress"


def test_all_day_ics_uses_the_stored_day():
    row = {"id": 1, "all_day": 1, "start_at": "2012-12-25T00:00:00Z", "end_at": "2012-12-26T00:00:00Z",
           "subject": "Christmas", "location": None, "recurrence": None, "body_text": "", "body_full": None,
           "sender_name": "", "sender_email": "", "cal_data": None}
    ics = emlbuild.build_ics(row).decode()
    assert "DTSTART;VALUE=DATE:20121225" in ics and "DTEND;VALUE=DATE:20121226" in ics


# ---------------------------------------------------------------------- 6: distribution lists
def test_distribution_list_members(tmp_path_factory):
    db, _, _ = _extracted("dist-list.pst", tmp_path_factory)
    dl = db.execute("SELECT id FROM items WHERE item_type='distlist'").fetchone()["id"]
    members = [tuple(r) for r in db.execute("SELECT name, email FROM recipients WHERE item_id=? AND kind='member'", (dl,))]
    assert members == [("contact name 1", "contact1@rjohnson.id.au"), ("dist name 1", "dist1@rjohnson.id.au"),
                       ("dist name 2", "dist2@rjohnson.id.au")]
    db2, _, _ = _extracted("mtnman.ost", tmp_path_factory)
    staff = db2.execute("SELECT id FROM items WHERE subject='Staff' AND item_type='distlist'").fetchone()["id"]
    assert [r[0] for r in db2.execute("SELECT name FROM recipients WHERE item_id=? AND kind='member'", (staff,))] == \
        ["Ed Pfromer", "Kyle Pfromer"]


# ---------------------------------------------------------------------- 7: recurrence
def test_recurrence_text_and_ics(tmp_path_factory):
    db, _, _ = _extracted("mtnman.ost", tmp_path_factory)
    rec = dict(db.execute("SELECT subject, recurrence FROM items WHERE item_type='appointment'").fetchall())
    assert rec["New Year's Day"] == "Every year on 1 January"
    assert rec["workout"] == "Every day, until 28 May 2018"
    db2, _, _ = _extracted("dist-list.pst", tmp_path_factory)
    r = db2.execute("SELECT * FROM items WHERE item_type='appointment'").fetchone()
    assert r["recurrence"] == "Every week on Tuesday"
    ics = emlbuild.build_ics(r).decode()
    assert "RRULE:FREQ=WEEKLY;BYDAY=TU" in ics
    assert "EXDATE;TZID=Pacific Standard Time:20160809T080000" in ics
    assert "RECURRENCE-ID;TZID=Pacific Standard Time:20160823T080000" in ics
    assert "BEGIN:VTIMEZONE" in ics


def test_recurrence_sentences():
    r = Recurrence()
    r.freq, r.pattern, r.period, r.days, r.first_dow = 0x200B, 1, 2, 0b0001010, 1
    r.end_type, r.end_date = 0x2021, (__import__("datetime").datetime(2012, 3, 3) -
                                      __import__("datetime").datetime(1601, 1, 1)).days * 1440
    assert r.describe() == "Every 2 weeks on Monday and Wednesday, until 3 March 2012"
    assert r.rrule() == "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE;WKST=MO"


# ---------------------------------------------------------------------- 8: very long bodies
def test_eml_keeps_the_whole_body(tmp_path):
    db = store.create(tmp_path / "mail.db")
    long_text = "x" * (extract.MAX_BODY_TEXT + 500) + " END"
    db.execute("INSERT INTO folders(id,parent_id,name,path,depth,kind,position) VALUES(1,NULL,'Inbox','Inbox',1,'mail',0)")
    db.execute("INSERT INTO items(id,folder_id,item_type,subject,body_kind,body_text,body_full) VALUES(1,1,'mail','Long','text',?,?)",
               (long_text[:extract.MAX_BODY_TEXT], zlib.compress(long_text.encode())))
    db.commit()
    db.row_factory = sqlite3.Row
    msg = email.message_from_bytes(emlbuild.build_eml(db, tmp_path / "blobs", 1), policy=policy.default)
    assert msg.get_body(("plain",)).get_content().rstrip().endswith(" END")


# ---------------------------------------------------------------------- 9: addresses
@pytest.mark.parametrize("raw, want", [
    ("IMCEANOTES-+3CAdolfo+5FMontesinos+40mckinsey+2Ecom+3E+40ENRON@ENRON.com", "Adolfo_Montesinos@mckinsey.com"),
    ("MSCHOPPER@houston.orgIMCEANOTES-+22Marilou+20Schopper+22+20+3CMSCHOPPER+40houston+2Eorg+3E+40ENRON@ENRON.com",
     "MSCHOPPER@houston.org"),
    ("imceanotes-+22jim+20lokay+22+20+3clokay+40bigfoot+2ecom+3e+40enron@enron.com", "lokay@bigfoot.com"),
    ("IMCEAEX-_O=ENRON_OU=NA_CN=RECIPIENTS_CN=JSMITH@enron.com", ""),
    ("Sally Beck/HOU/ECT@ECT", ""),
])
def test_imcea_addresses(raw, want):
    assert extract.clean_address(raw) == want


# ---------------------------------------------------------------------- 10, 11: exports
def test_csv_cells_are_never_formulas():
    assert [export.csv_cell(x) for x in ("=1+1", "+A1", "-A1", "-1+2", "@SUM(A1)", "\tx", "\rx", "ok", None)] == \
        ["'=1+1", "'+A1", "'-A1", "'-1+2", "'@SUM(A1)", "'\tx", "'\rx", "ok", ""]
    # a plain signed number is no formula: it stays a number (final review F5)
    assert [export.csv_cell(x) for x in ("+1", "-1", "-0.75", "-1,250.50")] == ["+1", "-1", "-0.75", "-1,250.50"]


def _blob(blobs, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    (blobs / digest[:2]).mkdir(parents=True, exist_ok=True)
    (blobs / digest[:2] / digest).write_bytes(data)
    return digest


def test_html_export_links_work_for_hash_and_percent_names(tmp_path):
    blobs = tmp_path / "blobs"
    db = store.create(tmp_path / "mail.db")
    db.execute("INSERT INTO folders(id,parent_id,name,path,depth,kind,position) VALUES(1,NULL,'Inbox','Inbox',1,'mail',0)")
    add = "INSERT INTO items(id,folder_id,parent_item_id,item_type,subject,body_kind,body_html,date) VALUES(?,?,?,?,?,?,?,?)"
    db.execute(add, (1, 1, None, "mail", "Files", "html", '<p>x</p>', "2001-01-01T00:00:00Z"))
    db.execute(add, (2, 1, 1, "mail", "Inner", "html", "<p>inner</p>", None))
    db.execute(add, (3, 1, 2, "mail", "Innermost", "html", "<p>deep</p>", None))
    att = "INSERT INTO attachments(item_id,position,filename,ext,size,blob,method,embedded_item_id) VALUES(?,?,?,?,?,?,?,?)"
    db.execute(att, (1, 0, "70P%01!.DOC", "doc", 3, _blob(blobs, b"doc"), "file", None))
    db.execute(att, (1, 1, "#1.dat", "dat", 3, _blob(blobs, b"dat"), "file", None))
    db.execute(att, (1, 2, "Inner.msg", "msg", 0, None, "email", 2))
    db.execute(att, (2, 0, "Innermost.msg", "msg", 0, None, "email", 3))
    db.execute("INSERT INTO meta(key,value) VALUES('stats','{}')")
    db.commit()
    db.close()
    out = tmp_path / "out.zip"
    export.Exporter(tmp_path, out, {}, "html").run()
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        page = z.read("items/1.html").decode()
        assert "items/3.html" in names  # an attached email inside an attached email has its page
    import re
    hrefs = [h for h in re.findall(r'href="(\.\./files/[^"]+)"', page)]
    assert len(hrefs) == 2
    for h in hrefs:
        target = unquote(h.replace("&amp;", "&"))[3:]
        assert target in names, (h, target)


# ---------------------------------------------------------------------- 12: search
def test_punctuation_terms_do_not_empty_the_search():
    q = search.build({"q": "Transwestern - Pipeline"})
    assert q.match == '"Transwestern"* AND "Pipeline"*'
    for punct in ("&", "/", "@", "-"):
        assert search.build({"q": punct}).match is None


# ---------------------------------------------------------------------- S2, S12, 15
def test_inline_image_type_cannot_inject_html(tmp_path):
    blobs = tmp_path / "blobs"
    db = store.create(tmp_path / "mail.db")
    evil = 'image/x"><meta http-equiv="refresh" content="0;url=http://evil">'
    db.execute("INSERT INTO attachments(item_id,position,filename,mime,size,blob,method,content_id,inline) "
               "VALUES(1,0,'a.bin',?,3,?,'file','img1',1)", (evil, _blob(blobs, b"abc")))
    db.execute("INSERT INTO attachments(item_id,position,filename,mime,size,blob,method,content_id,inline) "
               "VALUES(1,1,'b.png',?,3,?,'file','img2',1)", (evil, _blob(blobs, b"png")))
    db.commit()
    out = export.inline_images(db, blobs, 1, '<img src="cid:img1"><img src="cid:img2">', mode="data")
    assert "<meta" not in out and "evil" not in out
    assert 'src=""' in out and 'src="data:image/png;base64,' in out


@pytest.mark.parametrize("name, want", [
    ("invoice‮fdp.exe", "invoicefdp.exe"),
    ("con .txt", "_con.txt"),
    ("COM¹.txt", "_COM¹.txt"),
    ("LPT²", "_LPT²"),
    ("a\x7fb.txt", "ab.txt"),
    ("normal.pdf", "normal.pdf"),
])
def test_safe_name(name, want):
    assert export.safe_name(name) == want


def test_safe_name_is_short_enough():
    assert len(export.safe_name("é" * 400 + ".docx", 400).encode("utf-8")) <= 240


def test_vcf_and_ics_have_no_bare_carriage_returns():
    row = {"details": json.dumps({"name": "Ed", "addresses": {"Work": "300 Edison\rSuperior\r\nCO"}}),
           "subject": "Ed", "body_text": "note\rEND:VCARD\rBEGIN:VCARD", "body_full": None}
    vcf = emlbuild.build_vcf(row).decode()
    assert "\r" not in vcf.replace("\r\n", "")
    assert [line for line in vcf.split("\r\n") if line.startswith(("BEGIN:", "END:"))] == ["BEGIN:VCARD", "END:VCARD"]


def test_people_without_an_address_are_not_written_as_addresses(tmp_path):
    db = store.create(tmp_path / "mail.db")
    db.execute("INSERT INTO items(id,folder_id,item_type,subject,sender_name,sender_email) VALUES(1,1,'mail','x','Sally Beck','')")
    db.execute("INSERT INTO recipients(item_id,kind,name,email) VALUES(1,'to','All Enron Worldwide@ENRON','')")
    db.execute("INSERT INTO recipients(item_id,kind,name,email) VALUES(1,'to','Ann','ann@example.com')")
    db.commit()
    db.row_factory = sqlite3.Row
    msg = email.message_from_bytes(emlbuild.build_eml(db, tmp_path / "blobs", 1), policy=policy.default)
    assert [a.addr_spec for a in msg["To"].addresses] == ["ann@example.com"]
    assert not msg["From"].addresses


def test_reconciliation_counts(tmp_path_factory):
    _, _, stats = _extracted("mtnman.ost", tmp_path_factory)
    assert stats["outlook_reported_items"] == stats["read"] + stats["skipped"] + stats["unreadable"]
    assert stats["search_folder_items"] == 29 and stats["skipped"] == 15


def test_contact_fields_are_searchable_and_contact_is_its_own_sender(tmp_path_factory):
    db, _, _ = _extracted("mtnman.ost", tmp_path_factory)
    ids = [r[0] for r in db.execute("SELECT rowid FROM fts WHERE fts MATCH ?", ('"Klonzo"',))]
    types = {db.execute("SELECT item_type FROM items WHERE id=?", (i,)).fetchone()[0] for i in ids}
    assert "contact" in types
    r = db.execute("SELECT sender_email FROM items WHERE item_type='contact' AND subject='Ed Pfromer' "
                   "AND details LIKE '%Klonzo%'").fetchone()
    assert r["sender_email"] == "epfromer@gmail.com"
