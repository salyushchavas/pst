"""Round 3 of the lookup engine (askagent's tools, SYSTEM and loop), as the AI meets them: Gmail's bracketed
groups read as Gmail means them (from:(a OR b), NOT (a b)), SYSTEM's words as staffing emails write them, a reply
apart from a forward, weeks written as their days, two people with one name at two companies said apart, a whole
set of matches in date order, recipients by kind and how to see a cut list whole, a repeated call that uses up no
lookup, and an answer made with nothing looked up never taken for one from the emails (on the first question and
on every later one of a chat). Synthetic mailbox only (owner dana@acmetalent.test); no AI service."""

from __future__ import annotations

import re
from datetime import date

import pytest

import fake_ai
from pstviewer import askagent, indexdb, mails

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair

TODAY = date(2024, 7, 1)


def _box(session, paid=False, **kw):
    conn = indexdb.open_mail(session.dir)
    size = askagent.sizes(paid, 6500, 1800)
    if kw:
        size = askagent.Sizes(**{**size.__dict__, **kw})
    return askagent.Mailbox(conn, size, today=TODAY)


def _act(tool, **kw):
    return {"tool": tool, "query": None, "order": None, "group_by": None, "ids": [], **kw}


def _total(box, query) -> int:
    out = box.run(_act("count", query=query))
    m = re.match(r"Total: ([\d,]+) emails", out)
    assert m, out
    return int(m.group(1).replace(",", ""))


def _ids(box, query) -> set[int]:
    where, args, _ = box._where(query)
    return {r[0] for r in box.conn.execute(f"SELECT i.id FROM items i WHERE {where}", args)}


def _subject_ids(box, like: str) -> list[int]:
    """The emails (as every exact list reads them: no duplicate copy) whose subject is like `like`."""
    return [r[0] for r in box.conn.execute(f"SELECT i.id FROM items i WHERE {mails._BASE} AND i.subject LIKE ? "
                                           "ORDER BY i.id", (like,))]


def _shown(text) -> list[int]:
    return [int(i) for i in re.findall(r"^#(\d+) \|", text, re.M)]


def _scripted(*actions):
    return fake_ai.ScriptedProvider([(lambda req, a=a: fake_ai.chat_result(a, req)) if isinstance(a, dict) else a
                                     for a in actions])


def _run(box, provider, question="what is going on?", steps=None, head=None, earlier=""):
    steps = [] if steps is None else steps
    head = head or askagent.head(question, TODAY, "dana@acmetalent.test", box.stats(), earlier)
    final = askagent.run(provider.chat, box, question=question, head_text=head, steps=steps,
                         save=lambda st: None, label=lambda t: None, checkpoint=lambda: None)
    return final, steps


def _tails(provider) -> list[str]:
    return [r.user.rsplit("\n", 1)[-1] for r in provider.requests]


def _app_notes(user: str) -> list[str]:
    return [ln for ln in user.splitlines() if ln.startswith("APP NOTE: ")]


def _system() -> str:
    return " ".join(askagent.SYSTEM.split())


# ---------------------------------------------------------------------------------------------- r3-ai-pov-4
@pytest.mark.parametrize("grouped, plain", [
    ("from:(grace OR ben)", "from:grace OR from:ben"),
    ("from:(larkspurtech.test OR quillonpartners.test)", "from:larkspurtech.test OR from:quillonpartners.test"),
    ("from:(larkspurtech.test OR quillonpartners.test) is:received year:2024",
     "from:larkspurtech.test OR from:quillonpartners.test is:received year:2024"),
    ("to:(rhea OR tariq) is:sent", "to:rhea OR to:tariq is:sent"),
    ("subject:(submission OR requirement)", "subject:submission OR subject:requirement"),
    ("bcc:(desk00 OR desk01)", "bcc:desk00 OR bcc:desk01"),
    ('from:("owen partridge" OR "rhea castellan")', 'from:"owen partridge" OR from:"rhea castellan"'),
    ("subject:(java developer)", "subject:java subject:developer"),
    ("-from:(larkspurtech.test OR quillonpartners.test)", "-from:larkspurtech.test -from:quillonpartners.test"),
])
def test_a_fields_bracketed_group_is_read_as_gmail_means_it(indexed_small, grouped, plain):
    """r3-ai-pov-4: from:(grace OR ben) searched 'ben)' as a plain word (prefix-matching Benhamou in signatures):
    62 emails where from:grace OR from:ben is 46, given as an exact count."""
    box = _box(indexed_small)
    assert askagent._plain_query(grouped) == plain
    assert _ids(box, grouped) == _ids(box, plain) and _total(box, grouped) > 0
    assert askagent._plain_query(askagent._plain_query(grouped)) == plain        # read again: the same text


