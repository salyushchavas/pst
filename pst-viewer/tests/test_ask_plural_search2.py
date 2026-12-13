"""Word search for written answers, rounds two and three (funnel.top_conversations): a short lower-case word finds
its real forms as whole words ("bill" finds billing, "join" finds joined, "pay" finds paid and payments), and so
does an -s form ("bills", "joins", "submits") and a short word for a longer one ("dev", "subs"); a known name
typed with a capital stays as written ("Ben" is not "bench" or "Benning"), while a capital no one's name has
("Bill rates for our placements?") or a word typed in lower case ("bill rates", even with a contact called Bill)
is a word; an attachment is searched with whole forms and a few endings, never as the start of a longer word
("harbor" is not the resume line "Harborview Logistics"). Synthetic mailbox only (owner dana@acmetalent.test);
the AI is OracleProvider, never Groq."""
import json
import sqlite3

import pytest

from fake_ai import OracleProvider
from pstviewer import askplan, funnel, indexdb
from pstviewer.askstore import AskStore


@pytest.fixture(scope="module")
def conn(indexed_small):
    c = indexdb.open_mail(indexed_small.dir)
    yield c
    c.close()


def ask(conn, *words: str, fallback: bool = False) -> funnel.FunnelResult:
    plan = askplan.answer_plan("a question")
    plan.extra_terms = list(words)
    return funnel.top_conversations(conn, plan, fallback=fallback)


def found(res: funnel.FunnelResult) -> set[int]:
    return {i for r in res.ranked for i in r.item_ids}


def eligible(conn) -> set[int]:
    return {r[0] for r in conn.execute("SELECT item_id FROM ix.item_flags")}


def in_emails(conn, *words: str) -> set[int]:
    out: set[int] = set()
    for w in words:
        out |= {r[0] for r in conn.execute("SELECT rowid FROM fts WHERE fts MATCH ?", (f'"{w}"',))}
    return out & eligible(conn)


def in_attachments(conn, *words: str) -> set[int]:
    out: set[int] = set()
    for w in words:
        out |= set(funnel._Index(conn).fts_att(w))
    return out & eligible(conn)


def holders(conn, *words: str) -> set[int]:
    return in_emails(conn, *words) | in_attachments(conn, *words)


def _match(docs: dict[int, str], word: str, *, attachment: bool = False) -> set[int]:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE t USING fts5(text, tokenize='unicode61 remove_diacritics 2', prefix='2 3')")
    db.executemany("INSERT INTO t(rowid, text) VALUES (?, ?)", docs.items())
    expr = funnel._word_match(word, attachment=attachment)
    return {r[0] for r in db.execute("SELECT rowid FROM t WHERE t MATCH ?", (expr,))}


# ---------------------------------------------------------------------------------------------- short words
DOCS = {1: "Billing through Larkspur Tech", 2: "The bill is attached", 3: "Two bills are late", 4: "We billed them",
        5: "Hugo has joined Tailspin", 6: "He is joining Monday", 7: "Join the call", 8: "She joins in May",
        9: "The invoice was paid", 10: "Payments are due", 11: "One payment", 12: "Paying on Friday",
        13: "They signed the SOW", 14: "Signing today", 15: "We planned it", 16: "Planning notes",
        17: "Shipped the laptop", 18: "A shipment", 19: "We hired two", 20: "Hiring now", 21: "Copied you",
        22: "Copies of the SOW",
        # other words that start the same way
        40: "Bluepeak bench update", 41: "Benning Road", 42: "Our partners at Bluepeak", 43: "See you later",
        44: "My former employer", 45: "Joiner Street", 46: "Billingsley Avenue", 47: "Payroll is done",
        48: "Signature attached", 49: "Planing the wood", 50: "Hiroshi Tanaka", 51: "Copyright notice",
        52: "Planet Fitness", 53: "Shipley Lane", 54: "Benjamin Ashford", 55: "Paycheck stub"}


