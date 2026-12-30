"""Review fixes, viewer round 7, on the synthetic mailbox only (made-up names, no AI service):

3  the text the AI reads of an HTML email keeps where each link points ("Download the file (https://…)"), with no
   javascript: or tracking-pixel links, never cut part-way; the viewer's own HTML keeps working, visible links.
11 a file the index read only in part says so in the files and read_file RESULTs ("the first 6 pages of 8");
   attachment downloads and zips stay byte for byte the stored file.
10 the page's date helper (plainDates) never rewrites a date that is part of a web or email address or of a
   file name.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import zipfile
import zlib
from datetime import date
from pathlib import Path

import pytest

import synth
from pstviewer import askagent, docworker, doctext, htmlsafe, indexdb, units

APP_JS = Path(__file__).resolve().parent.parent / "pstviewer" / "static" / "app.js"
TODAY = date(2024, 7, 1)
URL = "https://files.contoso-share.test/d/AbC123?token=x9&dl=1"
LONG = "https://click.mailer.test/t/" + "a1b2c3" * 70            # a tracking link of 448 characters
SAFE = ("https://nam02.safelinks.protection.outlook.com/?url=https%3A%2F%2Ffiles.contoso-share.test%2Fd%2FX9"
        "&data=05%7C01%7Cdana%40acmetalent.test&sdata=AbC&reserved=0")

# an Outlook-style email laid out in a table, its button an <a> styled with the "background:" shorthand
TABLE_EMAIL = f"""<html><body><table role="presentation" width="600">
<tr><td>Week ending</td><td>10/06/2023</td></tr>
<tr><td>Hours</td><td>40</td></tr>
<tr><td colspan="2"><a href="{URL.replace('&', '&amp;')}"
 style="background:#0a66c2;color:#ffffff;padding:12px 20px;display:inline-block">Download the file</a></td></tr>