def test_two_companies_counted_with_a_field_group_are_exact(indexed_small):
    """r3-ai-pov-4: the numbers of the finding, against the senders' own addresses."""
    box = _box(indexed_small)
    by_sql = box.conn.execute(
        "SELECT COUNT(*) FROM items i WHERE " + mails._BASE +
        " AND (lower(i.sender_email) LIKE '%@larkspurtech.test' OR lower(i.sender_email) LIKE '%@quillonpartners.test')"
    ).fetchone()[0]
    assert _total(box, "from:(larkspurtech.test OR quillonpartners.test)") == by_sql > 0
    assert _total(box, "from:(grace OR ben)") == _total(box, "from:grace OR from:ben")


# ---------------------------------------------------------------------------------------------- r3-merge-8
def test_a_left_out_and_group_leaves_out_the_emails_holding_both(indexed_small):
    """r3-merge-8: -(a b) and NOT (a AND b) were read as -a -b (De Morgan the wrong way): 'not in March' counted
    0 emails, 'NOT (java AND developer)' 103 where 167 is right."""
    box = _box(indexed_small)
    every, march = _total(box, ""), _total(box, "after:2024-03-01 before:2024-04-01")
    for q in ("-(after:2024-03-01 before:2024-04-01)", "NOT (after:2024-03-01 AND before:2024-04-01)"):
        assert _total(box, q) == every - march > 0, q
    both = _total(box, "java developer")
    for q in ("NOT (java AND developer)", "-(java developer)", "-java OR -developer"):
        assert _total(box, q) == every - both, q
    # NOT (a OR b) is still neither
    assert _total(box, "NOT (java OR developer)") == _total(box, "-java -developer") == every - _total(
        box, "java OR developer")
    # a left-out word OR'd with a kept one is the OR it says (the search box ORs only words it keeps)
    assert _ids(box, "java OR -developer") == _ids(box, "java") | (_ids(box, "") - _ids(box, "developer"))


def test_a_left_out_group_mixing_and_with_or_is_told_back_never_misread(indexed_small):
    """r3-merge-8 (trap): NOT (a OR b c) has no plain-terms form here: told back as a query to write another way,
    never counted as something else."""
    box = _box(indexed_small)
    out = box.run(_act("count", query="NOT (java OR developer hotlist)"))
    assert out.startswith("The search box could not read that query") and "count each part" in out
    assert askagent._list_problem(box, "NOT (java OR developer hotlist)").startswith("The search box could not")


# ---------------------------------------------------------------------------------------------- r3-ai-pov-5
def _word_lists() -> list[str]:
    """The words a business writes a thing in, joined with OR as the prompt says to. The prompt's own examples are of no business,
    so what these prove is the search: these queries find such emails, and no others."""
    s = " ".join(_system().split())
    assert "Join the words a thing is said in with OR: " in s and not re.search(r"(?i)\b(?:placed|requirement|submission|vendor)s?\b", s)
    return ['placed OR onboard OR joined OR joining OR start OR "offer accepted" OR "accepted the offer"', 'requirement OR "req"',
            "submission OR submitted"]


