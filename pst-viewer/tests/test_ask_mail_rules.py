"""First questions for a list of emails, answered without the AI only when every word of them is understood: one
person, the direction, the dates and the words to find, with list and count words around them. Anything else
("except", "with attachments", "most", a second person, a date the rules do not read exactly) is for PLAN.
Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider, never Groq."""
from datetime import date

import pytest

from pstviewer import askplan

TODAY = date(2026, 12, 12)
STATS = {"date_from": "2023-06-01", "date_to": "2024-06-30"}
RHEA = "rhea@bluepeak.test"


def _read(text: str) -> tuple:
    p = askplan.quick_route(text, today=TODAY, stats=STATS)
    assert p is not None and p.route == "mails", text
    return p.person, p.direction, p.date_from, p.date_to, p.extra_terms


def _not_read(text: str) -> None:
    assert askplan.mails_request(text) is None, text
    p = askplan.quick_route(text, today=TODAY, stats=STATS)
    assert p is None or p.route != "mails", text


# ---------------------------------------------------------------------------------------------- 1: sent to us
@pytest.mark.parametrize("text,want", [
    ("list emails sent to me", (None, "received", None, None, [])),
    ("list emails sent to me from rhea", ("rhea", "received", None, None, [])),
    ("list emails sent to us by rhea", ("rhea", "received", None, None, [])),
    (f"list all emails sent to us by {RHEA}", (RHEA, "received", None, None, [])),
    ("list all emails that were sent to us", (None, "received", None, None, [])),
    ("emails to us from rhea", ("rhea", "received", None, None, [])),
    ("list emails we sent to rhea and send them to me", ("rhea", "sent", None, None, [])),
])
def test_sent_to_us_is_what_we_received(text, want):
    assert _read(text) == want


# ---------------------------------------------------------------------------------------------- 3: we sent rhea
@pytest.mark.parametrize("text,want", [
    ("how many emails have we sent rhea", ("rhea", "sent", None, None, [])),
    ("how many emails did we send rhea", ("rhea", "sent", None, None, [])),
    ("list emails we sent rhea in march 2024", ("rhea", "sent", "2024-03-01", "2024-03-31", [])),
])
def test_we_sent_someone_keeps_the_person(text, want):
    # read with the mailbox's people (mails.is_known): from the text alone "rhea" here reads like "invoice" in
    # "how many emails did we send invoice", which PLAN reads
    p = askplan.quick_route(text, today=TODAY, stats=STATS, known=lambda n: n.casefold() == "rhea")
    assert p is not None and p.route == "mails", text
    assert (p.person, p.direction, p.date_from, p.date_to, p.extra_terms) == want
    _not_read(text)


@pytest.mark.parametrize("text", ["list emails we sent out to rhea", "list emails we sent over to rhea"])
def test_a_word_after_sent_is_not_a_person(text):
    assert _read(text)[:2] == ("rhea", "sent")


# ---------------------------------------------------------------------------------------------- 4: two-ended ranges
@pytest.mark.parametrize("text,want", [
    ("list emails from rhea from dec 2023 to feb 2024", ("2023-12-01", "2024-02-29")),
    ("list emails from rhea between dec 2023 and feb 2024", ("2023-12-01", "2024-02-29")),
    ("list emails from rhea from march 2024 to may 2024", ("2024-03-01", "2024-05-31")),
    ("list emails from rhea from 2024-03-01 to 2024-03-15", ("2024-03-01", "2024-03-15")),
    ("list emails from rhea march-may 2024", ("2024-03-01", "2024-05-31")),
    ("list emails from rhea between 2023 and 2024", ("2023-01-01", "2024-12-31")),
])
def test_a_range_with_years_is_read_at_both_ends(text, want):
    assert _read(text) == ("rhea", "received", *want, [])


@pytest.mark.parametrize("text,want", [
    ("Java placements from dec 2023 to feb 2024", (date(2023, 12, 1), date(2024, 2, 29))),
    ("Java placements between dec 2023 and feb 2024", (date(2023, 12, 1), date(2024, 2, 29))),
    ("interviews from 2024-03-01 to 2024-03-15", (date(2024, 3, 1), date(2024, 3, 15))),
    ("emails from rhea before march 2024", (None, date(2024, 2, 29))),
])
def test_the_rules_read_a_range_with_years_at_both_ends(text, want):
    assert askplan.rule_dates(text, TODAY, STATS) == want


