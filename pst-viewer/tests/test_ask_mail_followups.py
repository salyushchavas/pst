"""Messages typed after a list of emails (askplan.mails_follow_up): who wrote them, whose they are, dates said
from today, our replies, an order or a count of the list, and questions about someone. The rules change the list
only when they read the whole message exactly; anything else is left for the AI (None here).
Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider, never Groq."""
from datetime import date

import pytest

pytest.importorskip("httpx")

from pstviewer import askplan  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)

RHEA = "rhea@bluepeak.test"
SELMA = "selma@larkspurtech.test"
TODAY = date(2026, 12, 12)


def _known(name: str) -> bool:
    return name.casefold() in {"ben", "selma", "rhea", "rhea castellan", "ben achterberg"}


def _sent_list():
    return askplan.quick_route(f"list all emails we sent to {RHEA} in march 2024", today=TODAY)


def _received_list():
    return askplan.quick_route(f"list all emails we received from {RHEA} in march 2024", today=TODAY)


def _follow(text: str, before=None, **kw):
    p = askplan.mails_follow_up(text, before or _sent_list(), today=TODAY, stats=kw.pop("stats", {}),
                                known=_known, **kw)
    return p and (p.person, p.direction, p.date_from, p.date_to, p.extra_terms)


# ------------------------------------------------------------------------------- the person named wrote them
@pytest.mark.parametrize("text,person", [
    ("and the ones ben sent", "ben"), ("the ones ben wrote", "ben"),
    ("and did selma write?", "selma"), ("and what did ben send?", "ben"), ("ben to us", "ben"),
    ("the ones rhea castellan sent", "rhea castellan"),
])
def test_someone_who_sent_them_is_who_we_received_them_from(text, person):
    assert _follow(text) == (person, "received", "2024-03-01", "2024-03-31", [])


def test_an_address_that_sent_them_is_who_we_received_them_from():
    assert _follow(f"the ones {SELMA} sent") == (SELMA, "received", "2024-03-01", "2024-03-31", [])


@pytest.mark.parametrize("text,want", [
    ("and the ones we sent ben", ("ben", "sent", "2024-03-01", "2024-03-31", [])),
    ("and to selma", ("selma", "sent", "2024-03-01", "2024-03-31", [])),
    ("sent by ben", ("ben", "received", "2024-03-01", "2024-03-31", [])),
])
def test_who_we_sent_them_to_is_still_read_from_the_words_around_the_name(text, want):
    assert _follow(text) == want


@pytest.mark.parametrize("text", ["the ones ben sent to her", "the ones john sent", "our replies to ben's emails",
                                  "and for ben's emails"])
def test_a_writer_the_rules_cannot_place_is_left_for_the_ai(text):
    assert _follow(text) is None


def test_the_ones_ben_sent_are_listed_from_ben(site):
    s = site()
    aid = s.ask(f"list all emails we sent to {RHEA} in march 2024").json()["id"]
    assert s.wait(aid)["state"] == "done"
    r = s.post(aid, "/refine", {"text": "and the ones ben sent", "base_v": s.get(aid)["current_v"], "open": True})
    assert r.status_code == 200 and r.json()["kind"] == "new", r.text
    assert r.json()["question"].startswith("List all emails we received from ben")
    body = {"request": r.json()["question"], "shown": "and the ones ben sent", "from": {"ask": aid, "n": r.json()["n"]}}
    new = s.c.post(s.url("/asks"), json=body, headers=H)
    assert new.status_code == 201, new.text
    a = s.wait(new.json()["id"])
    assert a["state"] == "done" and a["kind"] == "mails"
    with AskStore(manager.ask_dir(s.sid, new.json()["id"])) as st:
        plan = st.plan()
    assert "ben@contosohealth.test" in plan.person and plan.direction == "received"
    assert s.table(new.json()["id"], tab="answer", offset=0, limit=1)["total"] >= 1
    assert not s.provider.requests


# ------------------------------------------------------------------------------- whose emails ("ben's emails")
@pytest.mark.parametrize("text,person", [
    ("and ben's emails", "ben"), ("ben’s emails", "ben"),
    ("rhea castellan's messages", "rhea castellan"),
])
def test_someones_emails_are_the_ones_from_them(text, person):
    assert _follow(text) == (person, "received", "2024-03-01", "2024-03-31", [])


@pytest.mark.parametrize("text", ["and john's emails", "only john's emails", "and ben's?", "ben's invoice"])
def test_whose_emails_the_rules_cannot_tell_are_never_words_to_find(text):
    assert _follow(text) is None


# ------------------------------------------------------------------------------- our replies, her replies
# A reply is one kind of email, which the list of emails cannot pick out: "her replies" is not every email she
# sent, so the AI changes the list (as PLAN reads "replies" in a first question)
@pytest.mark.parametrize("text", ["our replies", "and our replies", "my replies", "the replies we sent",
                                  "her replies", "replies", "and the replies", "selma replied", "ben replied to us",
                                  "what about selma's replies"])