def test_words_joined_find_the_starts_and_accepted_offers_staffing_emails_write(indexed_small):
    """r3-ai-pov-5: 'placed OR onboarded OR joined OR started' missed 'Start date confirmed' (the two newest
    starts) and 'Start dates confirmed', and every 'accepted the offer'."""
    placed, req, sub = _word_lists()
    box = _box(indexed_small)
    found = _ids(box, placed)
    for like in ("Start date confirmed%", "Start dates confirmed%", "Offer accepted%", "%has joined%"):
        ids = _subject_ids(box, like)
        assert ids and set(ids) <= found, like
    accepted = [r[0] for r in box.conn.execute("SELECT id FROM items WHERE body_text LIKE '%accepted the offer%'")]
    assert accepted and set(accepted) <= found
    assert "accepted OR" not in placed and not placed.endswith(" accepted")      # never "Accepted: Interview …"


def test_req_is_that_word_only_and_profile_is_no_submission_word(indexed_small):
    """r3-ai-pov-5: req* matched 'requests' (an access-request email counted as a requirement) and 'profile'
    added 14 'Any update on the profiles?' chasers to the submissions."""
    placed, req, sub = _word_lists()
    assert req == 'requirement OR "req"' and "profile" not in sub
    box = _box(indexed_small)
    assert _total(box, "req -requirement") > 0                  # req* finds the requests
    assert _total(box, f"({req}) -requirement") == 0
    chasers = _subject_ids(box, "Any update on the profiles%")
    assert chasers and not set(chasers) & _ids(box, f"{sub} -is:reply")
    subs = _subject_ids(box, "Submission - %")
    assert set(subs) <= _ids(box, f"{sub} -is:reply")


def test_system_says_a_count_of_emails_is_said_as_emails():
    """owner-3: a count of requirement or submission emails is said as emails, never as requirements."""
    s = " ".join(_system().split())
    assert "A thing sent in one email each" in s and 'say "N order emails"' in s
    assert "with -is:reply" in s


# ---------------------------------------------------------------------------------------------- r3-ai-pov-13
def test_is_reply_is_re_only_and_a_forward_is_is_forward(indexed_small):
    """r3-ai-pov-13: is:reply held FW:/Fwd: too, so '-is:reply' (SYSTEM's way to count requirements) left out
    every forwarded requirement, and forwarded placement news ('Fwd: Greta Solberg has joined')."""
    box = _box(indexed_small)
    forwards = _subject_ids(box, "FW:%") + _subject_ids(box, "Fwd:%")
    replies = _subject_ids(box, "RE:%")
    assert forwards and replies
    assert set(forwards) <= _ids(box, "is:forward") and not set(forwards) & _ids(box, "is:reply")
    assert set(replies) <= _ids(box, "is:reply") and not set(replies) & _ids(box, "is:forward")
    assert set(forwards) & _ids(box, "joined -is:reply")
    assert _total(box, "is:fwd") == _total(box, "is:forward") == len(_ids(box, "is:forward"))
    s = _system()
    assert "is:reply (RE:), is:forward (FW:)" in s and "(RE:/FW:)" not in s


# ---------------------------------------------------------------------------------------------- r3-ai-pov-8
def test_count_by_week_writes_each_week_as_its_days(indexed_small):
    """r3-ai-pov-8: a week showed its Monday only, so 'Apr 1 - Apr 7' and 'April 8 to April 14' were refused."""
    box = _box(indexed_small)
    out = box.run(_act("count", query="after:2024-04-01 before:2024-05-01", group_by="week"))
    rows = re.findall(r"^(\d+)  (\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d)$", out, re.M)
    assert "By week (Monday to Sunday):" in out
    assert rows[0][1:] == ("2024-04-01", "2024-04-07") and rows[-1][1:] == ("2024-04-29", "2024-04-30")
    assert sum(int(c) for c, _a, _b in rows) == _total(box, "after:2024-04-01 before:2024-05-01")
    # the weeks add up to their month (r3-fixed-a-4: never any run of lines, only whole calendar spans)
    check = askagent.Check()
    check.add(out)
    assert sum(int(c) for c, _a, _b in rows) in check.count_sums