# ---------------------------------------------------------------------------------------------- 5: a day, a quarter
@pytest.mark.parametrize("text,want", [
    (f"list emails we sent to {RHEA} on march 5 2024", (RHEA, "sent", "2024-03-05", "2024-03-05", [])),
    ("list emails from ben in q1 2024", ("ben", "received", "2024-01-01", "2024-03-31", [])),
    ("list emails from rhea on 2024-03-05", ("rhea", "received", "2024-03-05", "2024-03-05", [])),
    ("list emails from rhea on 5 march 2024", ("rhea", "received", "2024-03-05", "2024-03-05", [])),
    ("list emails from rhea on 03/25/2024", ("rhea", "received", "2024-03-25", "2024-03-25", [])),
    ("list emails from rhea between march 1 and march 15 2024", ("rhea", "received", "2024-03-01", "2024-03-15", [])),
    ("list messages from selma in the first half of 2024", ("selma", "received", "2024-01-01", "2024-06-30", [])),
    ("list emails from selma in the second quarter of 2024", ("selma", "received", "2024-04-01", "2024-06-30", [])),
])
def test_a_day_or_part_of_a_year_is_read_exactly(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", [
    "list emails from rhea on 03/05/2024",              # the 3rd of May or the 5th of March
    "list emails from rhea in mid-march 2024", "list emails from rhea early march 2024",
    "list emails from rhea in the last quarter", "list emails from rhea from march 2024",
    "list emails from rhea in fy24", "list emails from rhea in 2024 and 2023",
])
def test_a_date_the_rules_do_not_read_exactly_is_for_the_ai(text):
    _not_read(text)


@pytest.mark.parametrize("text,want", [
    ("Java placements on march 5 2024", (date(2024, 3, 5), date(2024, 3, 5))),
    ("Java placements in q1 2024", (date(2024, 1, 1), date(2024, 3, 31))),
    ("Java placements in the first half of 2024", (date(2024, 1, 1), date(2024, 6, 30))),
])
def test_the_rules_read_a_day_or_part_of_a_year(text, want):
    assert askplan.rule_dates(text, TODAY, STATS) == want


# ---------------------------------------------------------------------------------------------- 6: relative dates
@pytest.mark.parametrize("text,want", [
    (f"list emails we sent to {RHEA} in the last 2 weeks of march 2024", ("2024-03-18", "2024-03-31")),
    (f"list emails we sent to {RHEA} in the last 3 days of march 2024", ("2024-03-29", "2024-03-31")),
    (f"list emails we sent to {RHEA} in the first 2 weeks of march 2024", ("2024-03-01", "2024-03-14")),
])
def test_the_last_weeks_of_a_month_are_that_months(text, want):
    assert _read(text) == (RHEA, "sent", *want, [])


@pytest.mark.parametrize("text,want", [
    ("list emails from rhea since last year", ("2023-01-01", None)),       # the mailbox ends in 2024
    ("list emails from rhea before last year", (None, "2022-12-31")),
    ("list emails from rhea until last month", (None, "2026-11-30")),
    ("list emails from rhea since last month", ("2026-11-01", None)),
    ("list emails from rhea in the past week", ("2026-12-05", "2026-12-12")),
])
def test_since_before_and_until_open_a_relative_date(text, want):
    assert _read(text) == ("rhea", "received", *want, [])


def test_relative_dates_of_a_month_are_not_counted_from_today():
    assert askplan.relative_dates("the last 2 weeks of march", TODAY) == (None, None)
    assert askplan.relative_dates("until last month", TODAY) == (None, date(2026, 11, 30))
    assert askplan.relative_dates("the past week", TODAY) == (date(2026, 12, 5), TODAY)
    assert askplan.rule_dates("and the last 2 weeks of april?", TODAY, STATS) == (date(2024, 4, 17), date(2024, 4, 30))
    assert askplan.rule_dates("emails from rhea since last year", TODAY, STATS) == (date(2023, 1, 1), None)
    assert askplan.rule_dates("emails from rhea before last year", TODAY, STATS) == (None, date(2022, 12, 31))


# ---------------------------------------------------------------------------------------------- 7, 14: filters
@pytest.mark.parametrize("text", [
    "show all emails with attachments", "list emails with attachments", "list emails from my manager",
    "list emails from the client", "list emails from last friday", "list emails from monday",
    "list all emails except from ben", "list all emails not from ben", "list emails other than from ben",
    "show me unread emails", "list emails with invoice in the subject", "list flagged emails from rhea",
    "list emails about invoices without attachments", "emails from rhea besides the invoices",
    "list emails we replied to", "emails about the contract", "list emails about invoices or payments",
])
def test_a_filter_the_list_cannot_make_is_for_the_ai(text):
    _not_read(text)


@pytest.mark.parametrize("text,want", [
    ("emails we got that mention invoice", (None, "received", None, None, ["invoice"])),
    ("list emails from rhea that mention the invoice", ("rhea", "received", None, None, ["invoice"])),
    ("list the past week's emails", (None, "any", "2026-12-05", "2026-12-12", [])),
    ("list emails from the past week", (None, "any", "2026-12-05", "2026-12-12", [])),
])
def test_words_and_dates_the_rules_read(text, want):
    assert _read(text) == want


# ---------------------------------------------------------------------------------------------- 8: two people
@pytest.mark.parametrize("text", [
    "list emails to ben and selma", "list emails to rhea from selma", "list emails from rhea or selma",
    "list emails between rhea and selma", f"list emails from {RHEA} to selma",
])
def test_a_second_person_is_for_the_ai(text):
    _not_read(text)


