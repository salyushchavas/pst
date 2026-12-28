"""Before an answer stands, the emails that name whom or what the question names are opened, once: the word that changes it often stands in one no
search showed. Made-up mailbox, a scripted AI, no cost."""
from __future__ import annotations

import time

import pytest

from collect_mailbox import Mailbox
from pstviewer import askagent, config, indexdb
from test_table_checks import Script, _ask, paid  # noqa: F401

pytestmark = pytest.mark.agent

RHEA, DANA, OMAR = ("Rhea Castellan", "rhea@northwind.test"), ("Dana Whitfield", "dana@fabrikam.test"), ("Omar Haddad", "omar@contoso.test")


@pytest.fixture()
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ASK_NAMED", 20)
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Second one for the lab", "The paper for Priya Nair is signed, it is capped at 480 hours.", sender=RHEA, to=[DANA], date="2025-06-03T10:00:00Z", thread="t:lab")
    mb.mail("Re: Second one for the lab", "They love her there. A new paper adds 160 to the first number.", sender=RHEA, to=[DANA], date="2025-07-23T10:00:00Z", thread="t:lab")
    mb.mail("June", "Work of Priya: 96 in June.", sender=OMAR, to=[DANA], date="2025-07-01T10:00:00Z")
    for n in range(8):
        mb.mail(f"Lunch {n}", f"Soup number {n} for all of us, the paper cups are out.", sender=OMAR, to=[DANA], date=f"2025-03-0{1 + n}T10:00:00Z")
    return mb.build()


def _ids(root):
    conn = indexdb.open_mail(root)
    try:
        return dict(conn.execute("SELECT subject, id FROM items").fetchall())
    finally:
        conn.close()


def _named(root, said, leave=(), about=()):
    conn = indexdb.open_mail(root)
    try:
        box = askagent.Mailbox(conn, askagent.sizes(True, 250_000, 8_000))
        box.said, box.about = said, list(about)
        return askagent._of_the_named(box, set(leave))
    finally:
        conn.close()


def test_the_emails_of_whom_the_question_names_come_first(root):
    ids = _ids(root)
    for said in ("How many hours has Priya left?", "how many hours are left on priyas paper"):        # typed in a hurry as well
        got = _named(root, said)
        assert set(got[:3]) == {ids["Second one for the lab"], ids["Re: Second one for the lab"], ids["June"]}, said
    assert ids["June"] not in _named(root, "How many hours has Priya left?", leave=[ids["June"]])


def test_a_conversation_taken_up_again_after_weeks_counts_as_one(root):
    ids = _ids(root)
    assert ids["Re: Second one for the lab"] in _named(root, "Priya")                                # it does not name her


def test_a_followup_without_a_name_goes_by_whom_the_chat_was_about(root):
    ids = _ids(root)
    assert ids["June"] in _named(root, "and how many are left?", about=["Priya Nair"])
    assert _named(root, "and?") == []


def test_a_word_of_the_whole_mailbox_and_the_switch(root, monkeypatch):
    monkeypatch.setattr(askagent, "NAMED_BY_MOST", 5)
    assert not set(_named(root, "soup")) and _named(root, "Priya")
    monkeypatch.setattr(config, "ASK_NAMED", 0)
    assert _named(root, "Priya") == []


def test_odd_text_breaks_nothing(root):
    for said in ('"', "\0 NEAR( * ^", "'; DROP TABLE items; --", "ÄÖÜ 日本語", "a" * 5000, "(((Priya)))", "[#1] {}"):
        assert isinstance(_named(root, said), list)


def test_the_app_opens_them_before_the_answer_stands(root, paid):  # noqa: F811
    ids = _ids(root)
    first, more = ids["Second one for the lab"], ids["Re: Second one for the lab"]
    prov = Script({"step": "search", "query": "capped"}, {"step": "read", "ids": [first]}, {"content": f"The cap is 480 hours [#{first}]."},
                  {"content": f"The cap is 480 hours, and a new paper adds 160 hours [#{more}]."})
    _, a = _ask(root, "what is the cap on priyas hours?", prov)
    last = prov.requests[-1]
    told = last.user + "".join(str(t.get("content") or "") for t in last.turns or ())
    assert "adds 160" in a["text"] and "A new paper adds 160" in told and "not opened" not in told and "of the same people or things" in told and "The cap is 480 hours" in told
    assert not prov.replies


def test_nothing_is_opened_twice_and_only_once_is_it_asked(root, paid):  # noqa: F811
    first = _ids(root)["Second one for the lab"]
    same = {"content": f"The cap is 480 hours [#{first}]."}
    prov = Script({"step": "search", "query": "capped"}, {"step": "read", "ids": [first]}, same, same)
    _, a = _ask(root, "what is the cap on priyas hours?", prov)
    assert "480" in a["text"] and not prov.replies


def test_a_count_of_the_whole_mailbox_stands_at_once(root, paid):  # noqa: F811
    prov = Script({"step": "count", "query": "from:omar"}, {"content": "Omar wrote 9 emails."})
    _, a = _ask(root, "how many emails did omar write?", prov)
    assert "9" in a["text"] and not prov.replies


def test_it_is_quick(root):
    t = time.time()
    for _ in range(20):
        _named(root, "How many hours has Priya left on the second one for the lab?")
    assert time.time() - t < 2
