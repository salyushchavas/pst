"""Ask chat, fourth round:
1. a message after a list made without the AI that is no change to it sends the AI the column names only, never
   a row of the list ("which candidates did we submit?"); a change to it ("only vendors") still sends a few rows;
2. "how many?" after a list or a table is the count of the rows shown, with no AI;
3. the Sources list of an answer covers every row, not only the first ones shown.
Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider, never Groq."""
import json

import pytest

pytest.importorskip("httpx")

from pstviewer import prompts, refine  # noqa: E402
from test_ask_api import site  # noqa: E402,F401  (site is a fixture)
from test_ask_chat_fixes3 import _list, _settled, _type  # noqa: E402

RHEA = "rhea@bluepeak.test"


def _sent_rows(s) -> int:
    user = [r for r in s.provider.requests if r.purpose == "refine"][-1].user
    # the sample rows are the only place the people's addresses appear in the request
    return user.count("@")


# ------------------------------------------------------------------- 1: no rows of a list for a non-change
@pytest.mark.parametrize("text", ["which candidates did we submit and at what rates", "what is the weather tomorrow",
                                  "who is the most frequent sender?"])
def test_a_message_that_changes_nothing_sends_no_row_of_the_list(site, text):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    _type(s, aid, text)
    a = _settled(s, aid)
    assert _sent_rows(s) == 0, text
    sent = [e["ai_sent"] for e in a["chat"] if e.get("ai_sent")]
    assert sent and sent[-1]["sent_rows"] == 0


def test_a_change_to_the_list_still_sends_a_few_rows(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    _type(s, aid, "only the vendors")
    a = _settled(s, aid)
    sent = [e["ai_sent"] for e in a["chat"] if e.get("ai_sent")]
    assert sent and 0 < sent[-1]["sent_rows"] <= prompts.MAX_SAMPLE_ROWS


def test_list_change_words():
    assert not refine.list_change("which candidates did we submit and at what rates", [])
    assert not refine.list_change("who is the most frequent sender?", [])
    for text in ("only vendors", "remove ben", "now the ones from 2024", "sort by company", "everyone but acme"):
        assert refine.list_change(text, []), text


# ------------------------------------------------------------------------------- 2: "how many?" counted here
@pytest.mark.parametrize("text", ["how many?", "How many are there", "count them", "and how many?"])
def test_how_many_after_a_list_is_counted_with_no_ai(site, text):
    s = site()
    aid = _list(s, f"list all emails we sent to {RHEA}")
    total = s.table(aid, tab="answer", offset=0, limit=1)["total"]
    r = _type(s, aid, text)
    assert r["kind"] == "said" and r["reply"] == f"{total:,} emails in this list now."
    assert not [x for x in s.provider.requests if x.purpose == "refine"]


def test_how_many_after_a_filter_counts_what_is_shown(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    _type(s, aid, "only people from bluepeak")
    shown = s.table(aid, tab="answer", offset=0, limit=1)["total"]
    r = _type(s, aid, "how many?")
    assert r["reply"].startswith(f"{shown:,} ")
    assert r["reply"].endswith(("people in this list now.", "person in this list now."))


def test_a_how_many_question_of_its_own_is_not_a_count_of_the_list(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    r = _type(s, aid, "how many emails did we send to rhea")
    assert r["kind"] != "said"


# ---------------------------------------------------------------------------- 3: Sources of every row
def test_the_sources_cover_every_row_not_only_the_first(site):
    s = site()
    aid = _list(s, f"list all emails we sent to {RHEA}")
    total = s.table(aid, tab="answer", offset=0, limit=1)["total"]
    assert total > 10
    r = s.c.get(s.url(f"/asks/{aid}/sources"))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["total"] == total and d["rows"] == total and len(d["sources"]) == total
    dates = [x["date"] for x in d["sources"]]
    assert dates == sorted(dates, reverse=True)
    assert all(set(x) == {"item_id", "date", "sender", "subject"} for x in d["sources"])
