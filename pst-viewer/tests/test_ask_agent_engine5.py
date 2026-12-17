"""Round 5 of the lookup engine (askagent's tools, SYSTEM and query reading), as the AI meets them: a Gmail month
window is read as a rule of the whole query (never a one-day window, "since May 31" or a day the question names);
a window one day short of a month says so; a two-key count gives each key's own total; count by weekday; brief
rows show each person's company; Gmail's in:anywhere and a folder that is not there; a show_emails that finds
nothing is checked like a search; a RESULT's period never passes as an email's date; the mailbox owner's own line
of a count says "(you)". Synthetic mailbox only (owner dana@acmetalent.test); no AI service."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest

import fake_ai
from pstviewer import askagent, indexdb, llm, mails, search, textutil

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair

TODAY = date(2024, 7, 1)


def _box(session, paid=False, today=TODAY, **kw):
    conn = indexdb.open_mail(session.dir)
    size = askagent.sizes(paid, 6500, 1800)
    if kw:
        size = askagent.Sizes(**{**size.__dict__, **kw})
    return askagent.Mailbox(conn, size, today=today)


def _act(tool, **kw):
    return {"tool": tool, "query": None, "order": None, "group_by": None, "ids": [], **kw}


def _total(box, query) -> int:
    out = box.run(_act("count", query=query))
    m = re.match(r"Total: ([\d,]+) emails", out)
    assert m, out
    return int(m.group(1).replace(",", ""))


def _lines(out: str, header: str) -> list[tuple[int, str]]:
    """The "N  key" lines under a count RESULT's header line."""
    got = []
    for ln in out.split(header + "\n", 1)[1].split("\n"):
        m = re.fullmatch(r"([\d,]+)  (.+)", ln)
        if not m:
            break
        got.append((int(m.group(1).replace(",", "")), m.group(2)))
    return got


def _scripted(*actions):
    return fake_ai.ScriptedProvider([(lambda req, a=a: fake_ai.chat_result(a, req)) if isinstance(a, dict) else a
                                     for a in actions])


def _run(box, provider, question="what is going on?", steps=None, today=TODAY):
    steps = [] if steps is None else steps
    head = askagent.head(question, today, "dana@acmetalent.test", box.stats())
    final = askagent.run(provider.chat, box, question=question, head_text=head, steps=steps,
                         save=lambda st: None, label=lambda t: None, checkpoint=lambda: None)
    return final, steps


def _check(box, question, *results) -> askagent.Check:
    """The check of an answer, as run() builds it: the question and head, then each (query, RESULT)."""
    check = askagent.Check()
    check.add(question, asked=True)
    check.add(askagent.head(question, TODAY, "dana@acmetalent.test", box.stats()), asked=True)
    for query, result in results:
        check.add(result, query=query)
    return check


def _bad(check, answer) -> list[str]:
    return askagent.review({"tool": "answer", "answer": answer}, check)


def _system() -> str:
    return " ".join(askagent.SYSTEM.split())


def _month_end(d: date) -> date:
    return (d.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)


# ---------------------------------------------------------------------------------------------- r5-fixed-a-1, r5-merge-5
@pytest.mark.parametrize("written, meant", [
    # a one-day window: "yesterday" asked on the 1st, "on June 30", a month-end day (SYSTEM's after: = the first day)
    ("after:2024-06-30 before:2024-07-01", "after:2024-06-30 before:2024-07-01"),
    ("after:2024-01-31 before:2024-02-01", "after:2024-01-31 before:2024-02-01"),
    ("is:received after:2023-08-31 before:2023-09-01", "is:received after:2023-08-31 before:2023-09-01"),
    # a few days, a week whose Monday is a month's last day
    ("after:2024-04-30 before:2024-05-04", "after:2024-04-30 before:2024-05-04"),
    ("after:2024-09-30 before:2024-10-07", "after:2024-09-30 before:2024-10-07"),
    ("after:2023-07-31 before:2023-08-07", "after:2023-07-31 before:2023-08-07"),
    ("after:2024-04-30 before:2024-05-08", "after:2024-04-30 before:2024-05-08"),   # 8 days: not a month's end
    # no before: ("since May 31"), a left-out after:, an OR'd one
    ("after:2024-05-31", "after:2024-05-31"),
    ("since:2024-05-31", "since:2024-05-31"),
    ("-after:2024-03-31 after:2024-03-01", "-after:2024-03-31 after:2024-03-01"),
    ("after:2024-01-31 OR before:2024-03-01", "after:2024-01-31 OR before:2024-03-01"),
    # Gmail's month, quarter and year windows (owner-6): after: on the last day of the period before
    ("after:2023-12-31 before:2024-02-01", "after:2024-01-01 before:2024-02-01"),       # January
    ("after:2024-01-31 before:2024-03-01", "after:2024-02-01 before:2024-03-01"),       # February
    ("after:2025-12-31 before:2026-02-01", "after:2026-01-01 before:2026-02-01"),       # owner-6's own
    ("after:2024-03-31 before:2024-07-01", "after:2024-04-01 before:2024-07-01"),       # Q2
    ("after:2023-12-31 before:2025-01-01", "after:2024-01-01 before:2025-01-01"),       # 2024
    ("after:2024-03-31 before:2024-04-30", "after:2024-04-01 before:2024-04-30"),       # before: on the last day
    ("year:2024 after:2024-03-31 before:2024-05-01", "year:2024 after:2024-04-01 before:2024-05-01"),
    ("newer:2024-03-31 older:2024-05-01", "newer:2024-04-01 older:2024-05-01"),
])
def test_after_a_months_last_day_moves_only_in_a_gmail_window(written, meant):
    """r5-fixed-a-1 (critical), r5-merge-5: every after:<a month's last day> moved to the next day, so 'yesterday'
    asked on the 1st became an empty, backwards window ('0 emails match. Days searched: 2024-07-01 to
    2024-06-30.') and 'April 30 to May 3' lost April 30. Now a rule of the whole query."""
    assert askagent._plain_query(written) == meant
    assert askagent._plain_query(meant) == meant                  # read again: the same text


