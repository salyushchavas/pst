"""The no-AI rules for lists of emails, second round: a question the strict rules decline goes to PLAN (never to
the address's person timeline), a message typed after a list goes to the AI whenever a date, "except", "unread",
"she sent to selma" or a word of longer names is in it, and words that say when or how ("yet", "so far", "as a
pdf") never become a person or a word to find. What the rules read exactly is still answered with no AI.
Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider, never Groq."""
from datetime import date

import re

import pytest

from pstviewer import askplan

TODAY = date(2026, 12, 12)
STATS = {"date_from": "2023-06-01", "date_to": "2024-06-30"}
RHEA = "rhea@bluepeak.test"
SELMA = "selma@larkspurtech.test"
BEN = "ben@contosohealth.test"


def _read(text: str, known=None) -> tuple:
    p = askplan.quick_route(text, today=TODAY, stats=STATS, known=known)
    assert p is not None and p.route == "mails", text
    return p.person, p.direction, p.date_from, p.date_to, p.extra_terms


def _not_read(text: str) -> None:
    """Neither a list of emails nor anything else the rules build: PLAN reads it."""
    assert askplan.mails_request(text) is None, text
    assert askplan.quick_route(text, today=TODAY, stats=STATS) is None, text


def _known(name: str) -> bool | None:
    # mails.is_known: True someone here, False no one, None a word of longer names ("bench", "sales")
    return {"ben": True, "selma": True, "rhea": True, "bluepeak": True, "bench": None, "sales": None,
            "tech": None}.get(name.casefold(), False)


def _march():
    return askplan.quick_route(f"list all emails we sent to {RHEA} in march 2024", today=TODAY, stats=STATS)


def _follow(text: str, before=None, stats=None):
    p = askplan.mails_follow_up(text, before or _march(), today=TODAY, stats=STATS if stats is None else stats,
                                known=_known)
    return p and (p.person, p.direction, p.date_from, p.date_to, p.extra_terms)


# ---------------------------------------------------------------------------------------------- read with no AI
@pytest.mark.parametrize("text,route", [
    (f"list all emails we sent to {RHEA}", "mails"), ("how many emails from Rhea in 2024", "mails"),
    ("emails to selma last month", "mails"), ("everyone in this mailbox", "directory"),
    ("list all contacts", "directory"), ("all vendors with email and phone", "directory"),
])
def test_what_the_rules_read_exactly_needs_no_ai(text, route):
    p = askplan.quick_route(text, today=TODAY, stats=STATS)
    assert p is not None and p.route == route, text


# ---------------------------------------------------------------------------------------------- 1: no timeline
@pytest.mark.parametrize("text", [
    f"emails to {RHEA} from 2023", f"emails from {RHEA} from 2023", f"first email from {RHEA}",
    f"latest email from {RHEA}", f"unread emails from {RHEA}", f"emails from {RHEA} not about invoices",
    f"emails from {RHEA} about the contract that were not answered",
    f"emails from {RHEA} about obligations in the subject", f"emails from {RHEA} about invoices with attachments",
    f"replies from {BEN}",
])
def test_an_email_question_with_an_address_the_rules_decline_is_for_plan(text):
    _not_read(text)


def test_emails_an_address_sent_are_the_ones_from_it():
    assert _read(f"emails {RHEA} sent about the invoice") == (RHEA, "received", None, None, ["invoice"])


@pytest.mark.parametrize("text", [f"who is {RHEA}", f"tell me about {RHEA}", RHEA, f"What do we know about {RHEA}",
                                  f"history with {RHEA}"])
def test_a_question_about_the_person_at_an_address_is_still_their_timeline(text):
    p = askplan.quick_route(text, today=TODAY, stats=STATS)
    assert p is not None and p.route == "person" and p.person == RHEA


# ---------------------------------------------------------------------------------------------- 4: trailing date
@pytest.mark.parametrize("text,want", [
    ("emails from Rhea about the invoice yesterday", ("Rhea", "received", "2026-12-11", "2026-12-11", ["invoice"])),
    ("emails from Rhea about the invoice today", ("Rhea", "received", "2026-12-12", "2026-12-12", ["invoice"])),
    (f"emails from {RHEA} about the invoice yesterday", (RHEA, "received", "2026-12-11", "2026-12-11", ["invoice"])),
    ("emails from Rhea about the invoice last week", ("Rhea", "received", "2026-11-30", "2026-12-06", ["invoice"])),
])
def test_a_date_after_the_words_to_find_says_when(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", ["emails from Rhea about the 2023 audit", "emails from Rhea about the invoice for march",
                                  "emails from rhea about march invoices"])
def test_a_date_in_the_words_to_find_is_for_plan(text):
    _not_read(text)


# ---------------------------------------------------------------------------------------------- 6: yet, back
@pytest.mark.parametrize("text", [
    "did ben send the invoice yet", "did ben send the invoice already", "did rhea send the contract back",
    "did ben still send the invoice", "did ben send the invoice again", "emails from rhea about the invoice total",
])
def test_a_word_that_is_not_one_to_find_is_never_searched_for(text):
    _not_read(text)
    assert all(w not in (askplan._mail_reading(text) or {}).get("terms", []) for w in ("yet", "already", "back"))


def test_did_ben_send_the_invoice_is_still_read():
    assert _read("did ben send the invoice") == ("ben", "received", None, None, ["invoice"])
    assert _read("did ben send any emails in march 2024") == ("ben", "received", "2024-03-01", "2024-03-31", [])
    assert _read("did ben send the invoice and list them") == ("ben", "received", None, None, ["invoice"])
    assert _read("emails from rhea about the invoice as a pdf") == ("rhea", "received", None, None, ["invoice"])


# ---------------------------------------------------------------------------------------------- 13: so far, as a pdf
@pytest.mark.parametrize("text", [
    "how many emails have we sent so far", "how many emails have we sent overall",
    "how many emails have we sent altogether", "how many emails did we send ever", "emails we sent as a pdf",
    "emails we sent into excel", "how many emails have we sent too", "how many emails have we sent also",
    "emails we sent pls",
])
def test_a_word_after_we_sent_is_not_a_person(text):
    assert _read(text) == (None, "sent", None, None, [])


@pytest.mark.parametrize("text", ["emails we sent back", "emails we sent again", "emails we sent once",
                                  "emails we sent twice"])
def test_we_sent_with_a_word_the_rules_do_not_read_is_for_plan(text):
    _not_read(text)


def test_a_name_ends_before_a_list_word():
    assert _read("how many emails have we sent rhea so far", _known) == ("rhea", "sent", None, None, [])
    assert _read("emails to rhea so far") == ("rhea", "sent", None, None, [])


# ---------------------------------------------------------------------------------------------- 14: to myself
@pytest.mark.parametrize("text", ["emails I sent to myself", "emails we sent to ourselves", "emails i sent to me",
                                  "emails we sent ourselves"])
def test_ours_and_theirs_at_once_is_for_plan(text):
    _not_read(text)


