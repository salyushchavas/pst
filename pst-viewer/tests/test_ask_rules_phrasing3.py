"""The no-AI rules for lists of emails, third phrasing round: well-known misspellings ("frm", "recieved"), more
dates ("last quarter", "2024 q2", "spring 2024", "03/2024", "may and june 2024", "emails from 2024"), a name
right after the word for emails ("all mails rhea"), "what's the count of", a skill or event word as the word to
find ("about java", "with the word interview"), and follow-ups that narrow a list ("only the ones from 2024",
"how many of those are from 2023") or order it ("oldest first"). Each reading is checked against the synthetic
mailbox with SQL of its own; near misses still go to the AI. Synthetic mailbox only (owner dana@acmetalent.test);
the AI is OracleProvider, never Groq."""
import re
from datetime import date

import pytest

from pstviewer import askplan, indexdb, mails, refine

TODAY = date(2024, 7, 1)          # conftest's "today" for every synthetic ask (the mailbox ends on 2024-06-30)
RHEA = ("rhea@bluepeak.test", "r.castellan@bluepeak.test")
SELMA = ("selma@larkspurtech.test",)
BEN = ("ben@contosohealth.test",)
TARIQ = ("tariq@quillonpartners.test",)
GRACE = ("grace.holloway@northwindbank.test",)


@pytest.fixture(scope="module")
def conn(indexed_small):
    c = indexdb.open_mail(indexed_small.dir)
    yield c
    c.close()


@pytest.fixture(scope="module")
def stats(conn):
    return mails.mailbox_dates(conn)


def _read(conn, stats, text):
    p = askplan.quick_route(text, today=TODAY, stats=stats, known=lambda n: mails.is_known(conn, n))
    assert p is not None and p.route == "mails", text
    return p


def _declined(conn, stats, text):
    """Neither with nor without the mailbox's people do the rules read it: PLAN does."""
    assert askplan.mails_request(text) is None, text
    assert askplan.mails_request(text, known=lambda n: mails.is_known(conn, n)) is None, text
    assert askplan.quick_route(text, today=TODAY, stats=stats, known=lambda n: mails.is_known(conn, n)) is None, text


# ---------------------------------------------------------------------------------------------- truth, by SQL
def truth(conn, *, frm=(), to=(), with_=(), sent=None, d1=None, d2=None, words=()) -> int:
    """Emails counted straight from mail.db: from/to/with these addresses, ours (sent=True) or theirs, between
    these days, that mention these words."""
    names = ",".join("?" * len(mails.SENT_FOLDER_NAMES))
    ours = f"(i.direction = 'sent' OR i.folder_id IN (SELECT id FROM folders WHERE lower(name) IN ({names})))"
    where = ["i.parent_item_id IS NULL", "i.dup_of IS NULL", "i.item_type IN ('mail','post','meeting','report')"]
    args: list = []

    def by(addrs):
        return f"lower(i.sender_email) IN ({','.join('?' * len(addrs))})"

    def got(addrs):
        return f"i.id IN (SELECT item_id FROM recipients WHERE lower(email) IN ({','.join('?' * len(addrs))}))"

    if frm:
        where += [by(frm), f"NOT {ours}"]
        args += [*frm, *mails.SENT_FOLDER_NAMES]
    if to:
        where += [ours, got(to)]
        args += [*mails.SENT_FOLDER_NAMES, *to]
    if with_:
        where.append(f"(({by(with_)} AND NOT {ours}) OR ({ours} AND {got(with_)}))")
        args += [*with_, *mails.SENT_FOLDER_NAMES, *mails.SENT_FOLDER_NAMES, *with_]
    if sent is True:
        where.append(ours)
        args += list(mails.SENT_FOLDER_NAMES)
    if d1:
        where.append("substr(i.date, 1, 10) >= ?")
        args.append(d1)
    if d2:
        where.append("substr(i.date, 1, 10) <= ?")
        args.append(d2)
    for w in words:
        where.append("i.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)")
        args.append(mails._terms([w]))
    return conn.execute(f"SELECT COUNT(*) FROM items i WHERE {' AND '.join(where)}", args).fetchone()[0]


def listed(conn, plan) -> int:
    return mails.mail_rows(conn, plan)["count"]