def test_yesterday_asked_on_every_first_of_the_month_is_that_day(indexed_small):
    """'What emails did we get yesterday?' on each 1st: the model's after:<the day> before:<the 1st> keeps the day
    (the month-end days of this mailbox have emails: 2023-03-31, 2024-01-31, 2024-04-30, 2024-06-30 …)."""
    box = _box(indexed_small)
    with_mail = 0
    first = date(2023, 2, 1)
    while first <= date(2024, 7, 1):
        day = first - timedelta(days=1)
        q = f"after:{day} before:{first}"
        out = box.run(_act("count", query=q))
        n = _total(box, f"on:{day}")
        with_mail += n > 0
        assert out.split("\n")[0] == (f"Total: {n} emails, {day}." if n else f"Total: 0 emails. Days searched: {day}."), q
        search_ = box.run(_act("search", query=q)).split("\n")[0]
        assert search_.startswith(f"{n} emails match, {day}" if n else f"0 emails match. Days searched: {day}."), q
        first = (first + timedelta(days=32)).replace(day=1)
    assert with_mail >= 5


@pytest.mark.parametrize("question, query, days", [
    ("How many emails did we get on June 30, 2024?", "after:2024-06-30 before:2024-07-01",
     ["2024-06-30"]),
    ("How many emails came in from April 30 to May 3, 2024?", "after:2024-04-30 before:2024-05-04",
     ["2024-04-30", "2024-05-01", "2024-05-02", "2024-05-03"]),
    ("Anything on 2024-01-31?", "after:2024-01-31 before:2024-02-01", ["2024-01-31"]),
])
def test_a_month_end_day_counts_its_own_emails_through_the_loop(indexed_small, question, query, days):
    """day2.py / o6c.py: 'We got no emails on June 30, 2024 (0 emails).' was kept; 'April 30 to May 3' counted 2
    where there are 3. The step's query and RESULT are the day's own, and the right count stands."""
    box = _box(indexed_small)
    n = sum(_total(_box(indexed_small), f"on:{d}") for d in days)
    assert n > 0
    span = days[0] if len(days) == 1 else f"{days[0]} to {days[-1]}"
    answer = f"From {days[0]} to {days[-1]} we got **{n}** emails." if len(days) > 1 else \
        f"On {days[0]} we got **{n}** emails."
    prov = _scripted({"step": "count", "query": query}, {"content": answer})
    final, steps = _run(box, prov, question=question)
    assert steps[0]["action"]["query"] == query
    assert steps[0]["result"] == f"Total: {n} emails, {span}."
    assert final.text == answer and final.dropped == 0


def test_since_a_months_last_day_keeps_that_day(indexed_small):
    """'since May 31' (after:2024-05-31, no before:): May 31 is in, as SYSTEM says after: is."""
    box = _box(indexed_small)
    out = box.run(_act("count", query="after:2024-04-30"))
    assert out.startswith(f"Total: {_total(box, 'since:2024-04-30')} emails, from 2024-04-30.")
    assert _total(box, "after:2024-04-30") == _total(box, "after:2024-05-01") + _total(box, "on:2024-04-30")
    assert _total(box, "on:2024-04-30") == 1