# ---------------------------------------------------------------------------------------------- 11: both ways
@pytest.mark.parametrize("text,want", [
    ("all emails to/from rhea", ("rhea", "any", None, None, [])),
    ("emails from/to rhea", ("rhea", "any", None, None, [])),
    ("emails to & from rhea", ("rhea", "any", None, None, [])),
    ("emails we got and sent", (None, "any", None, None, [])),
    ("how many did we send and receive", (None, "any", None, None, [])),
    ("emails we sent plus received", (None, "any", None, None, [])),
])
def test_both_ways_said_in_other_words_is_both_ways(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", ["emails from everyone except rhea", "emails to all vendors"])
def test_a_question_for_emails_is_never_the_list_of_everyone(text):
    _not_read(text)


# ---------------------------------------------------------------------------------------------- 17: the answer above
@pytest.mark.parametrize("text", ["emails from ben in it", "emails from ben on that",
                                  "emails from ben about the same thing", f"emails from {SELMA} about it",
                                  "how many emails did ben send about it?", "list emails we sent to them"])
def test_a_question_pointing_at_the_answer_above_is_not_read_by_the_rules(text):
    _not_read(text)


def test_this_mailbox_is_not_the_answer_above():
    assert _read("emails from ben in this mailbox") == ("ben", "received", None, None, [])
    assert _read("emails from ben in this month")[2:4] == ("2026-12-01", "2026-12-12")


# ---------------------------------------------------------------------------------------------- 8: month of a year
@pytest.mark.parametrize("text,want", [
    ("and april last year", ("2023-04-01", "2023-04-30")), ("and march last year", ("2023-03-01", "2023-03-31")),
    ("and in march last year", ("2023-03-01", "2023-03-31")),
])
def test_a_month_of_last_year_after_a_list_is_that_month(text, want):
    assert _follow(text) == (RHEA, "sent", *want, [])


def test_the_rules_read_a_month_of_last_year_as_that_month():
    assert askplan.rule_dates("java placements april last year", TODAY, STATS) == (date(2023, 4, 1), date(2023, 4, 30))
    assert askplan.rule_dates("java placements march this year", TODAY, STATS) == (date(2024, 3, 1), date(2024, 3, 31))


# ---------------------------------------------------------------------------------------------- 7: dates not read
@pytest.mark.parametrize("text", ["and in april and may", "and in april or may", "and in april and may 2024",
                                  "and on or after april 5", "and 2023 too", "the week after", "and may"])
def test_a_follow_up_date_the_rules_do_not_read_exactly_is_for_the_ai(text):
    assert _follow(text) is None


@pytest.mark.parametrize("text,want", [
    ("and in may", ("2024-05-01", "2024-05-31")), ("and in 2023?", ("2023-01-01", "2023-12-31")),
    ("before june", ("2024-03-01", "2024-05-31")), ("the following month", ("2024-04-01", "2024-04-30")),
])
def test_a_follow_up_date_read_exactly_changes_the_list(text, want):
    assert _follow(text) == (RHEA, "sent", *want, [])


def test_a_month_on_its_own_is_in_the_lists_year():
    before = askplan.quick_route(f"list all emails we sent to {RHEA} in 2023", today=TODAY, stats=STATS)
    assert _follow("and march?", before) == (RHEA, "sent", "2023-03-01", "2023-03-31", [])


# ---------------------------------------------------------------------------------------------- 9: between two others
@pytest.mark.parametrize("text", ["and what ben sent her", "and the ones selma sent her",
                                  "and the ones she sent to selma", "emails she sent to ben", "the ones she sent them",
                                  "the ones ben sent to her"])
def test_two_others_after_a_list_of_someones_emails_are_for_the_ai(text):
    before = askplan.quick_route("list emails from rhea", today=TODAY, stats=STATS)
    assert _follow(text, before) is None


def test_the_ones_we_sent_her_are_ours():
    before = askplan.quick_route("list emails from rhea", today=TODAY, stats=STATS)
    assert _follow("and the ones we sent her", before) == ("rhea", "sent", None, None, [])


# ---------------------------------------------------------------------------------------------- 10: from the team
def test_from_the_team_is_from_them():
    assert _follow("and from the bluepeak team") == ("bluepeak", "received", "2024-03-01", "2024-03-31", [])


@pytest.mark.parametrize("text", ["and from anyone but rhea", "everything but ben", "and from everyone else",
                                  "and to all vendors", "from my manager", "and this one"])
def test_some_left_out_or_a_word_that_names_no_one_is_for_the_ai(text):
    assert _follow(text) is None


# ---------------------------------------------------------------------------------------------- 11: attributes
@pytest.mark.parametrize("text", ["only unread ones", "only the flagged ones", "the important ones",
                                  "with attachments", "and selma too", "also from ben", "plus selma",
                                  "and to selma as well"])
def test_what_the_header_list_does_not_hold_or_more_added_is_for_the_ai(text):
    assert _follow(text) is None


# ---------------------------------------------------------------------------------------------- 17: in it, about it
@pytest.mark.parametrize("text", ["the ones in it", "and emails from ben in it", "emails from ben about the same thing",
                                  "and about it", "about the invoice yet", "about the invoice for ben",
                                  "who did ben email"])
def test_a_follow_up_the_rules_do_not_read_in_full_is_for_the_ai(text):
    assert _follow(text) is None


@pytest.mark.parametrize("text,want", [
    ("and about the invoice", (RHEA, "sent", "2024-03-01", "2024-03-31", ["invoice"])),
    ("who wrote to us about the invoice?", (RHEA, "received", "2024-03-01", "2024-03-31", ["invoice"])),
    ("with ben", ("ben", "any", "2024-03-01", "2024-03-31", [])),
    (f"and with {SELMA}", (SELMA, "any", "2024-03-01", "2024-03-31", [])),
    ("and to/from selma", ("selma", "any", "2024-03-01", "2024-03-31", [])),
    (f"and the ones we sent to {SELMA} that mention invoice", (SELMA, "sent", "2024-03-01", "2024-03-31",
                                                                ["invoice"])),
])
def test_a_follow_up_read_in_full_still_changes_the_list(text, want):
    assert _follow(text) == want


# ---------------------------------------------------------------------------------------------- 5: bench
@pytest.mark.parametrize("text", ["the bench ones", "with sales", "the tech ones"])
def test_a_word_of_longer_names_is_for_the_ai(text):
    assert _follow(text) is None


# ============================================================================================== third round
def _year_2024():
    return askplan.quick_route("how many emails from Rhea in 2024", today=TODAY, stats=STATS)


# ---------------------------------------------------------------------------------------------- 13: we sent <word>
@pytest.mark.parametrize("text,word", [
    ("emails we sent earlier", "earlier"), ("how many emails have we sent internally", "internally"),
    ("emails we sent via outlook", "via"), ("emails we sent weekly", "weekly"), ("emails we sent late", "late"),
    ("emails we sent externally", "externally"), ("emails we sent previously", "previously"),
    ("emails we sent later", "later"), ("emails we sent daily", "daily"), ("emails we sent monthly", "monthly"),
    ("emails we sent overseas", "overseas"), ("emails we sent abroad", "abroad"),
    ("emails we sent offshore", "offshore"), ("emails we sent to overseas clients", "overseas"),
    ("emails we sent wrongly", "wrongly"), ("emails I sent personally", "personally"),
    ("emails we sent invoices", "invoices"), ("emails from rhea quickly", "quickly"), ("emails from rhea asap", "asap"),
    ("emails from rhea urgently", "urgently"), ("emails to selma later", "later"),
])
def test_a_word_that_says_when_or_how_is_never_a_person(text, word):
    found = askplan._mail_reading(text)
    assert found is not None and word not in (found["person"] or "").lower().split(), found
    _not_read(text)                      # PLAN reads it, never "No one called earlier was found"


@pytest.mark.parametrize("text,want", [
    ("how many have we sent rhea", ("rhea", "sent", None, None, [])),
    ("how many times have we emailed rhea", ("rhea", "sent", None, None, [])),
    ("emails we sent Kelly", ("Kelly", "sent", None, None, [])),
    ("emails from Rhea Kelly", ("Rhea Kelly", "received", None, None, [])),
    ("emails we sent to rhea", ("rhea", "sent", None, None, [])),
])
def test_a_name_after_we_sent_is_still_read(text, want):
    assert _read(text, _known) == want          # "how many have we sent rhea": Rhea is someone in this mailbox


# ---------------------------------------------------------------------------------------------- 6: one thing sent
@pytest.mark.parametrize("text", [
    "did ben send the invoice on time", "did ben send the invoice quickly", "did ben send the invoice correctly",
    "did ben send the invoice properly", "did ben send the invoice for march", "did ben send the 2023 invoice",
    "how many emails did we send to rhea on time", "did selma ever email us on time",
    "emails from rhea about the invoice quickly", "emails from rhea about invoices and payments",
])
def test_more_than_one_thing_sent_is_for_plan(text):
    _not_read(text)


@pytest.mark.parametrize("text,want", [
    ("did ben send the invoice", ("ben", "received", None, None, ["invoice"])),
    ("did ben send the signed contract", ("ben", "received", None, None, ["signed", "contract"])),
    ("did ben send any invoices", ("ben", "received", None, None, ["invoices"])),
    ("did ben send the invoice at all", ("ben", "received", None, None, ["invoice"])),
    ("did ben send the invoice in march 2024", ("ben", "received", "2024-03-01", "2024-03-31", ["invoice"])),
    ("did ben send the invoice to us", ("ben", "received", None, None, ["invoice"])),
    (f"did {BEN} send the invoice", (BEN, "received", None, None, ["invoice"])),
    ("did ben mail us the contract", ("ben", "received", None, None, ["contract"])),
])
def test_one_thing_sent_is_still_read(text, want):
    assert _read(text) == want


# ---------------------------------------------------------------------------------------------- 11: direction words
@pytest.mark.parametrize("text", ["how many emails were sent", "emails received by rhea", "emails got by selma"])
def test_a_direction_word_the_reading_does_not_agree_with_is_for_plan(text):
    _not_read(text)


@pytest.mark.parametrize("text,want", [
    ("all sent emails", (None, "sent", None, None, [])),
    ("list all sent emails in 2024", (None, "sent", "2024-01-01", "2024-12-31", [])),
    ("emails sent by rhea", ("rhea", "received", None, None, [])),
    ("emails sent to rhea", ("rhea", "sent", None, None, [])),
    ("emails received from rhea", ("rhea", "received", None, None, [])),
    ("how many emails have we received", (None, "received", None, None, [])),
    ("emails sent and received with rhea", ("rhea", "any", None, None, [])),
])
def test_a_direction_word_that_agrees_is_read(text, want):
    assert _read(text) == want


# ---------------------------------------------------------------------------------------------- r1-A6: did X ever
@pytest.mark.parametrize("text,want", [
    ("did selma ever email us", ("selma", "received", None, None, [])),
    ("did ben ever send the invoice", ("ben", "received", None, None, ["invoice"])),
    ("did ben ever email us in 2024", ("ben", "received", "2024-01-01", "2024-12-31", [])),
    (f"did {RHEA} ever email us", (RHEA, "received", None, None, [])),
    (f"did {RHEA} ever send the invoice", (RHEA, "received", None, None, ["invoice"])),
    ("how many emails did selma ever send us", ("selma", "received", None, None, [])),
    ("did Rhea ever email us about the contract", ("Rhea", "received", None, None, ["contract"])),
])
def test_did_someone_ever_send_is_theirs(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", ["did she ever email us", "did they ever email us", "did he ever send the invoice",
                                  "did anyone ever send the invoice", "did anyone send the invoice",
                                  "did someone send the invoice", "did the client ever send the invoice"])
