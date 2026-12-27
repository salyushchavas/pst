"""The lookup's tools (askagent.Mailbox), as the AI meets them: what each one shows, that nothing unmasked gets out,
that a date is the user's own day everywhere, that a filter means what it says (or is told back with the right
syntax), that a long result never drops something without a word, and that any call the model writes is a RESULT
it can act on, never an ask that fails. Synthetic mailbox only (owner dana@acmetalent.test); no AI service."""

from __future__ import annotations

import types
import json
import re
import sqlite3
from datetime import date

import pytest

import fake_ai
from pstviewer import askagent, indexdb, mails, search, textutil
from pstviewer.aitypes import BadOutput
from pstviewer.mask import Masker

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair

TODAY = date(2024, 7, 1)


def _box(session, paid=False, tz_min=0, **kw):
    conn = indexdb.open_mail(session.dir)
    size = askagent.sizes(paid, 6500, 1800)
    if kw:
        size = askagent.Sizes(**{**size.__dict__, **kw})
    return askagent.Mailbox(conn, size, tz_min=tz_min, today=TODAY)


def _act(tool="answer", **kw):
    base = {"tool": tool, "query": None, "order": None, "group_by": None, "ids": [], "answer": None,
            "columns": [], "rows": [], "emails_query": None, "file": "none"}
    base.update(kw)
    return base


def _total(box, query) -> int:
    out = box.run(_act("count", query=query))
    m = re.match(r"Total: ([\d,]+) emails", out)
    assert m, out
    return int(m.group(1).replace(",", ""))


def _shown(text) -> list[int]:
    return [int(i) for i in re.findall(r"^#(\d+) \|", text, re.M)]


def _writable(session):
    conn = sqlite3.connect(session.dir / "mail.db")
    conn.row_factory = sqlite3.Row
    return conn


def _run(box, provider, question="what is going on?"):
    final = askagent.run(provider.chat, box, question=question,
                         head_text=askagent.head(question, TODAY, "", {}), steps=[], save=lambda st: None,
                         label=lambda t: None, checkpoint=lambda: None)
    return final


def _scripted(*actions):
    steps = []
    for a in actions:
        steps.append((lambda req, a=a: fake_ai.chat_result(a, req)) if isinstance(a, dict) else a)
    return fake_ai.ScriptedProvider(steps)


# ---------------------------------------------------------------------------------------------- privacy
PII = ("Please find the submission details below for the Zorvex Java Lead role. Candidate: Quinlan Marsh | "
       "Phone: (201) 555-0177 | SSN: 512487730 | DOB: 04/12/1988 | Visa: H1B | Location: Dallas TX | Rate: 65/hr "
       "C2C | Availability: immediate. We also need the date of birth 04/12/1988 are needed for the background check. "
       + "More notes about the role follow here. " * 40)


@pytest.fixture()
def pii_box(indexed_small, session_copy):
    s = session_copy(indexed_small)
    w = _writable(s)
    w.execute("UPDATE items SET body_text = ?, preview = ?, body_kind = 'text', raw_html = NULL, body_html = NULL, "
              "body_full = NULL WHERE id = 21", (PII, PII[:180]))
    w.execute("INSERT INTO fts(fts) VALUES('rebuild')")
    w.commit()
    w.close()
    return _box(s)


@pytest.mark.parametrize("query", ["h1b", "visa", "dallas", "immediate", "needed background", "location", "zorvex",
                                   "512487730", "1988"])
@pytest.mark.parametrize("order", ["best", "newest"])
def test_a_snippet_is_cut_from_text_masked_whole(pii_box, query, order):
    """tools-sql-1: the snippet used to be cut out of the raw body and masked after, so a window starting at the
    number ("… 512487730 | DOB …") left the label outside and sent the SSN to the AI."""
    out = pii_box.run(_act("search", query=query, order=order))
    line = next(ln for ln in out.split("\n") if ln.startswith("#21 |"))
    assert "512487730" not in line and "04/12/1988" not in line and "51248" not in line
    masked = Masker().mask(textutil.clean_text(PII))
    snippet = line.rsplit("“", 1)[-1]
    # every number the AI is shown in a snippet is one the email masked whole shows too
    assert set(re.findall(r"\d+", snippet)) <= set(re.findall(r"\d+", masked))