def test_january_and_february_windows_hold_each_month_once(indexed_small):
    """Jan vs Feb, the Gmail way: Jan 31's email is January's, never February's too."""
    box = _box(indexed_small)
    by_month = {k: n for n, k in _lines(box.run(_act("count", query="", group_by="month")), "By month:")}
    jan, feb = "after:2023-12-31 before:2024-02-01", "after:2024-01-31 before:2024-03-01"
    assert box.run(_act("count", query=jan)) == f"Total: {by_month['2024-01']} emails, 2024-01-01 to 2024-01-31."
    assert box.run(_act("count", query=feb)) == f"Total: {by_month['2024-02']} emails, 2024-02-01 to 2024-02-29."
    assert _total(box, "on:2024-01-31") == 1


def test_a_day_the_question_names_stays_in_a_month_window(indexed_small):
    """The trap of r5-fixed-a-1: 'from April 30 to May 31' (after:04-30 before:06-01) is the Gmail May window
    unless the question names April 30 itself. Kept as since:, so the list shown with the answer (read again by a
    new Mailbox, as askjob does) holds the same emails."""
    may = _total(_box(indexed_small), "month:2024-05")
    gmail = "after:2024-04-30 before:2024-06-01"
    for question, want, total in [
            ("How many emails did we get from April 30 to May 31, 2024?", "since:2024-04-30 before:2024-06-01",
             may + 1),
            ("How many emails did we get in May 2024?", "after:2024-05-01 before:2024-06-01", may)]:
        box = _box(indexed_small)
        answer = f"We got **{total}** emails."
        prov = _scripted({"step": "count", "query": gmail}, {"content": answer})
        final, steps = _run(box, prov, question=question)
        assert steps[0]["action"]["query"] == want, question
        assert steps[0]["result"].startswith(f"Total: {total} emails,"), steps[0]["result"]
        assert _total(_box(indexed_small), steps[0]["action"]["query"]) == total        # read again: the same
        assert final.text == answer and final.dropped == 0
    assert (0, 4, 30) in askagent._named_days("from April 30 to May 31")
    assert (2024, 6, 30) in askagent._named_days("on June 30, 2024")


def test_dates_that_leave_no_day_say_no_backwards_span(indexed_small):
    """r5-merge-5: 'Days searched: 2024-07-01 to 2024-06-30.' (a first day after its last) is never written."""
    box = _box(indexed_small)
    for q in ("after:2024-07-01 before:2024-07-01", "after:2024-07-05 before:2024-07-01"):
        assert box._days_said(q) == ""
        assert box.run(_act("count", query=q)) == "Total: 0 emails."
        assert box.run(_act("search", query=q)) == "0 emails match."


# ---------------------------------------------------------------------------------------------- r5-ai-pov-3 (agent)
@pytest.mark.parametrize("query, left_out, name, whole", [
    ("is:received after:2024-03-31 before:2024-04-30", "2024-04-30", "April 2024",
     "after:2024-04-01 before:2024-05-01"),
    ("is:received after:2024-04-01 before:2024-04-30", "2024-04-30", "April 2024",
     "after:2024-04-01 before:2024-05-01"),
    ("after:2024-06-01 before:2024-06-30", "2024-06-30", "June 2024", "after:2024-06-01 before:2024-07-01"),
    ("after:2023-01-01 before:2023-03-31", "2023-03-31", "Q1 2023", "after:2023-01-01 before:2023-04-01"),
    ("after:2024-01-01 NOT after:2024-01-31", "2024-01-31", "January 2024", "after:2024-01-01 before:2024-02-01"),
])
def test_a_month_short_by_its_last_day_says_so(indexed_small, query, left_out, name, whole):
    """r5-ai-pov-3: before:<the month's last day> counted April 1-29 and 'We received 16 emails in April 2024'
    passed (17 is right). The query is run as written; an APP NOTE names the day left out and the dates for all of
    the month; the whole month's count, asked so, stands."""
    box = _box(indexed_small)
    box.run(_act("count", query=query))
    assert box.app == [f"These dates leave out {left_out}, the last day of {name} (before: is the day after the last "
                       f"day): for all of {name} write {whole}."]
    short, full = _total(box, query), _total(box, whole + (" is:received" if "is:received" in query else ""))
    assert full == short + _total(box, f"on:{left_out}" + (" is:received" if "is:received" in query else ""))
    box.run(_act("search", query=query))
    assert box.app and box.app[0].startswith(f"These dates leave out {left_out}")


