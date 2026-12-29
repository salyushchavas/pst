"""A list from a mailbox read whole is read for again, several times at once, by requests that do not see the first answer (askagent._read_alone).
Made-up mailbox, a scripted AI, no cost."""
from __future__ import annotations

import pytest

import fake_ai
from pstviewer import askagent, config
from pstviewer.aitypes import BadOutput
from test_ask_whole import SEARCH, _told, root  # noqa: F401
from test_table_checks import _ask, paid  # noqa: F401

pytestmark = pytest.mark.agent
ASK = "list everybody who got a job"
ONE = {"content": "| Name | Start |\n|---|---|\n| Kenji Sato | 3 March 2025 [#1] |"}
ALL = {"content": "| Name | Start |\n|---|---|\n| Kenji Sato | 3 March 2025 [#1] |\n| Priya Nair | 14 April 2025 [#2] |\n| Omar Haddad | [#4] |"}
KENJI = "#1 | Kenji Sato | YES | you are placed with Contoso | start 3 March 2025 #1"
OMAR = "#4 | Omar Haddad | YES | support for June: $800 | start: not written"


class AI:
    name = model = "scripted"

    def __init__(self, second, *steps):
        self.second, self.replies, self.seconds, self.steps = second, list(steps), [], []

    def chat(self, req):
        if req.system.endswith(askagent._READ_ALONE):
            self.seconds.append(req)
            said = self.second[(len(self.seconds) - 1) % len(self.second)] if isinstance(self.second, list) else self.second
            if isinstance(said, Exception):
                raise said
            return fake_ai.chat_result({"content": said}, req)
        self.steps.append(req)
        return fake_ai.chat_result(self.replies.pop(0), req)


@pytest.fixture(autouse=True)
def twice(monkeypatch):
    monkeypatch.setattr(config, "ASK_READ_AGAIN", 3)


def test_whom_the_first_answer_lacks_is_added_with_empty_cells(root, paid):  # noqa: F811
    ai = AI(f"{KENJI}\n{OMAR}", SEARCH, ONE, ALL)
    _, a = _ask(root, ASK, ai)
    assert "Omar Haddad" in a["text"] and not ai.replies and len(ai.seconds) == 3
    second = ai.seconds[0].user
    assert len({r.user for r in ai.seconds}) == 3 and all("Pizza on Friday" in r.user and "support for June" in r.user for r in ai.seconds)       # each in an order of its own
    assert "YES 3, NO 0" in _told(ai.steps[-1])
    assert len({r.system for r in ai.seconds}) == 3            # each goes about it in a way of its own
    assert "Pizza on Friday" in second and ASK in second and "3 March 2025 [#1]" not in second          # every email, never the first answer
    assert "support for June: $800" in _told(ai.steps[-1]) and "leave those cells empty" in _told(ai.steps[-1])


def test_who_does_not_belong_goes_back(root, paid):  # noqa: F811
    ai = AI(f"{KENJI}\n#2 | Priya Nair | NO | only a list of details | start 14 April 2025", SEARCH, ALL, ONE)
    _, a = _ask(root, ASK, ai)
    assert "Priya Nair" not in a["text"] and not ai.replies


@pytest.mark.parametrize("said", [KENJI, "ONE", "", f"#99 | Rhea Castellan | YES | never shown | none\n{KENJI}", BadOutput("x")])
def test_where_both_agree_or_nothing_usable_came_the_answer_stands(root, paid, said):  # noqa: F811
    ai = AI(said, SEARCH, ONE)
    _, a = _ask(root, ASK, ai)
    assert "Kenji Sato" in a["text"] and not ai.replies and len(ai.seconds) == 3


def test_not_for_a_plain_answer_a_larger_mailbox_or_when_off(root, paid, monkeypatch):  # noqa: F811
    ai = AI(OMAR, SEARCH, {"content": "Kenji Sato starts on 3 March 2025 [#1]."})
    _ask(root, "when does Kenji start?", ai)
    assert not ai.seconds
    for name, value in (("ASK_WHOLE", 0), ("ASK_READ_AGAIN", 0)):
        with monkeypatch.context() as mp:
            mp.setattr(config, name, value)
            ai = AI(OMAR, SEARCH, ONE, ONE)
            _ask(root, ASK, ai)
            assert not ai.seconds


def test_one_reading_that_finds_somebody_is_enough_and_a_failed_one_takes_nothing(root, paid):  # noqa: F811
    ai = AI([KENJI, BadOutput("x"), f"{KENJI}\n{OMAR}"], SEARCH, ONE, ALL)
    _, a = _ask(root, ASK, ai)
    assert "Omar Haddad" in a["text"] and "Omar Haddad | YES 1, NO 0" in _told(ai.steps[-1]) and "Kenji Sato | YES 2, NO 0" in _told(ai.steps[-1])


def test_one_against_two_takes_nobody_off(root, paid):  # noqa: F811
    ai = AI([KENJI, KENJI, "#1 | Kenji Sato | NO | only a notice | none"], SEARCH, ONE)
    _, a = _ask(root, ASK, ai)
    assert "Kenji Sato" in a["text"] and not ai.replies


def test_ten_at_once(root, paid, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ASK_READ_AGAIN", 10)
    ai = AI(KENJI, SEARCH, ONE)
    _ask(root, ASK, ai)
    assert len(ai.seconds) == 10
