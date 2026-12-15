"""Bounty h5: a change typed after an email list (or a written answer's emails) sends up to 5 sample rows to the AI
with the Subject and Attachments cells exactly as in the mailbox: an SSN or card number in a subject goes out
unmasked, though every subject in an EXTRACT/ANSWER request is masked (units.build_units)."""
import sqlite3

import pytest

pytest.importorskip("httpx")
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401
from test_ask_chat_fixes3 import _list, _settled, _type  # noqa: E402

SSN, CARD = "512-48-7731", "4111 1111 1111 1111"


def test_refine_sample_rows_have_ids_masked(site):
    s = site()
    with sqlite3.connect(manager.root / s.sid / "mail.db") as c:
        c.execute("UPDATE items SET subject = ? WHERE id IN (SELECT id FROM items WHERE to_text LIKE '%rhea%' "
                  "ORDER BY date DESC LIMIT 3)", (f"Onboarding docs - SSN {SSN} - card {CARD}",))
    aid = _list(s, "list all emails we sent to rhea@bluepeak.test")
    _type(s, aid, "only the ones that look urgent")
    _settled(s, aid)
    sent = [r.user for r in s.provider.requests if r.purpose == "refine"]
    assert sent
    assert SSN not in sent[-1] and CARD not in sent[-1], sent[-1][sent[-1].find("<<<DATA"):][:400]
