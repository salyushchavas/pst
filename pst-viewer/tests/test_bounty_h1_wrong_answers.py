"""Bug bounty h1: confidently wrong counts and lists from the no-AI mail rules. Each test asserts the TRUTH
(computed with its own SQL on the synthetic mailbox), so each one FAILS while the bug is there.
Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider, never Groq."""
from datetime import date

import pytest

pytest.importorskip("httpx")

from pstviewer import askplan, indexdb, mails  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401  (site is a fixture)

TODAY = date(2024, 7, 1)          # conftest's "today" (a Monday; the mailbox ends on 2024-06-30)
BASE = ("i.parent_item_id IS NULL AND i.dup_of IS NULL AND i.item_type IN ('mail','post','meeting','report')")
OURS = "(i.direction = 'sent' OR i.folder_id IN (SELECT id FROM folders WHERE lower(name) = 'sent items'))"


@pytest.fixture(scope="module")
def conn(indexed_small):
    c = indexdb.open_mail(indexed_small.dir)
    yield c
    c.close()


def _rules(conn, text):
    plan = askplan.quick_route(text, today=TODAY, stats=mails.mailbox_dates(conn))
    assert plan is not None and plan.route == "mails", text
    info = mails.mail_rows(conn, plan)
    return info["count"], mails.headline(info, plan), plan


def _sql(conn, where: str, args=()) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM items i WHERE {BASE} AND {where}", args).fetchone()[0]


def _whole_word(conn, word: str, extra: str = "", args=()) -> int:
    """Emails whose indexed text has this exact word (an FTS phrase, no prefix '*')."""
    return _sql(conn, "i.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)" + extra, (f'"{word}"', *args))


# ------------------------------------------------------------------------------ 1: a word is searched as a prefix
@pytest.mark.parametrize("text,word", [
    ("emails mentioning ben", "ben"),               # "ben"* also finds Benhamou, bench, ...: 47, truth 11
    ("how many emails mention bill", "bill"),        # only "billing" is written: 22, truth 0
    ("emails with the word time", "time"),           # only "timesheet(s)": 15, truth 0
    ("emails mentioning man", "man"),                # "manager": 89, truth 0
    ("emails about sales", "sales"),                 # "salesforce": 10, truth 4
])
def test_a_word_to_find_is_that_word_not_every_word_starting_with_it(conn, text, word):
    n, said, plan = _rules(conn, text)
    truth = _whole_word(conn, word)
    assert n == truth, f"{text!r}: said {said!r}, emails with the word {word!r}: {truth}"


def test_no_one_called_bill_but_22_emails_mention_bill(conn):
    n, said, _ = _rules(conn, "emails from bill")
    truth = _whole_word(conn, "bill", f" AND NOT {OURS}")
    assert n == truth == 0, said      # said: "... 22 emails we received mention “bill”." (they say "billing")


# ------------------------------------------------------------------------------ 2: date words become words to find
@pytest.mark.parametrize("text", [
    "how many emails did selma send in the past six months",
    "how many emails did selma send in the last six months",
    "how many emails did selma send in the past year",
    "did selma email us in the past two weeks",
    "how many emails did we send in the past three months",
    "did we send emails in the past week",
])
def test_past_and_number_words_are_dates_not_words_to_find(conn, text):
    n, said, plan = _rules(conn, text)
    assert plan.extra_terms == [], (plan.extra_terms, said)   # ['past', 'six'], ['three'], ['past'] ...


def test_past_six_months_from_selma_is_not_zero(conn):
    n, said, plan = _rules(conn, "how many emails did selma send in the past six months")
    truth = _sql(conn, f"lower(i.sender_email) = 'selma@larkspurtech.test' AND NOT {OURS} "
                       "AND substr(i.date, 1, 10) BETWEEN ? AND ?", (plan.date_from, plan.date_to))
    assert truth == 16 and n == truth, said   # said: "I found no emails ... that mention “past” and “six”."


# ------------------------------------------------------------------------------ 3: "the last week of <month>"
@pytest.mark.parametrize("text,d1,d2,where", [
    ("emails from selma in the last week of december", "2023-12-25", "2023-12-31",
     "lower(i.sender_email) = 'selma@larkspurtech.test' AND NOT " + OURS),
    ("emails we sent in the last 2 weeks of december", "2023-12-18", "2023-12-31", OURS),
])
def test_last_week_of_a_month_is_the_mailbox_month_not_a_future_one(conn, text, d1, d2, where):
    n, said, plan = _rules(conn, text)
    truth = _sql(conn, where + " AND substr(i.date, 1, 10) BETWEEN ? AND ?", (d1, d2))
    assert truth > 0
    # read as 2024-12-25..2024-12-31 (after today and after the mailbox), so "I found no emails"; "the FINAL week
    # of december" and "the first week of september" are read in 2023
    assert (plan.date_from, plan.date_to) == (d1, d2) and n == truth, said


# ------------------------------------------------------------------------------ 4: a word of many names
def test_emails_from_bench_is_not_bench_partner_01(conn):
    n, said, plan = _rules(conn, "emails from bench")
    kestrel = _sql(conn, f"lower(i.sender_email) = 'bench@kestrelbench.test' AND NOT {OURS}")
    # said: "I found no emails we received from Bench Partner 01 <partner01@benchnet1.test>." (one of 21 bench
    # partners, picked for "bench"), while bench@kestrelbench.test (Kestrel Bench Sales) sent 4
    assert kestrel == 4
    assert "Bench Partner 01" not in said and n != 0, said


