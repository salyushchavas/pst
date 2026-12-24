"""Round 4 of the lookup engine (askagent's tools, SYSTEM and query reading), as the AI meets them: a month counted
the Gmail way (after:<the last day of the month before>) is that month, and every count or search with dates says
the days it covered; two keys in one count (per vendor per month); weeks with no email shown as 0; a reply's
snippet never taken from its quoted original unsaid; two people with one name never added up as one person's
count; a brief page, so a list the subject lines name is whole on the free plan. Synthetic mailbox only (owner
dana@acmetalent.test); no AI service."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest

import fake_ai
from pstviewer import askagent, indexdb, llm, mails, search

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


def _lines(out: str, header: str) -> list[tuple[int, str]]:
    """The "N  key" lines under a count RESULT's header line."""
    got = []
    for ln in out.split(header + "\n", 1)[1].split("\n"):
        m = re.fullmatch(r"(\d+)  (.+)", ln)
        if not m:
            break
        got.append((int(m.group(1)), m.group(2)))
    return got


def _shown(text) -> list[int]:
    return [int(i) for i in re.findall(r"^#(\d+) \|", text, re.M)]


def _scripted(*actions):
    return fake_ai.ScriptedProvider([(lambda req, a=a: fake_ai.chat_result(a, req)) if isinstance(a, dict) else a
                                     for a in actions])


def _run(box, provider, question="what is going on?", steps=None):
    steps = [] if steps is None else steps
    head = askagent.head(question, TODAY, "dana@acmetalent.test", box.stats())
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


# ---------------------------------------------------------------------------------------------- owner-6
@pytest.mark.parametrize("written, meant", [
    # gpt-oss's month window: after: on the month before's last day is from the month's first
    ("after:2025-12-31 before:2026-02-01", "after:2026-01-01 before:2026-02-01"),
    ("after:2026-01-31 before:2026-03-01", "after:2026-02-01 before:2026-03-01"),
    ("is:received after:2024-01-31 before:2024-03-01", "is:received after:2024-02-01 before:2024-03-01"),
    ("after:2024-02-29 before:2024-04-01", "after:2024-03-01 before:2024-04-01"),       # a leap year's February
    # r5-fixed-a-1 (updated): an after: with no before: is no Gmail window, and keeps its day ("since May 31")
    ("after:2023-02-28", "after:2023-02-28"),
    ("after:2024-06-30", "after:2024-06-30"),
    ("after:2024/12/31 before:2025/02/01", "after:2025-01-01 before:2025/02/01"),   # a year's last day; slashes
    ("after:12/31/2025 before:02/01/2026", "after:2026-01-01 before:02/01/2026"),   # US order
    ('after:"2025-12-31" before:2026-02-01', "after:2026-01-01 before:2026-02-01"),
    ("after:2025-12-31. before:2026-02-01", "after:2026-01-01 before:2026-02-01"),
    ("newer:2025-06-30 older:2025-08-01", "newer:2025-07-01 older:2025-08-01"),   # Gmail's other names
    ("NOT after:2025-12-31", "-after:2025-12-31"),          # a left-out after: starts no window
    ("-after:2025-12-31", "-after:2025-12-31"),
    ("after:2025‑12‑31 before:2026‑02‑01", "after:2026-01-01 before:2026-02-01"),  # U+2011
    ("(after:2025-12-31 before:2026-02-01)", "after:2026-01-01 before:2026-02-01"),
    ("from:(larkspurtech.test OR bluepeak.test) after:2024-04-30 before:2024-06-01",
     "from:larkspurtech.test OR from:bluepeak.test after:2024-05-01 before:2024-06-01"),
    # any other day, and every other filter, as written
    ("after:2024-03-05", "after:2024-03-05"),
    ("after:2024-02-28", "after:2024-02-28"),               # 2024 is a leap year: not February's last day
    ("after:2024-03-30", "after:2024-03-30"),
    ("since:2025-12-31", "since:2025-12-31"),
    ("before:2026-01-31", "before:2026-01-31"),
    ("on:2025-12-31", "on:2025-12-31"),
    ("until:2025-12-31", "until:2025-12-31"),
    ("after:2025-12", "after:2025-12"),
    ("after:2025", "after:2025"),
    ('"after:2025-12-31"', '"after:2025-12-31"'),           # a phrase, never a filter
    ("subject:after:2025-12-31", "subject:after:2025-12-31"),
])
def test_after_a_months_last_day_is_from_the_next_day(written, meant):
    """owner-6: after:2025-12-31 before:2026-02-01 counted Dec 31 too (187 where January had 186)."""
    assert askagent._plain_query(written) == meant
    assert askagent._plain_query(meant) == meant                  # read again: the same text