@pytest.mark.parametrize("word,want", [
    ("bill", {1, 2, 3, 4}), ("join", {5, 6, 7, 8}), ("pay", {9, 10, 11, 12}), ("sign", {13, 14}),
    ("plan", {15, 16}), ("ship", {17, 18}), ("hire", {19, 20}), ("copy", {21, 22}),
])
def test_a_short_lower_case_word_finds_its_forms_and_nothing_longer(word, want):
    # "plan" -> planned, planning (the n doubled), not "Planet" or "planing"; "pay" -> paid, payments, not "Payroll"
    assert _match(DOCS, word) == want
    assert _match(DOCS, word, attachment=True) == want


@pytest.mark.parametrize("word", ["ben", "late", "form", "part"])
def test_a_short_word_never_finds_a_different_word(word):
    # "late" is not "later", "form" is not "former", "part" is not "partners", "ben" is not "bench" or "Benjamin"
    got = _match(DOCS, word)
    assert not got & {40, 42, 43, 44, 54}, got


def test_a_persons_name_is_the_word_and_its_plural():
    # "ben" as a word would also be "benning" ("Benning Road"); as Ben Achterberg's name it is only ben, bens
    assert "benning" in funnel._word_forms("ben")[0]
    assert funnel._word_forms("ben", name=True) == (["ben", "bens"], False)


@pytest.mark.parametrize("word", ["Ben", "Bill", "Java", "Join"])
def test_a_short_word_typed_with_a_capital_is_the_word_and_its_plural(word):
    forms, longer = funnel._word_forms(word)
    assert forms == [word.lower(), word.lower() + "s"] and not longer


@pytest.mark.parametrize("word,want", [
    ("bill", ["billed", "billing"]), ("join", ["joined", "joining"]), ("sign", ["signed", "signing"]),
    ("pay", ["paid", "paying", "payment", "payments"]), ("plan", ["planned", "planning"]),
    ("quit", ["quitting"]), ("ship", ["shipped", "shipping", "shipment"]), ("hire", ["hired", "hiring"]),
    ("copy", ["copies", "copied", "copying"]), ("tax", ["taxes", "taxed", "taxing"]),
    ("agree", ["agreed", "agreeing", "agreement"]), ("submit", ["submitted", "submitting"]),
    ("open", ["opened", "opening"]), ("manage", ["managed", "managing", "manager", "management"]),
])
def test_the_forms_are_spelled_as_english_spells_them(word, want):
    forms, _ = funnel._word_forms(word)
    assert set(want) <= set(forms), forms
    assert "planing" not in forms and "feed" not in funnel._word_forms("fee")[0]


def test_the_bill_join_pay_and_sign_questions_find_their_emails(conn):
    # the mailbox says "Billing through Larkspur Tech", "has joined Tailspin Retail", "payments", "signed"
    for word, forms in [("bill", ("billing",)), ("join", ("joined", "joining")), ("pay", ("payments",)),
                        ("sign", ("signed",))]:
        want = holders(conn, *forms)
        assert want, word
        assert found(ask(conn, word)) >= want, word


def test_a_bill_rate_question_reads_the_billing_emails(conn):
    billing = in_emails(conn, "billing")
    for q in ("what are the bill rates for our placements?", "what is the bill rate for the Java developer role?",
              "when did our consultants join their clients?"):
        res = funnel.top_conversations(conn, askplan.answer_plan(q), limit=12)
        assert res.stages[0]["label"] == "best matches for the words of your question", q
        want = billing if "bill" in q else in_emails(conn, "joined", "joining")
        assert all(set(r.item_ids) & want for r in res.ranked[:12]), q


def test_the_bill_rate_question_is_answered_from_the_billing_emails(indexed_small, ask_runner):
    code, ask_dir = ask_runner(indexed_small, "what do the emails say about the bill rate?",
                               OracleProvider(indexed_small.truth))
    with AskStore(ask_dir) as s:
        assert s.stages()[0]["label"] == "best matches for the words of your question", s.stages()
        assert all(r.match == "mentions bill" for r in s.ranked()[:3]), [r.match for r in s.ranked()]