def test_did_with_no_one_named_is_for_plan(text):
    _not_read(text)


# ---------------------------------------------------------------------------------------------- r1-A4: no timeline
@pytest.mark.parametrize("text", [
    f"the ones {SELMA} sent", f"what {SELMA} sent", f"the ones from {SELMA}", f"the latest from {SELMA}",
    f"first one from {SELMA}", f"any from {SELMA}", f"did {SELMA} reply", f"the ones cc {SELMA}", f"{RHEA} emails",
    f"what did {RHEA} say about the invoice?",
])
def test_emails_asked_with_an_address_are_never_the_timeline(text):
    p = askplan.quick_route(text, today=TODAY, stats=STATS)
    assert p is None or p.route == "mails", (text, p and p.route)


@pytest.mark.parametrize("text", [f"who's {RHEA}?", f"info on {RHEA} please", f"summarize {BEN}",
                                  f"what about {RHEA}", f"show me {RHEA}"])
def test_other_questions_about_the_person_at_an_address_are_their_timeline(text):
    p = askplan.quick_route(text, today=TODAY, stats=STATS)
    assert p is not None and p.route == "person", text


def test_a_message_about_an_address_after_a_list_changes_the_list():
    assert _follow(f"the ones {SELMA} sent") == (SELMA, "received", "2024-03-01", "2024-03-31", [])
    assert _follow(f"the latest from {SELMA}") is None         # the AI reads it with the list


# ---------------------------------------------------------------------------------------------- r1-A5: attributes
@pytest.mark.parametrize("text", [
    "only the ones with pdfs", "with images", "with pictures", "only the ones with links", "only the big ones",
    "only the long ones", "only the short ones", "only her colleagues", "and only the ones from her colleagues",
    "only the ones with her manager", "only their invoices", "only the ones in sent items",
])
def test_what_is_attached_how_big_or_whose_is_for_the_ai(text):
    assert _follow(text, _year_2024()) is None


def test_her_emails_are_still_hers():
    assert _follow("and her emails") == (RHEA, "received", "2024-03-01", "2024-03-31", [])
    assert _follow("the ones we sent her about the invoice", _year_2024()) == (
        "Rhea", "sent", "2024-01-01", "2024-12-31", ["invoice"])