def test_a_per_week_answer_is_kept_whole(indexed_small):
    """r3-ai-pov-8: '| Apr 1 - Apr 7 | 7 |' rows were dropped (4 of 5) and 'The busiest week was April 8 to April
    14' left an empty answer; a made-up week is still left out."""
    count = {"step": "count", "query": "after:2024-04-01 before:2024-05-01", "group_by": "week"}
    box = _box(indexed_small, paid=True)
    out = box.run(_act("count", query=count["query"], group_by="week"))
    rows = re.findall(r"^(\d+)  (\d{4})-(\d\d)-(\d\d) to \d{4}-\d\d-(\d\d)$", out, re.M)
    table = "\n".join(f"| Apr {int(d)} – Apr {int(e)} | {c} |" for c, _y, _m, d, e in rows)
    final, _ = _run(_box(indexed_small, paid=True), _scripted(
        count, {"content": f"Emails each week in April 2024:\n\n| Week | Emails |\n|---|---|\n{table}"}))
    assert final.dropped == 0 and len(final.rows) == len(rows) == 5, final.rows
    busiest = max(rows, key=lambda r: int(r[0]))
    said = (f"The busiest week was April {int(busiest[3])} to April {int(busiest[4])}, 2024 "
            f"(**{busiest[0]} emails**).")
    final, _ = _run(_box(indexed_small, paid=True), _scripted(count, {"content": said}))
    assert final.dropped == 0 and final.text.startswith("The busiest week was April"), final.text
    wrong = "The busiest week was April 9 to April 15, 2024."
    final, _ = _run(_box(indexed_small, paid=True), _scripted(count, {"content": wrong}, {"content": wrong}))
    assert "April 9" not in final.text and final.dropped



def test_count_by_day_shows_the_days_of_a_short_period_with_no_email(indexed_small):
    """r3-ai-pov score (zero-email days): count by day left out the days with no email, so 'which days last week
    had no email?' was answered with dates no RESULT showed, and they were left out of the answer."""
    box = _box(indexed_small)
    q = "after:2024-06-24 before:2024-07-01"
    out = box.run(_act("count", query=q, group_by="day"))
    days = re.findall(r"^(\d+)  (\d{4}-\d\d-\d\d) [A-Z][a-z]{2}$", out, re.M)
    assert [d for _c, d in days] == [f"2024-06-{n}" for n in range(24, 31)]
    assert sum(int(c) for c, _d in days) == _total(box, q) and any(c == "0" for c, _d in days)
    zero = [d for c, d in days if c == "0"]
    said = f"No email came on {zero[0]} or {zero[1]}."
    final, _ = _run(_box(indexed_small, paid=True), _scripted({"step": "count", "query": q, "group_by": "day"},
                                                             {"content": said}))
    assert final.text == said and final.dropped == 0
    # a long period lists only the days with emails (as before)
    long = box.run(_act("count", query="year:2024", group_by="day"))
    assert not re.search(r"^0  ", long, re.M)

# ---------------------------------------------------------------------------------------------- r3-ai-pov-11
def test_one_name_at_two_companies_is_said_to_be_two_people(indexed_small):
    """r3-ai-pov-11: Owen Partridge of Bluepeak (7 emails) and of Larkspur Tech (6) were counted as one person
    who sent 13, with no note in count or in search."""
    box = _box(indexed_small)
    out = box.run(_act("count", query='from:"Owen Partridge"'))
    assert out.startswith("Total: 13 emails.")
    assert re.search(r'^Note: "owen partridge" is more than one person here: Owen Partridge <owen@bluepeak\.test>, '
                     r'Owen Partridge <opartridge@larkspurtech\.test> \(different companies\)\.$', out, re.M), out
    assert "\nBy sender:\n7  Owen Partridge <owen@bluepeak.test>\n6  Owen Partridge <opartridge@larkspurtech.test>" \
        in out
    assert any("by company" in n for n in box.app)
    assert "(different companies)" in box.run(_act("search", query="from:owen"))
    # one person at one company: no note, the total alone
    assert box.run(_act("count", query='from:"Rhea Castellan"')).count("\n") == 0


