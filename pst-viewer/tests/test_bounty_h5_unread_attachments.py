"""Bounty h5: an attachment that could not be read (over 40 MB, scanned, locked) is skipped by units.attachments
with no trace, and a PDF read only for its first 60 pages is said to the AI only ("(first pages only)"): the
written answer says "Read the N most relevant of M conversations" and never that a file in them was not read."""
import json
import sqlite3

import pytest

pytest.importorskip("httpx")
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401

Q = "what does Priya Kandaswamy's resume say about Struts experience?"


def _index_db(s):
    for p in (manager.root / s.sid).rglob("*.db"):
        with sqlite3.connect(p) as c:
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='att_text'").fetchone():
                return p


def test_attachments_not_read_are_not_told(site):
    s = site()
    with sqlite3.connect(_index_db(s)) as c:
        c.execute("UPDATE att_text SET status='too_large'")       # as doctext marks files over 40 MB
    aid = s.ask(Q).json()["id"]
    a = s.wait(aid)
    assert a["route"] == "answer" and a["state"] == "done"
    answers = [r for r in s.provider.requests if r.purpose == "answer"]
    assert answers and "Attachment:" not in answers[-1].user  # no attachment of the matched emails was read
    said = json.dumps({k: a[k] for k in ("label", "note", "answer", "chat", "why")}).lower()
    assert "too large" in said or "could not be read" in said or "not read" in said, a["label"]