@pytest.mark.parametrize("gmail, month", [
    ("after:2024-01-31 before:2024-03-01", "2024-02"),       # Jan 31 has an email: it is not February's
    ("after:2024-04-30 before:2024-06-01", "2024-05"),       # Apr 30 has one: it is not May's
    ("after:2024-02-29 before:2024-04-01", "2024-03"),
    ("year:2024 after:2024-03-31 before:2024-05-01", "2024-04"),
])
def test_a_month_counted_the_gmail_way_is_that_month(indexed_small, gmail, month):
    """owner-6: each count held one extra day's email, and the answer was wrong by one with nothing flagged."""
    box = _box(indexed_small)
    by_month = dict((k, n) for n, k in _lines(box.run(_act("count", query="", group_by="month")), "By month:"))
    first = date.fromisoformat(month + "-01")
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    out = box.run(_act("count", query=gmail))
    assert out == f"Total: {by_month[month]} emails, {first} to {last}.", out
    # the boundary day really has an email for the first two (so the old count was one more)
    if month in ("2024-02", "2024-05"):
        assert _total(box, gmail.replace("after:", "since:")) == by_month[month] + 1
    # a search says the same days
    assert box.run(_act("search", query=gmail)).startswith(f"{by_month[month]} emails match, {first} to {last}.")


def test_the_app_search_box_keeps_gmails_after():
    """owner-6: only the agent reads after:<a month's last day> as the next day; the app's search box keeps
    Gmail's after: (its own day is in)."""
    parsed = search.Query()
    search.parse_search("after:2024-01-31", parsed, has_index=False)
    assert "i.date >= ?" in parsed.where and "2024-01-31" in parsed.params


@pytest.mark.parametrize("query, said", [
    ("year:2024", "Total: 143 emails, 2024-01-01 to 2024-12-31."),
    ("after:2024-06-01", "from 2024-06-01."),
    ("before:2023-02-01", "up to 2023-01-31."),
    ("on:2024-03-11", ", 2024-03-11."),
    ("after:2024-03-01 before:2024-04-01 is:sent", ", 2024-03-01 to 2024-03-31."),
    ("after:2024-07-29 before:2024-09-01", "Total: 0 emails. Days searched: 2024-07-29 to 2024-08-31."),
])
def test_a_count_with_dates_says_the_days_it_covered(indexed_small, query, said):
    """owner-6: 'Total: 186 emails, 2026-01-01 to 2026-01-31.': the span is seen, by the model and the check."""
    out = _box(indexed_small).run(_act("count", query=query)).split("\n")[0]
    assert out.endswith(said) or out == said, out


@pytest.mark.parametrize("query, said", [
    ("year:2024 -after:2024-06-01", "2024-01-01 to 2024-05-31."),            # a left-out bound is the other end
    ("year:2024 -before:2024-03-15", "2024-03-15 to 2024-12-31."),
    # r5-fixed-a-1 (updated): after: keeps its day, so NOT after:<March 31> leaves March 31 out (an APP NOTE says
    # so: test_ask_agent_engine5)
    ("after:2024-03-01 NOT after:2024-03-31", "2024-03-01 to 2024-03-30."),
])
def test_a_left_out_date_bound_is_the_other_end(indexed_small, query, said):
    box = _box(indexed_small)
    out = box.run(_act("count", query=query)).split("\n")[0]
    assert out.endswith(", " + said), out
    first, last = said.rstrip(".").split(" to ")
    assert _total(box, query) == _total(box, f"after:{first} before:{date.fromisoformat(last) + timedelta(days=1)}")