@pytest.mark.parametrize("query", [
    "after:2024-04-01 before:2024-05-01",            # the whole month
    "after:2024-04-01 before:2024-04-29",            # two days short: no calendar month
    "after:2024-05-01 before:2024-05-31",            # May 31 has no email: the count is May's
    "before:2024-04-30",
    "after:2024-04-02 before:2024-04-30",
    "after:2024-02-01 before:2024-03-31",            # two months
    "after:2023-01-01 before:2023-12-31",            # 2023 but Dec 31, which has no email
])
def test_no_note_for_dates_that_are_no_month_short_by_a_day(indexed_small, query):
    box = _box(indexed_small)
    box.run(_act("count", query=query))
    assert not box.app, box.app


def test_the_short_month_note_reaches_the_model_outside_data(indexed_small):
    box = _box(indexed_small)
    q = "is:received after:2024-03-31 before:2024-04-30"
    prov = _scripted({"step": "count", "query": q}, {"content": "Done."})
    _run(box, prov, question="How many emails did we get in April 2024?")
    tail = prov.requests[1].user.split("STEP 1 ", 1)[1]
    assert 'RESULT\n<<<DATA\nTotal: 16 emails, 2024-04-01 to 2024-04-29.\nDATA>>>\nAPP NOTE: These dates leave out ' \
           "2024-04-30" in tail, tail


# ---------------------------------------------------------------------------------------------- r5-ai-pov-4
def test_a_two_key_count_gives_each_keys_total_in_a_one_key_block(indexed_small):
    """r5-ai-pov-4: per vendor per month gave no vendor's total, so 'bluepeak.test sent 22 emails in 2024' was
    refused (the model may not add lines by hand). The one-key block lists the same keys in the same order, each
    the sum of its lines and its one-key count's own number."""
    box = _box(indexed_small, paid=True)
    q = "is:received year:2024"
    out = box.run(_act("count", query=q, group_by="sender_domain", then_by="month"))
    first, rest = out.split("\n", 1)
    assert first == f"Total: {_total(box, q)} emails, 2024-01-01 to 2024-12-31."
    assert rest.startswith("By sender domain:\n")
    ones = _lines(out, "By sender domain:")
    twos = _lines(out, "By sender domain and month:")
    sums: dict[str, int] = {}
    for n, k in twos:
        key, month = k.split("  ")
        assert re.fullmatch(r"\d{4}-\d\d", month)
        sums[key] = sums.get(key, 0) + n
    assert [k for _, k in ones] == list(dict.fromkeys(k.split("  ")[0] for _, k in twos))     # same keys, order
    assert {k: n for n, k in ones} == sums
    one_key = dict((k, n) for n, k in _lines(box.run(_act("count", query=q, group_by="sender_domain")),
                                             "By sender domain:"))
    assert {k: n for n, k in ones} == one_key
    assert ones[0] == (22, "bluepeak.test")
    # the key's total stands, a wrong one does not
    check = _check(box, "Which vendor sent us the most emails in 2024, and how many per month?", (q, out))
    assert _bad(check, "bluepeak.test sent us the most emails in 2024: **22 emails**.") == []
    assert _bad(check, "bluepeak.test sent us the most emails in 2024: **23 emails**.")


@pytest.mark.parametrize("group_by, then_by, one, two", [
    ("sender", "month", "By sender:", "By sender and month:"),
    ("recipient_domain", "year", "By recipient domain:", "By recipient domain and year:"),
    ("direction", "week", "By direction:", "By direction and week (weeks: Monday to Sunday):"),
    ("cc", "month", "By Cc recipient:", "By Cc recipient and month:"),
])
def test_every_two_key_count_has_its_one_key_block(indexed_small, group_by, then_by, one, two):
    box = _box(indexed_small, paid=True)
    q = "after:2024-03-01 before:2024-05-01"
    out = box.run(_act("count", query=q, group_by=group_by, then_by=then_by))
    assert one + "\n" in out and two + "\n" in out, out
    ones, twos = _lines(out, one), _lines(out, two)
    assert ones and twos
    keys = [k for _, k in ones]
    assert keys == list(dict.fromkeys(k.rsplit("  ", 1)[0] for _, k in twos))
    for n, k in ones:
        assert n == sum(c for c, kk in twos if kk.rsplit("  ", 1)[0] == k), k