# ---------------------------------------------------------------------------------------------- 3: adverbs
_SAYS_HOW = ["yet", "already", "back", "over", "still", "ever", "again", "too", "so far", "overall", "altogether",
             "also", "once", "twice", "pls", "as a pdf", "into excel", "plus", "earlier", "later", "via outlook",
             "quickly", "internally", "weekly", "asap", "on time", "correctly"]


@pytest.mark.parametrize("word", _SAYS_HOW)
def test_a_word_that_says_when_or_how_never_becomes_a_person_or_a_word_to_find(word):
    said = set(word.split())
    for form in ["emails from rhea {}", "emails we sent {}", "did ben send the invoice {}",
                 "emails from rhea about the invoice {}", "how many emails have we sent {}", "emails to selma {}",
                 "how many emails did we send to rhea {}", "did selma ever email us {}", "emails with Rhea {}"]:
        p = askplan.quick_route(form.format(word), today=TODAY, stats=STATS)
        if p is not None:
            assert not said & {*(p.person or "").lower().split(), *(t.lower() for t in p.extra_terms)}, form
    for form in ["and from ben {}", "and to selma {}", "and in 2023 {}", "the ones ben sent {}", "only {}",
                 "and about the invoice {}"]:
        p = _follow(form.format(word))
        if p is not None:
            assert not said & {*(p[0] or "").lower().split(), *(t.lower() for t in p[4])}, form


# ---------------------------------------------------------------------------------------------- r1-A7, r1-A8
@pytest.mark.parametrize("text,want", [
    ("same but for 2023", (RHEA, "sent", "2023-01-01", "2023-12-31", [])),
    ("same but in 2023", (RHEA, "sent", "2023-01-01", "2023-12-31", [])),
    ("same but from ben", ("ben", "received", "2024-03-01", "2024-03-31", [])),
    ("same but to selma", ("selma", "sent", "2024-03-01", "2024-03-31", [])),
])
def test_same_but_changes_the_list(text, want):
    assert _follow(text) == want


@pytest.mark.parametrize("text", ["everything but ben", "the list but rhea", "same but not ben",
                                  "same but without attachments"])
def test_but_that_leaves_some_out_is_for_the_ai(text):
    assert _follow(text) is None


def test_threads_are_emails():
    assert _read(f"threads with {RHEA}") == (RHEA, "any", None, None, [])
    assert _read("how many threads from Rhea in 2024") == ("Rhea", "received", "2024-01-01", "2024-12-31", [])


# ---------------------------------------------------------------------------------------------- end to end
pytest.importorskip("httpx")

from pstviewer import indexdb, mails, store  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)


def test_is_known_tells_a_word_of_longer_names(indexed_small):
    conn = store.connect(indexed_small.dir / "mail.db", readonly=True)
    try:
        indexdb.attach(conn, indexed_small.dir)
        got = {n: mails.is_known(conn, n) for n in ("ben", "selma", "rhea", "rhea castellan", "bluepeak", RHEA,
                                                     "bench", "sales", "tech", "invoice")}
    finally:
        conn.close()
    assert got == {"ben": True, "selma": True, "rhea": True, "rhea castellan": True, "bluepeak": True, RHEA: True,
                   "bench": None, "sales": None, "tech": None, "invoice": False}


def _answer(s, text) -> tuple[dict, object, list[str]]:
    before = len(s.provider.requests)
    aid = s.ask(text).json()["id"]
    a = s.wait(aid)
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        plan = st.plan()
    return a, plan, [r.purpose for r in s.provider.requests[before:]]


@pytest.mark.parametrize("text", [f"first email from {RHEA}", f"emails from {RHEA} not about invoices"])
def test_an_email_question_with_an_address_goes_to_plan_not_the_timeline(site, text):
    s = site()
    a, plan, ai = _answer(s, text)
    assert ai[:1] == ["plan"] and plan.route != "person", (ai, plan.route)


@pytest.mark.parametrize("text,start", [
    ("how many emails have we sent so far", "78 emails we sent."),
    (f"emails from {RHEA} about the invoice yesterday", "I found no emails we received from Rhea Castellan"),
    ("all emails to/from rhea", "38 emails with Rhea Castellan"),
])
def test_read_with_no_ai(site, text, start):
    s = site()
    a, plan, ai = _answer(s, text)
    assert a["state"] == "done" and a["answer"]["text"].startswith(start), a["answer"]
    assert ai == []


@pytest.mark.parametrize("text", ["the bench ones", "only unread ones", "and in april and may"])
def test_a_follow_up_the_rules_do_not_read_goes_to_the_ai(site, text):
    s = site()
    aid = s.ask(f"list all emails we sent to {RHEA} in march 2024").json()["id"]
    assert s.wait(aid)["state"] == "done"
    r = s.post(aid, "/refine", {"text": text, "base_v": s.get(aid)["current_v"], "open": True})
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "queued", r.json()            # the AI changes the list, or says what it asks


def test_a_whole_email_question_after_a_list_is_asked_as_typed_and_plan_reads_it(site):
    """"emails to selma@... from 2023" leans on nothing above: it is its own question, asked as typed, and PLAN
    reads it (never Selma's timeline, never merged into this list)."""
    s = site()
    text = f"emails to {SELMA} from 2023"
    aid = s.ask(f"list all emails we sent to {RHEA} in march 2024").json()["id"]
    assert s.wait(aid)["state"] == "done"
    r = s.post(aid, "/refine", {"text": text, "base_v": s.get(aid)["current_v"], "open": True})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["kind"] == "new" and j["question"] == text, j
    body = {"request": j["question"], "shown": j["question"], "from": {"ask": aid, "n": j["n"]}}
    nid = s.c.post(s.url("/asks"), json=body, headers=H).json()["id"]
    a = s.wait(nid)
    with AskStore(manager.ask_dir(s.sid, nid)) as st:
        plan = st.plan()
    assert a["state"] == "done" and plan.source != "quick" and plan.route != "person", (a["state"], plan.route)
    assert "plan" in [q.purpose for q in s.provider.requests]


# ---------------------------------------------------------------------------------------------- third round, end to end
def _chat(s, text, first=f"list all emails we sent to {RHEA} in march 2024") -> dict:
    aid = s.ask(first).json()["id"]
    assert s.wait(aid)["state"] == "done"
    r = s.post(aid, "/refine", {"text": text, "base_v": s.get(aid)["current_v"], "open": True})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("text", ["emails we sent earlier", "emails we sent via outlook",
                                  "did ben send the invoice on time", "how many emails were sent",
                                  "emails received by rhea", "did she ever email us", f"the ones {SELMA} sent"])
def test_what_the_rules_decline_goes_to_plan(site, text):
    s = site()
    a, plan, ai = _answer(s, text)
    assert ai[:1] == ["plan"] and plan.source != "quick" and plan.route != "person", (ai, plan.source, plan.route)
    said = (a.get("answer") or {}).get("text") or ""
    assert not said.startswith(("No one called", "216 emails", "I found no emails")), said