# ---------------------------------------------------------------------------------------------- names stay exact
def test_a_known_persons_name_stays_as_written(conn):
    # Ben Achterberg and Rhea Castellan are in the directory; "Bill" and "Join" are nobody's name here, and a
    # word typed in lower case is a word ("bill rates"): its forms ("benning") are not another word in this mailbox
    plan = askplan.answer_plan("a question")
    assert funnel._name_words(conn, plan, ["ben", "rhea", "Bill", "Join", "Ben", "Selma"]) == {"Ben"}
    for word in ("Ben", "ben"):
        res = ask(conn, word)
        assert found(res) and found(res) <= holders(conn, "ben", "bens")
        assert not found(res) & (in_emails(conn, "bench") - in_emails(conn, "ben"))


def test_a_capitalised_short_word_no_one_is_called_finds_the_longer_forms(conn):
    # "Bill" is nobody's name here, and a capital may only start the question ("Bill rates for our
    # placements?"): no email says bill or bills, so the "Billing" emails are found; "Java" is a skill
    assert not holders(conn, "bill", "bills") and in_emails(conn, "billing")
    assert found(ask(conn, "Bill")) >= in_emails(conn, "billing")
    assert found(ask(conn, "Java")) <= holders(conn, "java", "javas")


def test_parties_still_never_finds_partners(conn):
    assert holders(conn, "partners") and ask(conn, "parties").ranked == [] and ask(conn, "part").ranked == []


# ---------------------------------------------------------------------------------------------- attachments
def test_harbor_is_not_the_start_of_harborview_in_a_resume(conn):
    # 41 resumes say "Senior Engineer, Harborview Logistics"; one email's signature says "400 Harbor Blvd"
    harborview = in_attachments(conn, "harborview") - holders(conn, "harbor")
    assert len(harborview) > 30 and holders(conn, "harbor")
    res = ask(conn, "harbor")
    assert found(res) == holders(conn, "harbor"), len(found(res))
    assert not found(res) & harborview


@pytest.mark.parametrize("word,want,never", [
    ("harbor", {1, 2, 3}, {4}), ("agree", {5, 6, 7, 8}, set()), ("manage", {9, 10, 11}, set()),
    ("submit", {12, 13}, set()), ("plan", {14}, {15}),
])
def test_an_attachment_finds_whole_forms_and_a_few_endings(word, want, never):
    docs = {1: "Harbor Blvd", 2: "Two harbors", 3: "Harbored", 4: "Harborview Logistics", 5: "The agreement",
            6: "Agreed rate", 7: "Agreeing to terms", 8: "We agree", 9: "Hiring manager", 10: "Managed services",
            11: "Managing the team", 12: "Submitted Monday", 13: "Submit by Friday", 14: "Planning",
            15: "Planetary"}
    assert _match(docs, word, attachment=True) == want
    assert not _match(docs, word, attachment=True) & never


def test_a_word_not_only_letters_is_as_written_in_an_attachment():
    assert funnel._word_match("c2c", attachment=True) == '"c2c"'
    assert funnel._word_match("part-time", attachment=True) == '"part-time"'
    assert funnel._word_match("c2c") == '"c2c"*'          # an email: as before


def test_attachments_still_find_the_planning_resume_lines(conn):
    # resumes say "planning"; "plan" (a short word) finds it as a whole form, the same as in an email
    want = in_attachments(conn, "planning")
    assert want and found(ask(conn, "plan")) >= want


# ---------------------------------------------------------------------------------------------- -s forms
# An -s form finds its word's other forms: "bills" finds the "Billing" emails, "joins" the "has joined" ones and
# "submits" the "submitted" ones. A short one ("bills", "notes") adds them only when over three times as many
# emails hold them as the word or its singular, ranked after those, so "notes" (six emails) does not also read
# the one email that says "as noted".
@pytest.mark.parametrize("word,forms", [
    ("bills", ("billing",)), ("joins", ("joined", "joining")), ("signs", ("signed",)), ("pays", ("payments",)),
    ("confirms", ("confirmed",)), ("accepts", ("accepted",)), ("submits", ("submitted", "submit")),
])
def test_an_s_form_finds_the_other_forms_of_its_word(conn, word, forms):
    want = holders(conn, *forms)
    assert want and not holders(conn, word)
    res = ask(conn, word)
    assert found(res) >= want, (word, sorted(want - found(res)))


