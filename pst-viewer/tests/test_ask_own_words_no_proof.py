"""An earlier answer is the AI's own words: brought back by the memory brief, recall or fetch it proves nothing it says. A query run again
says what it said the first time. Made-up mailbox, no AI, no cost."""
from __future__ import annotations

from datetime import date

import pytest

from pstviewer import askagent, askwork, mask

from collect_mailbox import sheet
from test_ask_sql_totals import APRIL, MAY, SUM, _sql, _work

INVENTED = "Contoso pays 9,417 a month, and ₹48,250 is outstanding."


class _Box:
    ids: set = set()
    opened: list = []
    texts: list = []
    _row_items: set = set()


@pytest.fixture
def work(tmp_path):
    w = _work(tmp_path, [("Rates.xlsx", sheet("Main", [["Client", "Rate"], ["Contoso", 60], ["Bluepeak", 75]]))])
    w.add_turn("user", "What does Contoso pay?")
    w.add_turn("assistant", INVENTED)
    return w


def test_what_it_said_before_proves_nothing(work):
    q = "how much is outstanding for Contoso?"
    brief = askwork.brief_text(work.session_dir, work.chat, q, mask.Masker().mask)
    assert "48,250" in brief and "own earlier words" in brief
    given = askagent._given_words(askagent.head(q, date(2026, 12, 24), "dana@fabrikam.test", {"n_items": 1}, "", "", views="V", brief=brief))
    assert "48,250" not in given and "What does Contoso pay?" in given
    told = work.run("recall", {"query": "Contoso outstanding"})
    step = {"action": {"tool": "recall", "args": {"query": "Contoso outstanding"}}, "result": told}
    assert "48,250" in told and "48,250" not in askagent._evidence(step)
    assert askagent.prose_numbers(INVENTED, [askagent._evidence(step), given])["numbers_not_in_results"] == 2
    assert "Nothing was looked up" in askagent._look_first_or_again([step], _Box, INVENTED, False, q)


def test_fetch_of_an_answer_too(work):
    told = work.run("fetch", {"ids": ["turn:2"]})
    assert "48,250" in told and askagent._evidence({"action": {"tool": "fetch", "args": {"ids": ["turn:2"]}}, "result": told}) == ""


def test_a_saved_result_is_a_source(work):
    step = {"action": {"tool": "recall", "args": {}}, "result": "result:invoices: result set invoices: 4 rows"}
    assert askagent._reads_for_itself([step]) and askagent._reads_for_itself([{"action": {"tool": "sql"}, "result": "1"}])


@pytest.mark.parametrize("said,again", [("hi", False), ("thank you", False), ("contoso rate?", True), ("invoice 4471", True)])
def test_a_short_question_is_a_question(said, again):
    assert bool(askagent._look_first_or_again([], _Box, "It is 75.", False, said)) is again


def test_a_query_run_again_says_what_it_said(tmp_path):
    w = _work(tmp_path, [APRIL, MAY])
    _, first = _sql(w, SUM)
    out, again = _sql(w, SUM)
    assert "is reused" in out and "62,500 (here 44,500)" in first and "62,500 (here 44,500)" in again


def test_a_query_about_today_is_run_again_the_next_day_or_in_another_zone(tmp_path):
    w = _work(tmp_path, [APRIL])
    for q, stays in (("SELECT date('now') AS d, count(*) AS n FROM emails", False), ("SELECT count(*) AS n FROM emails", True)):
        w.today, w.tz_min = date(2026, 12, 1), 0
        _sql(w, q)
        assert "is reused" in _sql(w, q)[0]
        w.today = date(2026, 12, 2)
        assert ("is reused" in _sql(w, q)[0]) is stays
        w.tz_min = -300
        assert "is reused" not in _sql(w, q)[0]