@pytest.mark.parametrize("text,start", [
    ("did selma ever email us", "24 emails we received from Selma Brightman"),
    ("how many emails did selma ever send us", "24 emails we received from Selma Brightman"),
    # an address typed is that address only (r.castellan@ sent the other 2)
    (f"did {RHEA} ever email us", f"19 emails we received from Rhea Castellan <{RHEA}>"),
    ("did ben ever send the invoice", "1 email we received from Ben Achterberg"),
    ("did ben send the invoice", "1 email we received from Ben Achterberg"),
    ("all sent emails", "78 emails we sent."),
    (f"threads with {RHEA}", f"36 emails with Rhea Castellan <{RHEA}>"),
    (f"list all emails we sent to {RHEA}", "17 emails we sent to Rhea Castellan"),
    ("how many have we sent rhea", "17 emails we sent to Rhea Castellan"),
])
def test_read_exactly_with_no_ai(site, text, start):
    s = site()
    a, plan, ai = _answer(s, text)
    assert a["state"] == "done" and a["answer"]["text"].startswith(start), a["answer"]
    assert ai == []


@pytest.mark.parametrize("text,question", [
    (f"the ones {SELMA} sent", f"List all emails we received from {SELMA} from 2024-03-01 to 2024-03-31"),
    (f"what {SELMA} sent", f"List all emails we received from {SELMA} from 2024-03-01 to 2024-03-31"),
    (f"the ones from {SELMA}", f"List all emails we received from {SELMA} from 2024-03-01 to 2024-03-31"),
    ("same but from ben", "List all emails we received from ben from 2024-03-01 to 2024-03-31"),
    ("same but for 2023", f"List all emails we sent to Rhea Castellan <{RHEA}> from 2023-01-01 to 2023-12-31"),
])
def test_a_follow_up_read_exactly_is_this_list_changed_with_no_ai(site, text, question):
    s = site()
    j = _chat(s, text)
    assert j["kind"] == "new" and j["question"] == question, j
    assert s.provider.requests == []


@pytest.mark.parametrize("text,first", [
    (f"the latest from {SELMA}", None), (f"first one from {SELMA}", None), (f"did {SELMA} reply", None),
    (f"the ones cc {SELMA}", None), ("only the ones with pdfs", "how many emails from Rhea in 2024"),
    ("only her colleagues", "how many emails from Rhea in 2024"),
    ("only the big ones", "how many emails from Rhea in 2024"),
])
def test_a_follow_up_the_rules_do_not_read_is_changed_by_the_ai_never_the_timeline(site, text, first):
    s = site()
    j = _chat(s, text, *([first] if first else []))
    assert j["kind"] == "queued", j                     # the AI changes the list, or says what it asks


# ============================================================================================== fourth round: shrink
# Each earlier round taught the rules new phrasings, and those readings caused the next wrong answers. Here the
# rules decline (PLAN, or the AI changing the list) for each shape that went wrong, and read again only what the
# rules before any round read exactly.
_BEFORE = ["emails from rhea in 2024", f"list all emails we sent to {RHEA} in march 2024",
           "how many emails from Rhea in 2024", "emails to selma last month"]


def _after(before: str, text: str):
    return _follow(text, askplan.quick_route(before, today=TODAY, stats=STATS))


# ---------------------------------------------------------------------------------------------- r2-A1, r2-A6: for x
@pytest.mark.parametrize("text", [
    "same but for selma", "the same but for selma", "same but only for selma", "same but now for selma",
    "same but for ben", "same but for bluepeak", "same but in 2024 for selma", "same for selma", "and for selma",
    "but for selma", "and the same for selma", "what about for ben", "and for ben?", f"and for {SELMA}",
    f"same but for {SELMA}", "the ones for her",
])
@pytest.mark.parametrize("before", _BEFORE)
def test_for_someone_after_a_list_is_for_the_ai(before, text):
    """"same but for selma" after the emails from Rhea: hers in place of Rhea's, or the ones we sent her? The
    rules read neither (they read "for" as sent): the AI changes the list."""
    assert _after(before, text) is None


@pytest.mark.parametrize("text,want", [
    ("same but from ben", ("ben", "received", "2024-01-01", "2024-12-31", [])),
    ("same but to ben", ("ben", "sent", "2024-01-01", "2024-12-31", [])),
    ("and to selma", ("selma", "sent", "2024-01-01", "2024-12-31", [])),
    ("and the ones we sent her", ("rhea", "sent", "2024-01-01", "2024-12-31", [])),
    ("same but for 2023", ("rhea", "received", "2023-01-01", "2023-12-31", [])),
])
def test_from_or_to_someone_after_a_list_is_still_read(text, want):
    assert _after("emails from rhea in 2024", text) == want


# ---------------------------------------------------------------------------------------------- r2-A2: the others
@pytest.mark.parametrize("text", [
    "what about the others", "what about the rest", "and what about the rest of them", "what about the remaining",
    "what about the remainder", "what about the rest in 2023", "and what about the others?",
])
@pytest.mark.parametrize("before", _BEFORE[:2])
def test_the_others_or_the_rest_after_a_list_is_for_the_ai(before, text):
    assert _after(before, text) is None


@pytest.mark.parametrize("text", ["emails from rhea about the rest", "emails from rhea about the others",
                                  "emails from others", "emails to the others", "emails from the rest",
                                  "emails from everyone else"])
def test_others_and_the_rest_are_never_a_person_or_a_word_to_find(text):
    found = askplan._mail_reading(text)
    assert found is not None and not {"others", "rest", "else"} & {
        *(found["person"] or "").lower().split(), *(t.lower() for t in found["terms"])}, found
    _not_read(text)


@pytest.mark.parametrize("text", ["emails from rhea about the remaining", "emails from rhea about the remaining ones",
                                  "list the remaining emails from rhea"])
def test_the_remaining_rows_are_never_a_word_to_find(text):
    _not_read(text)


def test_remaining_in_a_topic_is_still_a_word_to_find():
    assert _read("emails from selma about remaining invoices") == ("selma", "received", None, None,
                                                                   ["remaining", "invoices"])


# ---------------------------------------------------------------------------------------------- r2-A3: x email y
@pytest.mark.parametrize("text", [
    "did dana ever email rhea", "did rhea ever email selma", "did marcus ever email rhea",
    "did rhea ever email ben in 2024", f"did {RHEA} ever email selma", "did rhea ever send selma anything",
    "did dana ever send rhea anything", "did dana email rhea", "did rhea email selma", "did rhea mail selma",
    "did rhea ever mail selma", "did rhea email marcus", f"did {RHEA} ever email ben", "did ben mail the contract",
    "did ben email the manager", "did ben send selma", "did ben send the manager anything",
])
def test_did_someone_email_someone_else_is_for_plan(text):
    """After "email", "mail" or "write" the word is who it went to (never a word to find); after "send" a bare
    word, or one followed by what was sent, may be someone too: PLAN reads both."""
    _not_read(text)