def test_every_search_snippet_holds_only_what_the_masked_email_holds(indexed_small):
    box = _box(indexed_small, paid=True)
    from pstviewer import units
    for query in ("java", "rate", "start", "resume", "invoice", ""):
        out = box.run(_act("search", query=query))
        rows = {r["id"]: r for r in box._rows(_shown(out))}
        for line in out.split("\n"):
            m = re.match(r"#(\d+) \|.*“(.*)”$", line)
            if not m or m.group(2).startswith("(the same words as #"):
                continue
            masked = Masker().mask(textutil.clean_text(units.email_body(rows[int(m.group(1))])))
            said = re.sub(r"\[quoted earlier text, of \d{4}-\d\d-\d\d\]", "", m.group(2))      # the app's mark, with that text's day
            assert set(re.findall(r"\d+", said)) <= set(re.findall(r"\d+", masked)), line


# ---------------------------------------------------------------------------------------------- attached emails
def test_an_email_attached_inside_another_opens_and_is_in_its_conversation(indexed_small):
    """tools-sql-2: #91 forwards the vendor's email as a .msg (@30, child #92). read_file said "This file has no
    text in it" and thread left #92 out, so the start date and rate were out of reach."""
    box = _box(indexed_small)
    files = box.run(_act("files", query="hugo"))
    assert re.search(r"^@30 \|.*attached email: read_file opens it", files, re.M)
    out = box.run(_act("read_file", ids=[30]))
    assert "is an attached email" in out and out.split("\n")[1].startswith("#92 | ")
    assert "01/29/2024" in out and "$70/hr" in out and 92 in box.ids and 92 in box.opened
    assert "no text" not in out
    conv = box.run(_act("thread", ids=[91]))
    assert conv.startswith("This conversation has 2 emails") and set(_shown(conv)) == {91, 92}
    assert "attached to #91" in conv
    read = box.run(_act("search", query="hugo"))
    assert "(attached email: read_file opens it)" in read


def test_a_file_never_read_is_not_said_to_have_no_text(indexed_small, session_copy):
    s = session_copy(indexed_small)
    ix = sqlite3.connect(s.dir / "index" / "index.db")
    blob = ix.execute("SELECT blob FROM att_text WHERE status = 'ok' LIMIT 1").fetchone()[0]
    ix.execute("DELETE FROM att_text WHERE blob = ?", (blob,))
    ix.commit()
    ix.close()
    box = _box(s)
    att = box.conn.execute("SELECT id FROM attachments WHERE blob = ? LIMIT 1", (blob,)).fetchone()[0]
    box.atts.add(att)
    out = box.run(_act("read_file", ids=[att]))
    assert "not read" in out and "has no text" not in out


# ---------------------------------------------------------------------------------------------- the user's days
@pytest.fixture()
def tz_box(indexed_small, session_copy):
    """#140 moved to 10 pm on Dec 31 2023 in New York (03:00 UTC on Jan 1 2024)."""
    s = session_copy(indexed_small)
    w = _writable(s)
    w.execute("UPDATE items SET date = '2024-01-01T03:00:00Z' WHERE id = 140")
    w.commit()
    w.close()
    return s


def test_dates_and_date_filters_are_the_users_days(tz_box):
    """tools-sql-3, ai-pov-4, coverage-14: year:/after:/before: compared UTC while group_by year used the user's
    day, and every date shown was UTC: 47 against 48, and "Jan 1, 3:00" for an email of Dec 31, 10 pm."""
    box = _box(tz_box, tz_min=-300)
    by_year = box.run(_act("count", query="", group_by="year"))
    in_2023 = int(re.search(r"^([\d,]+)\s+2023$", by_year, re.M).group(1))
    days = [textutil.email_day(r[0], -300) for r in box.conn.execute(f"SELECT i.date FROM items i WHERE {mails._BASE}")]
    assert _total(box, "year:2023") == in_2023 == sum(d.startswith("2023") for d in days)
    assert _total(box, "after:2023-01-01 before:2024-01-01") == in_2023
    assert _total(box, "on:2023-12-31") == sum(d == "2023-12-31" for d in days)
    december = box.run(_act("count", query="year:2024", group_by="month"))
    assert "2023-12" not in december
    box.ids.add(140)
    read = box.run(_act("read", ids=[140]))
    assert read.startswith("#140 | 2023-12-31 22:00 | ")
    found = box.run(_act("search", query="on:2023-12-31"))
    assert re.search(r"^#140 \| 2023-12-31 \|", found, re.M)
    assert "UTC-05:00" in askagent.head("q", TODAY, "", box.stats())
    # the same email in a UTC mailbox is Jan 1
    utc = _box(tz_box)
    assert _total(utc, "year:2023") == in_2023 - 1 and _total(utc, "-year:2023") == _total(utc, "") - in_2023 + 1


