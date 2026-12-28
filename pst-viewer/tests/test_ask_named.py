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
    monkeypatch.setattr(config, "ASK_NAMED_FIRST", False)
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


def test_they_are_open_before_the_first_step(root, paid, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ASK_NAMED_FIRST", True)
    more = _ids(root)["Re: Second one for the lab"]
    prov = Script({"content": f"The cap is 480 hours, and a new paper adds 160 hours [#{more}]."})
    _, a = _ask(root, "what is the cap on priyas hours?", prov)
    told = prov.requests[0].user + "".join(str(t.get("content") or "") for t in prov.requests[0].turns or ())
    assert "adds 160" in a["text"] and "A new paper adds 160" in told and "The app opened these emails" in told and not prov.replies


def test_a_question_that_names_nobody_starts_as_before(root, paid, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ASK_NAMED_FIRST", True)
    prov = Script({"content": "Hello, what would you like to know?"})
    _ask(root, "good morning", prov)
    assert "The app opened these emails" not in prov.requests[0].user


def test_whom_the_answer_brings_in_is_looked_up_too(root):
    conn = indexdb.open_mail(root)
    try:
        box = askagent.Mailbox(conn, askagent.sizes(True, 250_000, 8_000))
        box.said = "who signs the hours?"
        got = askagent._left_of_the_named(box, "Priya Nair does [#1].", set())
        assert _ids(root)["June"] in got
    finally:
        conn.close()


def _box(root, said=""):
    box = askagent.Mailbox(indexdb.open_mail(root), askagent.sizes(True, 7500, 1500))
    box.said, box.today = said, "2025-12-01"
    box.ids = {i for (i,) in box.conn.execute("SELECT id FROM items")}
    return box


def test_an_address_like_a_known_one_is_pointed_out(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    dana = ("Dana Whitfield", "dana@fabrikam.test")
    for day in ("03", "04", "05"):
        mb.mail("Paint", "The bill is on its way.", sender=("Rhea Castellan", "rhea@northwind.test"), to=[dana], date=f"2025-06-{day}T10:00:00Z")
    fake = mb.mail("New bank", "Pay to 77-10 from now on.", sender=("Northwind Accounts", "pay@northwind-billing.test"), to=[dana], date="2025-07-01T10:00:00Z")
    odd = mb.mail("New bank", "Pay to 77-11 from now on.", sender=("Rhea Castellan", "rhea@northvvind.test"), to=[dana], date="2025-07-02T10:00:00Z")
    same = mb.mail("Hello", "From my other machine.", sender=("Rhea Castellan", "rhea@mail.northwind.test"), to=[dana], date="2025-07-03T10:00:00Z")
    other = mb.mail("Quote", "Here is our quote.", sender=("Omar Haddad", "omar@bluepeak.test"), to=[dana], date="2025-07-04T10:00:00Z")
    box = _box(mb.build())
    read = str(box.run(askagent._normal({"step": "read", "ids": [1, 2, 3, fake, odd, same, other]})))
    heads = {int(line.split(" ")[0][1:]): line for line in read.splitlines() if line.startswith("#")}
    assert "not northwind.test, the address of 4 other emails" in heads[fake] and "not northwind.test" in heads[odd]
    assert not any("the app:" in heads[i] for i in (1, 2, 3, same, other))


@pytest.mark.parametrize("a, b, alike", [("northwind", "northwindbilling", True), ("northwind", "northwlnd", True), ("bluepeak", "contoso", False),
                                         ("acme", "acmesupply", False), ("northwind", "northfield", False)])
def test_what_counts_as_easily_taken_for(a, b, alike):
    assert askagent._easily_taken_for(a, b) is alike


def test_the_other_name_of_a_person_is_looked_for_too(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ASK_NAMED", 20)
    mb = Mailbox(tmp_path / "mb")
    dana, kenji = ("Dana Whitfield", "dana@fabrikam.test"), ("Kenji Sato", "kenji@fabrikam.test")
    mb.mail("Paint", "The bill is on its way.", sender=("Rhea Castellan", "rhea@northwind.test"), to=[dana], date="2025-06-03T10:00:00Z")
    by_first = mb.mail("Bank", "I rang Rhea, nothing has changed there.", sender=kenji, to=[dana], date="2025-07-03T10:00:00Z")
    for n in range(8):
        mb.mail(f"Lunch {n}", "Shall we go at noon?", sender=kenji, to=[dana], date=f"2025-08-0{n + 1}T10:00:00Z")
    box = _box(mb.build(), "what do we owe castellan")
    assert by_first in askagent._of_the_named(box, set())


def test_a_long_conversation_an_answer_rests_on_is_opened_whole(tmp_path, monkeypatch, paid):  # noqa: F811
    monkeypatch.setattr(config, "ASK_NAMED", 0)
    mb = Mailbox(tmp_path / "mb")
    for n in range(30):
        said = {3: "My client offers 90,000.", 14: "I can go to 120,000.", 25: "Our last offer: 187,500."}.get(n, f"Exhibit {n} is on the shelf.")
        mb.mail("Halden case" if not n else "Re: Halden case", said, sender=OMAR if n % 2 else RHEA, to=[DANA], date=f"2025-04-{n + 1:02d}T10:00:00Z", thread="t:case")
    ai = Script({"step": "search", "query": "offer"}, {"step": "read", "ids": [4]}, {"content": "They offered 90,000 [#4]."}, {"content": "They offered 90,000 [#4], 120,000 [#15] and 187,500 [#26]."})
    _, a = _ask(mb.build(), "List the offers in the Halden case", ai)
    assert "120,000" in a["text"] and not ai.replies
    last = ai.requests[-1].user + str(ai.requests[-1].turns)
    assert "I can go to 120,000" in last and "Exhibit 7 is on the shelf" in last and "the last RESULT is all of it" in last