def test_a_two_key_count_cut_short_says_so_in_both_blocks_and_cuts_keys_whole(indexed_small):
    box = _box(indexed_small, paid=True, result_tokens=450)
    out = box.run(_act("count", query="", group_by="sender_domain", then_by="month"))
    m1 = re.search(r"^By sender domain \(the top (\d+) of (\d+)\):$", out, re.M)
    m2 = re.search(r"^By sender domain and month \(the top (\d+) of (\d+)\):$", out, re.M)
    assert m1 and m2 and m1.groups() == m2.groups() and int(m1.group(1)) < int(m1.group(2)), out
    ones = _lines(out, m1.group(0))
    twos = _lines(out, m2.group(0))
    assert len(ones) == int(m1.group(1))
    full = box.run(_act("count", query="", group_by="sender_domain"))
    every = dict((k, n) for n, k in _lines(full, "By sender domain:"))
    for n, k in ones:       # each key shown has every one of its months
        assert every[k] == n == sum(c for c, kk in twos if kk.split("  ")[0] == k)


# ---------------------------------------------------------------------------------------------- r5-ai-pov-9
@pytest.mark.parametrize("written", ["weekday", "day_of_week", "dow", "weekday_name", "weekdays", "Day of week",
                                     "by weekday"])
def test_count_by_weekday_is_seven_lines_monday_to_sunday(indexed_small, written):
    """r5-ai-pov-9: 'which day of the week is busiest' or 'weekend emails in 2024' needed day counts capped at 62
    days and hand sums; group_by weekday was refused."""
    box = _box(indexed_small)
    q = "is:received year:2024 has:attachment"
    out = box.run(_act("count", query=q, group_by=written))
    lines = _lines(out, "By weekday:")
    assert [k for _, k in lines] == ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    assert sum(n for n, _ in lines) == _total(box, q)
    assert any(n == 0 for n, _ in lines)            # a day with none is shown as 0
    # each line is its day's emails, as the emails' own days read
    want = [0] * 7
    for (d,) in box.conn.execute(f"SELECT i.date FROM items i WHERE {box._where(q)[0]}", box._where(q)[1]):
        want[date.fromisoformat(textutil.email_day(d, 0)).weekday()] += 1
    assert [n for n, _ in lines] == want


def test_count_by_weekday_reads_the_users_own_days(indexed_small):
    """An email sent early on a Monday (UTC) is the user's Sunday five hours west."""
    q = "year:2024"
    east = _lines(_box(indexed_small).run(_act("count", query=q, group_by="weekday")), "By weekday:")
    conn = indexdb.open_mail(indexed_small.dir)
    west_box = askagent.Mailbox(conn, askagent.sizes(False, 6500, 1800), today=TODAY, tz_min=-300)
    west = _lines(west_box.run(_act("count", query=q, group_by="weekday")), "By weekday:")
    want = [0] * 7
    where, args, _ = west_box._where(q)
    for (d,) in conn.execute(f"SELECT i.date FROM items i WHERE {where}", args):
        want[date.fromisoformat(textutil.email_day(d, -300)).weekday()] += 1
    assert [n for n, _ in west] == want
    assert sum(n for n, _ in west) == sum(n for n, _ in east)


def test_weekday_is_a_function_argument_and_said_in_system():
    groups = askagent.functions()[1]["function"]["parameters"]["properties"]["group_by"]["enum"]
    assert "weekday" in groups
    assert '"weekday"' in json.dumps(askagent.schema()["properties"]["group_by"])
    assert "per day, weekday, week or month" in _system()
    then = askagent.functions()[1]["function"]["parameters"]["properties"]["then_by"]["enum"]
    assert "weekday" not in then            # then_by stays a series of days


# ---------------------------------------------------------------------------------------------- r5-ai-pov-6
def test_brief_rows_show_each_persons_company(indexed_small):
    """r5-ai-pov-6: 'To: Rhea Castellan' did not say she is at bluepeak.test, so 'which vendor' was guessed. On
    the paid plan every row shows it; free mail is '(personal email)'."""
    box = _box(indexed_small, paid=True)
    out = box.run(_act("search", query="subject:submission is:sent -is:reply year:2024", brief=True))
    assert "#97 | 2024-05-08 | To: Rhea Castellan (bluepeak.test) | Submission - Sofia Delacroix - Java" in out
    rows = [ln for ln in out.split("\n") if ln.startswith("#")]
    assert rows and all(re.search(r"\| To: [^|]+ \((?:[\w-]+\.)+[a-z]+\)( \+\d+)? \| ", r) for r in rows), rows
    got = box.run(_act("search", query="is:received subject:resume", brief=True))
    assert re.search(r"\| From: [A-Z][a-z]+ [A-Z][a-z]+ \(personal email\) \| Resume", got), got
    # Check still takes the person's name from the row
    check = askagent.Check()
    check.add(out, query="subject:submission is:sent -is:reply year:2024")
    assert {"rhea", "castellan"} <= check.people
    assert "bluepeak" in check.labels


