"""The second reader (askreview): what it is given, that only a point with the texts' own words counts, and that the first
AI corrects its answer once. Made-up mailbox, scripted AI, no cost."""
from __future__ import annotations

from datetime import date

import pytest

from collect_mailbox import Mailbox
from fake_ai import ScriptedProvider, chat_result
from pstviewer import askagent, askreview, config, indexdb
from pstviewer.aitypes import Refused

pytestmark = pytest.mark.agent

DANA, OMAR = ("Dana Whitfield", "dana@northwind.test"), ("Omar Haddad", "omar@contoso.test")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("review") / "mb")
    i = mb.mail("Service fee", "Contoso will deduct the 4% fee from each invoice. Northwind pays the rest.", sender=OMAR,
                date="2024-03-04T10:00:00Z")
    mb.mail("Lunch", "Pizza on Friday?", sender=DANA, date="2024-03-05T10:00:00Z")
    return mb.build(), i


@pytest.fixture()
def ask(built, monkeypatch):
    monkeypatch.setattr(config, "ASK_REVIEW", True)
    conn = indexdb.open_mail(built[0])

    def go(replies):
        prov = ScriptedProvider(replies)
        q = "Who deducts the 4% fee?"
        final = askagent.run(prov.chat, askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000)), question=q, steps=[],
                             head_text=askagent.head(q, date(2024, 4, 1), "", {}), save=lambda st: None,
                             label=lambda s: None, checkpoint=lambda: None)
        return final, prov.requests
    yield go
    conn.close()


def _r(name, **a):
    return chat_result({"step": name, **a})


def _points(*p):
    return chat_result({"points": [dict(zip(("kind", "says", "should", "quote", "source"), x)) for x in p]})


def _start(i):
    return [_r("search", query="4% fee"), _r("read", ids=[i]), _r("answer", answer=f"Northwind deducts the 4% fee [#{i}].")]


def test_a_mistake_shown_by_the_texts_goes_back_once_and_the_answer_is_corrected(ask, built):
    i = built[1]
    final, reqs = ask([*_start(i), _points(("who", "Northwind deducts", "Contoso deducts it",
                                            "Contoso  will deduct the 4% fee", f"#{i}")),
                       _r("answer", answer=f"Contoso deducts the 4% fee [#{i}].")])
    assert final.text.startswith("Contoso deducts") and "second reader" not in final.text
    check = reqs[3]
    assert check.schema_name == "review" and not check.tools and not check.turns
    assert "Contoso will deduct the 4% fee" in check.user and "Northwind deducts the 4% fee" in check.user
    assert "Pizza" not in check.user and "search" not in check.user.split("The texts:")[0]
    assert "Contoso deducts it" in reqs[4].turns[-1]["content"].rsplit("DATA>>>", 1)[1]
    assert len(reqs) == 5                                   # one check, never a second


def test_a_point_without_the_texts_own_words_changes_nothing(ask, built):
    i = built[1]
    for p in (("who", "Northwind", "Fabrikam deducts it", "Fabrikam deducts the fee", f"#{i}"),      # not in the texts
              ("wrong", "4%", "5%", "4%", f"#{i}"),                                                  # too short to show it
              ("style", "x", "Say it shorter", "Contoso will deduct the 4% fee", f"#{i}")):
        final, reqs = ask([*_start(i), _points(p)])
        assert final.text.startswith("Northwind deducts") and len(reqs) == 4
    final, reqs = ask([*_start(i), _points()])
    assert final.text.startswith("Northwind deducts") and len(reqs) == 4


def test_a_check_that_cannot_be_made_never_costs_the_user_the_answer(ask, built):
    final, reqs = ask([*_start(built[1]), Refused("no")])
    assert final.text.startswith("Northwind deducts") and not final.failed


def test_what_is_checked():
    step = [{"action": {"tool": "read"}, "result": "#1 | x"}]
    assert askreview.worth("It is $60 [#1].", step)
    assert askreview.worth("12 days [[table:a]]", step) and not askreview.worth("Here it is: [[table:sum_1]]", step)
    assert not askreview.worth("Hello, how can I help?", step)
    assert not askreview.worth("12 rows [[table:a]]", [*step, {"action": {"tool": "collect"}, "result": "12 records"}])
    assert not askreview.worth("2 + 2 = 4", []) and not askreview.worth("1" * 7000, step)


def test_a_list_shows_what_was_not_cited_as_a_short_line_and_opened_texts_have_room_first():
    steps = [{"action": {"tool": "search"}, "result": "3 emails match.\n#1 | one | “words”\n#2 | two | “words of two”"},
             {"action": {"tool": "read"}, "result": "#2 | whole text " + "y" * 900},
             {"action": {"tool": "read"}, "result": "#9 | of another matter " + "z" * 900},
             {"action": {"tool": "count"}, "result": "Total: 7 emails."}]
    got = askreview.evidence("Two [#2].", steps)
    assert "words of two" in got and "#1 | one\n" in got and "Total: 7" in got and got.index("whole text") < got.index("Total: 7")
    tight = askreview.evidence("Two [#2].", steps, room=1000)
    assert "whole text" in tight and "another matter" not in tight
