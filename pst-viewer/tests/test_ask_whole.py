"""A mailbox that fits is put before the AI whole (askagent.Mailbox.entire), and pictures pasted into an email are read (preindex._pasted).
"List who got a job" gave one of three: the second stood in a list of project details and in invoices, the third in invoices and a screenshot.
Made-up mailboxes, a scripted AI, a fake tesseract, no cost."""
from __future__ import annotations

import sqlite3
import struct

import pytest

import fake_ai
import format_files as ff
from collect_mailbox import Mailbox
from pstviewer import askagent, config, indexdb, preindex, store
from test_table_checks import Script, _ask, paid  # noqa: F401

DESK = ("Accounts", "accounts@northwind.test")
NOTICE = "Your yearly notice: everybody who takes part has to confirm the address on file before the end of the month, or it is taken off."
SEARCH = {"step": "search", "query": "placed"}
DONE = {"content": "- Kenji Sato [#1]\n- Priya Nair [#2]\n- Omar Haddad [#4]"}


@pytest.fixture()
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ASK_WHOLE", 30_000)
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Good news", f"Congratulations, Kenji Sato: you are placed with Contoso from 3 March 2025.\n{NOTICE}", sender=DESK, date="2025-02-20T10:00:00Z")
    mb.mail("Project details", f"Name: Priya Nair\nVendor: Bluepeak\nStart date: 14 April 2025\n{NOTICE}", sender=DESK, date="2025-04-10T10:00:00Z")
    mb.mail("Lunch", "Pizza on Friday?", date="2025-04-11T10:00:00Z")
    mb.mail("Invoice 71", "Omar Haddad, support for June: $800.", sender=DESK, date="2025-07-01T10:00:00Z")
    return mb.build()


def _told(req):
    return req.user + "".join(str(t.get("content") or "") for t in req.turns or ())


@pytest.mark.agent
def test_the_first_lookup_in_a_small_mailbox_brings_every_email(root, paid):  # noqa: F811
    ai = Script(SEARCH, DONE)
    _, a = _ask(root, "list everybody who got a job", ai)
    told = _told(ai.requests[1])
    for words in ("you are placed with Contoso", "Priya Nair", "Bluepeak", "Pizza on Friday", "support for June: $800", "every one of its 4 emails"):
        assert words in told, words
    assert "Omar Haddad" in a["text"] and [s["item_id"] for s in a["sources"]] == [1, 2, 4] and len(ai.requests) == 2
    assert ai.requests[1].user.count(NOTICE[:60]) == 1 and "[the same paragraph as in #1]" in told        # sent once, and named where it stands again


@pytest.mark.agent
def test_it_comes_once_and_what_it_calls_next_runs(root, paid):  # noqa: F811
    ai = Script(SEARCH, {"step": "search", "query": "invoice"}, DONE)
    _ask(root, "list everybody who got a job", ai)
    assert ai.requests[2].user.count("This is the whole mailbox") == 1 and not ai.replies


@pytest.mark.agent
def test_a_greeting_brings_nothing(root, paid):  # noqa: F811
    ai = Script({"content": "Hello! What would you like to know?"})
    _ask(root, "hello", ai)
    assert len(ai.requests) == 1 and "Pizza" not in _told(ai.requests[0])


@pytest.mark.agent
@pytest.mark.parametrize("name, value", [("ASK_WHOLE", 0), ("ASK_WHOLE", 60)])
def test_a_mailbox_too_large_is_searched_as_before(root, paid, monkeypatch, name, value):  # noqa: F811
    monkeypatch.setattr(config, name, value)
    ai = Script(SEARCH, {"content": "Kenji Sato [#1]"})
    _ask(root, "list everybody who got a job", ai)
    assert "Pizza" not in _told(ai.requests[1]) and "whole mailbox" not in _told(ai.requests[1])


def test_the_free_plan_never_gets_it(root):
    conn = store.connect(root / "mail.db", readonly=True)
    indexdb.attach(conn, root)
    assert askagent.Mailbox(conn, askagent.sizes(False, 6500, 1500)).entire() == []
    assert askagent.Mailbox(conn, askagent.sizes(True, 6500, 1500)).entire() == [1, 2, 3, 4]
    conn.close()


# ------------------------------------------------------------------------------------------------ pictures in an email's text
def _png(n: int, size: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 800, 600) + bytes([8, 2, 0, 0, 0]) + bytes([n]) * size


@pytest.fixture()
def pasted(tmp_path, monkeypatch):
    """Email 1 to 5 have the same big logo, 1 a small mark, 2 a screenshot; all stand in the text, none is an attached file."""
    monkeypatch.setattr(config, "ASK_WHOLE", 30_000)
    mb = Mailbox(tmp_path / "mb")
    logo, mark, shot = _png(1, 60_000), _png(2, 900), _png(3, 60_000)
    for n in range(1, 6):
        mb.mail(f"Note {n}", "Please see my details below." if n == 2 else f"Note number {n}.", date=f"2025-03-0{n}T10:00:00Z",
                files=[("logo.png", "png", logo), *([("mark.png", "png", mark)] if n == 1 else []), *([("details.png", "png", shot)] if n == 2 else [])])
    root = mb.build(index=False)
    db = sqlite3.connect(root / "mail.db")
    db.execute("UPDATE attachments SET inline = 1, kind = 'image'")
    db.commit()
    db.close()
    return root


def _built(root, monkeypatch, tmp_path, fake: bool):
    folder = tmp_path / "bin"
    folder.mkdir()
    if fake:
        ff.fake_tesseract(folder, 'cat >/dev/null\necho "The contract with Fabrikam ends on 15 September."')
        monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    else:
        monkeypatch.setenv("PATH", str(folder))
    assert fake_ai.run_preindex(root, {"ocr_seconds": 20.0}) == 0
    conn = store.connect(root / "mail.db", readonly=True)
    indexdb.attach(conn, root)
    return conn


def test_a_screenshot_in_an_email_is_read_and_a_logo_is_not(pasted, monkeypatch, tmp_path):
    conn = _built(pasted, monkeypatch, tmp_path, True)
    assert [r[0] for r in conn.execute("SELECT filename FROM ix.att_text")] == ["details.png"]
    box = askagent.Mailbox(conn, askagent.sizes(True, 6500, 1500))
    assert len(box.entire()) == 5
    text = box.read_entire()
    assert "The contract with Fabrikam ends on 15 September." in text and "details.png (a picture in the email's text)" in text and "logo.png" not in text
    assert "#2 |" in box.search("in:attachments Fabrikam", "best", 1)
    conn.close()


def test_a_screenshot_that_could_not_be_read_is_said(pasted, monkeypatch, tmp_path):
    conn = _built(pasted, monkeypatch, tmp_path, False)
    box = askagent.Mailbox(conn, askagent.sizes(True, 6500, 1500))
    box.entire()
    assert "details.png (a picture in the email's text: what it shows could not be read)" in box.read_entire()
    conn.close()


def test_only_the_newest_pictures_are_read(pasted, monkeypatch, tmp_path):
    monkeypatch.setattr(preindex, "PASTED_MOST", 0)
    conn = _built(pasted, monkeypatch, tmp_path, True)
    assert not conn.execute("SELECT COUNT(*) FROM ix.att_text").fetchone()[0]
    conn.close()