@pytest.mark.parametrize("q,forms", [
    ("what do the emails say about bills?", ("billing",)), ("who joins next month?", ("joined", "joining")),
    ("who confirms the start dates?", ("confirmed",)),
])
def test_an_s_form_question_reads_the_emails_that_hold_its_word(conn, q, forms):
    # before: no email said bills or bill, and the answer was read from the newest unrelated conversations
    res = funnel.top_conversations(conn, askplan.answer_plan(q), limit=12)
    assert res.stages[0]["label"] == "best matches for the words of your question", (q, res.stages)
    assert found(res) >= holders(conn, *forms), q


@pytest.mark.parametrize("q,title", [("what do the emails say about bills?", "Submission - "),
                                     ("who joins next month?", " has joined ")])
def test_an_s_form_question_is_answered_from_the_emails_that_hold_its_word(indexed_small, ask_runner, q, title):
    code, ask_dir = ask_runner(indexed_small, q, OracleProvider(indexed_small.truth))
    with AskStore(ask_dir) as s:
        assert s.plan().route == "answer"
        assert s.stages()[0]["label"] == "best matches for the words of your question", s.stages()
        assert any(title in r.title for r in s.ranked()[:3]), [r.title for r in s.ranked()[:3]]


def test_a_short_plural_adds_its_other_forms_only_when_nothing_holds_it(conn):
    assert funnel._word_forms("bills") == (["bills", "bill"], False)
    assert {"billed", "billing"} <= set(funnel._more_forms("bills"))
    assert {"joined", "joining"} <= set(funnel._more_forms("joins"))
    assert {"paid", "paying", "payment", "payments"} <= set(funnel._more_forms("pays"))
    assert {"submitted", "submitting"} <= set(funnel._word_forms("submits")[0])    # a long word: always
    parties = funnel._word_forms("parties")[0] + funnel._more_forms("parties")
    assert "partied" in parties and not any(f.startswith("partn") or f == "part" for f in parties)
    assert "new" not in funnel._word_forms("news")[0] and not funnel._more_forms("news")
    # "notes" is in the tracker's attachments and "note" in three emails: the "as noted" email is not added
    assert holders(conn, "notes", "note") and in_emails(conn, "noted") - holders(conn, "notes", "note")
    assert found(ask(conn, "notes")) == holders(conn, "notes", "note")
    assert ask(conn, "parties").ranked == []


@pytest.mark.parametrize("word,forms", [("dev", ("developer",)), ("devs", ("developer",)), ("sub", ("submission",)),
                                        ("subs", ("submission",))])
def test_a_short_word_for_a_longer_one_finds_it(conn, word, forms):
    # the mailbox says "Java Developer" and "Submission - Chen Wexley - Java"; only two emails say "dev"
    want = holders(conn, *forms)
    assert len(want) > 50 and len(holders(conn, word)) < 5
    assert found(ask(conn, word)) >= want


# ---------------------------------------------------------------------------------------------- capitals and names
def test_a_capital_is_a_name_only_when_the_mailbox_knows_the_name(conn):
    # Ben Achterberg and Rhea Castellan write to the mailbox and Java is a skill; "Tech Hiring Digest" is a
    # newsletter, "Vendor Desk 00" a bcc list and "Bench Partner 01" a hotlist, so their words are no one's name
    plan = askplan.answer_plan("a question")
    words = ["Ben", "Rhea", "Java", "Bill", "Pay", "Join", "Tech", "Desk", "Bench", "ben", "tech", "bill"]
    assert funnel._name_words(conn, plan, words) == {"Ben", "Rhea", "Java"}
    plan.person = "bill"                                 # the person the question is about stays as written
    assert funnel._name_words(conn, plan, ["bill"]) == {"bill"}