# ---------------------------------------------------------------------------------------------- filters
@pytest.mark.parametrize("query, same_as", [
    ("month:2024-04", "after:2024-04-01 before:2024-05-01"),
    ("since:2024-04-01 until:2024-04-30", "after:2024-04-01 before:2024-05-01"),
    ("after:2024-4-1 before:2024-5-1", "after:2024-04-01 before:2024-05-01"),
    ("after:04/01/2024 before:05/01/2024", "after:2024-04-01 before:2024-05-01"),
    ("year:2024-04", "after:2024-04-01 before:2024-05-01"),
    ("newer_than:30d", "after:2024-06-01"),
    ("(is:sent)", "is:sent"),
    ("is:sent,", "is:sent"),
    ("is:sent OR is:received", ""),
    ("has:file", "has:attachment"),
    ("label:inbox", "folder:inbox"),
    ("domain:bluepeak.test", "from:bluepeak.test OR to:bluepeak.test"),
])
def test_gmail_habits_mean_what_they_say(indexed_small, query, same_as):
    """tools-sql-7, ai-pov-3: an unknown filter or a date not written YYYY-MM-DD was searched as a plain word, and
    count said "Total: 0 emails" as if exact."""
    box = _box(indexed_small)
    assert _total(box, query) == _total(box, same_as) > 0


def test_filters_joined_with_or_are_one_or(indexed_small, session_copy):
    """The search box ORs only words: "is:unread OR is:flagged" was both at once, "is:sent OR is:received" none."""
    s = session_copy(indexed_small)
    w = _writable(s)
    w.execute("UPDATE items SET is_flagged = 1 WHERE id IN (10, 11, 12)")
    w.execute("UPDATE items SET is_read = 0 WHERE id IN (12, 13, 14, 15)")
    w.commit()
    w.close()
    box = _box(s)
    assert _total(box, "is:unread OR is:flagged") == 6 and _total(box, "is:starred") == 3
    assert _total(box, "is:unread OR is:flagged -is:sent") == box.conn.execute(
        f"SELECT COUNT(*) FROM items i WHERE {mails._BASE} AND i.id IN (10, 11, 12, 13, 14, 15) AND NOT {box.sent}"
    ).fetchone()[0]
    assert _total(box, "java OR is:flagged") == _total(box, "java") + _total(box, "is:flagged -java")


@pytest.mark.parametrize("query, says", [
    ("month:04", "after:2024-03-01 before:2024-04-01"),
    ("after:March", "after:2024-03-01"),
    ("is:inbox", "is: takes sent, received"),
    ("is:outgoing", "is: takes sent, received"),
    ("has:pdf", "has: takes attachment, resume or tracker"),
    ("week:12", "after:2024-03-01"),
    ("sent:2024-03", "after:2024-03-01"),
    ("kind:image", "type: takes"),
    ("newer_than:soon", "newer_than:30d"),
])
def test_a_filter_it_cannot_read_is_told_back_with_the_right_syntax(indexed_small, query, says):
    out = _box(indexed_small).run(_act("count", query=query))
    assert out.startswith("The search box could not read that query") and says in out, out


@pytest.mark.parametrize("query", ["RE: Submission", "FW: Hugo", "http://bluepeak.test", "Rate: 70"])
def test_text_that_only_looks_like_a_filter_is_still_searched(indexed_small, query):
    assert _box(indexed_small).run(_act("count", query=query)).startswith("Total: ")


def test_cc_is_only_cc_and_to_is_any_recipient(indexed_small):
    """tools-sql-8, ai-pov-5, coverage-12: cc:, to: and bcc: all read one column of every recipient, so "emails
    Marcus was cc'd on" gave 15 (he is in Cc on 1)."""
    box = _box(indexed_small)

    def truth(kind, word):
        return box.conn.execute(f"SELECT COUNT(DISTINCT r.item_id) FROM recipients r JOIN items i ON i.id = r.item_id "
                                f"WHERE {mails._BASE} AND r.kind = ? AND lower(r.name || ' ' || r.email) LIKE ?",
                                (kind, f"%{word}%")).fetchone()[0]

    assert _total(box, "cc:marcus") == truth("cc", "marcus") == 1
    assert _total(box, "to:marcus") > 1
    assert _total(box, "bcc:desk00") == truth("bcc", "desk00") > 0 and _total(box, "cc:desk00") == 0
    assert _total(box, "-cc:marcus") == _total(box, "") - 1
    assert _total(box, "cc:arcus") == 0                             # a word's start, never any part of it
    assert _total(box, 'cc:"marcus tillery"') == 1 and _total(box, "cc:acmetalent.test") >= 1
    assert _total(box, "cc:marcus OR cc:ben") == _total(box, "cc:marcus") + _total(box, "cc:ben") - _total(
        box, "cc:marcus cc:ben")
    # the mail lists and the search box read cc: the same way
    clause, args = search.ask_clause("cc:marcus", has_index=True)
    assert box.conn.execute(f"SELECT COUNT(*) FROM items i WHERE {clause}", args).fetchone()[0] == 1
    assert search.list_items(box.conn, {"q": "cc:marcus"})["total"] == 1
    # a search line shows who was in Cc
    out = box.run(_act("search", query="cc:marcus"))
    assert re.search(r"^#\d+ \|.*\| Cc: Marcus Tillery", out, re.M)