def test_brief_rows_on_the_free_plan_keep_their_subjects(indexed_small):
    """27 rows a page on the free plan: each person's company on their first row (the subjects keep their room),
    on every row of one name at two companies."""
    box = _box(indexed_small)
    out = box.run(_act("search", query="subject:submission is:sent -is:reply year:2024", brief=True))
    rows = [ln for ln in out.split("\n") if ln.startswith("#")]
    assert len(rows) == 27
    firsts: dict[str, str] = {}
    for r in rows:
        m = re.match(r"#\d+ \| [\d-]+ \| To: ([^|(]+?)(?: \(([^)]+)\))?(?: \+\d+)? \| (.+)$", r)
        assert m, r
        who, co, subject = m.groups()
        if who not in firsts:
            assert co, r                    # a person's first row names the company
            firsts[who] = co
        assert not subject.endswith("…") or len(subject) > 40, r
    assert firsts["Rhea Castellan"] == "bluepeak.test" and firsts["Selma Brightman"] == "larkspurtech.test"
    assert "#74 | 2024-02-05 | To: Owen Partridge (bluepeak.test) | " in out
    check = askagent.Check()
    check.add(out, query="")
    assert {"rhea", "castellan", "selma", "brightman"} <= check.people


# ---------------------------------------------------------------------------------------------- r5-ai-pov-7
@pytest.mark.parametrize("written, meant", [
    ("in:anywhere invoice", "invoice"),
    ("invoice in:all", "invoice"),
    ("label:all invoice", "invoice"),
    ('in:"all mail" invoice', "invoice"),
    ("folder:all is:received", "is:received"),
    ("in:anywhere OR invoice", "invoice"),
    ("in:inbox invoice", "in:inbox invoice"),
    ("-in:spam invoice", "-in:spam invoice"),
])
def test_gmails_every_folder_is_left_out(written, meant):
    assert askagent._plain_query(written) == meant


def test_in_anywhere_finds_what_the_words_find(indexed_small):
    """r5-ai-pov-7: 'in:anywhere invoice' gave '0 emails match.' and 'No email mentions an invoice' was kept."""
    box = _box(indexed_small)
    n = _total(box, "requirement")
    assert n > 0
    for q in ("in:anywhere requirement", "in:all requirement", "label:all requirement"):
        assert _total(box, q) == n, q


@pytest.mark.parametrize("query", ["in:archive requirement", "folder:Submissions", "label:Clients requirement",
                                   "in:inbox OR in:archive"])
def test_a_folder_that_is_not_there_is_told_back_with_the_folders(indexed_small, query):
    box = _box(indexed_small)
    out = box.run(_act("count", query=query))
    assert out.startswith("The search box could not read that query (no folder here is named"), out
    assert "Inbox, Sent Items" in out and "leave in: out" in out
    # through the loop: a note, no lookup used up (an answer with nothing looked up is sent back once, as ever)
    box = _box(indexed_small, paid=True, steps=3)
    prov = _scripted({"step": "count", "query": query}, {"content": "Done."}, {"content": "Done."})
    final, steps = _run(box, prov)
    assert steps[0].get("note") and steps[0].get("refused")
    assert 'APP NOTE: The search box could not read that query (no folder here is named' in prov.requests[1].user
    assert prov.requests[1].user.rstrip().endswith("Steps left: 3. Call the next function, or answer when you can.")


@pytest.mark.parametrize("query, same_as", [
    ("in:inbox", "is:received"),
    ("in:sent", "is:sent"),
    ('folder:"Sent Items"', "is:sent"),
    ("-in:sent", "is:received"),
    ("-in:spam", ""),                   # no such folder: nothing left out
    ("-in:trash requirement", "requirement"),
])
def test_folders_there_are_still_read(indexed_small, query, same_as):
    box = _box(indexed_small)
    assert _total(box, query) == _total(box, same_as) > 0


def test_the_search_box_leaves_a_folder_out(indexed_small):
    """search.py read '-in:sent' as 'in:sent' (the minus was dropped), in the app's search box too."""
    conn = indexdb.open_mail(indexed_small.dir)

    def n(q):
        parsed = search.Query()
        search.parse_search(q, parsed)
        where = " AND ".join(parsed.where) or "1"
        return conn.execute(f"SELECT COUNT(*) FROM items i WHERE {mails._BASE} AND {where}", parsed.params).fetchone()[0]

    every = n("")
    assert n("in:sent") + n("-in:sent") == every and 0 < n("in:sent") < every
    assert n("-folder:inbox") == every - n("folder:inbox")
    assert n("-in:spam") == every
    parsed = search.Query()
    search.parse_search("in:archive", parsed)           # the app's search box: no error, as before
    assert parsed.where