@pytest.mark.parametrize("q,forms", [
    ("Bill rates for our placements?", ("billing",)), ("Pay rates?", ("payments",)),
    ("Join dates for our consultants?", ("joined",)), ("Bills from Larkspur?", ("billing",)),
])
def test_a_capital_that_starts_a_question_is_not_a_name(conn, q, forms):
    # before: "Bill" was read as a name (bill, bills) and the answer came from the newest unrelated conversations
    res = funnel.top_conversations(conn, askplan.answer_plan(q), limit=12)
    assert res.stages[0]["label"] == "best matches for the words of your question", (q, res.stages)
    assert found(res) >= holders(conn, *forms), q


def test_a_known_name_typed_with_a_capital_stays_as_written(conn):
    # "Ben" is Ben Achterberg (not "Bluepeak bench update"), "Java" is the skill (not JavaScript)
    res = ask(conn, "Ben")
    assert found(res) and found(res) <= holders(conn, "ben", "bens")
    assert found(ask(conn, "Java")) <= holders(conn, "java", "javas")


def _with_contact(session, name: str, email: str) -> None:
    """A synthetic contact added to a copy of the directory, with one ordinary email of the mailbox."""
    db = sqlite3.connect(indexdb.db_path(session.dir))
    try:
        item = db.execute("SELECT item_id FROM item_flags WHERE mass = 0 ORDER BY item_id LIMIT 1").fetchone()[0]
        pid = db.execute("SELECT max(pid) + 1 FROM people").fetchone()[0]
        db.execute("INSERT INTO people(pid, email, name, names, name_key, domain, kind, n_from, n_to) "
                   "VALUES (?, ?, ?, ?, ?, ?, 'external', 0, 1)",
                   (pid, email, name, json.dumps([name]), " ".join(sorted(name.lower().split())),
                    email.split("@")[1]))
        db.execute("INSERT INTO person_items(pid, item_id, role) VALUES (?, ?, 'cc')", (pid, item))
        db.commit()
    finally:
        db.close()


def test_a_contact_called_bill_does_not_stop_bill_rates_finding_the_billing_emails(indexed_small, session_copy):
    session = session_copy(indexed_small)
    _with_contact(session, "Bill Ostrander", "bill@fabrikamstaff.test")
    conn = indexdb.open_mail(session.dir)
    try:
        billing = in_emails(conn, "billing")
        for q in ("what are the bill rates for our placements?", "what is the bill rate for the Java role?"):
            res = funnel.top_conversations(conn, askplan.answer_plan(q), limit=12)
            assert res.stages[0]["label"] == "best matches for the words of your question", (q, res.stages)
            assert found(res) >= billing, q
        # typed with a capital, Bill is the contact's name first; no email says bill or bills, so the "Billing"
        # emails are read ("Bill rates for our placements?" only starts with a capital)
        assert funnel._name_words(conn, askplan.answer_plan("a question"), ["Bill", "bill"]) == {"Bill"}
        assert found(ask(conn, "Bill")) >= billing
    finally:
        conn.close()


# ---------------------------------------------------------------------------------------------- round four
# A real mailbox holds the bare word somewhere: meeting invites say "Join Microsoft Teams Meeting", a contact
# signs "Thanks, Bill". An -s question still reads the emails that hold its word's other forms ("has joined",
# "Billing"), after the few that hold the word; and "Bill" typed with a capital, with a contact called Bill,
# still reads the "Billing" emails after his.
def _copy(indexed_small, tmp_path_factory, name: str):
    import shutil

    import synth
    dest = tmp_path_factory.mktemp(name) / "session"
    shutil.copytree(indexed_small.dir, dest, ignore=shutil.ignore_patterns("asks"))
    return synth.load(dest)