def test_resumes_and_trackers_are_counted_by_what_they_are(indexed_small):
    """ai-pov-22, coverage-19: files counted every kind of attachment together, and has:resume searched the word."""
    box = _box(indexed_small)
    truth = box.conn.execute(
        f"""SELECT COUNT(*), COUNT(DISTINCT a.blob) FROM attachments a JOIN items i ON i.id = a.item_id
            JOIN ix.att_text t ON t.blob = a.blob WHERE a.inline = 0 AND t.is_resume = 1 AND {mails._BASE}"""
    ).fetchone()
    out = box.run(_act("files", query="", kind="resumes"))
    assert out.startswith(f"{truth[0]:,} resume attachments ({truth[1]:,} different files).")
    assert all(" | resume | " in ln for ln in out.split("\n") if ln.startswith("@"))
    got = box.run(_act("files", query="is:received"))
    n_resumes = box.conn.execute(
        f"""SELECT COUNT(*) FROM attachments a JOIN items i ON i.id = a.item_id JOIN ix.att_text t ON t.blob = a.blob
            WHERE a.inline = 0 AND t.is_resume = 1 AND {mails._BASE} AND NOT {box.sent}""").fetchone()[0]
    assert re.match(rf"[\d,]+ attachments: {n_resumes} resumes?, ", got)
    with_resume = box.conn.execute(
        f"""SELECT COUNT(*) FROM items i WHERE {mails._BASE} AND i.id IN (SELECT a.item_id FROM attachments a
            JOIN ix.att_text t ON t.blob = a.blob WHERE a.inline = 0 AND t.is_resume = 1)""").fetchone()[0]
    assert _total(box, "has:resume") == with_resume
    assert box.run(_act("files", query="", kind="image")).startswith("That call could not be run: kind takes")


def test_calendar_items_are_found_only_when_asked_for(indexed_small, session_copy):
    """coverage-15: type:calendar always gave 0, so "when is the interview with Nikhil" had no answer."""
    s = session_copy(indexed_small)
    w = _writable(s)
    w.execute("UPDATE items SET start_at = '2024-02-16T15:00:00Z', end_at = '2024-02-16T15:45:00Z', "
              "location = 'Teams call' WHERE id = 144")
    w.commit()
    w.close()
    box = _box(s)
    out = box.run(_act("search", query="interview nikhil type:calendar"))
    assert re.search(r"^#144 \| 2024-02-16 \|.*\| When: 2024-02-16 15:00 to 2024-02-16 15:45 at Teams call \|", out,
                     re.M)
    assert _total(box, "type:calendar") == 5
    every = box.conn.execute(f"SELECT COUNT(*) FROM items i WHERE {mails._BASE}").fetchone()[0]
    assert _total(box, "") == every                     # emails stay emails


def test_unanswered_is_a_received_email_with_no_later_one_from_us(indexed_small):
    """coverage-2: "emails from freemail addresses I have not replied to" listed 4, 3 of them already answered."""
    box = _box(indexed_small)
    out = box.run(_act("search", query="from:freemail.test is:unanswered"))
    assert _shown(out) == [135]
    # exactly: a received email with no email from us later in its conversation (is:awaiting: the other way)
    rows = box.conn.execute(f"SELECT i.id, i.date, f.conv, {box.sent} AS ours FROM items i JOIN ix.item_flags f "
                            f"ON f.item_id = i.id WHERE {mails._BASE}").fetchall()
    every = box.conn.execute(f"SELECT i.date, f.conv, {box.sent} AS ours FROM items i JOIN ix.item_flags f "
                             f"ON f.item_id = i.id WHERE i.parent_item_id IS NULL").fetchall()
    for name, side in (("unanswered", 0), ("awaiting", 1)):
        truth = {r["id"] for r in rows if r["ours"] == side and not any(
            e["conv"] == r["conv"] and e["date"] > r["date"] and e["ours"] != side for e in every)}
        assert _total(box, f"is:{name}") == len(truth) > 0
        listed = set()
        for p in range(1, 40):
            got = _shown(box.run(_act("search", query=f"is:{name}", order="newest", page=p)))
            if not got:
                break
            listed |= set(got)
        assert listed == truth
    assert 120 not in listed and 121 in listed          # we answered #120 with #121, which no one answered


