"""What a run over many emails sends of the threads they carry: each quoted passage once, nothing of it lost, and the cost of
the emails left told as it is. Made-up mailbox, scripted AI, no cost."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from pstviewer import collect

from collect_mailbox import FakeAI, Mailbox

RHEA, OMAR = ("Rhea Castellan", "rhea@northwind.test"), ("Omar Haddad", "omar@contoso.test")
FIELDS = ["Name", "Rate"]
OLD = "\n\nFrom: Priya Nair\nSent: Monday, January 1, 2024 9:00 AM\nTo: Omar Haddad\nSubject: Open items\n\n"


def _go(root: Path, ai, **ctx) -> collect.Outcome:
    return collect.run({"what": "a person placed", "fields": FIELDS, "query": "", "match_on": ["Name"],
                        "scope": {"sheets": False, "emails": True, "exhaustive": True}},
                       collect.Ctx(session_dir=root, chat="chat0001", call=ai, today=date(2026, 12, 1), **ctx))


def _data(ai) -> str:
    """Everything the extraction requests held."""
    return "\n".join(r.user for r in ai.requests if r.schema_name == "collect_records")


@pytest.fixture
def thread(tmp_path):
    """30 replies that all carry the same three old passages, which stand in no email of the mailbox."""
    mb = Mailbox(tmp_path / "mb")
    passages = ["Kenji Sato was placed with Northwind at a rate of 71 an hour, the paperwork is done.", "$9,600",
                "Lena Moreau starts next month and her rate is 64 an hour, as we said on the phone."]
    for n in range(30):
        own = f"Update number {n}: please see the notes below about the open items."
        mb.mail("RE: Open items", own + OLD + "\n\n".join(passages), sender=RHEA if n % 2 else OMAR, thread="t",
                date=f"2024-02-{n % 28 + 1:02d}T{10 + n // 28}:00:00Z")
    return mb.build(), passages


def test_each_quoted_passage_is_sent_once_and_none_is_lost(thread):
    root, passages = thread
    ai = FakeAI([{"Name": "Kenji Sato", "Rate": "71"}, {"Name": "Lena Moreau", "Rate": "64"}])
    out = _go(root, ai)
    assert out.error is None, out.error
    sent = _data(ai)
    assert [sent.count(p) for p in passages] == [1, 1, 1]                      # the short amount with the passage it stands by
    assert all(f"Update number {n}:" in sent for n in range(30))               # what each says itself always


def test_a_short_line_goes_with_the_passage_beside_it(tmp_path):
    """"$9,600" stands in two passages about two people: it is sent with each."""
    mb = Mailbox(tmp_path / "mb")
    a, b = "The invoice of Kenji Sato for the month of March is still open:", "The invoice of Lena Moreau for the month of April is still open:"
    mb.mail("RE: Open items", "Please check the first of these." + OLD + a + "\n\n$9,600", sender=RHEA, thread="t", date="2024-02-01T10:00:00Z")
    mb.mail("RE: Open items", "Please check the second of these." + OLD + b + "\n\n$9,600", sender=OMAR, thread="t", date="2024-02-02T10:00:00Z")
    ai = FakeAI([])
    _go(mb.build(), ai)
    assert _data(ai).count("$9,600") == 2


def test_a_quoted_text_too_long_for_one_email_goes_on_in_the_next(tmp_path):
    """An email that quotes more than it may carry must not mark as sent what it left out."""
    mb = Mailbox(tmp_path / "mb")
    parts = [f"Passage {n:03d}: " + f"the notes of meeting {n} say what was agreed with the client that day. " * 3 for n in range(60)]
    for n in range(8):
        mb.mail("RE: Open items", f"Reply number {n}." + OLD + "\n\n".join(parts), sender=RHEA if n % 2 else OMAR, thread="t", date=f"2024-02-{n + 1:02d}T10:00:00Z")
    ai = FakeAI([])
    _go(mb.build(), ai)
    sent = _data(ai)
    assert [n for n in range(60) if sent.count(f"Passage {n:03d}:") != 1] == []


def test_the_cost_of_the_emails_left_is_near_what_reading_them_takes(thread, monkeypatch):
    root, _ = thread
    got = {}
    sync = collect._Run._sync_sources

    def look(run):
        got["est"] = sum(e.chars for e in run.universe.emails.values())
        got["real"] = sum(len(line.text) for i in run.universe.emails for line in run.composer.compose(i))
        got["whole"] = sum(len(b or "") for (b,) in run.conn.execute("SELECT body_text FROM items"))
        return sync(run)

    monkeypatch.setattr(collect._Run, "_sync_sources", look)
    _go(root, FakeAI([]))
    assert 0.6 * got["real"] <= got["est"] <= 1.8 * got["real"], got
    assert got["est"] < 0.75 * got["whole"], got


def test_a_plain_text_that_starts_like_a_quote_line_is_counted():
    """What is not a quote is counted whole; a forwarded email's text is the first time it is said."""
    say = "Dear all, from: Monday on we meet at nine.\n" + "Please come. " * 200
    assert collect._sent_chars(say, True) == len(say)
    fwd = "FYI\n\n-----Original Message-----\nFrom: Priya\nSent: Monday\n\n" + "A long letter. " * 100
    assert collect._sent_chars(fwd, False) == len(fwd) and collect._sent_chars(fwd, True) < len(fwd) / 4