def _say(session, n: int, body: str, *, sender: str = "", not_holding: tuple[str, ...] = ()) -> list[int]:
    """Synthetic text added to n ordinary emails of a copy of the mailbox that hold none of the words given (and
    with sender, to who sent them), its search index rebuilt: the emails changed."""
    conn = indexdb.open_mail(session.dir)
    try:
        skip = holders(conn, *not_holding)
        ids = [r[0] for r in conn.execute("SELECT item_id FROM ix.item_flags WHERE mass = 0 ORDER BY item_id")
               if r[0] not in skip][:n]
    finally:
        conn.close()
    db = sqlite3.connect(session.dir / "mail.db")
    try:
        db.executemany("UPDATE items SET body_text = body_text || ?, sender_text = sender_text || ? WHERE id = ?",
                       [(" " + body, " " + sender if sender else "", i) for i in ids])
        db.execute("INSERT INTO fts(fts) VALUES ('rebuild')")
        db.commit()
    finally:
        db.close()
    return ids


@pytest.fixture(scope="module")
def invites(indexed_small, tmp_path_factory):
    """(conn, ids): a copy of the mailbox where two ordinary emails are Teams invites ("Join ... join")."""
    session = _copy(indexed_small, tmp_path_factory, "invites")
    ids = _say(session, 2, "Join Microsoft Teams Meeting. Click here to join the meeting",
               not_holding=("joined", "joining"))
    conn = indexdb.open_mail(session.dir)
    yield conn, ids
    conn.close()


@pytest.fixture(scope="module")
def signed(indexed_small, tmp_path_factory):
    """(conn, ids): a copy of the mailbox with a contact Bill Ostrander (bill@fabrikamstaff.test) in the
    directory who sent two ordinary emails signed "Thanks, Bill"."""
    session = _copy(indexed_small, tmp_path_factory, "signed")
    ids = _say(session, 2, "Thanks, Bill", sender="Bill Ostrander bill@fabrikamstaff.test",
               not_holding=("billing",))
    _with_contact(session, "Bill Ostrander", "bill@fabrikamstaff.test")
    conn = indexdb.open_mail(session.dir)
    yield conn, ids
    conn.close()


def _holding(res: funnel.FunnelResult, ids: set[int], n: int = 12) -> int:
    """How many of the first n conversations hold one of these emails."""
    return sum(1 for r in res.ranked[:n] if set(r.item_ids) & ids)


@pytest.mark.parametrize("q,least", [("who joins next month?", 11), ("what do the emails say about joins?", 11),
                                     ("who joins Contoso?", 8)])
def test_joins_still_reads_has_joined_when_two_invites_say_join(invites, q, least):
    # before: the two invites were all "joins" found, and the answer read one conversation with no "joined"
    conn, teams = invites
    joined = in_emails(conn, "joined", "joining")
    assert set(teams) <= in_emails(conn, "join") and len(joined) > 3 * len(teams)
    res = funnel.top_conversations(conn, askplan.answer_plan(q), limit=12)
    assert res.stages[0]["label"] == "best matches for the words of your question", (q, res.stages)
    assert found(res) >= joined | set(teams), q
    assert _holding(res, joined) >= least, (q, [r.title for r in res.ranked[:12]])


def test_the_emails_that_hold_the_word_come_before_its_other_forms(invites, signed):
    # "joins": the invites ("Join") first, then "has joined"; "bills": the emails signed "Bill", then "Billing"
    for (conn, ids), word, other in [(invites, "joins", ("joined", "joining")), (signed, "bills", ("billing",))]:
        res = ask(conn, word)
        first = [r for r in res.ranked if set(r.item_ids) & set(ids)]
        rest = [r for r in res.ranked if not set(r.item_ids) & set(ids)]
        assert first and rest and max(r.rank for r in first) < min(r.rank for r in rest), word
        assert all(set(r.item_ids) & in_emails(conn, *other) for r in rest), word


@pytest.mark.parametrize("q,least", [("what do the emails say about bills?", 10),
                                     ("what did the emails say about the bills?", 10),
                                     ("any bills from Larkspur?", 8)])
def test_bills_still_reads_the_billing_emails_when_two_are_signed_bill(signed, q, least):
    # before: the two emails signed "Bill" were all "bills" found, and the answer read no "Billing" email
    conn, ids = signed
    billing = in_emails(conn, "billing")
    res = funnel.top_conversations(conn, askplan.answer_plan(q), limit=12)
    assert res.stages[0]["label"] == "best matches for the words of your question", (q, res.stages)
    assert found(res) >= billing | set(ids), q
    assert _holding(res, billing) >= least, (q, [r.title for r in res.ranked[:12]])