# ---------------------------------------------------------------------------------------------- what is read now
# (question, (person, direction, from, to, words), the truth's own reading)
READ = [
    # well-known misspellings
    ("mails frm rhea", ("rhea", "received", None, None, []), dict(frm=RHEA)),
    ("emails form selma", ("selma", "received", None, None, []), dict(frm=SELMA)),
    ("emails we recieved from selma", ("selma", "received", None, None, []), dict(frm=SELMA)),
    ("emails we recived from selma", ("selma", "received", None, None, []), dict(frm=SELMA)),
    ("emials from ben", ("ben", "received", None, None, []), dict(frm=BEN)),
    (f"emails form {SELMA[0]}", (SELMA[0], "received", None, None, []), dict(frm=SELMA)),
    # dates
    ("emails from selma last quarter", ("selma", "received", "2024-04-01", "2024-06-30", []),
     dict(frm=SELMA, d1="2024-04-01", d2="2024-06-30")),
    ("emails from selma previous quarter", ("selma", "received", "2024-04-01", "2024-06-30", []),
     dict(frm=SELMA, d1="2024-04-01", d2="2024-06-30")),
    ("emails from rhea in 2024 q2", ("rhea", "received", "2024-04-01", "2024-06-30", []),
     dict(frm=RHEA, d1="2024-04-01", d2="2024-06-30")),
    ("emails from rhea in spring 2024", ("rhea", "received", "2024-03-01", "2024-05-31", []),
     dict(frm=RHEA, d1="2024-03-01", d2="2024-05-31")),
    ("emails from rhea in 03/2024", ("rhea", "received", "2024-03-01", "2024-03-31", []),
     dict(frm=RHEA, d1="2024-03-01", d2="2024-03-31")),
    ("emails from rhea in 2024-03", ("rhea", "received", "2024-03-01", "2024-03-31", []),
     dict(frm=RHEA, d1="2024-03-01", d2="2024-03-31")),
    ("emails from rhea in may and june 2024", ("rhea", "received", "2024-05-01", "2024-06-30", []),
     dict(frm=RHEA, d1="2024-05-01", d2="2024-06-30")),
    ("emails we sent in the second half of 2023", (None, "sent", "2023-07-01", "2023-12-31", []),
     dict(sent=True, d1="2023-07-01", d2="2023-12-31")),
    ("emails from 2024", (None, "any", "2024-01-01", "2024-12-31", []), dict(d1="2024-01-01", d2="2024-12-31")),
    ("how many emails from 2023", (None, "any", "2023-01-01", "2023-12-31", []),
     dict(d1="2023-01-01", d2="2023-12-31")),
    # wording
    ("all mails rhea", ("rhea", "any", None, None, []), dict(with_=RHEA)),
    ("what's the count of emails grace sent", ("grace", "received", None, None, []), dict(frm=GRACE)),
    ("whats the number of emails from selma", ("selma", "received", None, None, []), dict(frm=SELMA)),
    # a skill or event word as the word to find
    ("emails from selma with the word interview", ("selma", "received", None, None, ["interview"]),
     dict(frm=SELMA, words=["interview"])),
    ("emails from selma about offer", ("selma", "received", None, None, ["offer"]), dict(frm=SELMA, words=["offer"])),
    ("list emails from tariq about java", ("tariq", "received", None, None, ["java"]),
     dict(frm=TARIQ, words=["java"])),
    ("emails from grace about java developer", ("grace", "received", None, None, ["java", "developer"]),
     dict(frm=GRACE, words=["java", "developer"])),
    ("emails about java", (None, "any", None, None, ["java"]), dict(words=["java"])),
    ("emails from selma about interview in 2024", ("selma", "received", "2024-01-01", "2024-12-31", ["interview"]),
     dict(frm=SELMA, d1="2024-01-01", d2="2024-12-31", words=["interview"])),
    ("emails from selma about contract", ("selma", "received", None, None, ["contract"]),
     dict(frm=SELMA, words=["contract"])),
]


# the one reading checked as before: Selma never wrote about a contract
ZERO = {"emails from selma about contract"}