def test_days_left_out_inside_a_period_are_no_span_and_never_0(indexed_small):
    """A query that leaves days out inside its dates says no span, and a day left out is not shown as 0 emails."""
    box = _box(indexed_small, paid=True)
    assert re.fullmatch(r"Total: \d+ emails\.", box.run(_act("count", query="year:2024 -month:2024-03")).split("\n")[0])
    days = box.run(_act("count", query="after:2024-03-01 before:2024-04-01", group_by="day"))
    gone = next(ln.split("  ")[1].split()[0] for ln in days.split("\n") if re.match(r"[1-9]\d*  2024-03-", ln))
    out = box.run(_act("count", query=f"after:2024-03-01 before:2024-04-01 -on:{gone}", group_by="day"))
    assert gone not in out, out


@pytest.mark.parametrize("query", ["", "java", "is:received", "after:2024-03-01 OR from:grace"])
def test_a_count_without_its_own_dates_says_no_days(indexed_small, query):
    """Both directions: no date filter (or one OR'd, which bounds nothing), no days said."""
    out = _box(indexed_small).run(_act("count", query=query)).split("\n")[0]
    assert re.fullmatch(r"Total: [\d,]+ emails\.", out), out


def test_february_or_may_answered_from_the_month_windows(indexed_small):
    """owner-6 through the loop, as gpt-oss asks: two Gmail month windows. The right counts stand; the old
    one-off ones (the RESULTs said them before) are flagged."""
    box = _box(indexed_small)
    q = "Did we get more emails in February 2024 or May 2024? Give both counts."
    feb, may = "after:2024-01-31 before:2024-03-01", "after:2024-04-30 before:2024-06-01"
    right = "February 2024 had more: **30 emails**, against **21 emails** in May 2024."
    prov = _scripted({"step": "count", "query": feb}, {"step": "count", "query": may}, {"content": right})
    final, steps = _run(box, prov, question=q)
    assert final.text == right and final.dropped == 0
    assert steps[0]["result"] == "Total: 30 emails, 2024-02-01 to 2024-02-29."
    assert steps[1]["result"] == "Total: 21 emails, 2024-05-01 to 2024-05-31."
    # the STEP line shows the query as it was read
    assert 'STEP 1 {"query":"after:2024-02-01 before:2024-03-01","step":"count"}' in prov.requests[-1].user
    check = _check(box, q, (steps[0]["action"]["query"], steps[0]["result"]),
                   (steps[1]["action"]["query"], steps[1]["result"]))
    assert _bad(check, right) == []
    bad = _bad(check, "February 2024 had more: **31 emails**, against **22 emails** in May 2024.")
    assert any("31 emails" in b for b in bad) and any("22 emails" in b for b in bad), bad
    # the period said of a count is its own days
    assert _bad(check, "From 2024-02-01 to 2024-02-29 we got **30 emails**.") == []


def test_system_says_after_is_the_first_day():
    assert "after:YYYY-MM-DD (the first day), before:YYYY-MM-DD (the day after the last)" in _system()


# ---------------------------------------------------------------------------------------------- owner-7: two keys
@pytest.mark.parametrize("group_by, then_by, header", [
    ("sender_domain", "month", "By sender domain and month:"),
    ("month", "sender_domain", "By sender domain and month:"),        # keyed the other way round: the same count
    ("recipient_domain", "month", "By recipient domain and month:"),
    ("direction", "month", "By direction and month:"),
    ("sender_domain", "year", "By sender domain and year:"),
])
def test_a_count_by_two_keys_is_one_step(indexed_small, group_by, then_by, header):
    """owner-7: 'emails per vendor per month' took a count per vendor; each line is 'N  key  period', and the
    lines add up to the one-key counts of either key."""
    box = _box(indexed_small, paid=True)
    q = "year:2024"
    out = box.run(_act("count", query=q, group_by=group_by, then_by=then_by))
    assert out.split("\n")[0] == "Total: 143 emails, 2024-01-01 to 2024-12-31."
    lines = _lines(out, header)
    assert lines and all(len(k.split("  ")) == 2 for _, k in lines), lines
    key = group_by if group_by not in askagent.SERIES else then_by
    series = then_by if then_by in askagent.SERIES else group_by
    one = dict((k, n) for n, k in _lines(box.run(_act("count", query=q, group_by=key)), "By " +
                                        key.replace("_", " ") + ":"))
    per_key: dict[str, int] = {}
    per_period: dict[str, int] = {}
    for n, k in lines:
        a, b = k.split("  ")
        per_key[a] = per_key.get(a, 0) + n
        per_period[b] = per_period.get(b, 0) + n
    assert per_key == one
    by_series = dict((k, n) for n, k in _lines(box.run(_act("count", query=q, group_by=series)), f"By {series}:"))
    if key != "recipient_domain":           # an email to two domains is on both lines
        assert per_period == by_series
    # a key's periods in date order, keys with the most emails first
    order = list(dict.fromkeys(k.split("  ")[0] for _, k in lines))
    assert [per_key[k] for k in order] == sorted((per_key[k] for k in order), reverse=True)