def test_replies_are_left_for_the_ai(text):
    assert _follow(text, _received_list()) is None
    assert _follow(text) is None


def test_the_ones_we_replied_to_are_left_for_the_ai():
    # her emails that we answered: neither all we sent nor all we received
    assert _follow("the ones we replied to", _received_list()) is None


# ------------------------------------------------------------------------------- dates said from today
@pytest.mark.parametrize("text,want", [
    ("and last year", ("2025-01-01", "2025-12-31")), ("this year", ("2026-01-01", "2026-12-31")),
    ("and before last year", (None, "2024-12-31")), ("last month", ("2026-11-01", "2026-11-30")),
    ("and in feb?", ("2024-02-01", "2024-02-29")),              # a month on its own: in the list's year
    ("and the last week of march 2023", ("2023-03-25", "2023-03-31")),
])
def test_a_relative_date_is_counted_from_today_not_from_the_list(text, want):
    p = _follow(text)
    assert p is not None and (p[2], p[3]) == want and p[:2] == (RHEA, "sent")


def test_last_year_in_a_mailbox_that_ended_before_today_is_the_year_before_its_last_email():
    stats = {"date_from": "2023-01-01", "date_to": "2024-06-30"}
    assert _follow("and last year", stats=stats) == (RHEA, "sent", "2023-01-01", "2023-12-31", [])


def test_last_year_after_a_list_of_emails_lists_that_year(site):
    s = site()
    aid = s.ask(f"list all emails we sent to {RHEA} in march 2024").json()["id"]
    assert s.wait(aid)["state"] == "done"
    r = s.post(aid, "/refine", {"text": "and last year", "base_v": s.get(aid)["current_v"], "open": True})
    assert r.json()["kind"] == "new", r.text
    assert "from 2023-01-01 to 2023-12-31" in r.json()["question"]       # the mailbox ends in June 2024


# ------------------------------------------------------------------------------- an order or a count of the list
@pytest.mark.parametrize("text", [
    "the latest emails", "the most recent ones", "just the new ones", "the oldest emails", "only the latest ones",
    "who sent the most emails", "the newest first", "older ones", "the first ones", "the last ones",
    "the ones about the latest invoice", "first 5", "last 3 emails", "only mine", "only ours",
])
def test_an_order_or_a_count_is_never_a_word_to_find(text):
    assert _follow(text) is None
    assert _follow(text, askplan.quick_route(f"list all emails we sent to {RHEA}", today=TODAY)) is None


@pytest.mark.parametrize("text,want", [
    ("and the first week of march?", ("2024-03-01", "2024-03-07")),
    ("the last week of march", ("2024-03-25", "2024-03-31")),
])
def test_first_and_last_in_a_week_of_a_month_are_dates(text, want):
    assert _follow(text) == (RHEA, "sent", *want, [])


def test_the_latest_emails_are_not_searched_for_the_word_latest(site):
    s = site()
    aid = s.ask(f"list all emails we sent to {RHEA}").json()["id"]
    assert s.wait(aid)["state"] == "done"
    r = s.post(aid, "/refine", {"text": "the latest emails", "base_v": s.get(aid)["current_v"], "open": True})
    assert r.status_code == 200, r.text
    assert "latest" not in (r.json().get("question") or "") or r.json()["kind"] != "new"


# ------------------------------------------------------------------------------- a question about someone
@pytest.mark.parametrize("text", [
    "who is selma?", "who is ben?", "who is rhea castellan?", "who's ben", "whos selma", "what is selma",
    "and who is she?", "what's bluepeak", "tell me about ben", "tell me everything about selma",
])
def test_a_question_about_someone_is_not_this_list_changed(text):
    assert _follow(text) is None


def test_who_is_selma_is_not_read_as_emails_we_sent_her(site):
    s = site()
    aid = s.ask(f"list all emails we sent to {RHEA}").json()["id"]
    assert s.wait(aid)["state"] == "done"
    r = s.post(aid, "/refine", {"text": "who is selma?", "base_v": s.get(aid)["current_v"], "open": True})
    assert r.status_code == 200, r.text
    assert not (r.json().get("question") or "").startswith("List all emails")


# ------------------------------------------------------------------------------- what we got
@pytest.mark.parametrize("text,want", [
    ("how many emails did we get that mention the invoice?", (RHEA, "received", "2024-03-01", "2024-03-31",
                                                              ["invoice"])),
    ("the ones we get", (RHEA, "received", "2024-03-01", "2024-03-31", [])),
    ("and what did i get in 2023", (RHEA, "received", "2023-01-01", "2023-12-31", [])),
])
def test_what_we_get_is_what_we_received(text, want):
    assert _follow(text) == want
