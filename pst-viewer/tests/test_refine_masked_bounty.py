"""Bounty h5: a change typed for an email list (or a written answer's emails) sent up to 5 sample rows to the AI
with the Subject and Attachments cells exactly as in the mailbox: an SSN or card number in a subject went out
unmasked, though every subject in an EXTRACT/ANSWER request is masked (units.build_units). In the chat every message
now goes to the lookup AI as typed; a change typed in an email list's own table tab is one the program makes by
itself or none, so no row of the list goes to the AI at all (and refine.run_ai_refine masks the sample cells it
sends for the tables that do take AI changes)."""
import sqlite3

import pytest

pytest.importorskip("httpx")
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401
from test_ask_chat_fixes3 import _list, _v  # noqa: E402

SSN, CARD = "512-48-7731", "4111 1111 1111 1111"


@pytest.mark.in_depth
def test_refine_sample_rows_have_ids_masked(site):
    s = site()
    with sqlite3.connect(manager.root / s.sid / "mail.db") as c:
        c.execute("UPDATE items SET subject = ? WHERE id IN (SELECT id FROM items WHERE to_text LIKE '%rhea%' "
                  "ORDER BY date DESC LIMIT 3)", (f"Onboarding docs - SSN {SSN} - card {CARD}",))
    aid = _list(s, "list all emails we sent to rhea@bluepeak.test")
    r = s.post(aid, "/refine", {"text": "only the ones that look urgent", "base_v": _v(s, aid)})
    assert r.status_code == 400 and r.json()["code"] == "not_understood", r.text
    assert not [x for x in s.provider.requests if x.purpose == "refine"]
    assert not [x for x in s.provider.requests if SSN in x.user or CARD in x.user]
