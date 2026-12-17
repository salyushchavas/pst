"""Bounty h2: an "undo" typed in the table tab with nothing to undo is kept as a "done" turn (a change) with a row count. The page
renders a "done" last turn as "<reply> Now N rows." plus a preview titled "The changed answer" (app.js
followNodes), and app.py _found then counts it as a message that changed the rows."""
import pytest

pytest.importorskip("httpx")

from pstviewer import app as web  # noqa: E402
from test_ask_api import site  # noqa: E402,F401
from test_ask_chat_fixes3 import _list, _tab, _v  # noqa: E402


def test_nothing_to_undo_is_not_kept_as_a_change(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    j = _tab(s, aid, "undo")
    assert j["reply"] == web.NOTHING_TO_UNDO and j["v"] == 1
    e = s.get(aid)["chat"][-1]
    assert e["state"] != "done", e          # "done" is what the page shows as a change ("The changed answer")


def test_a_no_op_undo_does_not_make_the_first_reply_count_button_changes(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    _tab(s, aid, "undo")                    # changes nothing
    r = s.post(aid, "/ops", {"ops": [{"op": "sort", "column": "company", "dir": "desc"}], "base_v": _v(s, aid)})
    assert r.status_code == 200, r.text
    assert s.get(aid)["found"] is None        # as with no message typed: only a message that changed rows counts