def test_unanswered_says_so_when_the_mailbox_holds_none_of_our_emails(indexed_small, session_copy):
    s = session_copy(indexed_small)
    w = _writable(s)
    w.execute("UPDATE items SET direction = 'external' WHERE direction = 'sent'")
    w.execute("UPDATE folders SET name = 'Old' WHERE lower(name) IN ('sent items', 'sent')")
    w.commit()
    w.close()
    out = _box(s).run(_act("count", query="is:unanswered"))
    assert "holds no email sent by us" in out


# ---------------------------------------------------------------------------------------------- counts
def test_one_person_is_one_row_by_sender(indexed_small):
    """tools-sql-6: Rhea writes from two addresses; by address she tied at 16 with Selma, by person she has 18."""
    box = _box(indexed_small)
    out = box.run(_act("count", query="is:received year:2024", group_by="sender"))
    rhea = [ln for ln in out.split("\n") if "Rhea Castellan" in ln]
    truth = box.conn.execute(
        f"SELECT COUNT(*) FROM items i WHERE {mails._BASE} AND NOT {box.sent} AND substr(i.date, 1, 4) = '2024' "
        "AND lower(i.sender_email) IN ('rhea@bluepeak.test', 'r.castellan@bluepeak.test')").fetchone()[0]
    assert rhea == [f"{truth}  Rhea Castellan <r.castellan@bluepeak.test, rhea@bluepeak.test>"]
    assert out.split("\n")[2] == rhea[0]                    # the clear top sender
    # free mail is never merged by name
    assert all("freemail.test," not in ln for ln in out.split("\n"))


def test_counts_by_recipient_domain_count_each_email_once(indexed_small):
    """coverage-13: there was no recipient_domain; adding the address lines by hand counted one email sent to five
    people at a company five times."""
    box = _box(indexed_small)
    out = box.run(_act("count", query="is:sent", group_by="recipient_domain"))
    truth = dict(box.conn.execute(
        f"""SELECT lower(substr(r.email, instr(r.email, '@') + 1)), COUNT(DISTINCT i.id) FROM items i
            JOIN recipients r ON r.item_id = i.id WHERE {mails._BASE} AND {box.sent} GROUP BY 1""").fetchall())
    got = {m.group(2): int(m.group(1)) for m in re.finditer(r"^([\d,]+)  (\S+)", out, re.M)}
    assert got == {k: v for k, v in truth.items() if k in got} and got["vendornet0.test"] == truth["vendornet0.test"]
    assert re.search(r"^\d+  acmetalent\.test \(our company\)$", out, re.M)


def test_the_head_total_is_counts_total_and_names_our_company(indexed_small):
    """ai-pov-15, ai-pov-24: the head said 217 emails (an attached email counted) while count said 216, and it
    never said which domain is ours."""
    box = _box(indexed_small)
    stats = box.stats()
    assert stats["n_items"] == _total(box, "")
    text = askagent.head("which vendor sent the most?", TODAY, "dana@acmetalent.test", stats)
    assert f"Mailbox: {_total(box, ''):,} emails from " in text
    assert "Our company: acmetalent.test (its people are colleagues, never an outside party)." in text
    assert "(our company)" in box.run(_act("count", query="is:received", group_by="sender_domain"))


def test_an_owner_on_free_mail_has_no_company_domain(indexed_small, session_copy):
    s = session_copy(indexed_small)
    ix = sqlite3.connect(s.dir / "index" / "index.db")
    ix.execute("UPDATE meta SET value = 'gmail.com' WHERE key = 'owner_domain'")
    ix.commit()
    ix.close()
    stats = _box(s).stats()
    assert stats["own_domains"] == [] and "Our company" not in askagent.head("q", TODAY, "", stats)


# ------------------------------------------------------------------------------------ nothing dropped silently
def test_read_names_what_it_did_not_open_and_opens_the_rest_when_asked_again(indexed_small):
    """tools-sql-10, ai-pov-10, coverage-18, loop-13: read opened 2 of 4 (free plan) without a word, and asking
    again was answered "Already done above". (Room for a third step: the free plan's own room ends the lookup
    after two, which the loop says honestly.)"""
    box = _box(indexed_small, request_tokens=16000)
    ids = _shown(box.run(_act("search", query="java")))[:4]
    a, b, c, d = ids
    prov = _scripted(_act("search", query="java"), _act("read", ids=ids), _act("read", ids=ids),
                     _act(answer="Done."))
    _run(box, prov)
    first, second = prov.requests[2].user, prov.requests[3].user
    assert f"Not opened yet: #{c}, #{d}: read them in another step." in first
    again = second[len(first.rsplit("\n", 1)[0]):]
    assert "Already done above" not in again
    assert set(_shown(again)) == {c, d} and f"Opened in an earlier step: #{a}, #{b}." in again
    assert f'"ids":[{a},{b}]' in second and f'"ids":[{c},{d}]' in second       # each step is kept as it ran
    box2 = _box(indexed_small)
    box2.ids.add(a)
    out = box2.run(_act("read", ids=[a, 999999]))
    assert "Not in any RESULT, so not opened: 999999." in out