def test_a_count_by_sender_and_month_holds_each_persons_months(indexed_small):
    """owner-7: per sender per month, each person as the one-key count shows them; a line's count is that
    person's emails in that month."""
    box = _box(indexed_small, paid=True)
    out = box.run(_act("count", query="is:received year:2024", group_by="sender", then_by="month"))
    lines = _lines(out, "By sender and month:")
    selma = {k.split("  ")[1]: n for n, k in lines if k.startswith("Selma Brightman <selma@larkspurtech.test>  ")}
    for month, n in selma.items():
        first = date.fromisoformat(month + "-01")
        end = (first + timedelta(days=32)).replace(day=1)
        assert n == _total(box, f"from:selma@larkspurtech.test is:received after:{first} before:{end}")
    assert sum(selma.values()) == _total(box, "from:selma@larkspurtech.test is:received year:2024")


def test_a_two_key_count_too_long_for_the_room_says_how_many_keys_it_shows(indexed_small):
    box = _box(indexed_small)           # the free plan: a result of 900 tokens
    out = box.run(_act("count", query="", group_by="recipient", then_by="week"))
    assert re.search(r"^By recipient and week \(the top \d+ of \d+; recipients: To, Cc and Bcc; weeks: Monday to "
                     r"Sunday\):$", out, re.M), out[:300]
    assert len(out) <= box.room() + 80


@pytest.mark.parametrize("group_by, then_by", [("month", "year"), ("week", "day"), ("sender", "sender_domain")])
def test_two_keys_of_one_kind_are_told_back(indexed_small, group_by, then_by):
    """A call that cannot be read as two keys is told back as a RESULT it can put right, never an error."""
    out = _box(indexed_small).run(_act("count", query="", group_by=group_by, then_by=then_by))
    assert out.startswith("That call could not be run: then_by takes day, week, month or year"), out


@pytest.mark.parametrize("group_by", ["sender_domain, month", ["sender_domain", "month"], "sender_domain by month",
                                      "sender_domain per month", "month, sender_domain"])
def test_two_keys_written_in_group_by_alone_are_read_as_two(indexed_small, group_by):
    """gpt-oss may put both keys in group_by (a list, or words): read as group_by and then_by."""
    box = _box(indexed_small, paid=True)
    want = box.run(_act("count", query="year:2024", group_by="sender_domain", then_by="month"))
    assert box.run(_act("count", query="year:2024", group_by=group_by)) == want
    assert "By sender domain and month:" in want


@pytest.mark.parametrize("group_by", ["by month", "per month", "monthly", "month"])
def test_one_key_written_with_words_is_one_key(indexed_small, group_by):
    box = _box(indexed_small)
    assert box.run(_act("count", query="year:2024", group_by=group_by)) == \
        box.run(_act("count", query="year:2024", group_by="month"))


@pytest.mark.parametrize("then_by", ["vendor", "hourly"])
def test_a_then_by_count_has_no_name_for_is_told_back(indexed_small, then_by):
    out = _box(indexed_small).run(_act("count", query="", group_by="sender_domain", then_by=then_by))
    assert out == "That call could not be run: then_by takes day, week, month or year (a second key after group_by)."