def test_many_emails_holding_the_word_keep_its_other_forms_out(conn):
    # "notes": the tracker's attachments and three emails hold notes or note, one email "as noted"; that is over
    # a third as many, so the "as noted" email is not read
    own, other = holders(conn, "notes", "note"), holders(conn, "noted") - holders(conn, "notes", "note")
    assert other and len(other) <= 3 * len(own)
    assert not found(ask(conn, "notes")) & other


@pytest.mark.parametrize("q,least", [("Bill rates for our placements?", 10), ("Bill rate for Hugo Brandvold?", 9)])
def test_a_question_starting_with_bill_reads_the_billing_emails_with_a_contact_called_bill(signed, q, least):
    # before: "Bill" was the contact's name only, and the answer read his two emails and none about billing
    conn, ids = signed
    plan = askplan.answer_plan(q)
    assert "Bill" in funnel._name_words(conn, plan, funnel.answer_words(plan))
    res = funnel.top_conversations(conn, plan, limit=12)
    assert res.stages[0]["label"] == "best matches for the words of your question", (q, res.stages)
    assert found(res) >= in_emails(conn, "billing"), q
    assert _holding(res, in_emails(conn, "billing")) >= least, (q, [r.title for r in res.ranked[:12]])


@pytest.mark.parametrize("q,least", [("Bill rates for our placements?", 12), ("Bill rate for Hugo Brandvold?", 10)])
def test_a_contact_called_bill_with_no_email_saying_bill_does_not_hide_billing(indexed_small, session_copy, q,
                                                                                least):
    # before: "Bill rates for our placements?" read the newest unrelated conversations
    session = session_copy(indexed_small)
    _with_contact(session, "Bill Ostrander", "bill@fabrikamstaff.test")
    conn = indexdb.open_mail(session.dir)
    try:
        res = funnel.top_conversations(conn, askplan.answer_plan(q), limit=12)
        assert res.stages[0]["label"] == "best matches for the words of your question", (q, res.stages)
        assert _holding(res, in_emails(conn, "billing")) >= least, (q, [r.title for r in res.ranked[:12]])
    finally:
        conn.close()


def test_the_person_asked_about_and_a_skill_stay_only_that(signed):
    # the plan's person "Bill" is the contact: his emails, never "Billing"; "Java" is the skill, not "javas"
    conn, ids = signed
    plan = askplan.answer_plan("a question")
    plan.extra_terms, plan.person = [], "Bill"
    res = funnel.top_conversations(conn, plan, fallback=False)
    assert found(res) and found(res) <= holders(conn, "bill", "bills")
    assert funnel._more_forms("Bill", name=True) == [] and funnel._more_forms("Java", name=True) == []
    assert {"billed", "billing"} <= set(funnel._more_forms("Bill")) and \
        not {"bill", "bills"} & set(funnel._more_forms("Bill"))


def test_ben_stays_ben_with_a_few_benning_road_emails(indexed_small, tmp_path_factory):
    # Ben Achterberg is in eleven emails; three that say "Benning Road" are other forms of "Ben", too few to read
    # (typed in lower case, "ben" is a word, and finds them as "bill" finds "billing")
    session = _copy(indexed_small, tmp_path_factory, "benning")
    road = set(_say(session, 3, "Our office moved to 12 Benning Road", not_holding=("ben",)))
    conn = indexdb.open_mail(session.dir)
    try:
        assert road == in_emails(conn, "benning") and "benning" in funnel._more_forms("Ben")
        res = ask(conn, "Ben")
        assert found(res) and found(res) <= holders(conn, "ben", "bens") and not found(res) & road
    finally:
        conn.close()