def test_a_long_conversation_keeps_its_first_and_newest_emails(indexed_small, tmp_path):
    """tools-sql-4, ai-pov-13: the room cut the end of an oldest-first list, so the newest email (the outcome) was
    lost while still counted as shown. (Four mailings of one subject, a month apart, are no conversation.)"""
    from collect_mailbox import OWNER, Mailbox as Made
    lone = _box(indexed_small, result_tokens=2500)
    lone.ids.add(66)
    assert "#67" not in lone.run(_act("thread", ids=[66]))
    made, ravi, words = Made(tmp_path / "mb"), ("Ravi Kumar", "ravi@bluepeak.test"), "The order and what is in it, line by line, as before. " * 12
    ids = [made.mail(("RE: " if n else "") + "Order of lamps", f"Letter {n}. {words}", sender=OWNER if n % 2 else ravi, to=[ravi if n % 2 else OWNER],
                     date=f"2024-02-{5 + n:02d}T07:30:00Z") for n in range(4)]
    box = _box(types.SimpleNamespace(dir=made.build()), result_tokens=450)
    box.ids.add(ids[0])
    out = box.run(_act("thread", ids=[ids[0]]))
    shown = _shown(out)
    assert out.startswith("This conversation has 4 emails") and shown[0] == ids[0] and shown[-1] == ids[-1]
    left = [i for i in ids if i not in shown]
    assert left and f"emails in between are left out here: {', '.join(f'#{i}' for i in left)}" in out
    assert set(left) <= box.ids                              # named, so read can open them
    assert "[… the rest is left out" not in out


def test_a_conversation_of_more_than_forty_keeps_the_newest(indexed_small, session_copy):
    s = session_copy(indexed_small)
    ix = sqlite3.connect(s.dir / "index" / "index.db")
    ix.execute("UPDATE item_flags SET conv = 'big' WHERE item_id IN (SELECT item_id FROM item_flags "
               "ORDER BY item_id LIMIT 45)")
    ix.commit()
    ix.close()
    whole = _box(s, paid=True)                  # a paid plan: every one of them, one line each (test_ask_threads)
    members = [r[0] for r in whole.conn.execute(
        "SELECT i.id FROM ix.item_flags f JOIN items i ON i.id = f.item_id WHERE f.conv = 'big' "
        "AND i.dup_of IS NULL ORDER BY i.date, i.id")]
    whole.ids.add(members[0])
    assert _shown(whole.run(_act("thread", ids=[members[0]]))) == members
    box = _box(s)
    box.ids.add(members[0])
    out = box.run(_act("thread", ids=[members[0]]))
    shown = _shown(out)
    assert shown[0] == members[0] and shown[-1] == members[-1] and len(shown) <= 40
    assert "in between are left out here" in out