@pytest.mark.parametrize("then_by", [None, "", "none", "month"])
def test_then_by_alone_or_the_same_key_is_one_key(indexed_small, then_by):
    box = _box(indexed_small)
    assert box.run(_act("count", query="year:2024", group_by="month", then_by=then_by)) == \
        box.run(_act("count", query="year:2024", group_by="month"))


def test_a_count_by_two_keys_through_the_loop(indexed_small):
    """The function takes then_by; the step is kept with it (its STEP line says it); repeating it is no lookup."""
    fns = {f["function"]["name"]: f["function"]["parameters"]["properties"] for f in askagent.functions()}
    assert fns["count"]["then_by"]["enum"] == [*askagent.SERIES, None]
    assert "then_by" in askagent.schema()["properties"]
    assert "group_by sender_domain, then_by month" in _system()
    box = _box(indexed_small, paid=True)
    call = {"step": "count", "query": "is:received year:2024", "group_by": "sender_domain", "then_by": "month"}
    answer = "Larkspur Tech sent the most in April 2024: **6 emails** (larkspurtech.test)."
    prov = _scripted(call, call, {"content": answer})
    final, steps = _run(box, prov, question="How many emails did each vendor send us per month in 2024?")
    assert "By sender domain and month:" in steps[0]["result"] and steps[0]["action"]["then_by"] == "month"
    assert steps[1].get("repeat")                       # the same call again: told back, no lookup
    assert '"then_by":"month"' in prov.requests[1].user
    assert final.text == answer


def test_a_stored_step_reads_as_it_did(indexed_small):
    """A step stored before then_by and brief: its STEP line is the same bytes (the cache holds) and the same call
    again is a repeat."""
    old = {"action": {"tool": "count", "query": "year:2024", "order": None, "group_by": "month", "ids": None,
                      "page": None, "kind": None, "part": None}, "result": "Total: 143 emails.", "shown": [],
           "atts": [], "opened": []}
    assert askagent.transcript([old]).split("\n")[0] == 'STEP 1 {"group_by":"month","query":"year:2024","step":"count"}'
    new = askagent._normal({"step": "count", "query": "year:2024", "group_by": "month"})
    assert askagent._same(new) == askagent._same(old["action"])
    assert askagent._same({**new, "then_by": "sender_domain"}) != askagent._same(old["action"])
    search_ = askagent._normal({"step": "search", "query": "submission"})
    assert askagent._same({**search_, "brief": True}) != askagent._same(search_)
    assert askagent._normal({"step": "search", "query": "x", "brief": False})["brief"] is None


# ---------------------------------------------------------------------------------------------- owner-7: weeks
def test_weeks_with_no_email_are_shown_as_0_when_the_query_has_dates(indexed_small):
    """owner-7: 'which week had no emails' was worked out from the weeks a count left out (as days are shown)."""
    box = _box(indexed_small, paid=True)
    q = "after:2023-02-01 before:2023-06-01"
    out = box.run(_act("count", query=q, group_by="week"))
    lines = _lines(out, "By week (Monday to Sunday):")
    first, last = date(2023, 2, 1), date(2023, 5, 31)
    mondays = []
    d = first - timedelta(days=first.weekday())
    while d <= last:
        mondays.append(d)
        d += timedelta(days=7)
    assert len(lines) == len(mondays)
    assert lines[0][1] == "2023-02-01 to 2023-02-05" and lines[-1][1] == "2023-05-29 to 2023-05-31"
    assert any(n == 0 for n, _ in lines) and any(n > 0 for n, _ in lines)
    assert sum(n for n, _ in lines) == _total(box, q)
    for n, k in lines:              # each line's count is its week's
        a, b = k.split(" to ") if " to " in k else (k, k)
        assert n == _total(box, f"after:{a} before:{date.fromisoformat(b) + timedelta(days=1)}"), k
    # the answer read off the RESULT stands; a week said to have none that had some is flagged
    question = "Which weeks from February to May 2023 had no emails?"
    check = _check(box, question, (q, out))
    zero = next(k for n, k in lines if n == 0)
    busy = next(k for n, k in lines if n > 0)
    assert _bad(check, f"No emails came in the week of {zero}.") == []
    assert _bad(check, f"The week {zero} had **0 emails**.") == []
    assert _bad(check, f"The week {busy} had **0 emails**.") != []


