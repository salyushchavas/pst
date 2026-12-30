"""Before an answer stands, one small request asks what in the opened emails makes a statement of it wrong. Made-up mailbox, a scripted AI, no cost."""
from __future__ import annotations

import pytest

import fake_ai
from collect_mailbox import Mailbox
from pstviewer import askagent, config, indexdb
from pstviewer.aitypes import BadOutput
from test_table_checks import _ask, paid  # noqa: F401

pytestmark = pytest.mark.agent

RHEA, DANA, FAKE = ("Rhea Castellan", "rhea@northwind.test"), ("Dana Whitfield", "dana@fabrikam.test"), ("Rhea Castellan", "rhea@northvvind.test")


@pytest.fixture()
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ASK_SECOND_LOOK", True)
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Paint", "We still owe 640. Please pay to account 20-44.", sender=RHEA, to=[DANA], date="2025-06-03T10:00:00Z")
    mb.mail("Paint, new bank", "Please pay the 640 to account 77-10 from now on.", sender=FAKE, to=[DANA], date="2025-07-23T10:00:00Z")
    return mb.build()


class AI:
    name, model = "scripted", "scripted-model"

    def __init__(self, check, *replies):
        self.check, self.replies, self.steps, self.checks = check, list(replies), [], []

    def chat(self, req):
        if req.schema_name == "check":
            self.checks.append(req)
            if isinstance(self.check, Exception):
                raise self.check
            return fake_ai.chat_result({"content": self.check}, req)
        self.steps.append(req)
        return fake_ai.chat_result(self.replies.pop(0), req)


def _told(req):
    return req.user + "".join(str(t.get("content") or "") for t in req.turns or ())


SEARCH, READ, DRAFT = {"step": "search", "query": "account"}, {"step": "read", "ids": [1, 2]}, {"content": "Pay 640 to account 77-10 [#2]."}
RIGHT = {"content": "Pay 640 to account 20-44 [#1]."}


def test_what_the_check_finds_is_put_right(root, paid):  # noqa: F811
    ai = AI("#2 | Please pay the 640 to account 77-10 | another address than hers: pay to 20-44", SEARCH, READ, DRAFT, RIGHT)
    _, a = _ask(root, "where do we pay the paint?", ai)
    assert "20-44" in a["text"] and "77-10" not in a["text"] and not ai.replies and len(ai.checks) == 1
    check = ai.checks[0]
    assert "northvvind" in check.user and "Pay 640 to account 77-10" in check.user and "where do we pay the paint?" in check.user
    assert "another address than hers" in _told(ai.steps[-1])


@pytest.mark.parametrize("said", ["HOLDS", "", "I am not sure about this.", "#99 | never shown | something else", "no place | words | instead",
                                  "#1 | “Pay 640 to account 20-44” | stands in another email, leave it out", "#2 | the 640 is paid | nothing is owed", BadOutput("x")])
def test_an_answer_that_holds_stands_at_once(root, paid, said):  # noqa: F811
    ai = AI(said, SEARCH, READ, RIGHT)
    _, a = _ask(root, "where do we pay the paint?", ai)
    assert "20-44" in a["text"] and not ai.replies and len(ai.checks) == 1


def test_it_is_asked_once(root, paid):  # noqa: F811
    ai = AI("#1 | We still owe 640 | say 640", SEARCH, READ, DRAFT, RIGHT)
    _ask(root, "where do we pay the paint?", ai)
    assert len(ai.checks) == 1


def test_small_talk_and_the_switch(root, paid, monkeypatch):  # noqa: F811
    ai = AI("HOLDS", {"content": "Hello, what would you like to know?"})
    _ask(root, "good morning", ai)
    assert not ai.checks
    monkeypatch.setattr(config, "ASK_SECOND_LOOK", False)
    ai = AI("HOLDS", SEARCH, READ, RIGHT)
    _ask(root, "where do we pay the paint?", ai)
    assert not ai.checks


@pytest.mark.parametrize("line, holds", [
    ("#1 | We still owe 640 | say 640", True), ("#1 | “we still owe … to account 20-44” | say 640", True), ("#1 | “We still owe 640” (her own words) | say 640", True),
    ('#1 | Owed: 640 | Account: "20-44" | say so', True), ("#1 | “Rhea – owes 640” | is on another page: leave it out", False), ("#1 | “” | nothing", False), ("#1 | … | nothing", False)])
def test_only_words_that_were_shown_count_against_an_answer(line, holds):
    """It once quoted the draft itself, name and date, against five rows that were right."""
    text = "Paint. We still owe 640. Please pay to account 20-44."
    assert askagent._quotes(line, text, text) is holds


def test_the_words_stand_in_the_very_email_that_is_named(root):
    """A person confirmed after the list was sent was struck off again: "#1 | their name | not in the list", the name being that of the other email."""
    box = askagent.Mailbox(indexdb.open_mail(root), askagent.sizes(True, 120_000, 8_000))
    shown = "#1 | Paint | We still owe 640. Please pay to account 20-44.\n#2 | Paint, new bank | Please pay the 640 to account 77-10 from now on."
    for line, holds in (("#1 | account 77-10 | not in this email: leave it out", False), ("#2 | account 77-10 | a stranger wrote it", True), ("#1 | “owe 640” | say 640", True),
                        ("#1 #2 | account 77-10 | two accounts", True), ("#99 | account 77-10 | x", False), ("#1 | Please pay the 640 to account 77-10 from now on | a new account", True), ("@5 | account 77-10 | x", False)):
        assert askagent._quotes(line, shown, askagent._text_of(box, line.split("|")[0])) is holds, line


def test_the_check_sees_what_the_answer_rests_on_whole(root):
    """The last rows of the sheet an answer was read off, and an email opened after many others, were cut away: the check then said they do not exist."""
    box = askagent.Mailbox(indexdb.open_mail(root), askagent.sizes(True, 120_000, 8_000))
    box.ids |= {1, 2}
    rows = "\n".join(f"Sheet: Staff | No: {n} | Name: Person {n} | Start: 2025-06-{n % 28 + 1:02d} | Yard: North | Paid by: Fabrikam" for n in range(230))
    steps = [{"action": {"tool": "read", "ids": [2]}, "result": f"#2 | 2025-07-23 10:00 | From: {n}\n" + "Other words. " * 1200} for n in range(4)]
    steps += [{"action": {"tool": "read_file", "ids": ["@7"]}, "result": f"@7 staff.xlsx (attached to #1):\n{rows}\nSheet: Staff | No: 231 | Name: Lena Moreau"}]
    seen = []

    def call(req):
        seen.append(req.user)
        return fake_ai.chat_result({"content": "HOLDS"}, req)
    assert askagent._second_look(call, box, "who started?", "Lena Moreau started in June 2025 [#1].", steps) == ""
    evidence = seen[0].split("DRAFT ANSWER")[0]
    assert "Name: Lena Moreau" in evidence and "Name: Person 0 " in evidence and "Other words." in evidence
    assert len(evidence) < askagent.MOST_CHECKED + 3_000