# ---------------------------------------------------------------------------------------------- r3-ai-pov-12
def test_a_whole_set_on_one_page_is_listed_newest_first_and_says_so(indexed_small):
    """r3-ai-pov-12: search 'Bianca Holtz' (5 emails, best order) listed a resume follow-up first, read as her
    status; the offer accepted on 05/29 was 4th."""
    box = _box(indexed_small)
    out = box.run(_act("search", query="Bianca Holtz"))
    assert out.startswith("5 emails match, the newest first.\n"), out.split("\n")[0]
    days = re.findall(r"^#\d+ \| (\d{4}-\d\d-\d\d) ", out, re.M)
    assert len(days) == 5 and days == sorted(days, reverse=True)
    old = box.run(_act("search", query="Bianca Holtz", order="oldest"))
    assert old.startswith("5 emails match, the oldest first.\n")
    assert re.findall(r"^#\d+ \| (\d{4}-\d\d-\d\d) ", old, re.M) == sorted(days)
    assert "the most relevant first (not by date)." in box.run(_act("search", query="java"))   # more than a page


# ---------------------------------------------------------------------------------------------- r3-ai-pov-14
def test_recipients_are_counted_by_kind(indexed_small):
    """r3-ai-pov-14: 'By recipient:' mixed To, Cc and Bcc unsaid, and nothing counted Cc alone ('who do we cc the
    most?')."""
    box = _box(indexed_small)
    out = box.run(_act("count", query="", group_by="recipient"))
    assert "\nBy recipient (To, Cc and Bcc) (the top 40):\n" in out
    assert "cc" in askagent.GROUPS and "cc" in askagent.functions()[1]["function"]["parameters"]["properties"][
        "group_by"]["enum"]
    cc = box.run(_act("count", query="", group_by="cc"))
    assert "\nBy Cc recipient" in cc
    lines = re.findall(r"^(\d+)  .*<([^>]+)>$", cc, re.M)
    assert lines
    for n, email in lines[:5]:
        got = box.conn.execute("SELECT COUNT(DISTINCT r.item_id) FROM recipients r JOIN items i ON i.id = r.item_id "
                               "WHERE r.kind = 'cc' AND lower(r.email) = ? AND " +
                               mails._BASE, (email,)).fetchone()[0]
        assert int(n) == got, email


def test_a_cut_recipient_list_names_the_call_that_lists_it_whole(indexed_small):
    """r3-ai-pov-14: read showed 6 of a Bcc blast's 30 vendor desks '+24 more' with no way to see the rest."""
    prov = _scripted({"step": "search", "query": "to:desk00"}, lambda req: fake_ai.chat_result(
        {"step": "read", "ids": [int(re.findall(r"^#(\d+) \|", req.user, re.M)[0])]}, req), {"content": "Done."})
    _run(_box(indexed_small), prov)
    notes = _app_notes(prov.requests[2].user)
    assert any('ends "+N more" is cut: count with group_by recipient' in n for n in notes), notes
    box = _box(indexed_small)
    blast = _shown(box.run(_act("search", query="to:desk00")))[-1]
    subject, day = box.conn.execute("SELECT subject, substr(date, 1, 10) FROM items WHERE id = ?", (blast,)).fetchone()
    out = box.run(_act("count", query=f'subject:"{subject}" on:{day}', group_by="recipient"))
    # (round 4: a count with dates says the days it covers, "Total: 1 emails, 2024-03-11.")
    assert out.startswith(f"Total: 1 emails, {day}.") and len(re.findall(r"^1  Vendor Desk \d\d ", out, re.M)) == 30
    # a list that is whole says nothing
    prov = _scripted({"step": "search", "query": "Bianca Holtz"}, lambda req: fake_ai.chat_result(
        {"step": "read", "ids": [int(re.findall(r"^#(\d+) \|", req.user, re.M)[0])]}, req), {"content": "Done."})
    _run(_box(indexed_small), prov)
    assert not any("+N more" in n for n in _app_notes(prov.requests[2].user))