</table>
<img src="https://track.mailer.test/open.gif" width="1" height="1">
<a href="javascript:alert(1)">Run this</a>
<a href="data:text/html,hi">Open data</a>
<a href="https://track.mailer.test/c"><img src="https://track.mailer.test/p.gif" width="1" height="1"></a>
<a href="https://www.contoso.test/careers"><img src="https://contoso.test/logo.png" alt="Contoso careers" width="120"></a>
<a href="mailto:dana@acmetalent.test">Dana Whitfield</a> or <a href="mailto:dana@acmetalent.test">dana@acmetalent.test</a>
<a href="{SAFE.replace('&', '&amp;')}">Signed copy</a>
<a href="https://www.contoso.test/">www.contoso.test</a>
<a href="{URL.replace('&', '&amp;')}">the same file again</a>
<a href="{LONG}">Unsubscribe</a>
</body></html>"""

PLAIN_EMAIL = f"""<html><body><p>Hi Dana, the October timesheet is ready.</p>
<p><a href="{URL.replace('&', '&amp;')}" style="background:#0a66c2;color:#ffffff;padding:12px 20px"
>Download the file</a></p></body></html>"""


def _row(html: str, plain: str | None = None) -> dict:
    """An items row as extract stores it: the HTML kept whole, the plain text Outlook kept (else the HTML's
    words)."""
    text = plain if plain is not None else htmlsafe.html_to_text(html)
    return {"body_kind": "html", "raw_html": zlib.compress(html.encode()), "body_html": htmlsafe.sanitize(html)[0],
            "body_text": text, "body_full": None}


# ---------------------------------------------------------------------------------------------- 3: AI reading
def test_a_table_email_is_read_with_where_its_button_points():
    """3: a table-laid-out HTML email (no plain text kept) read as 'Download the file' with no address."""
    body = units.email_body(_row(TABLE_EMAIL))
    assert f"Download the file ({URL})" in body
    assert "Week ending | 10/06/2023" in body                       # its rows still read as rows


def test_an_html_email_whose_plain_text_has_no_links_is_read_from_its_html():
    """3: a plain HTML email made into text (no plain body, or one written without the links) lost the address."""
    for plain in (None, "Hi Dana, the October timesheet is ready.\n\nDownload the file"):
        body = units.email_body(_row(PLAIN_EMAIL, plain))
        assert body.startswith("Hi Dana, the October timesheet is ready.")
        assert f"Download the file ({URL})" in body


def test_outlooks_own_plain_text_with_its_links_is_still_read_as_it_is():
    plain = f"Hi Dana, the October timesheet is ready.\r\n\r\nDownload the file<{URL}>\r\n"
    assert units.email_body(_row(PLAIN_EMAIL, plain)) == plain


def test_links_read_are_only_web_and_mail_addresses_each_once_and_never_cut():
    body = units.email_body(_row(TABLE_EMAIL))
    assert "javascript" not in body and "data:" not in body
    assert "Run this" in body and "Open data" in body                # their words stay, never an address
    assert "track.mailer.test" not in body                          # a tracking pixel and its link: nothing
    assert "[picture: Contoso careers] (https://www.contoso.test/careers)" in body
    assert "Dana Whitfield (dana@acmetalent.test)" in body and "mailto:" not in body
    assert body.count("dana@acmetalent.test") == 2                 # its second link's words already give it
    assert "Signed copy (https://files.contoso-share.test/d/X9)" in body and "safelinks" not in body
    assert "www.contoso.test" in body and "(https://www.contoso.test/)" not in body
    assert body.count(URL) == 1 and "the same file again" in body   # one address written once
    assert LONG not in body and "Unsubscribe (a link to click.mailer.test, too long to show)" in body
    assert htmlsafe.link_targets(TABLE_EMAIL)[:2] == [URL, "https://track.mailer.test/c"]
    assert "https://files.contoso-share.test/d/X9" in htmlsafe.link_targets(TABLE_EMAIL)


def test_safe_links_in_a_plain_text_body_are_read_as_their_address():
    row = {"body_kind": "text", "raw_html": None, "body_html": None, "body_full": None,
           "body_text": f"Signed copy: <{SAFE}>\nThanks"}
    assert units.email_body(row) == "Signed copy: <https://files.contoso-share.test/d/X9>\nThanks"


def test_search_text_and_previews_keep_no_link_addresses():
    """Only the AI's reading gets the addresses: the stored text (search, the list's preview line) is as before."""
    text = htmlsafe.html_to_text(TABLE_EMAIL)
    assert "https://" not in text and "Download the file" in text


def test_an_email_text_is_never_cut_inside_a_link():
    """3: a cut address is worse than none: an email's text, a long cell and a long row are cut before it."""
    text = f"Please use Download the file ({URL}) today."
    assert units.clip(text, text.index("https://") + 10) == "Please use Download the file "
    assert units.clip(text, len(text)) == text and units.clip(text, 5) == "Pleas"
    cell = "Signed copy " + "y" * 80 + f" ({URL}) end"               # longer than a cell may be
    first = units.fit_row(" | ".join([cell] + ["z" * 100] * 15)).split(" | ")[0]
    assert "https" not in first and "(" not in first and first.endswith("…")
    row = units.fit_row(" | ".join(["w" * 100] * 14 + [f"Link ({URL})"]))    # the limit falls inside the address
    assert len(row) <= units.ROW_CHARS and "https" not in row and row.rstrip().endswith("Link")


def test_the_agents_read_result_shows_where_a_button_points(indexed_small, session_copy):
    """3, end to end: the lookup's read RESULT (what the AI sees) of an HTML email stored with no plain text."""
    s = session_copy(indexed_small)
    w = sqlite3.connect(s.dir / "mail.db")
    iid = w.execute("SELECT id FROM items WHERE item_type='mail' AND parent_item_id IS NULL ORDER BY id LIMIT 1"
                    ).fetchone()[0]
    r = _row(TABLE_EMAIL)
    w.execute("UPDATE items SET body_kind='html', raw_html=?, body_html=?, body_text=?, body_full=NULL WHERE id=?",
              (r["raw_html"], r["body_html"], r["body_text"], iid))
    w.commit()
    w.close()
    box = askagent.Mailbox(indexdb.open_mail(s.dir), askagent.sizes(True, 6500, 1800), today=TODAY)
    box.ids.add(iid)
    out = box.run({"tool": "read", "ids": [iid], "query": None, "order": None, "group_by": None, "answer": None,
                   "columns": [], "rows": [], "emails_query": None, "file": "none"})
    assert f"Download the file ({URL})" in out
    assert "javascript" not in out and "track.mailer.test" not in out