@pytest.mark.parametrize("text,want,spec", READ, ids=[r[0] for r in READ])
def test_each_phrasing_is_read_exactly_and_counts_what_sql_counts(conn, stats, text, want, spec):
    p = _read(conn, stats, text)
    assert (p.person, p.direction, p.date_from, p.date_to, p.extra_terms) == want
    n = truth(conn, **spec)
    assert n > 0 or text in ZERO, (text, n)            # a real check, not 0 = 0
    assert listed(conn, p) == n, text


def test_the_truth_is_not_trivial(conn):
    """The SQL above tells the readings apart (spring is not the whole year, "with" is more than "from")."""
    assert truth(conn, frm=RHEA, d1="2024-03-01", d2="2024-05-31") < truth(conn, frm=RHEA, d1="2024-01-01",
                                                                          d2="2024-12-31")
    assert truth(conn, with_=RHEA) > truth(conn, frm=RHEA)
    assert truth(conn, frm=SELMA, words=["interview"]) < truth(conn, frm=SELMA)


# ---------------------------------------------------------------------------------------------- near misses
@pytest.mark.parametrize("text", [
    # misspellings: only the well-known ones, and "form"/"frm" only before someone here
    "emails fro selma", "emails recieveed from selma", "the email form selma filled",
    "emails form data", "emails form submissions", "mails frm nobodyhere",
    # dates
    "emails from selma in the last quarter", "emails from selma in the past quarter", "emails from rhea in winter 2024",
    "emails from rhea in spring", "emails from rhea in early spring 2024", "emails from rhea in 13/2024",
    "emails from rhea in april and june 2024", "emails from rhea in 2024 and 2023", "emails from 2024 on",
    "emails we sent from 2024", "emails from 2024 to rhea", "emails sent in the second half of 2023",
    "emails from rhea in 2024-25",
    # wording
    "all mails invoice", "all mails bench", "emails rhea selma", "what's the count of emails grace sent back",
    "what's in the emails grace sent", "what's new in emails from rhea",
    # skill and event words outside "about"
    "java emails from tariq", "interview emails from selma", "emails from selma who interviewed",
    "emails about java developer", "emails from selma about offer and interview",
    "emails from grace about java developers we placed",
])
def test_a_near_miss_still_goes_to_the_ai(conn, stats, text):
    _declined(conn, stats, text)


def test_a_misspelt_from_is_never_a_person_when_no_one_here_has_the_name(conn, stats):
    for text in ("emails form data", "emails form submissions", "mails frm nobodyhere"):
        p = askplan.quick_route(text, today=TODAY, stats=stats, known=lambda n: mails.is_known(conn, n))
        assert p is None or p.person is None, text


def test_frm_is_only_from_before_someone():
    """"emails about the frm exam": a word to find, never "from"."""
    assert askplan.mails_request("emails about the frm exam")["terms"] == ["frm", "exam"]


def test_a_name_right_after_the_word_for_emails_needs_the_mailbox():
    """"all mails rhea" with no one to ask (the text alone): PLAN reads it, never "rhea" guessed as someone."""
    assert askplan.mails_request("all mails rhea") is None
    assert askplan.mails_request("mails frm rhea") is None


def test_last_quarter_is_the_calendar_quarter_before_this_one():
    read = askplan._read_dates("emails from selma last quarter", date(2024, 2, 10), {})
    assert read[:2] == (date(2023, 10, 1), date(2023, 12, 31))
    read = askplan._read_dates("emails from selma this quarter", date(2024, 5, 10), {})
    assert read[:2] == (date(2024, 4, 1), date(2024, 5, 10))
    # "the last quarter of 2023", "last quarter 2023": Q4 2023
    assert askplan._read_dates("emails in the last quarter of 2023", TODAY, {})[:2] == (date(2023, 10, 1),
                                                                                     date(2023, 12, 31))


@pytest.mark.parametrize("text,want", [
    ("in summer 2023", (date(2023, 6, 1), date(2023, 8, 31))),
    ("in fall 2023", (date(2023, 9, 1), date(2023, 11, 30))),
    ("in autumn of 2023", (date(2023, 9, 1), date(2023, 11, 30))),
    ("in 2023 h2", (date(2023, 7, 1), date(2023, 12, 31))),
    ("in 2023 and 2024", (date(2023, 1, 1), date(2024, 12, 31))),
    ("in 12/2023", (date(2023, 12, 1), date(2023, 12, 31))),
])
def test_more_dates_read_exactly(text, want):
    assert askplan._read_dates(text, TODAY, {})[:2] == want