@pytest.mark.parametrize("text,want", [
    ("did ben send the invoice", ("ben", "received", None, None, ["invoice"])),
    ("did ben email us the invoice", ("ben", "received", None, None, ["invoice"])),
    ("did ben send us invoices", ("ben", "received", None, None, ["invoices"])),
    ("did selma ever email us", ("selma", "received", None, None, [])),
    ("did rhea email us in 2024", ("rhea", "received", "2024-01-01", "2024-12-31", [])),
    ("did we email rhea", ("rhea", "sent", None, None, [])),
])
def test_what_was_sent_or_who_we_wrote_to_is_still_read(text, want):
    assert _read(text) == want


# ---------------------------------------------------------------------------------------------- r2-A4: marcus
@pytest.mark.parametrize("text,want", [
    ("did we email marcus", ("marcus", "sent", None, None, [])),
    ("did i email marcus", ("marcus", "sent", None, None, [])),
    ("did we ever email marcus", ("marcus", "sent", None, None, [])),
    ("did we mail marcus", ("marcus", "sent", None, None, [])),
    ("did we email marcus in 2024", ("marcus", "sent", "2024-01-01", "2024-12-31", [])),
    ("have we emailed marcus", ("marcus", "sent", None, None, [])),
    ("how many times have we emailed marcus", ("marcus", "sent", None, None, [])),
    ("did we email chris", ("chris", "sent", None, None, [])),
])
def test_a_name_ending_in_s_after_we_emailed_is_who_it_went_to(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", [
    "did we send marcus anything", "how many did we send marcus", "how many emails did we send marcus",
    "how many emails did we send marcus in 2024", "did we send invoices", "have we emailed internally",
    "did we email weekly", "have we emailed again", "did we email yet",
])
def test_a_word_after_we_send_that_may_be_someone_or_says_how_is_for_plan(text):
    """"did we send marcus": Marcus, or what was sent? Never a word search for "marcus"; PLAN reads it."""
    found = askplan._mail_reading(text)
    assert found is not None and found["person"] is None, found
    _not_read(text)


# ---------------------------------------------------------------------------------------------- r2-A7: read by HEAD
@pytest.mark.parametrize("text,want", [
    ("emails from rhea about the statement of work", ("rhea", "received", None, None, ["statement", "work"])),
    ("emails from rhea about the certificate of insurance",
     ("rhea", "received", None, None, ["certificate", "insurance"])),
    ("did selma send the proof of insurance", ("selma", "received", None, None, ["proof", "insurance"])),
    ("emails sent between me and selma", ("selma", "any", None, None, [])),
    ("all emails sent between us and rhea in 2024", ("rhea", "any", "2024-01-01", "2024-12-31", [])),
])
def test_what_the_first_rules_read_exactly_is_read_again(text, want):
    assert _read(text) == want


def test_a_topic_with_of_in_it_after_a_list_is_read():
    assert _after("emails from rhea in 2024", "and about the statement of work") == (
        "rhea", "received", "2024-01-01", "2024-12-31", ["statement", "work"])
    assert _after("emails from rhea in 2024", "about the certificate of insurance") == (
        "rhea", "received", "2024-01-01", "2024-12-31", ["certificate", "insurance"])


@pytest.mark.parametrize("text", [
    "did rhea send in the morning", "did ben send over the weekend", "did ben send over the invoice",
    "emails we sent between me and selma", "emails from rhea about the end of march",
    "emails from rhea about the copy of the invoice", "emails from rhea about invoices and payments",
])
def test_words_around_what_was_sent_that_the_rules_do_not_read_are_for_plan(text):
    """"send in the morning", "send over the weekend": when it was sent, not what ("send in the timesheet" is
    read, test_ask_mail_rules2's r3 tests)."""
    _not_read(text)


# ---------------------------------------------------------------------------------------------- end to end
@pytest.mark.parametrize("text", ["did dana ever email rhea", "did rhea ever email selma",
                                  f"did {RHEA} ever email selma", "did dana ever send rhea anything"])
def test_did_someone_email_someone_else_goes_to_plan(site, text):
    s = site()
    a, plan, ai = _answer(s, text)
    assert ai[:1] == ["plan"] and plan.source != "quick", (ai, plan.source)
    said = (a.get("answer") or {}).get("text") or ""
    assert "that mention" not in said, said


@pytest.mark.parametrize("text", ["did we email marcus", "did we ever email marcus", "did we mail marcus",
                                  "have we emailed marcus", "how many times have we emailed marcus"])
def test_we_emailed_marcus_is_read_with_no_ai(site, text):
    s = site()
    a, plan, ai = _answer(s, text)
    assert a["state"] == "done" and a["answer"]["text"].startswith("14 emails we sent to Marcus Tillery"), a["answer"]
    assert ai == []


@pytest.mark.parametrize("text", ["did dana ever send the invoice", "did dana send the invoice", "emails from dana"])
def test_the_owners_emails_are_the_ones_we_sent(site, text):
    """Dana owns the mailbox: never "none received from Dana", but the emails we sent, said plainly."""
    s = site()
    a, plan, ai = _answer(s, text)
    said = a["answer"]["text"]
    assert a["state"] == "done" and ai == [], (a["state"], ai)
    assert "received from Dana" not in said and "we sent" in said and "owns this mailbox" in said, said
    assert plan.direction == "sent" and not plan.person, (plan.direction, plan.person)


def test_emails_to_the_owner_say_plainly_what_was_counted(site):
    s = site()
    a, plan, ai = _answer(s, "emails to dana")
    said = a["answer"]["text"]
    assert ai == [] and "owns this mailbox" in said and "the ones we received" in said, said


def test_the_owners_emails_are_all_we_sent(site):
    s = site()
    a, _plan, _ai = _answer(s, "emails from dana")
    b, _plan, _ai = _answer(s, "all sent emails")
    assert a["answer"]["count"] == b["answer"]["count"] > 0, (a["answer"], b["answer"])


def test_the_owners_emails_after_a_list_are_the_ones_we_sent(site):
    """"and from dana" after a list: the list changed with no AI, and still never "none received from Dana"."""
    s = site()
    aid = s.ask(f"list all emails we sent to {RHEA} in march 2024").json()["id"]
    assert s.wait(aid)["state"] == "done"
    j = s.post(aid, "/refine", {"text": "and from dana", "base_v": s.get(aid)["current_v"], "open": True}).json()
    assert j["kind"] == "new", j
    body = {"request": j["question"], "shown": "and from dana", "from": {"ask": aid, "n": j["n"]}}
    nid = s.c.post(s.url("/asks"), json=body, headers=H).json()["id"]
    a = s.wait(nid)
    said = a["answer"]["text"]
    assert "received from Dana" not in said and "we sent" in said and "owns this mailbox" in said, said
    assert s.provider.requests == []