@pytest.mark.parametrize("query", ["", "is:received", "after:2023-01-01"])
def test_weeks_without_both_dates_show_only_weeks_with_emails(indexed_small, query):
    out = _box(indexed_small, paid=True).run(_act("count", query=query, group_by="week"))
    assert not re.search(r"^0  ", out, re.M)


# ---------------------------------------------------------------------------------------------- owner-7: snippets
def test_a_snippet_from_a_replys_quoted_original_says_it_is_quoted(indexed_small):
    """owner-7: Rhea's reply 'Interview scheduled for Nikhil Varmaan …' showed '…Rate: $68/hr C2C…' from Dana's
    quoted submission below it, as if Rhea's email said it."""
    box = _box(indexed_small)
    reply = box.conn.execute("SELECT id FROM items WHERE subject LIKE 'RE: Submission - Nikhil Varmaan%' AND "
                             "body_text LIKE 'Hi Dana,%Interview scheduled for Nikhil Varmaan%'").fetchone()[0]
    out = box.run(_act("search", query='C2C "Nikhil Varmaan"'))
    out, near = out.split("Closest emails", 1)          # beside so few, what is near them: each lacks a part
    assert all("[differs: lacks " in ln for ln in near.split("\n") if ln.startswith("#"))
    rows = {int(m.group(1)): m.group(0) for m in re.finditer(r"^#(\d+) \|.*$", out, re.M)}
    assert len(rows) == 3 and reply in rows
    assert re.search(r"“\[quoted earlier text, of 2024-02-\d\d\] …", rows[reply]) and "$68/hr C2C" in rows[reply]
    # the submission itself, and the reply whose own text says C2C ("Billing … at $68/hr C2C"): no mark
    for i, ln in rows.items():
        if i != reply:
            assert "[quoted earlier text" not in ln and "$68/hr C2C" in ln, ln
    # the same reply found by a word of its own: its own text, no mark
    own = box.run(_act("search", query='interview "Nikhil Varmaan"'))
    line = next(ln for ln in own.split("\n") if ln.startswith(f"#{reply} |"))
    assert "Interview scheduled" in line and "[quoted earlier text" not in line


def test_every_snippet_says_when_it_is_quoted(indexed_small):
    """Both directions over the whole mailbox: a snippet is from the email's own text, or marked as quoted."""
    from pstviewer import textutil
    box = _box(indexed_small)
    rows = box._rows([r[0] for r in box.conn.execute(f"SELECT i.id FROM items i WHERE {mails._BASE}")])
    marked = 0
    for r in rows:
        own, quoted = textutil.split_quoted(askagent._body(r))
        for hit in ("C2C", "Rate", "Hi", ""):
            snip = box._snippet(r, hit)
            if snip.startswith("[quoted earlier text"):
                marked += 1
                assert quoted.strip()
            elif own.strip():
                words = re.findall(r"\w+", snip)[:3]
                assert all(w in box.mask(own) for w in words), (r["id"], hit, snip)
    assert marked > 0


# ---------------------------------------------------------------------------------------------- r4-ai-pov-6
def test_two_people_with_one_name_are_said_apart_on_every_count_line(indexed_small):
    """r4-ai-pov-6: '7 Owen Partridge <owen@bluepeak.test>' and '6 Owen Partridge <opartridge@larkspurtech.test>'
    had no note (it ran only when the query named him)."""
    box = _box(indexed_small)
    out = box.run(_act("count", query="is:received", group_by="sender"))
    lines = _lines(out, "By sender:")
    assert (7, "Owen Partridge <owen@bluepeak.test>, 1 of 2 lines with this name") in lines
    assert (6, "Owen Partridge <opartridge@larkspurtech.test>, 1 of 2 lines with this name") in lines
    assert (24, "Selma Brightman <selma@larkspurtech.test>") in lines          # one person: as before
    assert any("never their sum as one person's" in n for n in box.app)
    # recipients too, and a count by two keys
    assert "Owen Partridge <owen@bluepeak.test>, 1 of 2 lines with this name" in box.run(
        _act("count", query="is:sent", group_by="recipient"))
    two = box.run(_act("count", query="is:received", group_by="sender", then_by="year"))
    assert re.search(r"^\d+  Owen Partridge <owen@bluepeak\.test>, 1 of 2 lines with this name  20\d\d$", two, re.M)
    # no namesake: no note
    box2 = _box(indexed_small)
    plain = box2.run(_act("count", query="from:bluepeak.test", group_by="sender"))
    assert "lines with this name" not in plain and not box2.app


