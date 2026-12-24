"""A long conversation read for what settles it: every email of it shown, each with its own words. Made-up mailbox, no AI, no cost."""
from __future__ import annotations

import pytest

from collect_mailbox import Mailbox
from pstviewer import askagent, indexdb

pytestmark = pytest.mark.agent

RHEA, OMAR = ("Rhea Castellan", "rhea@northwind.test"), ("Omar Haddad", "omar@contoso.test")
SIGN = "\n\nRegards,\nRhea Castellan\nNorthwind Accounts\nrhea@northwind.test"
N, KEY = 90, 47


@pytest.fixture(scope="module")
def conn(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("threads") / "mb")
    was = "Please pay invoice 4410 for Lena Moreau, $6,300."
    for n in range(N):
        day = f"2024-{1 + n // 28:02d}-{1 + n % 28:02d}"
        who, to = (RHEA, OMAR) if n % 2 == 0 else (OMAR, RHEA)
        own = was if n == 0 else "We received the deposit of $6,300 on 14 February 2024." if n == KEY - 1 else \
            "Correction: the deposit was $6,030." if n == KEY else "Gentle reminder, please update us on the open items below." if n % 2 == 0 else f"We are working on it, note {n}."
        quoted = "" if n == 0 else f"\n\nFrom: Rhea Castellan\nSent: 1 January 2024\nTo: Omar Haddad\nSubject: Open items\n\n{was}\n" + "Table row\n" * 40
        mb.mail(("" if n == 0 else "RE: ") + "Open items", own + (SIGN if who is RHEA else "") + quoted, sender=who, to=[to], date=f"{day}T10:00:00Z", thread="open-items")
    c = indexdb.open_mail(mb.build())
    yield c
    c.close()


def _box(conn, said="did Lena Moreau's payment come?"):
    box = askagent.Mailbox(conn, askagent.sizes(True, 250_000, 8_000))
    box.said = said
    return box


def _run(box, **step):
    return box.run(askagent._normal(step))


def test_the_message_in_the_middle_of_a_long_conversation_is_shown(conn):
    """Its first email and its newest 39 were shown, and the ones between named by number."""
    box = _box(conn)
    _run(box, step="search", query="invoice 4410")
    first = conn.execute("SELECT min(id) FROM items").fetchone()[0]
    out = _run(box, step="thread", id=first)
    assert f"This conversation has {N} emails" in out and out.count("\n#") == N
    assert "We received the deposit of $6,300 on 14 February 2024." in out and "Correction: the deposit was $6,030." in out
    assert "Table row" not in out and "Northwind Accounts" not in out                 # not what they quote, not a signature
    assert "the same words as #" in out and "go through all of them" in " ".join(box.app)
    assert len(out) <= askagent.sizes(True, 250_000, 8_000).result_tokens * 4 + 200


def test_a_page_by_date_shows_twice_the_emails_with_their_own_words(conn):
    box = _box(conn)
    out = _run(box, step="by_date", query="lena moreau", first="newest")
    assert "Showing 1-50, the newest first" in out and "We received the deposit of $6,300" in out and "same conversation as #" in out
    assert "Table row" not in out.split("The best matches")[0]
    old = askagent.Mailbox(conn, askagent.sizes(False, 8_000, 1_000))                 # a free plan's small page as it was
    assert "same conversation as" not in _run(old, step="by_date", query="lena moreau", first="newest")


def test_a_very_long_conversation_has_pages(conn, monkeypatch):
    monkeypatch.setattr(askagent, "THREAD_LINES", 30)
    box = _box(conn)
    _run(box, step="search", query="invoice 4410")
    i = conn.execute("SELECT min(id) FROM items").fetchone()[0]
    two = _run(box, step="thread", id=i, page=2)
    assert "page 2 of 3" in two and "We received the deposit" in two and two.count("\n#") == 30
    assert askagent._same(askagent._normal({"step": "thread", "id": i, "page": 2})) != askagent._same(askagent._normal({"step": "thread", "id": i}))