# ---------------------------------------------------------------------------------------------- 3: the viewer
def test_a_button_with_the_background_shorthand_keeps_its_colour():
    """3: 'background:#0a66c2;color:#ffffff' lost its background and showed white words on a white page."""
    safe, _ = htmlsafe.sanitize(TABLE_EMAIL)
    assert 'href="https://files.contoso-share.test/d/AbC123?token=x9&amp;dl=1"' in safe
    assert "background-color:#0a66c2;color:#ffffff" in safe
    odd, _ = htmlsafe.sanitize('<p style="background: url(https://evil.test/x.png) no-repeat #ff0000; color: red">a</p>'
                               '<p style="BACKGROUND:white">b</p><p style="background: rgb(1, 2, 3) url(x.png)">c</p>'
                               '<p style="background-image:url(https://evil.test/y.png)">d</p>'
                               '<p style="background: url(https://evil.test/z.png)">e</p>')
    assert "url(" not in odd and "evil.test" not in odd
    assert "background-color:#ff0000" in odd and "background-color:white" in odd
    assert "background-color:rgb(1, 2, 3)" in odd


def test_the_viewer_links_stay_safe_and_a_picture_only_link_shows_where_it_goes():
    safe, remote = htmlsafe.sanitize(TABLE_EMAIL + '<a href="https://files.contoso-share.test/r"><img '
                                     'src="https://files.contoso-share.test/b.png" width="200" height="44"></a>'
                                     '<a href="//cdn.contoso-share.test/f.pdf">the PDF</a>'
                                     '<a href="vbscript:x">v</a><a href=" JAVASCRIPT:alert(2)">j</a>')
    assert "javascript" not in safe.lower() and "vbscript" not in safe and "data:text" not in safe
    assert "<script" not in safe and "onclick" not in safe
    assert re.search(r'<a href="https://files.contoso-share.test/r"[^>]*>Link: files.contoso-share.test</a>', safe)
    assert re.search(r'<a href="https://track.mailer.test/c"[^>]*><img[^>]*></a>', safe)     # a pixel: no words
    assert '<a href="https://cdn.contoso-share.test/f.pdf"' in safe
    assert 'alt="Contoso careers"' in safe                         # the browser shows these words in its place
    assert remote >= 3 and "src=\"https://" not in safe              # remote pictures are still never loaded