@pytest.mark.parametrize("answer, wrong", [
    ("Owen Partridge sent us **13 emails**.", "13 emails"),                    # two people added up
    ("owen@bluepeak.test sent **6 emails** and opartridge@larkspurtech.test sent **7 emails**.", "6 emails"),
    ("Selma Brightman sent **21 emails**.", "21 emails"),                     # another key's number
    ("Two people named Owen Partridge emailed us: owen@bluepeak.test sent **7 emails** and "
     "opartridge@larkspurtech.test sent **6 emails**.", None),
    ("Owen Partridge sent us **13 emails** in all: 7 from owen@bluepeak.test and 6 from "
     "opartridge@larkspurtech.test.", None),                                    # the sum, with its parts
    ("Owen Partridge sent us **13 emails** (7 from owen@bluepeak.test and 6 from opartridge@larkspurtech.test).",
     None),                         # the verdict's false positive: each key read twice (name and address), 26
    ("Owen Partridge of Bluepeak (owen@bluepeak.test) sent **7 emails**.", None),
    ("Selma Brightman sent the most: **24 emails**.", None),
])
def test_a_sum_of_two_namesakes_is_flagged_and_their_own_counts_stand(indexed_small, answer, wrong):
    """r4-ai-pov-6: 'Owen Partridge sent us 13 emails' passed: 13 was read as the sum of the two keys his name
    matched. Both directions."""
    box = _box(indexed_small)
    q = "How many emails did Owen Partridge send us?"
    check = _check(box, q, ("is:received", box.run(_act("count", query="is:received", group_by="sender"))))
    bad = _bad(check, answer)
    if wrong is None:
        assert bad == [], bad
    else:
        assert any(wrong in b for b in bad), bad


def test_the_sum_of_two_namesakes_is_sent_back_and_put_right(indexed_small):
    box = _box(indexed_small)
    right = ("Two people named Owen Partridge emailed us: owen@bluepeak.test (Bluepeak) sent **7 emails** and "
             "opartridge@larkspurtech.test (Larkspur Tech) sent **6 emails**.")
    prov = _scripted({"step": "count", "query": "is:received", "group_by": "sender"},
                     {"content": "Owen Partridge sent us **13 emails**."}, {"content": right})
    final, steps = _run(box, prov, question="How many emails did Owen Partridge send us?")
    assert steps[-1].get("draft") and any("13 emails" in b for b in steps[-1]["bad"])
    assert "1 of 2 lines with this name" in prov.requests[1].user
    assert final.text == right and final.dropped == 0


# ---------------------------------------------------------------------------------------------- r4-ai-pov-7
def test_a_brief_page_lists_three_times_the_rows_on_the_free_plan(indexed_small):
    """r4-ai-pov-7: a free-plan search page was 8 rows with snippets (2,690 characters), so 'which candidates did
    we submit in 2024' (34) saw at most 24 before 'Answer now'."""
    box = _box(indexed_small)
    q = "submission year:2024 -is:reply"
    out = box.run(_act("search", query=q, brief=True))
    first = out.split("\n")[0]
    assert first.startswith("34 emails match, 2024-01-01 to 2024-12-31. Showing 1-27, the newest first; brief rows")
    rows = re.findall(r"^#\d+ \| \d{4}-\d\d-\d\d \| (?:To|From): [^|\n]+ \| Submission - .+$", out, re.M)
    assert len(rows) == 27 >= 25 and "“" not in out and len(out) <= box.room()
    assert "did not fit" not in out
    days = re.findall(r"^#\d+ \| (\d{4}-\d\d-\d\d) ", out, re.M)
    assert days == sorted(days, reverse=True)
    rest = box.run(_act("search", query=q, brief=True, page=2))
    assert "Showing 28-34" in rest and "That is the last page." in rest
    every = set(_shown(out)) | set(_shown(rest))
    where, args, _ = box._where(q)
    assert every == {r[0] for r in box.conn.execute(f"SELECT i.id FROM items i WHERE {where}", args)}
    # an email we received says who sent it
    got = box.run(_act("search", query="requirement is:received year:2024 -is:reply", brief=True))
    assert re.search(r"^#\d+ \| [\d-]+ \| From: \S", got, re.M) and not re.search(r"\| To: ", got)