# ---------------------------------------------------------------------------------------------- r3-ai-pov-16
def test_a_repeated_call_uses_up_no_lookup(indexed_small):
    """r3-ai-pov-16: a repeated search and a repeated read, each answered 'Already done above', each used up one
    of the free plan's lookups."""
    first = {"step": "search", "query": "Kavya Raghunathan", "order": "newest"}
    again = {"step": "search", "query": "kavya  raghunathan", "order": "newest"}
    prov = _scripted(first, again, lambda req: fake_ai.chat_result(
        {"step": "read", "ids": [int(re.findall(r"^#(\d+) \|", req.user, re.M)[0])]}, req),
        lambda req: fake_ai.chat_result(
            {"step": "read", "ids": [int(re.findall(r"^#(\d+) \|", req.user, re.M)[0])]}, req),
        {"content": "Done."})
    box = _box(indexed_small, paid=True, result_tokens=2000)
    # a paid plan's lookups as sizes() gives them (8, then 16 since the owner's 2026-12-21 directive): what is
    # checked is which calls use one up
    n = box.size.steps
    _run(box, prov)
    tails = _tails(prov)
    assert [t.split(".")[0] for t in tails] == [f"Steps left: {n - k}" for k in (0, 1, 1, 2, 2)], tails
    # still never without end: two free calls at most (repeats and calls that could not run together)
    bad = {"step": "count", "query": "", "group_by": "hour"}
    prov = _scripted(first, again, again, bad, bad, {"content": "Done."})
    _run(_box(indexed_small, paid=True, result_tokens=2000), prov)
    assert [t.split(".")[0] for t in _tails(prov)][-1] == f"Steps left: {n - 3}"


# ---------------------------------------------------------------------------------------------- r3-merge-4
def test_an_answer_with_nothing_looked_up_is_never_confirmed_by_the_questions_own_number(indexed_small):
    """r3-merge-4: 'Did Rohan Talwarkar have 3 interviews…?' answered at once 'Yes, … 3 interviews' passed with no
    send-back and no NOT_LOOKED_UP: the 3 was in the head (the question), read as a program fact."""
    q = "Did Rohan Talwarkar have 3 interviews with Northwind before he joined?"
    said = "Yes, Rohan Talwarkar had 3 interviews with Northwind before he joined."
    prov = _scripted({"content": said}, {"content": said})
    final, _ = _run(_box(indexed_small), prov, question=q)
    assert len(prov.requests) == 2 and "You have not looked anything up" in prov.requests[1].user
    assert final.text.endswith(askagent.NOT_LOOKED_UP)
    q = "Did Rohan join in 2024?"
    prov = _scripted({"content": "Rohan joined in 2024."}, {"content": "Rohan joined in 2024."})
    final, _ = _run(_box(indexed_small), prov, question=q)
    assert len(prov.requests) == 2 and final.text.endswith(askagent.NOT_LOOKED_UP)


def test_an_answer_from_the_programs_own_facts_needs_no_lookup(indexed_small):
    """r3-merge-4 (the other direction): the mailbox's size and days are head facts, never sent back."""
    box = _box(indexed_small)
    stats = box.stats()
    said = f"There are **{stats['n_items']:,}** emails, from {stats['date_from']} to {stats['date_to']}."
    prov = _scripted({"content": said})
    final, _ = _run(box, prov, question="How many emails are in this mailbox?")
    assert len(prov.requests) == 1 and final.text == said


# ---------------------------------------------------------------------------------------------- r3-fixed-b-3
EARLIER = "Q: who sent us the most emails in May?\nA: Rhea Castellan sent us the most emails in May, **9** [#98]."
UNLOOKED = ("Q: how many interviews did we schedule last week?\nA: You scheduled **14** interviews last week, most "
            f"of them on Tuesday.\n\n{askagent.NOT_LOOKED_UP}")


@pytest.mark.parametrize("question, said", [
    ("how many interviews did we schedule last week?", "You scheduled **14** interviews last week, most on Tuesday."),
    ("did the client approve Kavya's timesheet?", "Yes, the client approved the timesheet on Friday."),
    ("and in June?", "Rhea Castellan sent us the most emails in June too, **7**."),
])
def test_a_later_chat_message_answered_from_nothing_is_sent_back_and_said(indexed_small, question, said):
    """r3-fixed-b-3: every message after an answer has 'Earlier in this chat' in its head, and any answer to it
    with nothing looked up was taken at once, unmarked ('and in June?' -> a made-up 7)."""
    prov = _scripted({"content": said}, {"content": said})
    final, _ = _run(_box(indexed_small), prov, question=question, earlier=EARLIER)
    assert len(prov.requests) == 2 and "You have not looked anything up" in prov.requests[1].user
    assert final.text.endswith(askagent.NOT_LOOKED_UP)