# ---------------------------------------------------------------------------------------------- round five
# A short first name is plainly a name with the rest of the name ("what did Mark Tollen say?") or typed with its
# capital inside a sentence ("what did Mark say?"): the contact's emails, never the ones that say "marked". A
# capital that only starts the question ("Bill rates for our placements?") still reads the "Billing" emails.
@pytest.fixture(scope="module")
def marked(indexed_small, tmp_path_factory):
    """(conn, ids): a copy of the mailbox with a contact Mark Tollen (mark@fabrikamstaff.test) who sent three
    ordinary emails signed "Thanks, Mark", and twelve other emails that say "I marked the timesheet"."""
    session = _copy(indexed_small, tmp_path_factory, "marked")
    never = ("mark", "marks", "marked", "marking")
    ids = _say(session, 3, "Thanks, Mark", sender="Mark Tollen mark@fabrikamstaff.test", not_holding=never)
    _say(session, 12, "I marked the timesheet as approved", not_holding=never)
    _with_contact(session, "Mark Tollen", "mark@fabrikamstaff.test")
    conn = indexdb.open_mail(session.dir)
    yield conn, ids
    conn.close()


@pytest.mark.parametrize("q", ["what did Mark Tollen say?", "summarize the emails from Mark Tollen",
                               "what did Mark say?", "what does Mark want?"])
def test_a_first_name_that_is_plainly_a_name_never_reads_marked(marked, q):
    # before: twelve "marked" emails outnumbered Mark's three, and six of the seven conversations read said
    # only "I marked the timesheet"
    conn, ids = marked
    others = in_emails(conn, "marked") - set(ids)
    assert len(others) > 3 * len(ids)
    res = funnel.top_conversations(conn, askplan.answer_plan(q), limit=12, question=q)
    assert found(res) >= set(ids), q
    assert not found(res) & others, (q, [r.title for r in res.ranked])


def test_a_full_name_is_a_name_without_the_question_text(marked):
    # "Mark" with "Tollen": one person's name, so a plan whose words are those is read as the name
    conn, ids = marked
    res = ask(conn, "Tollen", "Mark")
    assert found(res) >= set(ids) and not found(res) & (in_emails(conn, "marked") - set(ids))
    assert funnel._full_name(conn, "Mark", ["Tollen", "Mark"])
    assert not funnel._full_name(conn, "Mark", ["Selma", "Mark", "timesheet"])
    assert not funnel._full_name(conn, "Bill", ["Brandvold", "Hugo", "rate", "Bill"])


@pytest.mark.parametrize("q,inside", [
    ("what did Mark say?", True), ("did Rhea mention Mark?", True), ("emails from Mark Tollen", True),
    ("Mark the timesheets?", False), ("Bill rates for our placements?", False), ("Thanks. Bill rates?", False),
    ("what did Ben say? (follow-up: Bill rates?)", False), ("what about mark?", False), ("Mark's start date", False),
])
def test_a_capital_inside_a_sentence_is_told_from_one_that_starts_it(q, inside):
    word = "Bill" if "Bill" in q else "Mark"
    assert funnel._typed_inside(word, q) is inside, q


@pytest.mark.parametrize("q,least", [("Bill rates for our placements?", 10), ("Bill rate for Hugo Brandvold?", 9)])
def test_a_question_starting_with_bill_still_reads_billing_with_the_question_text(signed, q, least):
    conn, ids = signed
    res = funnel.top_conversations(conn, askplan.answer_plan(q), limit=12, question=q)
    assert found(res) >= in_emails(conn, "billing"), q
    assert _holding(res, in_emails(conn, "billing")) >= least, (q, [r.title for r in res.ranked[:12]])


def test_the_answer_job_searches_with_the_question_typed(indexed_small, ask_runner, monkeypatch):
    # the job hands the question to the search, which tells "what did Mark say?" from "Bill rates?"
    seen: list[str] = []
    real = funnel.top_conversations

    def spy(*args, **kwargs):
        seen.append(kwargs.get("question", ""))
        return real(*args, **kwargs)

    monkeypatch.setattr(funnel, "top_conversations", spy)
    q = "what do the emails say about the bill rate?"
    code, ask_dir = ask_runner(indexed_small, q, OracleProvider(indexed_small.truth))
    with AskStore(ask_dir) as s:
        assert s.plan().route == "answer"
    assert seen and seen[0] == q