def test_which_candidates_we_submitted_is_whole_in_two_steps_on_the_free_plan(indexed_small):
    """r4-ai-pov-7 through the loop: two brief pages show all 34 submission emails, and an answer naming every
    candidate from the subject lines stands whole."""
    box = _box(indexed_small)
    q = "submission year:2024 -is:reply"

    def answer(req):
        names = re.findall(r"^#(\d+) \| [\d-]+ \| To: [^|\n]+ \| Submission - ([A-Z][a-z]+ [A-Z][a-z]+) -", req.user,
                           re.M)
        seen: dict[str, list[str]] = {}
        for i, name in names:
            seen.setdefault(name, []).append(f"[#{i}]")
        text = "\n".join(f"- {name} {''.join(c)}" for name, c in seen.items())
        return fake_ai.chat_result({"content": f"We submitted {len(seen)} candidates in 2024:\n{text}"}, req)

    prov = _scripted({"step": "search", "query": q, "brief": True},
                     {"step": "search", "query": q, "brief": True, "page": 2}, answer)
    final, steps = _run(box, prov, question="Which candidates did we submit in 2024?")
    tails = [r.user.rsplit("\n", 1)[-1] for r in prov.requests]
    assert tails[0].startswith("Steps left: 3") and tails[1].startswith("Steps left: 2"), tails
    where, args, _ = box._where(q)
    assert {r[0] for r in box.conn.execute(f"SELECT i.id FROM items i WHERE {where}", args)} <= box.ids
    assert final.dropped == 0 and final.text.count("\n- ") == 31, final.text       # 31 people (3 sent twice)
    assert "Wei Lindqvist" in final.text and "Sofia Delacroix" in final.text
    assert '"brief":true' in prov.requests[1].user


def test_brief_is_a_search_argument_and_said_in_system(indexed_small):
    fns = {f["function"]["name"]: f["function"]["parameters"]["properties"] for f in askagent.functions()}
    assert fns["search"]["brief"] == {"type": "boolean"}
    assert "A list of what subject lines name (orders, requests): search with brief true." in _system()
    box = _box(indexed_small, paid=True)
    out = box.run(_act("search", query="submission year:2024 -is:reply", brief="true"))
    assert out.startswith("34 emails match, 2024-01-01 to 2024-12-31, the newest first; brief rows")
    assert len(_shown(out)) == 34
    # without brief: the page with snippets, as before
    full = box.run(_act("search", query="submission year:2024 -is:reply"))
    page = full.split("\nThe newest of them, not on this page:")[0]
    assert len(_shown(page)) == box.size.rows and "“" in full


def test_the_free_plan_keeps_room_for_three_lookups_with_the_new_arguments(indexed_small):
    """SYSTEM and the functions grew by then_by, brief and after:'s first day: the free plan still starts with
    three lookups (as test_the_free_plan_starts_with_room_for_three_lookups), with room to spare."""
    box = _box(indexed_small)
    q = "Which vendor sent us the most requirements?"
    head = askagent.head(q, TODAY, "dana@acmetalent.test", box.stats(), "", "requirement is:received")
    fixed = llm.estimate_tokens(askagent.SYSTEM + json.dumps(list(askagent.functions()), separators=(",", ":")) +
                                head, box.cpt)
    s = box.size
    assert (s.request_tokens - fixed - s.answer_tokens - 400) // s.result_tokens >= 3