# ---------------------------------------------------------------------------------------------- r5-ai-pov-11
def test_a_show_emails_that_finds_nothing_is_checked_like_a_search(indexed_small):
    """r5-ai-pov-11: 'Rhea sent no emails last week (June 24-30, 2024).' after a show_emails that found none was
    sent back ('June 24'). Its days are checked as a search's, and no lookup is used up."""
    box = _box(indexed_small, paid=True, steps=3)
    q = "from:rhea after:2024-06-24 before:2024-07-01"
    right = "Rhea sent no emails last week (June 24–30, 2024)."
    prov = _scripted({"step": "show_emails", "query": q}, {"content": right})
    final, steps = _run(box, prov, question="show me Rhea's emails from last week")
    assert final.text == askagent.plain_chars(right) and final.dropped == 0
    assert len(prov.requests) == 2                  # no repair, never sent back as an answer with nothing looked up
    assert steps[0]["result"].startswith("0 emails match that query (days searched: 2024-06-24 to 2024-06-30): "
                                         "nothing to show.")
    assert steps[0].get("zero") and steps[0].get("refused")
    assert prov.requests[1].user.rstrip().endswith("Steps left: 3. Call the next function, or answer when you can.")
    # a day it did not search is still sent back
    box = _box(indexed_small)
    wrong = "Rhea sent no emails from June 17 to June 30, 2024."
    prov = _scripted({"step": "show_emails", "query": q}, {"content": wrong}, {"content": right})
    final, steps = _run(box, prov, question="show me Rhea's emails from last week")
    assert any(s.get("draft") and any("June 17" in b for b in s["bad"]) for s in steps)
    assert final.text == askagent.plain_chars(right)


def test_a_resumed_round_checks_the_show_emails_that_found_nothing(indexed_small):
    q = "from:rhea after:2024-06-24 before:2024-07-01"
    box = _box(indexed_small)
    prov = _scripted({"step": "show_emails", "query": q}, {"content": "Done."})
    _, steps = _run(box, prov, question="show me Rhea's emails from last week")
    stored = json.loads(json.dumps(steps[:1]))
    right = "Rhea sent no emails last week (June 24–30, 2024)."
    prov = _scripted({"content": right})
    final, _ = _run(_box(indexed_small), prov, question="show me Rhea's emails from last week", steps=stored)
    assert final.text == askagent.plain_chars(right) and final.dropped == 0


# ---------------------------------------------------------------------------------------------- r5-merge-3
def _first_lines(box) -> list[tuple[str, str]]:
    """(query, RESULT) of every first-line form search and count write with dates."""
    may = "from:selma after:2024-05-01 before:2024-06-01"
    out = [(may, box.run(_act("search", query=may)))]                                  # fits, the newest first
    out.append((may, box.run(_act("search", query=may, brief=True))))                  # brief, fits
    one = "from:grace after:2024-05-03 before:2024-05-04"
    out.append((one, box.run(_act("search", query=one))))                              # one match
    wide = "after:2024-03-01 before:2024-04-01"
    out.append((wide, box.run(_act("search", query=wide))))                            # Showing 1-8
    out.append((wide, box.run(_act("search", query=wide, brief=True))))                # brief, Showing
    out.append((wide, box.run(_act("search", query=wide, order="oldest"))))
    none = "from:rhea after:2024-06-24 before:2024-07-01"
    out.append((none, box.run(_act("search", query=none))))                            # Days searched
    out.append((wide, box.run(_act("count", query=wide))))
    out.append((none, box.run(_act("count", query=none))))
    out.append((wide, box.run(_act("count", query=wide, group_by="sender_domain"))))
    out.append(("after:2024-05-01", box.run(_act("count", query="after:2024-05-01"))))     # from …
    out.append(("before:2023-03-01", box.run(_act("count", query="before:2023-03-01"))))   # up to …
    return out


