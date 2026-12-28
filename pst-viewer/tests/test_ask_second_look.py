"""Before an answer stands, one small request asks what in the opened emails makes a statement of it wrong. Made-up mailbox, a scripted AI, no cost."""
from __future__ import annotations

import pytest

import fake_ai
from collect_mailbox import Mailbox
from pstviewer import config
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


@pytest.mark.parametrize("said", ["HOLDS", "", "I am not sure about this.", "#99 | never shown | something else", "no place | words | instead", BadOutput("x")])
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