@pytest.fixture()
def viewer_site(tmp_path, monkeypatch, indexed_small):
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient

    from pstviewer import app as web
    from pstviewer import config
    from pstviewer.sessions import manager
    from test_ask_api import _register
    monkeypatch.setattr(config, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(config, "MODE", "server")
    monkeypatch.setattr(config, "LOCAL_FILES", False)
    monkeypatch.setattr(config, "BIND_HOST", "127.0.0.1")
    monkeypatch.setattr(config, "ALLOWED_HOSTS", frozenset({"localhost", "127.0.0.1", "::1"}))
    monkeypatch.setattr(config, "_GROQ_KEY", "")
    monkeypatch.setattr(config, "ASK_CODE", "")
    web._fails_by_ip.clear()
    web._fails_all.clear()
    c = TestClient(web.app, base_url="http://127.0.0.1", client=("203.0.113.5", 50000))
    c.__enter__()
    c.get("/static/icon.svg")
    sid = _register(c.cookies.get("pstv_owner"), indexed_small)
    yield c, sid, manager.root / sid, web
    c.__exit__(None, None, None)


def test_a_mailbox_opened_before_shows_the_button_too(viewer_site):
    """3: the viewer showed the safe copy made when the mailbox was opened; it is made again from the original
    HTML, so a mailbox opened before this fix shows the button's colour and the picture link's words too."""
    c, sid, d, _ = viewer_site
    w = sqlite3.connect(d / "mail.db")
    iid = w.execute("SELECT id FROM items WHERE item_type='mail' ORDER BY id LIMIT 1").fetchone()[0]
    old_copy = ('<a href="https://files.contoso-share.test/d/AbC123?token=x9&amp;dl=1" style="color:#ffffff;'
                'padding:12px 20px" rel="noopener noreferrer nofollow">Download the file</a>')
    w.execute("UPDATE items SET body_kind='html', raw_html=?, body_html=? WHERE id=?",
              (zlib.compress(TABLE_EMAIL.encode()), old_copy, iid))
    w.commit()
    w.close()
    for tail in ("body", "print"):
        r = c.get(f"/api/sessions/{sid}/items/{iid}/{tail}")
        assert r.status_code == 200
        assert "background-color:#0a66c2" in r.text and "Download the file" in r.text
        assert 'href="https://files.contoso-share.test/d/AbC123?token=x9&amp;dl=1"' in r.text
        assert "javascript" not in r.text.lower() and "https://track.mailer.test/p.gif" not in r.text
        assert "img-src data:" in r.headers["content-security-policy"]


# ---------------------------------------------------------------------------------------------- 11: files read in part
def _att_of(box: askagent.Mailbox, blob: str) -> tuple[int, int]:
    att, item = box.conn.execute("SELECT id, item_id FROM attachments WHERE blob = ? ORDER BY id LIMIT 1",
                                 (blob,)).fetchone()
    return int(att), int(item)


def _act(tool: str, **kw) -> dict:
    base = {"tool": tool, "query": None, "order": None, "group_by": None, "ids": [], "answer": None,
            "columns": [], "rows": [], "emails_query": None, "file": "none"}
    base.update(kw)
    return base


def test_the_index_keeps_a_pdfs_number_of_pages(tmp_path, indexed_small):
    pages = [[f"Page {i} of the Northwind master agreement"] for i in range(1, 9)]
    p = tmp_path / "msa.pdf"
    p.write_bytes(synth.make_pdf(pages))
    r = doctext.extract(p, "pdf", limit=200_000, pdf_pages=6)
    assert (r.status, r.pages_read, r.pages_total) == ("truncated", 6, 8)
    sent = json.dumps({k: getattr(r, k) for k in docworker._FIELDS}).encode()     # through the worker's line
    assert docworker._result(sent, 200_000).pages_total == 8
    ix = sqlite3.connect(indexdb.db_path(indexed_small.dir))
    row = ix.execute("SELECT status, pages_read, pages_total FROM att_text WHERE blob = ?",
                     (indexed_small.truth["cases"]["R05"]["blob"],)).fetchone()
    ix.close()
    assert tuple(row) == ("truncated", 6, 8)


def test_read_file_says_a_file_was_read_only_in_part(indexed_small):
    """11: a resume PDF the index read to 6 of its 8 pages came back as if it were the whole file."""
    box = askagent.Mailbox(indexdb.open_mail(indexed_small.dir), askagent.sizes(True, 6500, 1800), today=TODAY)
    att, item = _att_of(box, indexed_small.truth["cases"]["R05"]["blob"])
    box.atts.add(att)
    out = box.run(_act("read_file", ids=[att]))
    head, rest = out.split("\n", 1)
    assert askagent._FILE_HEAD.match(out) and askagent._BLOCK.match(head)     # the head reads as before
    assert rest.startswith("[read in part: the first 6 pages of 8; the rest of the file was not read]\n")
    text, after = out.split("\n[the rest of this file was not read: it is not in this text]")   # said once, where the file's text stops
    assert text.endswith("release planning.")
    assert after.startswith(f"\n[The email it came with, #{item} ") and after.count("\n[") == 1 and after.endswith("]")
    assert any("read only in part" in n for n in box.app)          # an APP NOTE: never "the file has no …"
    assert "truncated" not in out                                  # never the status code


def test_the_files_lists_say_which_files_were_read_in_part(indexed_small):
    box = askagent.Mailbox(indexdb.open_mail(indexed_small.dir), askagent.sizes(True, 6500, 1800), today=TODAY)
    att, item = _att_of(box, indexed_small.truth["cases"]["R05"]["blob"])
    listed = " ".join(box._att_list([item])[item])
    assert f"@{att} " in listed and "(read in part: the first 6 pages of 8)" in listed
    same = {int(a) for (a,) in box.conn.execute("SELECT id FROM attachments WHERE blob = ?",
                                                 (indexed_small.truth["cases"]["R05"]["blob"],))}
    out = box.run(_act("files", query="after:2024-04-01 before:2024-05-01"))
    lines = [ln for ln in out.split("\n") if ln.startswith("@")]
    mine = [ln for ln in lines if int(ln[1:].split(" ", 1)[0]) in same]
    assert mine and all("(read in part: the first 6 pages of 8) | in #" in ln for ln in mine)
    assert all(askagent._FILE_LINE.search(ln) for ln in mine)     # read by the check as before
    whole = [ln for ln in lines if ln not in mine]
    assert whole and not any("read in part" in ln for ln in whole)


def test_an_index_built_before_still_says_read_in_part(indexed_small, session_copy):
    s = session_copy(indexed_small)
    ix = sqlite3.connect(indexdb.db_path(s.dir))
    ix.execute("ALTER TABLE att_text DROP COLUMN pages_total")
    ix.commit()
    ix.close()
    box = askagent.Mailbox(indexdb.open_mail(s.dir), askagent.sizes(True, 6500, 1800), today=TODAY)
    att, _ = _att_of(box, indexed_small.truth["cases"]["R05"]["blob"])
    box.atts.add(att)
    assert "\n[read in part: the first 6 pages; the rest of the file was not read]\n" in \
        box.run(_act("read_file", ids=[att]))


def test_a_file_the_mailbox_held_only_part_of_is_told_as_incomplete(indexed_small, session_copy):
    """11: a stored copy shorter than the file (extract's "Only … bytes" note) was read to the AI as if whole."""
    s = session_copy(indexed_small)
    blob = indexed_small.truth["cases"]["R05"]["blob"]
    mail = sqlite3.connect(s.dir / "mail.db")
    mail.execute("UPDATE attachments SET note = ? WHERE blob = ?",
                 ("Only 3 of 1,000 bytes of this file could be read from the mailbox: it may be incomplete.", blob))
    mail.commit()
    mail.close()
    box = askagent.Mailbox(indexdb.open_mail(s.dir), askagent.sizes(True, 6500, 1800), today=TODAY)
    att, item = _att_of(box, blob)
    box.atts.add(att)
    out = box.run(_act("read_file", ids=[att]))
    assert f"\n[{askagent.SHORT_COPY}: what its text does not show may be in the part that is missing]\n" in out
    assert any("read only in part" in n for n in box.app)
    assert askagent.SHORT_COPY in " ".join(box._att_list([item])[item])


def test_attachment_downloads_and_zips_are_byte_for_byte_the_stored_file(viewer_site):
    """11: every attachment downloaded alone, in its email's zip, and in an answer's zip is the stored file."""
    from pstviewer.sessions import manager
    c, sid, d, web = viewer_site
    db = sqlite3.connect(d / "mail.db")
    db.row_factory = sqlite3.Row
    atts = db.execute("SELECT id, item_id, size, blob FROM attachments WHERE blob IS NOT NULL AND inline = 0 "
                      "AND embedded_item_id IS NULL ORDER BY id").fetchall()
    assert len(atts) > 20
    for a in atts:
        r = c.get(f"/api/sessions/{sid}/attachments/{a['id']}")
        assert r.status_code == 200
        assert len(r.content) == a["size"] and hashlib.sha256(r.content).hexdigest() == a["blob"]
    items = sorted({a["item_id"] for a in atts})
    for iid in items[:25]:
        r = c.get(f"/api/sessions/{sid}/items/{iid}/attachments.zip")
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            assert z.testzip() is None
            got = {hashlib.sha256(z.read(n)).hexdigest() for n in z.namelist()}
        want = {a["blob"] for a in atts if a["item_id"] == iid}
        assert want <= got
    path = web._ask_zip(manager.sessions[sid], "files", items, [a["id"] for a in atts])
    try:
        with zipfile.ZipFile(path) as z:
            assert z.testzip() is None
            got = [hashlib.sha256(z.read(n)).hexdigest() for n in z.namelist() if not n.startswith("_")]
    finally:
        path.unlink(missing_ok=True)
    assert sorted(got) == sorted(a["blob"] for a in atts)
    db.close()


class _ShortAttachment:
    """A pypff attachment that says it holds `size` bytes but gives only `give` (a damaged or cut PST block list),
    then nothing, or an error."""

    def __init__(self, size: int, give: int, fail: bool = False):
        self.size, self.give, self.pos, self.fail = size, give, 0, fail

    def seek_offset(self, offset, whence):
        self.pos = offset

    def read_buffer(self, n):
        if self.pos >= self.give:
            if self.fail:
                raise OSError("unable to read")
            return b""
        k = min(n, self.give - self.pos)
        self.pos += k
        return b"x" * k


class _Props:
    entries: dict = {}

    def int(self, code):
        return 1 if code == 0x3705 else None          # attach method: a file

    def str(self, code):
        return "Timesheet_October.pdf" if code == 0x3707 else None

    def bool(self, code):
        return False


def test_an_attachment_the_mailbox_gave_only_part_of_is_never_stored_as_if_whole(tmp_path, monkeypatch):
    """11: a short read was stored as the whole file with no word; a read error part-way left a temporary file."""
    from pstviewer import extract
    ex = extract.Extractor.__new__(extract.Extractor)
    ex.blobs = tmp_path / "blobs"
    (ex.blobs / "tmp").mkdir(parents=True)
    ex.file_codepage = None
    monkeypatch.setattr(extract.Props, "of", staticmethod(lambda *a, **k: _Props()))
    att = ex._attachment(_ShortAttachment(1_000_000, 300_000), 0, 0)
    assert att["size"] == 300_000 and "300,000 of 1,000,000 bytes" in att["note"]
    assert (ex.blobs / att["blob"][:2] / att["blob"]).stat().st_size == 300_000
    whole = ex._attachment(_ShortAttachment(5_000, 5_000), 1, 0)
    assert whole["size"] == 5_000 and whole["note"] is None
    with pytest.raises(OSError):
        ex._save_stream(_ShortAttachment(1_000_000, 300_000, fail=True), 1_000_000)
    assert not list((ex.blobs / "tmp").iterdir())


# ---------------------------------------------------------------------------------------------- 10: plainDates
_NODE = shutil.which("node") is None


def _plain_dates(texts: list[str]) -> list[str]:
    js = APP_JS.read_text(encoding="utf-8")

    def grab(pattern: str) -> str:
        m = re.search(pattern, js)
        assert m, pattern
        return m.group(0)
    code = "".join([grab(r"  function parseDate\(iso\)[^\n]*\n"), grab(r"  const dDay = new Intl[^\n]*\n"),
                    grab(r"  function fmtDay\(iso\)[^\n]*\n"),
                    (re.search(r"  const PLAIN_DATE = [^\n]*\n", js) or re.match("", js)).group(0),
                    grab(r"  function plainDates\(text\) \{[\s\S]*?\n  \}\n")])
    script = (code + f"\nconsole.log(JSON.stringify({json.dumps(texts)}.map((t) => plainDates(t))));")
    env = {**os.environ, "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "TZ": "UTC"}
    out = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=30, check=True,
                         env=env).stdout
    return json.loads(out)


@pytest.mark.skipif(_NODE, reason="needs node")
def test_dates_in_addresses_and_file_names_are_kept_as_written():
    """10: the chat and the lists showed '…/timesheets/Oct 2, 2023/week.xlsx', 'Invoice Oct 2, 2023.pdf' and
    'hr-Oct 2, 2023@contoso.test'."""
    kept = ["https://files.contoso-share.test/timesheets/2023-10-02/week.xlsx",
            "dl?date=2023-10-02&id=7",
            "/2023-10-02/x.pdf",                                    # a piece of an address (italics split it)
            "Timesheet-2023-10-02.xlsx", "Timesheet_2023-10-02.xlsx", "Invoice 2023-10-02.pdf",
            "mailto:hr-2023-10-02@contoso.test", "hr-2023-10-02@contoso.test",
            "www.contoso.test/2023-10-02", "\\\\fs01\\hr\\2023-10-02\\week.xlsx",
            "2023-10-02T09:00", "2023-10-02-2023-10-08"]
    assert _plain_dates(kept) == kept
    texts = ["The link is https://files.contoso-share.test/dl?from=2023-10-02&to=2023-10-08 [1]. From 2023-10-02.",
             "The file is **Timesheet-2023-10-02.xlsx**, sent on 2023-10-02."]
    assert _plain_dates(texts) == [
        "The link is https://files.contoso-share.test/dl?from=2023-10-02&to=2023-10-08 [1]. From Oct 2, 2023.",
        "The file is **Timesheet-2023-10-02.xlsx**, sent on Oct 2, 2023."]


@pytest.mark.skipif(_NODE, reason="needs node")
def test_dates_standing_alone_are_still_shown_as_days():
    assert _plain_dates(["From 2023-10-02 to 2023-10-08 we got 4 emails.", "(2023-10-02)", "on 2023-10-02.",
                         "on 2023-10-02, then", "2023-10-02–2023-10-08", "Dates:2023-10-02",
                         "2023-13-45 is no day"]) == [
        "From Oct 2, 2023 to Oct 8, 2023 we got 4 emails.", "(Oct 2, 2023)", "on Oct 2, 2023.",
        "on Oct 2, 2023, then", "Oct 2, 2023–Oct 8, 2023", "Dates:Oct 2, 2023", "2023-13-45 is no day"]