def test_no_first_line_form_leaves_its_period_as_evidence(indexed_small):
    """r5-merge-3: '4 emails match, 2024-05-01 to 2024-05-31, the newest first.' (and the brief form) kept their
    span, so 'Selma's last email in May came on 2024-05-31.' passed."""
    box = _box(indexed_small)
    forms = _first_lines(box)
    starts = {r.split("\n")[0][:30] for _, r in forms}
    assert any(", the newest first." in r.split("\n")[0] and "Showing" not in r for _, r in forms)
    assert any("; brief rows" in r.split("\n")[0] and "Showing" not in r for _, r in forms)
    assert len(starts) >= 6
    for query, result in forms:
        first = result.split("\n")[0]
        ends = re.findall(r"\d{4}-\d\d-\d\d", first)
        assert ends, first
        stripped = askagent._SPAN_SAID.sub(r"\1", askagent.plain_chars(first))
        assert not re.search(r"\d{4}-\d\d-\d\d", stripped), (first, stripped)
        check = askagent.Check()
        check.add(result, query=query)
        for e in ends:
            d = tuple(int(x) for x in e.split("-"))
            in_rows = re.search(rf"^#\d+ \| {e}\b", result, re.M)
            assert in_rows or d not in check.dates, (first, e)
            assert d not in check.loose.get("dates", set()), (first, e)
            assert d in check.filter_days, (first, e)


@pytest.mark.parametrize("answer, ok", [
    ("Selma's last email in May came on 2024-05-31.", False),
    ("Selma Brightman last wrote to us on May 31, 2024.", False),
    ("Her first email in May was on 2024-05-01.", False),
    ("Selma's last email in May came on 2024-05-21 [#36].", True),
    ("From 2024-05-01 to 2024-05-31 Selma sent us **4** emails.", True),
])
def test_a_searchs_period_is_no_email_date(indexed_small, answer, ok):
    box = _box(indexed_small)
    q = "from:selma after:2024-05-01 before:2024-06-01"
    result = box.run(_act("search", query=q))
    assert result.startswith("4 emails match, 2024-05-01 to 2024-05-31, the newest first.")
    check = _check(box, "When did Selma last email us in May?", (q, result))
    assert (_bad(check, answer) == []) == ok, _bad(check, answer)


# ---------------------------------------------------------------------------------------------- owner-11
@pytest.mark.parametrize("group_by, query", [
    ("sender", "has:attachment"),
    ("sender", ""),
    ("recipient", "year:2024"),
    ("cc", ""),
])
def test_the_owners_own_line_says_you(indexed_small, group_by, query):
    """owner-11 (real AI, 'who sent us the most emails with attachments?'): the owner's own 40 emails came first
    with nothing saying whose they were; the model summed them and named the owner."""
    box = _box(indexed_small, paid=True)
    out = box.run(_act("count", query=query, group_by=group_by))
    lines = [ln for ln in out.split("\n") if re.match(r"[\d,]+  ", ln)]
    mine = [ln for ln in lines if ln.endswith(" (you)")]
    assert all("dana@acmetalent.test" in ln for ln in mine)
    assert all("dana@acmetalent.test" not in ln for ln in lines if ln not in mine)
    assert len(mine) == (1 if any("dana@acmetalent.test" in ln for ln in lines) else 0)
    if group_by != "cc":
        assert mine


def test_the_owners_line_in_a_two_key_count_and_the_check(indexed_small):
    box = _box(indexed_small, paid=True)
    out = box.run(_act("count", query="has:attachment", group_by="sender", then_by="month"))
    ones = _lines(out, "By sender:")
    assert ones[0] == (40, "Dana Whitfield <dana@acmetalent.test> (you)")
    assert all(k.startswith("Dana Whitfield <dana@acmetalent.test> (you)  ") for _, k in
               _lines(out, "By sender and month:")[:5])
    # Check reads a "(you)" key as it reads "(our company)"
    q = "has:attachment"
    one = box.run(_act("count", query=q, group_by="sender"))
    check = _check(box, "Who sent the most emails with attachments?", (q, one))
    assert _bad(check, "Dana Whitfield sent the most: **40 emails**, all your own.") == []
    assert _bad(check, "Dana Whitfield sent the most: **41 emails**.")
    assert _bad(check, "Marcus Tillery sent **4 emails** with attachments.") == []


def test_system_says_what_sent_us_means_and_when_then_by_is_for():
    s = _system()
    assert 'is:received ("sent us", "we got")' in s
    assert "then_by only for two groupings" in s
    assert "group_by sender_domain, then_by month" in s


def test_the_free_plan_still_starts_with_room_for_three_lookups(indexed_small):
    box = _box(indexed_small)
    q = "Which vendor sent us the most requirements?"
    head = askagent.head(q, TODAY, "dana@acmetalent.test", box.stats(), "", "requirement is:received")
    fixed = llm.estimate_tokens(askagent.SYSTEM + json.dumps(list(askagent.functions()), separators=(",", ":")) +
                                head, box.cpt)
    s = box.size
    assert (s.request_tokens - fixed - s.answer_tokens - 400) // s.result_tokens >= 3
    assert fixed <= 1895, fixed
