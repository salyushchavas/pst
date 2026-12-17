"""The AI's search habits the search box has no meaning for: an order written inside the query ("order:newest")
is the order argument, never a word every email must hold (that found nothing and the answer said "there are no
emails from Marcus Tillery"); any other filter the search box does not know is told back to the AI with the
filters there are, never a silent 0. Synthetic mailbox only; no AI service."""

from __future__ import annotations

import re
from datetime import date

import pytest

from pstviewer import askagent, indexdb, search

TODAY = date(2024, 7, 1)


def _box(session):
    return askagent.Mailbox(indexdb.open_mail(session.dir), askagent.sizes(False, 6500, 1800), today=TODAY)


def _act(tool, **kw):
    return {"tool": tool, "query": None, "order": None, "group_by": None, "ids": [], **kw}


@pytest.mark.parametrize("written, query, order", [
    ('from:"Marcus Tillery" order:newest', 'from:"Marcus Tillery"', "newest"),
    ("from:marcus sort:date", "from:marcus", "newest"),
    ("subject:tracker ORDER:oldest", "subject:tracker", "oldest"),
    ('from:rhea order_by:"latest"', "from:rhea", "newest"),
    ("sortby:asc is:received", "is:received", "oldest"),
])
def test_an_order_written_in_the_query_is_the_order_argument(written, query, order):
    a = askagent._normal({"step": "search", "query": written})
    assert a["query"] == query and a["order"] == order


def test_an_order_the_model_gave_as_the_argument_is_kept():
    a = askagent._normal({"step": "search", "query": "from:marcus order:newest", "order": "oldest"})
    assert a["query"] == "from:marcus" and a["order"] == "oldest"


def test_an_order_word_in_an_emails_query_is_left_out_too():
    a = askagent._normal({"step": "answer", "answer": "x", "emails_query": "from:marcus order:newest"})
    assert a["emails_query"] == "from:marcus"


def test_the_marcus_search_finds_his_emails_newest_first(indexed_small):
    box = _box(indexed_small)
    plain = box.run(_act("count", query='from:"Marcus Tillery"'))
    n = int(re.match(r"Total: ([\d,]+) emails", plain).group(1))
    assert n > 0
    a = askagent._normal({"step": "search", "query": 'from:"Marcus Tillery" order:newest'})
    out = box.run(a)
    days = re.findall(r"^#\d+ \| (\d{4}-\d\d-\d\d)", out, re.M)
    assert days and days == sorted(days, reverse=True), out[:400]


@pytest.mark.parametrize("query", ["from:marcus priority:high", "from:marcus importance:high", "status:open"])
def test_a_filter_the_search_box_does_not_know_is_told_back(indexed_small, query):
    box = _box(indexed_small)
    with pytest.raises(search.SearchError) as e:
        box._where(query)
    msg = str(e.value)
    assert "is not a filter here" in msg and "from:" in msg and "order argument" in msg


@pytest.mark.parametrize("query", ['"https://portal.example.com/x"', "subject:tracker", "from:rhea after:2024-05-01",
                                   "is:received has:attachment", "domain:bluepeak.test", "in:inbox"])
def test_known_filters_and_plain_words_still_work(indexed_small, query):
    box = _box(indexed_small)
    box._where(query)          # no SearchError