def test_a_season_answer_says_its_dates(conn, stats):
    p = _read(conn, stats, "emails from rhea in spring 2024")
    info = mails.mail_rows(conn, p)
    assert "from 2024-03-01 to 2024-05-31" in mails.headline(info, p)


def test_a_word_to_find_answer_says_the_emails_mention_it(conn, stats):
    p = _read(conn, stats, "emails from selma about offer")
    assert "that mention “offer”" in mails.headline(mails.mail_rows(conn, p), p)


# ---------------------------------------------------------------------------------------------- follow-ups
def _follow(conn, stats, text, before):
    base = askplan.quick_route(before, today=TODAY, stats=stats, known=lambda n: mails.is_known(conn, n))
    assert base is not None and base.route == "mails"
    return askplan.mails_follow_up(text, base, today=TODAY, stats=stats, known=lambda n: mails.is_known(conn, n))


FOLLOW = [
    ("emails from rhea", "only the ones from 2024", ("2024-01-01", "2024-12-31")),
    ("emails from rhea", "from 2024 only", ("2024-01-01", "2024-12-31")),
    ("emails from rhea", "only 2024", ("2024-01-01", "2024-12-31")),
    ("emails from rhea", "how many of those are from 2023", ("2023-01-01", "2023-12-31")),
    ("emails from rhea", "how many of them were in march 2024", ("2024-03-01", "2024-03-31")),
    # narrowed, never widened: "only march" after a list of 2024 is March 2024
    ("emails from rhea in 2024", "only march", ("2024-03-01", "2024-03-31")),
    ("emails from rhea in 2024", "how many of those are in march", ("2024-03-01", "2024-03-31")),
]


@pytest.mark.parametrize("before,text,dates", FOLLOW, ids=[f"{b} / {t}" for b, t, _ in FOLLOW])
def test_a_follow_up_that_narrows_the_list_counts_what_sql_counts(conn, stats, before, text, dates):
    p = _follow(conn, stats, text, before)
    assert p is not None and (p.person, p.direction, p.date_from, p.date_to, p.extra_terms) == \
        ("rhea", "received", *dates, [])
    n = truth(conn, frm=RHEA, d1=dates[0], d2=dates[1])
    assert n > 0 and listed(conn, p) == n


@pytest.mark.parametrize("before,text", [
    ("emails from rhea in 2024", "how many of those are from 2023"),      # none of these: the AI says so
    ("emails from rhea in 2024", "only 2023"),
    ("emails from rhea in march 2024", "only 2024"),                       # nothing changed
    ("emails from rhea", "how many of those are from selma"),             # of Rhea's, none, or Selma's?
    ("emails from rhea", "how many of those did we send"),
    ("emails from rhea", "only the ones from 2024 on"),
    ("emails from rhea", "and from 2024"),
    ("emails from rhea in 2024", "how many of those are from march"),    # since March, or during it?
    ("emails from rhea", "how many?"),
    ("emails from rhea", "how many"),
    ("emails from rhea", "oldest first"),
    ("emails from rhea", "sort by oldest first"),
    ("emails from rhea", "the oldest ones"),
    ("emails from rhea", "and in april and may"),
])
def test_a_follow_up_the_rules_do_not_read_as_a_new_list(conn, stats, before, text):
    assert _follow(conn, stats, text, before) is None


@pytest.mark.parametrize("text,order", [
    ("oldest first", "asc"), ("sort by oldest first", "asc"), ("sorted by earliest first", "asc"),
    ("newest first", "desc"), ("sort by newest first", "desc"), ("latest first", "desc"), ("Oldest first.", "asc"),
])
def test_oldest_or_newest_first_sorts_a_list_of_emails_by_date(text, order):
    plan = askplan.mails_plan("rhea", direction="received")
    assert refine.parse_local(text, mails.mail_columns(), plan) == [{"op": "sort", "column": "date", "order": order}]


@pytest.mark.parametrize("text", ["the oldest ones", "oldest 5", "oldest first 5", "only the oldest first",
                                  "oldest first except ben"])
def test_which_of_them_is_never_a_sort(text):
    plan = askplan.mails_plan("rhea", direction="received")
    assert refine.parse_local(text, mails.mail_columns(), plan) is None