@pytest.mark.parametrize("question, said", [
    ("say it in one line", "Rhea Castellan: the most emails in May, **9** [#98]."),
    ("put that in a table", "| Sender | Month | Emails |\n|---|---|---|\n| Rhea Castellan | May | 9 [#98] |"),
])
def test_a_rework_of_a_checked_answer_needs_no_lookup(indexed_small, question, said):
    """r3-fixed-b-3 (the other direction): a follow-up that only reworks a looked-up answer is never sent back."""
    box = _box(indexed_small)
    box.ids.add(98)                         # askjob: the earlier answer's cites may be cited again
    prov = _scripted({"content": said}, {"content": said})
    final, _ = _run(box, prov, question=question, earlier=EARLIER)
    assert not any("You have not looked anything up" in r.user for r in prov.requests)
    assert askagent.NOT_LOOKED_UP not in final.text
    assert askagent._no_lookup_needed(askagent.head(question, TODAY, "", {}, EARLIER), said)
    # worked out from its numbers: a total or an average of them
    rates = "Q: rates?\nA: Kavya Raghunathan at $72/hr [#21] and Sanjay Brightwater at $69/hr [#36]."
    head = askagent.head("the average?", TODAY, "", {}, rates)
    assert askagent._no_lookup_needed(head, "The average of $72/hr and $69/hr is **$70.50/hr**.")
    assert not askagent._no_lookup_needed(head, "The average is **$75/hr**.")


def test_a_rework_of_an_answer_made_from_nothing_keeps_saying_so(indexed_small):
    """r3-fixed-b-3: 'put that in a table' after a NOT_LOOKED_UP answer turned its made-up values into rows with
    the note gone, and the earlier answer was evidence for them."""
    table = "| Week | Interviews | Busiest day |\n|---|---|---|\n| Last week | 14 | Tuesday |"
    prov = _scripted({"content": table}, {"content": table})
    final, _ = _run(_box(indexed_small), prov, question="put that in a table", earlier=UNLOOKED)
    assert len(prov.requests) == 2 and final.text.endswith(askagent.NOT_LOOKED_UP)
    check = askagent.Check()
    check.add(askagent.head("put that in a table", TODAY, "", {}, UNLOOKED), asked=True)
    assert 14 not in check.numbers                      # never evidence for the next answer


@pytest.mark.agent
@pytest.mark.ai_first
def test_the_earlier_answers_not_looked_up_note_survives_on_the_free_plan(indexed_small, ask_runner, tmp_path):
    """r3-fixed-b-3: the free plan cut the earlier answer's words to fit; the note at its end was cut first, so a
    long made-up answer read as a checked one. The earlier answer is given whole now, note and all."""
    from test_ask_agent_product import _ask_dir, _Lookup
    long = " ".join(f"Vendor Desk {k:02d} asked about the java role and its rate." for k in range(40))
    first = _ask_dir(tmp_path, "what did the vendors ask?", answer={
        "text": f"{long}\n\n{askagent.NOT_LOOKED_UP}", "agent": True, "table": False, "items": [], "sources": [],
        "parts": []})
    q = "and which of them asked twice?"
    prov = _Lookup(indexed_small.truth, agent=lambda req: {"content": "Done."})
    ask_runner(indexed_small, q, prov, ask_dir=_ask_dir(tmp_path, q, earlier_ask=first.name))
    user = next(r for r in prov.requests if r.purpose == "agent").user
    earlier = user.split("Earlier in this chat", 1)[1].split("\n>>>", 1)[0]
    assert "…" not in earlier and "A: (Nothing was looked up in your emails" in earlier
    assert earlier.count("asked about the java role and its rate") == 40