# ---------------------------------------------------------------------------------------------- 13: names and words
def test_with_a_word_is_not_a_person():
    _not_read("list emails with invoices")


@pytest.mark.parametrize("text", ["except ben", "not from ben", "without ben", "the first from ben",
                                  "older ones from ben", "mine from ben"])
def test_words_that_end_a_name_are_not_passed_over_after_a_list(text):
    # the words that end a name in a first question ("from rhea except march") change what a follow-up asks:
    # "except ben" after a list is never Ben's emails
    before = askplan.quick_route(f"list all emails we sent to {RHEA} in march 2024", today=TODAY, stats=STATS)
    p = askplan.mails_follow_up(text, before, today=TODAY, stats={}, known=lambda n: n.casefold() == "ben")
    assert p is None or p.person != "ben", text


# ---------------------------------------------------------------------------------------------- 17: ranking
@pytest.mark.parametrize("text", [
    "who did we email most?", "which vendor did we email most", "who have we emailed recently?",
    "who did we email the most?", "top 5 people we emailed", "how often did we email rhea",
    "list the latest email from rhea", "who emailed us in march 2024",
])
def test_a_ranking_question_is_for_the_ai(text):
    _not_read(text)


# ---------------------------------------------------------------------------------------------- still read at once
@pytest.mark.parametrize("text,want", [
    (f"how many mails we sent to {RHEA}, list them and make a pdf", (RHEA, "sent", None, None, [])),
    (f"how many emails did we send to {RHEA}? list them", (RHEA, "sent", None, None, [])),
    ("List all emails we received from Rhea Castellan <rhea@bluepeak.test> from 2024-03-01 to 2024-03-31 "
     "that mention “invoice”", (RHEA, "received", "2024-03-01", "2024-03-31", ["invoice"])),
    ("emails from rhea newest first", ("rhea", "received", None, None, [])),
    ("did we ever email Selma?", ("Selma", "sent", None, None, [])),
    ("how many times did we email selma in 2024", ("selma", "sent", "2024-01-01", "2024-12-31", [])),
    ("list all emails", (None, "any", None, None, [])),
    ("emails from Rhea Castellan in may 2024", ("Rhea Castellan", "received", "2024-05-01", "2024-05-31", [])),
    ("emails with Selma since march 2024", ("Selma", "any", "2024-03-01", None, [])),
    ("did rhea send us anything in march 2024", ("rhea", "received", "2024-03-01", "2024-03-31", [])),
    ("list emails to rhea and from rhea", None),
])
def test_a_question_every_word_of_which_is_understood_is_read_at_once(text, want):
    if want is None:
        _not_read(text)
    else:
        assert _read(text) == want


# "now" opening a message typed after an answer starts a new question; anywhere else it is a date PLAN reads
@pytest.mark.parametrize("text,want", [
    ("now emails from ben", ("ben", "received", None, None, [])),
    ("ok, now emails to selma", ("selma", "sent", None, None, [])),
    ("emails from ben until now", None),
    ("emails from rhea from 2023 to now", None),
    ("how many emails do we have now", None),
])
def test_now_opening_a_message_is_understood(text, want):
    if want is None:
        _not_read(text)
    else:
        assert _read(text) == want


def test_the_rules_fallback_does_not_list_emails_it_did_not_understand():
    # PLAN failed twice: a list of Ben's emails for "except from ben" would be the opposite of what was asked
    plan = askplan.rules_plan("list all emails except from ben", TODAY, STATS)
    assert plan.route != "mails"
    assert askplan.rules_plan("how many emails did dana send?", TODAY, STATS).route == "mails"


# ---------------------------------------------------------------------------------------------- end to end
pytest.importorskip("httpx")

from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401  (site is a fixture)


def _answer(s, text) -> tuple[dict, list[str]]:
    before = len(s.provider.requests)
    aid = s.ask(text).json()["id"]
    a = s.wait(aid)
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        plan = st.plan()
    return {"a": a, "plan": plan}, [r.purpose for r in s.provider.requests[before:]]


@pytest.mark.parametrize("text,start", [
    ("list emails sent to me from rhea", "21 emails we received from"),
    ("list emails we sent rhea in march 2024", "2 emails we sent to"),
    ("list emails from rhea from dec 2023 to feb 2024", "9 emails we received from"),
])
@pytest.mark.in_depth
def test_a_list_of_emails_without_ai_is_the_one_asked(site, text, start):
    s = site()
    got, ai = _answer(s, text)
    assert got["a"]["state"] == "done" and got["a"]["answer"]["text"].startswith(start), got["a"]["answer"]
    assert RHEA in got["a"]["answer"]["text"] and ai == []


@pytest.mark.parametrize("text", ["list all emails except from ben", "list emails with attachments",
                                  "who did we email most?", "list emails to ben and selma"])
@pytest.mark.planned
def test_a_question_the_rules_do_not_understand_goes_to_plan(site, text):
    s = site()
    got, ai = _answer(s, text)
    assert ai[:1] == ["plan"], ai
    assert got["plan"].source != "quick"