def test_search_pages_go_on_where_the_last_stopped(indexed_small):
    """ai-pov-12, coverage-10: search showed the first 8 and nothing could show the rest."""
    box = _box(indexed_small)
    one = box.run(_act("search", query="java"))
    total = int(re.match(r"([\d,]+) emails match", one).group(1))
    assert "Showing 1-8, the most relevant first (not by date). Page 2 shows more." in one   # r2-ai-pov-6
    two = box.run(_act("search", query="java", page=2))
    assert "Showing 9-16," in two and not set(_shown(one)) & set(_shown(two))
    last = -(-total // 8)
    end = box.run(_act("search", query="java", page=last))
    assert "That is the last page." in end and len(_shown(end)) == total - (last - 1) * 8
    assert "past the last one" in box.run(_act("search", query="java", page=last + 1))
    # every page together is every match, once
    every = set()
    for p in range(1, last + 1):
        every |= set(_shown(box.run(_act("search", query="java", order="newest", page=p))))
    assert len(every) == total
    files = box.run(_act("files", query="", page=2))
    assert "Showing 9-16, the newest first." in files
    # a next page is a new step, not one already done
    prov = _scripted(_act("search", query="java"), {**_act("search", query="java"), "page": 2}, _act(answer="Ok."))
    _run(_box(indexed_small), prov)
    assert "Already done above" not in prov.requests[2].user and "Showing 9-16" in prov.requests[2].user


def test_a_long_file_is_read_in_parts(indexed_small, session_copy):
    """ai-pov-14: read_file cut a long tracker at the result's room with no way to read on."""
    s = session_copy(indexed_small)
    ix = sqlite3.connect(s.dir / "index" / "index.db")
    rows = "\n".join(f"Candidate {i:03d} | Java | Northwind Bank | Onboarded | SSN: 512-48-{7700 + i}"
                     for i in range(120))
    blob = ix.execute("SELECT blob FROM att_text WHERE is_tracker = 1 LIMIT 1").fetchone()[0]
    ix.execute("UPDATE att_text SET text = ?, is_tracker = 0 WHERE blob = ?", ("Name | Skill\n" + rows, blob))
    ix.commit()
    ix.close()
    box = _box(s)
    att = box.conn.execute("SELECT id FROM attachments WHERE blob = ? LIMIT 1", (blob,)).fetchone()[0]
    box.atts.add(att)
    one = box.run(_act("read_file", ids=[att]))
    n = int(re.search(r", part 1 of (\d+):", one).group(1))
    assert n > 1 and f"read_file id={att} part=2 goes on]" in one
    parts = [one] + [box.run({**_act("read_file", ids=[att]), "part": p}) for p in range(2, n + 1)]
    text = "\n".join(p.split(":\n", 1)[1].split("\n[part ")[0] for p in parts)
    assert text == Masker().mask("Name | Skill\n" + rows)          # masked whole, nothing lost between parts
    assert "512-48" not in "".join(parts)
    assert "past the end" in box.run({**_act("read_file", ids=[att]), "part": n + 1})


def test_namesakes_are_pointed_out(indexed_small):
    """coverage-16: a search for "priya" shows two different Priyas and nothing said so."""
    out = _box(indexed_small).run(_act("search", query="priya"))
    assert re.search(r'^Note: "priya" is more than one person here: .*Priya Kandaswamy.*Priya Sharma', out, re.M)
    assert "Note:" not in _box(indexed_small).run(_act("search", query="rhea"))      # one person, two addresses


# ---------------------------------------------------------------------------------------------- calls as written
@pytest.mark.parametrize("call, starts", [
    ({"tool": "count", "query": "", "group_by": "hour"}, "That call could not be run: group_by takes sender"),
    ({"tool": "count", "query": "", "group_by": "week"}, "Total: "),          # r2-ai-pov-10: day and week count
    ({"tool": "count", "query": "", "group_by": "folder"}, "That call could not be run: group_by takes"),
    ({"tool": "count", "query": "", "group_by": ["sender"]}, "That call could not be run: group_by takes"),
    ({"tool": "count", "query": "is:received", "group_by": "Domain"}, "Total: "),
    ({"tool": "count", "query": "is:received", "group_by": "Sender"}, "Total: "),
    ({"tool": "search", "query": "java", "order": "latest", "page": "2"}, ""),
    ({"tool": "search", "query": ["java", "rate"], "order": 7, "page": None}, ""),
    ({"tool": "files", "query": "", "kind": 3}, "That call could not be run: kind takes"),
    ({"tool": "read", "ids": {"a": 1}}, "No email to read"),
    ({"tool": "read_file", "ids": [[None]], "part": "x"}, "No file to read"),
])
def test_any_call_is_a_result_the_model_can_act_on(indexed_small, call, starts):
    """tools-sql-5, loop-3: a refused call is run as it was written; an off-list group_by raised KeyError and failed
    the whole ask."""
    out = _box(indexed_small).run(call)
    assert isinstance(out, str) and out.startswith(starts), out


@pytest.mark.parametrize("value, want", [
    (45, [45]), ("45", [45]), ("#45", [45]), ("217,211", [217, 211]), ("#91 #80", [91, 80]), ([[3, "4"]], [3, 4]),
    (12.0, [12]), (True, []), (None, []), ({"x": 1}, []), (["#12", "@7", 3, "x", True, " 40 "], [12, 7, 3, 40]),
])
def test_ids_are_read_as_the_model_wrote_them(value, want):
    """ai-pov-19: _ints(217) raised TypeError and "217,211" was read digit by digit."""
    assert askagent._ints(value) == want


def test_a_refused_call_with_a_bad_argument_does_not_fail_the_ask(indexed_small):
    box = _box(indexed_small)
    out = box.run(_act("search", query="java"))
    one = _shown(out)[0]
    refused = BadOutput("tool_use_failed", draft={"step": "count", "query": "", "group_by": "hour"})
    scalar = BadOutput("tool_use_failed", draft={"step": "read", "ids": one})
    prov = _scripted(_act("search", query="java"), refused, scalar, _act(answer="Done."))
    final = _run(box, prov)
    assert not final.failed and final.text == "Done."
    assert "group_by takes sender" in prov.requests[2].user
    assert re.search(rf"^#{one} \| ", prov.requests[3].user, re.M)


# ---------------------------------------------------------------------------------------------- what the AI is told
def test_count_is_said_to_count_emails_never_people_or_events():
    """ai-pov-1, coverage-1, coverage-9: SYSTEM sent every "how many" and "which vendor" question to count, which
    counts emails: "We placed 26 candidates" (33 were placed) passed every check."""
    s = " ".join(askagent.SYSTEM.split())
    assert 'every "how many"' not in s and '"which vendor"' not in s
    # r2-ai-pov-9: emails about a thing sent once each (a requirement) are counted as emails and said so; people,
    # placements and submissions are read and counted
    # r3-ai-pov-5 (updated): a submission is one email, counted and said as "N submission emails"
    # 2026-12-24: the same rule in words of no business (the app is for any mailbox)
    assert "exact numbers of EMAILS" in s and "People and projects run over several emails" in s
    assert 'say "N order emails"' in s and "-is:reply" in s
    assert "ask the next page; else say what it covers" in s


def test_the_syntax_lines_say_to_join_words_and_the_days_staff_use():
    """ai-pov-21: no rule for joining the words a thing is said in and none for "this week", so "placed year:2024" found 0 emails."""
    s = " ".join(askagent.SYSTEM.split())
    assert 'Join the words a thing is said in with OR: invoice OR bill OR "amount due"' in s
    assert "Today, this week, last month: from Today" in s
    for f in ("to:x (any recipient)", "cc:x (Cc only)", "has:resume", "is:unanswered", "type:calendar"):
        assert f in s


@pytest.mark.parametrize("paid", [True, False])
def test_the_ai_is_told_of_no_business(paid):
    """The app answers for any office's mailbox: an office's own words come from its owner's terms, never from the prompt or the tools."""
    size = askagent.sizes(paid, 250_000 if paid else 8_000, 8_000)
    said = askagent.system(size) + json.dumps(askagent.functions(size))
    assert not re.findall(r"(?i)\b(?:staffing|vendor|placement|submission|recruiter|consultant|bill rate|pay rate|payroll|requirement)s?\b", said)


def test_the_functions_take_the_new_arguments_and_stay_the_same_bytes():
    fns = {f["function"]["name"]: f["function"]["parameters"]["properties"] for f in askagent.functions()}
    assert "page" in fns["search"] and "page" in fns["files"] and "kind" in fns["files"]
    assert "part" in fns["read_file"] and "recipient_domain" in fns["count"]["group_by"]["enum"]
    assert askagent.functions() == askagent.functions()
    assert "UTC" not in askagent.SYSTEM and "acmetalent" not in askagent.SYSTEM     # per-ask facts go in head


class _AnswerPlan(fake_ai.OracleProvider):
    """The oracle, with every question planned as one answered in words."""

    def _plan(self, req):
        return {**fake_ai.fallback_plan(fake_ai.between(req.user, "<<<", ">>>") or ""), "route": "answer"}


@pytest.mark.agent
@pytest.mark.ai_first
def test_the_job_gives_the_ai_counts_total_its_days_and_our_company(indexed_small, ask_runner):
    """ai-pov-15, ai-pov-24 through the job: the head is Mailbox.stats(), not the index's own item count."""
    prov = _AnswerPlan(indexed_small.truth)
    code, _ask_dir = ask_runner(indexed_small, "how many emails are in this mailbox?", prov)
    first = next(r for r in prov.requests if r.purpose == "agent").user
    total = _total(_box(indexed_small), "")
    assert f"Mailbox: {total:,} emails from " in first
    assert "Our company: acmetalent.test" in first and "Dates and times are the user's own (UTC" in first


def test_unanswered_reads_the_same_in_the_mail_lists_and_the_search_box(indexed_small):
    """coverage-2: the mail lists run the PLAN's search-box query (search.ask_clause): is:unanswered there too."""
    box = _box(indexed_small)
    clause, args = search.ask_clause("from:freemail.test is:unanswered", has_index=True)
    assert [r[0] for r in box.conn.execute(f"SELECT i.id FROM items i WHERE {clause}", args)] == [135]
    listed = search.list_items(box.conn, {"q": "from:freemail.test is:unanswered"})
    assert [it["id"] for it in listed["items"]] == [135]
