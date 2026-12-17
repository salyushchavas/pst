"""Bounty fixes, extra checks: a written answer whose words no email holds never calls the newest conversations
"matching" nor shows their emails as the answer's; what the conversations read left out is told in the chat
(the files hold the answer only, no status line);
the left-out note is counts only, in plain words."""
import json
import sqlite3

import pytest

pytest.importorskip("httpx")

from pstviewer import askjob  # noqa: E402
from test_ask_api import site  # noqa: E402,F401
from test_ask_chat_fixes3 import _docx_text  # noqa: E402
from test_bounty_h5_unread_attachments import Q, _index_db  # noqa: E402


def test_words_no_email_holds_are_not_read_as_matching_conversations(site):
    s = site()
    aid = s.ask("what did zork say about the quuxblat?").json()["id"]
    a = s.wait(aid)
    assert a["route"] == "answer" and a["state"] == "done", a
    ans = a["answer"]
    assert "matching" not in ans["read_note"] and "most relevant" not in ans["read_note"], ans["read_note"]
    assert ans["read_note"].startswith("No email held the words of your question"), ans["read_note"]
    assert "matching" not in a["label"], a["label"]
    # none of the stand-in emails is listed as the answer's (nothing was quoted from them)
    assert s.table(aid, tab="answer", offset=0, limit=50)["total"] == 0


def test_files_that_could_not_be_read_are_told_in_the_downloads(site):
    s = site()
    with sqlite3.connect(_index_db(s)) as c:
        c.execute("UPDATE att_text SET status='too_large'")
    aid = s.ask(Q).json()["id"]
    a = s.wait(aid)
    assert a["left_out"] and "could not be read" in a["left_out"]
    assert a["answer"]["left_out"] == a["left_out"]
    # the files hold what the answer is, never the app's status line (review E2E-7: "no status lines, the file
    # = the chat"); the chat's line under the answer says it
    docx = _docx_text(s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"}).content)
    assert "could not be read" not in docx


def test_the_left_out_note_is_counts_in_plain_words():
    assert askjob.left_out_note({}) is None
    note = askjob.left_out_note({"emails": 12, "tracker_rows": 1, "atts": 3, "part": 1})
    assert note == ("12 emails in long conversations were not read. 1 matching row of long tracker files was not "
                    "read. 3 attachments could not be read (too large, scanned or locked). 1 attachment was read "
                    "only in part (the first pages).")
    json.dumps(note)