def test_emails_to_desk_is_not_one_of_thirty_vendor_desks(conn):
    n, said, plan = _rules(conn, "emails to desk")
    desks = conn.execute("SELECT COUNT(*) FROM ix.people WHERE name LIKE 'Vendor Desk %'").fetchone()[0]
    assert desks == 30
    assert "Vendor Desk 00" not in said, said   # said: "2 emails we sent to Vendor Desk 00 <desk00@...>."


# ------------------------------------------------------------------------------ 5: a word after the name
@pytest.mark.parametrize("text", ["emails from rhea now", "emails from rhea herself", "emails from selma ytd",
                                  "pls show emails from rhea thx", "emails from rhea btw"])
def test_a_word_after_the_name_never_makes_it_no_one(conn, text):
    n, said, plan = _rules(conn, text)
    # said: "No one called rhea now sent or got an email in this mailbox. 0 emails we received mention “rhea now”."
    assert not said.startswith("No one called"), said


# ------------------------------------------------------------------------------ 6: "emails to <owner>"
def test_emails_to_the_owner_are_the_ones_sent_to_her(conn):
    n, said, plan = _rules(conn, "emails to dana")
    truth = _sql(conn, f"NOT {OURS} AND i.id IN (SELECT item_id FROM recipients "
                       "WHERE lower(email) = 'dana@acmetalent.test')")
    # said: "138 emails sent to Dana Whitfield." One of them was sent to jobs@acmetalent.test, not to Dana
    assert n == truth == 137, said


# ------------------------------------------------------------------------------ 7: "the last 3 months" is 90 days
def test_the_last_three_months_starts_on_the_first_of_april(conn):
    n, said, plan = _rules(conn, "how many emails did we send in the last 3 months")
    truth = _sql(conn, f"{OURS} AND substr(i.date, 1, 10) BETWEEN '2024-04-01' AND '2024-07-01'")
    # read as 2024-04-02..2024-07-01 (3 x 30 days), so the email we sent on 2024-04-01 is left out: 21, truth 22.
    # "the last 12 months" starts on 2023-07-07, "the last 6 months" on 2024-01-03, "the last 30 days" is 31 days.
    assert n == truth == 22, said


# ------------------------------------------------------------------------------ 8: a quoted phrase
def test_a_quoted_phrase_is_that_phrase(conn):
    n, said, plan = _rules(conn, 'emails with the phrase "start date"')
    truth = _whole_word(conn, "start date")
    assert n == truth == 5, said      # said: "6 emails that mention “start” and “date”."


# ------------------------------------------------------------------------------ end to end, no AI asked
def _answer(s, text):
    before = len(s.provider.requests)
    aid = s.ask(text).json()["id"]
    a = s.wait(aid)
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        plan = st.plan()
    return a, plan, [r.purpose for r in s.provider.requests[before:]]


@pytest.mark.parametrize("text,truth", [
    ("emails from selma in the last week of december", 1),      # said: "I found no emails ... 2024-12-25 ..."
    ("emails mentioning ben", 11),                               # said: "47 emails that mention “ben”."
    ("emails from rhea now", 21),                                # said: "No one called rhea now ... 0 emails"
])
def test_end_to_end_the_answer_shown_is_wrong_with_no_ai(site, text, truth):
    s = site()
    a, plan, ai = _answer(s, text)
    assert a["state"] == "done" and ai == [], (a["state"], ai)
    assert a["answer"]["count"] == truth, a["answer"]["text"]


def test_end_to_end_past_six_months_searches_for_past_and_six(site):
    s = site()
    a, plan, ai = _answer(s, "how many emails did selma send in the past six months")
    assert a["state"] == "done" and ai == [], (a["state"], ai)
    assert plan.extra_terms == [], a["answer"]["text"]   # ['past', 'six']: "... that mention “past” and “six”."


# ------------------------------------------------------------------------------ 9: "how many of those" drops the filter shown
H = {"X-PSTV": "1"}


def _chat(s, aid, text):
    r = s.post(aid, "/refine", {"text": text, "base_v": s.get(aid)["current_v"], "open": True})
    assert r.status_code == 200, r.text
    return r.json()


def _follow_new(s, aid, text, j):
    body = {"request": j["question"], "shown": text, "from": {"ask": aid, "n": j["n"]}}
    return s.wait(s.c.post(s.url("/asks"), json=body, headers=H).json()["id"])


@pytest.mark.parametrize("narrow,truth", [
    ("only those with attachments", 0),                              # no email of Rhea's has an attachment
    ("remove the ones from r.castellan@bluepeak.test", 16),          # rhea@ only, 2024: 16
])
def test_how_many_of_those_counts_the_list_shown(site, conn, narrow, truth):
    s = site()
    aid = s.ask("emails from rhea").json()["id"]
    assert s.wait(aid)["answer"]["count"] == 21
    assert _chat(s, aid, narrow)["kind"] == "local"
    j = _chat(s, aid, "how many of those are from 2024?")
    b = _follow_new(s, aid, "how many of those are from 2024?", j)
    # said: "18 emails we received from Rhea Castellan (rhea@bluepeak.test, r.castellan@bluepeak.test) in 2024."
    # for "those" = the list on screen ("0 emails in this list now." one message earlier for the first case)
    assert b["answer"]["count"] == truth, b["answer"]["text"]