def test_oldest_first_is_only_for_a_list_of_emails(plan_factory):
    assert refine.parse_local("oldest first", mails.mail_columns(), plan_factory()) is None


# ---------------------------------------------------------------------------------------------- end to end
pytest.importorskip("httpx")

from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401  (site is a fixture)

_COUNT = re.compile(r"^(?:(\d[\d,]*) emails?|I found no emails?)\b")


def _answer(s, text):
    before = len(s.provider.requests)
    aid = s.ask(text).json()["id"]
    a = s.wait(aid)
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        plan = st.plan()
    return a, plan, [r.purpose for r in s.provider.requests[before:]]


def _said_count(a) -> int:
    said = a["answer"]["text"]
    m = _COUNT.match(said)
    assert m, said
    return int(m.group(1).replace(",", "")) if m.group(1) else 0


@pytest.mark.parametrize("text,spec,says", [
    ("mails frm rhea", dict(frm=RHEA), "we received from Rhea Castellan"),
    ("emails we recieved from selma", dict(frm=SELMA), "we received from Selma Brightman"),
    ("emails from rhea in spring 2024", dict(frm=RHEA, d1="2024-03-01", d2="2024-05-31"),
     "from 2024-03-01 to 2024-05-31"),
    ("emails from 2024", dict(d1="2024-01-01", d2="2024-12-31"), "emails in 2024."),
    ("all mails rhea", dict(with_=RHEA), "with Rhea Castellan"),
    ("emails from selma with the word interview", dict(frm=SELMA, words=["interview"]), "that mention “interview”"),
    ("list emails from tariq about java", dict(frm=TARIQ, words=["java"]), "that mention “java”"),
])
def test_answered_with_no_ai_and_the_exact_count(site, conn, text, spec, says):
    s = site()
    a, plan, ai = _answer(s, text)
    assert ai == [] and plan.source == "quick", (ai, plan.source)
    assert a["state"] == "done" and says in a["answer"]["text"], a["answer"]
    assert _said_count(a) == truth(conn, **spec)


def _chat(s, text, first):
    aid = s.ask(first).json()["id"]
    assert s.wait(aid)["state"] == "done"
    r = s.post(aid, "/refine", {"text": text, "base_v": s.get(aid)["current_v"], "open": True})
    assert r.status_code == 200, r.text
    return aid, r.json()


@pytest.mark.parametrize("text,d1,d2", [
    ("only the ones from 2024", "2024-01-01", "2024-12-31"),
    ("from 2024 only", "2024-01-01", "2024-12-31"),
    ("how many of those are from 2023", "2023-01-01", "2023-12-31"),
])
def test_a_narrowing_follow_up_is_answered_with_no_ai_and_the_exact_count(site, conn, text, d1, d2):
    s = site()
    _aid, j = _chat(s, text, "emails from rhea")
    assert j["kind"] == "new" and j["question"].endswith(f"from {d1} to {d2}"), j
    assert s.provider.requests == []
    nid = s.c.post(s.url("/asks"), json={"request": j["question"], "shown": text}, headers={"X-PSTV": "1"}).json()["id"]
    a = s.wait(nid)
    assert _said_count(a) == truth(conn, frm=RHEA, d1=d1, d2=d2)
    assert s.provider.requests == []


@pytest.mark.parametrize("text,desc", [("oldest first", False), ("sort by oldest first", False),
                                       ("newest first", True)])
def test_oldest_first_sorts_the_list_with_no_ai(site, text, desc):
    s = site()
    aid, j = _chat(s, text, "emails from rhea")
    assert j["kind"] != "queued", j
    assert s.provider.requests == []
    rows = s.table(aid, tab="answer", offset=0, limit=500)["rows"]
    days = [str(r["cells"]["date"]["v"]) for r in rows if (r["cells"].get("date") or {}).get("v")]
    assert len(days) > 2 and days == sorted(days, reverse=desc), days


# "how many?" is the count of the list shown, made in app.py (test_ask_perfect4.py), not a new list
@pytest.mark.parametrize("text", ["the oldest ones", "only 2023 and the oldest"])
def test_what_the_rules_do_not_read_after_a_list_goes_to_the_ai(site, text):
    s = site()
    _aid, j = _chat(s, text, "emails from rhea in 2024")
    assert j["kind"] == "queued", j