@pytest.mark.parametrize("text,first", [
    ("same but for selma", "emails from rhea in 2024"), ("same but for ben", "how many emails from Rhea in 2024"),
    ("and for ben", "how many emails from Rhea in 2024"), ("what about the others", None),
    ("what about the rest", "emails from rhea in 2024"), ("what about the rest in 2023", None),
])
def test_for_someone_or_the_others_after_a_list_goes_to_the_ai(site, text, first):
    s = site()
    j = _chat(s, text, *([first] if first else []))
    assert j["kind"] == "queued", j                     # the AI changes the list, or says what it asks


@pytest.mark.parametrize("text", ["emails from rhea about the statement of work", "emails sent between me and selma",
                                  "did selma send the proof of insurance"])
def test_read_again_with_no_ai(site, text):
    s = site()
    a, plan, ai = _answer(s, text)
    assert a["state"] == "done" and plan.route == "mails" and ai == [], (a["state"], plan.route, ai)


# ============================================================================================== fifth round
# A lower-case word after "send" is someone only when this mailbox has them (mails.is_known, carried by
# mails.mailbox_dates while the mailbox is open), what was sent only when no one here is called that, and for PLAN
# otherwise. From the text alone it is neither.
def _with_people(text: str):
    p = askplan.quick_route(text, today=TODAY, stats=STATS, known=_known)
    return p and (p.person, p.direction, p.date_from, p.date_to, p.extra_terms)


# ---------------------------------------------------------------------------------------------- r2-A4: emily
@pytest.mark.parametrize("text,want", [
    ("have we emailed emily", ("emily", "sent", None, None, [])),
    ("did we email emily", ("emily", "sent", None, None, [])),
    ("did we email kelly", ("kelly", "sent", None, None, [])),
    ("did we ever email molly in 2024", ("molly", "sent", "2024-01-01", "2024-12-31", [])),
])
def test_a_short_name_in_ly_after_we_emailed_is_who_it_went_to(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", ["did we email shelly", "have we emailed shelly"])
def test_a_longer_name_in_ly_is_read_when_someone_here_has_it(text):
    _not_read(text)                                     # "shelly" reads like "weekly" in the text alone
    p = askplan.quick_route(text, today=TODAY, stats=STATS, known=lambda n: n.casefold() == "shelly")
    assert p is not None and (p.person, p.direction) == ("shelly", "sent"), p
    assert askplan.quick_route(text, today=TODAY, stats=STATS, known=lambda n: False) is None


@pytest.mark.parametrize("text", ["emails we sent daily", "did we email weekly", "have we emailed internally",
                                  "emails we sent fully", "emails we sent monthly"])
def test_a_word_in_ly_that_says_how_is_still_for_plan(text):
    _not_read(text)
    assert _with_people(text) is None


# ---------------------------------------------------------------------------------------------- r2-A7: send in
@pytest.mark.parametrize("text,want", [
    ("did rhea send in the timesheet", ("rhea", "received", None, None, ["timesheet"])),
    ("did rhea send in the timesheet in march", ("rhea", "received", "2024-03-01", "2024-03-31", ["timesheet"])),
])
def test_send_in_the_thing_is_what_was_sent(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", ["did rhea send in the morning", "did rhea send in the meantime",
                                  "did ben send in the afternoon", "did rhea send in the end"])
def test_send_in_the_morning_is_still_for_plan(text):
    _not_read(text)


# ---------------------------------------------------------------------------------------------- r3-A3, r3-A4
@pytest.mark.parametrize("text", [
    "did we send invoice", "did we send contract", "did we send invoices", "did we send rhea", "did we send marcus",
    "did rhea send invoices", "did rhea send timesheet", "did ben send contract", "did selma send updates",
    "how many emails did we send invoices", "did we send invoices in 2024",
])
def test_a_bare_word_after_send_is_never_read_from_the_text_alone(text):
    """"did we send invoice" and "did we send rhea" read alike: never "No one called invoice was found"."""
    found = askplan._mail_reading(text)
    assert found is not None and (found["person"] or "").lower() not in ("invoice", "contract", "invoices"), found
    _not_read(text)


@pytest.mark.parametrize("text,want", [
    ("did we send invoices", (None, "sent", None, None, ["invoices"])),
    ("did i send invoices", (None, "sent", None, None, ["invoices"])),
    ("did we send invoice", (None, "sent", None, None, ["invoice"])),
    ("did we send timesheets", (None, "sent", None, None, ["timesheets"])),
    ("did we send invoices in 2024", (None, "sent", "2024-01-01", "2024-12-31", ["invoices"])),
    ("how many emails did we send invoices", (None, "sent", None, None, ["invoices"])),
    ("did rhea send invoices", ("rhea", "received", None, None, ["invoices"])),
    ("did rhea send timesheet", ("rhea", "received", None, None, ["timesheet"])),
    ("did ben send contract", ("ben", "received", None, None, ["contract"])),
    ("did selma send updates in march", ("selma", "received", "2024-03-01", "2024-03-31", ["updates"])),
    ("did rhea ever send invoices", ("rhea", "received", None, None, ["invoices"])),
    ("did we send rhea", ("rhea", "sent", None, None, [])),
    ("how many emails did we send ben in 2024", ("ben", "sent", "2024-01-01", "2024-12-31", [])),
    ("did we send rhea the invoice", ("rhea", "sent", None, None, ["invoice"])),
])
def test_a_bare_word_after_send_is_read_with_the_mailboxs_people(text, want):
    assert _with_people(text) == want


@pytest.mark.parametrize("text,want", [
    ("did we send invoices to rhea", ("rhea", "sent", None, None, ["invoices"])),
    ("did we send invoice to rhea", ("rhea", "sent", None, None, ["invoice"])),
])
def test_what_was_sent_to_someone_named_after_it_is_read(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", [
    "did we send rhea invoices", "did we send selma updates", "did we send selma timesheets in 2024",
    "have we sent selma timesheets", "did we send ben contract", "did we send rhea castellan",
    "did ben send selma", "did rhea send ben", "did we send bench", "did we send tech", "did rhea send sales",
    "have we sent invoices", "emails we sent invoices",
])
def test_someone_and_a_word_after_send_or_a_word_of_longer_names_is_for_plan(text):
    found = askplan._mail_reading(text, _known)
    assert found is not None and " " not in (found["person"] or ""), found          # never "rhea invoices"
    _not_read(text)
    assert _with_people(text) is None, text


# ---------------------------------------------------------------------------------------------- r3-A5: mail in a topic
@pytest.mark.parametrize("before", ["emails from rhea in 2024", f"list all emails we sent to {RHEA}"])
@pytest.mark.parametrize("text,word", [
    ("about the mail server", "server"), ("and about the mail server", "server"),
    ("about the mail merge", "merge"), ("mentioning the email signature", "signature"),
    ("only the ones about the email signature", "signature"), ("only about the write-up", "write-up"),
])
def test_mail_or_write_inside_the_words_to_find_after_a_list_is_read(before, text, word):
    first = askplan.quick_route(before, today=TODAY, stats=STATS)
    got = _follow(text, first)
    assert got is not None and got[:4] == (first.person, first.direction, first.date_from, first.date_to), got
    assert word in got[4], got


@pytest.mark.parametrize("text", ["and did we email marcus", "and the one we mail"])
def test_a_mail_word_that_says_who_wrote_after_a_list_is_still_for_the_ai(text):
    assert _after("emails from rhea in 2024", text) is None


# ---------------------------------------------------------------------------------------------- r3-A6: other, rest
@pytest.mark.parametrize("text,want", [
    ("emails about rest days", (None, "any", None, None, ["rest", "days"])),
    ("emails from rhea about rest days", ("rhea", "received", None, None, ["rest", "days"])),
    ("emails about other expenses", (None, "any", None, None, ["other", "expenses"])),
    ("emails from rhea about other expenses", ("rhea", "received", None, None, ["other", "expenses"])),
    ("emails about the rest api", (None, "any", None, None, ["rest", "api"])),
    ("emails mentioning rest", (None, "any", None, None, ["rest"])),
    ("emails mentioning others", (None, "any", None, None, ["others"])),
    ("emails about remainder payment", (None, "any", None, None, ["remainder", "payment"])),
    ("emails about the remainder", (None, "any", None, None, ["remainder"])),
])
def test_other_or_rest_in_the_words_to_find_is_read(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", [
    "emails from rhea about the rest in 2024", "emails from rhea about the remaining in 2024",
    "emails from rhea about the others as a pdf", "emails from rhea about anything else", "emails from rhea about else",
    "emails from others", "emails to others", "emails others sent", "emails from rhea or others",
    "show me the rest of the emails from rhea",
])
def test_the_others_and_the_rest_are_still_never_read(text):
    _not_read(text)


# ---------------------------------------------------------------------------------------------- r3-A7: email x the y
@pytest.mark.parametrize("text,want", [
    ("did we email rhea the invoice", ("rhea", "sent", None, None, ["invoice"])),
    ("did we email selma the signed contract", ("selma", "sent", None, None, ["signed", "contract"])),
    ("did i mail rhea the timesheet in 2024", ("rhea", "sent", "2024-01-01", "2024-12-31", ["timesheet"])),
])
def test_who_we_emailed_then_what_is_read(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", ["did we email rhea invoices", "did we email selma updates", "did rhea email the invoice",
                                  "did ben email the client", "did ben mail the manager"])
def test_after_email_a_thing_that_may_be_who_it_went_to_is_for_plan(text):
    """"did rhea email the invoice" reads like "did ben mail the manager", "did we email selma updates" like "did
    we email rhea castellan": PLAN tells who it went to."""
    _not_read(text)
    assert askplan.mails_request(text, _known) is None


def test_a_whole_name_in_lower_case_after_we_emailed_is_read_when_someone_here_has_it():
    _not_read("did we email rhea castellan")
    known = lambda n: n.casefold() in ("rhea", "rhea castellan")                          # noqa: E731
    p = askplan.quick_route("did we email rhea castellan", today=TODAY, stats=STATS, known=known)
    assert p is not None and (p.person, p.direction) == ("rhea castellan", "sent"), p
    assert _read("have i written to rhea castellan")[:2] == ("rhea castellan", "sent")


# ---------------------------------------------------------------------------------------------- end to end
@pytest.mark.parametrize("text,start", [
    ("did we send invoice", "13 emails we sent that mention “invoice”"),
    ("did we send invoices", "13 emails we sent that mention “invoices”"),     # the plural finds "invoice"
    ("did rhea send timesheet", "2 emails we received from Rhea Castellan"),
    ("did rhea send in the timesheet", "2 emails we received from Rhea Castellan"),
    ("how many emails did we send marcus", "14 emails we sent to Marcus Tillery"),
    ("did we send rhea", "17 emails we sent to Rhea Castellan"),
    ("did we email rhea the invoice", "emails we sent to Rhea Castellan"),
    ("emails about other expenses", "I found no emails that mention “other” and “expenses”"),
    ("did we email kelly", "No one called kelly sent or got an email in this mailbox."),
    ("did we email rhea castellan", "17 emails we sent to Rhea Castellan"),
])
def test_read_with_the_mailboxs_people_and_no_ai(site, text, start):
    s = site()
    a, plan, ai = _answer(s, text)
    assert a["state"] == "done" and start in a["answer"]["text"], a["answer"]
    assert ai == []


@pytest.mark.parametrize("text", ["did we send rhea invoices", "did we send selma updates",
                                  "have we sent selma timesheets", "did we send ben contract", "did ben send selma",
                                  "did we send bench"])
def test_someone_and_a_word_after_send_goes_to_plan(site, text):
    s = site()
    a, plan, ai = _answer(s, text)
    assert ai[:1] == ["plan"] and plan.source != "quick", (ai, plan.source)
    said = (a.get("answer") or {}).get("text") or ""
    assert not said.startswith("No one called"), said


def test_a_bare_word_after_send_typed_after_a_list_is_asked_as_typed(site):
    s = site()
    j = _chat(s, "did we send invoice", "emails from rhea in 2024")
    assert j["kind"] == "new" and j["question"] == "did we send invoice", j
    a, _plan, ai = _answer(s, j["question"])
    said = a["answer"]["text"]
    assert a["state"] == "done" and "that mention “invoice”" in said and not said.startswith("No one called"), said
    assert ai == []


@pytest.mark.parametrize("text", ["about the mail server", "only about the write-up", "mentioning the email signature"])
def test_mail_inside_the_words_to_find_after_a_list_needs_no_ai(site, text):
    s = site()
    j = _chat(s, text, "emails from rhea in 2024")
    assert j["kind"] == "new", j
    assert s.provider.requests == []


# ---------------------------------------------------------------------------------------------- a plural word to find
@pytest.mark.parametrize("plural,singular", [("did ben send invoices", "did ben send the invoice"),
                                             ("did we send invoices", "did we send the invoice")])
def test_a_plural_word_to_find_also_finds_its_singular(site, plural, singular):
    # "invoices"* alone missed every email that says "invoice", so a list of emails answered a confident "no"
    s = site()
    one, _, _ = _answer(s, singular)
    many, _, _ = _answer(s, plural)
    assert one["state"] == many["state"] == "done"
    n = lambda a: int((re.match(r"\s*(\d+)", a["answer"]["text"]) or [0, 0])[1])
    if one["answer"]["text"].startswith("I found no"):
        return
    assert n(many) >= n(one) > 0, (one["answer"]["text"], many["answer"]["text"])


def test_a_name_no_one_in_the_mailbox_has_lists_the_emails_that_mention_it(site):
    # "did we send felix": Felix is a candidate named in emails, not someone who sent or got one; the answer
    # never says "no one called felix" and stops: it lists the emails that mention the name, and says so
    s = site()
    a, plan, ai = _answer(s, "did we send felix")
    text = a["answer"]["text"]
    assert a["state"] == "done" and ai == []
    assert text.startswith("No one called felix sent or got an email in this mailbox.")
    assert re.search(r"\d+ emails? we sent mention “felix”\.$", text), text
