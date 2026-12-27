"""Round 2 of the lookup engine (askagent's tools, SYSTEM and loop), as the AI meets them: recipients shown whole
and honest (Bcc, "+N more"), gpt-oss's query habits read as it means them, "the latest" from order newest, count
by day and week, emails a file came in still readable, the namesake note as data with its instruction outside
DATA, a paid key's owner-set per-minute cap honored, and an answer with nothing looked up never shown as one
from the emails. Synthetic mailbox only (owner dana@acmetalent.test); no AI service."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest

import fake_ai
from pstviewer import askagent, indexdb, llm
from pstviewer.aitypes import RequestTooLarge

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


def _shown(text) -> list[int]:
    return [int(i) for i in re.findall(r"^#(\d+) \|", text, re.M)]


def _scripted(*actions):
    return fake_ai.ScriptedProvider([(lambda req, a=a: fake_ai.chat_result(a, req)) if isinstance(a, dict) else a
                                     for a in actions])


def _run(box, provider, question="what is going on?", steps=None, head=None, saved=None):
    steps = [] if steps is None else steps
    final = askagent.run(provider.chat, box, question=question,
                         head_text=head or askagent.head(question, TODAY, "", {}), steps=steps,
                         save=(saved.append if saved is not None else (lambda st: None)), label=lambda t: None,
                         checkpoint=lambda: None)
    return final, steps


def _fenced(user: str) -> str:
    return "\n".join(re.findall(r"<<<DATA\n(.*?)\nDATA>>>", user, re.S))


def _app_notes(user: str) -> list[str]:
    return [ln for ln in user.splitlines() if ln.startswith("APP NOTE: ")]


def _recipients(box, item, kind):
    return box.conn.execute("SELECT COUNT(*) FROM recipients WHERE item_id = ? AND kind = ?",
                            (item, kind)).fetchone()[0]


# ---------------------------------------------------------------------------------------------- r2-ai-pov-1
def test_a_bcc_blast_shows_its_recipients_in_search_and_read(indexed_small):
    """r2-ai-pov-1: a requirement sent by Bcc to 30 vendors showed "To: (none)" in search and in read, and "the
    email lists no recipients" passed the check; to:x found it through the Bcc, yet every row hid them."""
    box = _box(indexed_small)
    out = box.run(_act("search", query="to:desk00"))
    blasts = _shown(out)
    assert blasts and all(_recipients(box, i, "bcc") == 30 and _recipients(box, i, "to") == 0 for i in blasts)
    row = next(ln for ln in out.splitlines() if ln.startswith(f"#{blasts[0]} |"))
    assert "To: (none)" in row and re.search(r"\| Bcc: Vendor Desk \d\d <desk\d\d@[^>]+>, Vendor Desk .* \+28 more",
                                             row), row
    read = box.run(_act("read", ids=[blasts[0]]))
    head = read.splitlines()[0]
    assert "To: (none)" in head and "| Bcc: Vendor Desk" in head and head.count("<desk") == 6 and "+24 more" in head
    paid = _box(indexed_small, paid=True)
    paid.ids.add(blasts[0])
    assert "+10 more" in paid.run(_act("read", ids=[blasts[0]])).splitlines()[0]       # 20 names on a paid plan


def test_a_long_to_list_says_how_many_more_it_leaves_out(indexed_small):
    """r2-ai-pov-1: read cut a hotlist sent To 22 people at 6 names with no count, so 6 read as the whole list."""
    box = _box(indexed_small)
    item = box.conn.execute("SELECT item_id FROM recipients WHERE kind = 'to' GROUP BY item_id "
                            "HAVING COUNT(*) = 22 LIMIT 1").fetchone()[0]
    box.ids.add(item)
    head = box.run(_act("read", ids=[item])).splitlines()[0]
    to = re.search(r"\| To: ([^|]*)", head).group(1)
    assert to.count("<") == 6 and to.rstrip().endswith("+16 more"), head


def test_an_answer_naming_bcc_recipients_is_kept(indexed_small):
    """r2-ai-pov-1: the real recipients of a Bcc blast were refused by the check (no RESULT showed them)."""
    box = _box(indexed_small)
    blast = _shown(box.run(_act("search", query="to:desk00")))[0]
    names = [r[0] for r in box.conn.execute("SELECT name FROM recipients WHERE item_id = ? AND kind = 'bcc' "
                                            "ORDER BY rowid LIMIT 2", (blast,))]
    answer = f"We sent it by Bcc to {names[0]} and {names[1]} [#{blast}]."
    prov = _scripted({"step": "search", "query": "to:desk00"}, {"step": "read", "ids": [blast]},
                     {"content": answer})
    final, _ = _run(_box(indexed_small, paid=True), prov)
    assert final.dropped == 0 and names[0] in final.text and names[1] in final.text


# ---------------------------------------------------------------------------------------------- r2-ai-pov-3
@pytest.mark.parametrize("habit, meant", [
    ("from:northwind AND java", "from:northwind java"),
    ("from:northwind && java", "from:northwind java"),
    ("java NOT hotlist", "java -hotlist"),
    ("java AND NOT hotlist", "java -hotlist"),
    ("NOT (hotlist OR bench) java", "java -hotlist -bench"),
    ("java -(hotlist OR bench)", "java -hotlist -bench"),
    ("placed or onboarded or joined", "placed OR onboarded OR joined"),
    ("from:bluepeak | to:bluepeak", "from:bluepeak OR to:bluepeak"),
    ("from:bluepeak || to:bluepeak", "from:bluepeak OR to:bluepeak"),
    ("from:me", "is:sent"),
    ("from:us after:2024-05-01", "is:sent after:2024-05-01"),
    ("to:me", "is:received"),
    ("-from:me", "is:received"),
])
def test_the_models_query_habits_find_what_it_means(indexed_small, habit, meant):
    """r2-ai-pov-3: AND, NOT, a lowercase or, | and Gmail's from:me were searched as required words: 'java NOT
    hotlist' found the hotlists (or 0), 'from:me' found 0, each as an exact-looking count."""
    box = _box(indexed_small)
    assert _total(box, habit) == _total(box, meant) > 0


def test_a_quoted_phrase_and_a_fields_value_are_never_rewritten():
    """r2-ai-pov-3 (trap): only bare words are read as AND/NOT/or; '"do NOT reply"' stays a phrase."""
    assert askagent._plain_query('"do NOT reply" subject:or from:"me too"') == '"do NOT reply" subject:or from:"me too"'
    assert askagent._plain_query("java NOT") == "java"
    once = askagent._plain_query("a AND b NOT c or d")
    assert once == "a b -c OR d" and askagent._plain_query(once) == once


def test_nothing_found_for_several_words_is_told_outside_the_data(indexed_small):
    """r2-ai-pov-3: '0 emails match' for three words gave no hint that every word is required."""
    prov = _scripted({"step": "search", "query": "zorbleq java submission"}, {"content": "Nothing was found."})
    _run(_box(indexed_small), prov)
    user = prov.requests[1].user
    notes = _app_notes(user)
    assert "0 emails match." in _fenced(user)
    assert any("each plain word must be in the email" in n and "OR" in n for n in notes), notes
    assert "plain word" not in _fenced(user)
    # one word, or words joined with OR: nothing to say
    prov = _scripted({"step": "count", "query": "zorbleq OR qwxv"}, {"content": "None."})
    _run(_box(indexed_small), prov)
    assert not _app_notes(prov.requests[1].user)
    # the emails an answer would list: the same words
    assert "Each plain word must be in the email" in askagent._list_problem(_box(indexed_small), "zorbleq java")
    assert "plain word" not in askagent._list_problem(_box(indexed_small), "zorbleq")


def test_a_repeat_written_with_and_is_the_same_call(indexed_small):
    """r2-ai-pov-3: the stored query is what the model meant, so 'java AND rate' after 'java rate' is done."""
    prov = _scripted({"step": "search", "query": "java rate"}, {"step": "search", "query": "java AND rate"},
                     {"content": "Done."})
    _run(_box(indexed_small, paid=True), prov)
    assert "APP NOTE: Already done above" in prov.requests[2].user


# ---------------------------------------------------------------------------------------------- r2-merge-7
def test_a_date_written_with_non_breaking_hyphens_is_read_in_every_query(indexed_small):
    """r2-merge-7: gpt-oss writes 2024‑03‑01 with U+2011 in its calls too: every search, count, files and the
    emails an answer lists failed as 'not a date'."""
    box = _box(indexed_small)
    nb = "after:2024‑03‑01 before:2024‑04‑01"
    assert _total(box, nb) == _total(box, "after:2024-03-01 before:2024-04-01") > 0
    assert _total(box, "after:2024–03–01") == _total(box, "after:2024-03-01")     # en dash
    assert "could not read" not in box.run(_act("search", query=nb))
    assert "could not read" not in box.run(_act("files", query=nb))
    assert askagent._list_problem(box, nb) == ""
    prov = _scripted({"step": "show_emails", "query": nb})
    final, _ = _run(_box(indexed_small), prov)
    assert final.emails_query == "after:2024-03-01 before:2024-04-01" and not final.failed


# ---------------------------------------------------------------------------------------------- r2-ai-pov-6
def test_the_latest_is_searched_newest_first_and_relevance_says_it_is_not_by_date(indexed_small):
    """r2-ai-pov-6: SYSTEM sent 'the latest' to paging, and a relevance page (best) rarely holds the newest."""
    s = " ".join(askagent.SYSTEM.split())
    assert "The first, last, latest or current status: search with order oldest or newest" in s
    assert "(a list, the highest, the latest)" not in s
    box = _box(indexed_small)
    assert "the most relevant first (not by date)." in box.run(_act("search", query="java"))
    newest = box.run(_act("search", query="java", order="newest"))
    assert "the newest first." in newest and "not by date" not in newest


# ---------------------------------------------------------------------------------------------- r2-ai-pov-9
def test_requirement_emails_are_counted_as_emails_without_their_replies(indexed_small):
    """r2-ai-pov-9: SYSTEM forbade count for requirements outright; an email count by sender, originals only
    (-is:reply), is the ranking, said as emails."""
    s = " ".join(askagent.SYSTEM.split())
    # (updated: the rule is said without one trade's words, and holds for orders, requests and submissions alike)
    assert "A thing sent in one email each" in s and 'say "N order emails"' in s and "-is:reply" in s
    assert "People and projects run over several emails: read and count the different ones" in s
    box = _box(indexed_small)
    # r3-ai-pov-13 (updated): is:reply is RE: only; a forward (FW:, Fwd:) is is:forward, so -is:reply keeps it
    replies = box.conn.execute(
        "SELECT COUNT(*) FROM items i WHERE " + __import__("pstviewer.mails", fromlist=["_BASE"])._BASE +
        " AND upper(ltrim(i.subject)) LIKE 'RE:%'").fetchone()[0]
    assert _total(box, "is:reply") == replies > 0
    assert _total(box, "-is:reply") == _total(box, "") - replies
    assert 0 < _total(box, "subject:submission -is:reply") < _total(box, "subject:submission")
    out = box.run(_act("count", query="subject:requirement -is:reply", group_by="sender_domain"))
    assert out.startswith("Total: ") and "By sender domain:" in out


# ---------------------------------------------------------------------------------------------- r2-ai-pov-10
def test_count_groups_by_day_and_by_week(indexed_small):
    """r2-ai-pov-10: no group_by day or week, so 'each day this week' took one count step a day."""
    box = _box(indexed_small)
    q = "after:2024-05-01 before:2024-07-01"
    total = _total(box, q)
    days = box.run(_act("count", query=q, group_by="daily"))
    rows = re.findall(r"^(\d+)  (\d{4}-\d\d-\d\d) (Mon|Tue|Wed|Thu|Fri|Sat|Sun)$", days, re.M)
    assert "By day:" in days and rows and sum(int(c) for c, _d, _w in rows) == total
    assert all(date.fromisoformat(d).strftime("%a") == w for _c, d, w in rows)
    weeks = box.run(_act("count", query=q, group_by="weekly"))
    # r3-ai-pov-8 (updated): each week is written as its days, Monday to Sunday within the query's dates
    wrows = re.findall(r"^(\d+)  (\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d)$", weeks, re.M)
    assert "By week (Monday to Sunday):" in weeks and sum(int(c) for c, _d, _e in wrows) == total
    assert all(date.fromisoformat(d).weekday() == 0 for _c, d, _e in wrows[1:])
    assert all(date.fromisoformat(e).weekday() == 6 for _c, _d, e in wrows[:-1])
    assert [d for _c, d, _e in wrows] == sorted(d for _c, d, _e in wrows)
    # a whole week's (Monday to Sunday) or month's days are a total the answer may give; r3-fixed-a-4: never any
    # run of day lines (with 1 to 3 emails a day, every number up to the total was some run)
    check = askagent.Check()
    check.add(days)
    weeks: dict = {}
    for c, d, _w in rows:
        day = date.fromisoformat(d)
        monday = day - timedelta(days=day.weekday())
        weeks[monday] = weeks.get(monday, 0) + int(c)
    assert set(weeks.values()) <= check.count_sums
    assert len(check.count_sums & set(range(1, total + 1))) <= len(weeks) + 4
    assert "a company: sender_domain or recipient_domain" in box.run(_act("count", query="", group_by="vendor"))


def test_a_call_that_could_not_run_does_not_use_up_a_step(indexed_small):
    """r2-ai-pov-10: a refused call (a bad group_by) counted as a lookup, so a week of daily counts lost a day."""
    prov = _scripted({"step": "count", "query": "", "group_by": "hour"}, {"step": "count", "query": ""},
                     {"content": "Done."})
    box = _box(indexed_small, paid=True, result_tokens=2000)
    # a paid plan's lookups as sizes() gives them (8, then 16 since the owner's 2026-12-21 directive): the test is
    # about which calls use one up, not about how many there are
    n = box.size.steps
    _run(box, prov)          # steps, not room, say what is left
    tails = [r.user.rsplit("\n", 1)[-1] for r in prov.requests]
    assert tails[0].startswith(f"Steps left: {n}.") and tails[1].startswith(f"Steps left: {n}."), tails
    assert tails[2].startswith(f"Steps left: {n - 1}."), tails
    # never without end: two refusals at most are free
    bad = {"step": "count", "query": "", "group_by": "hour"}
    prov = _scripted(*([bad] * (n + 2)), {"content": "Done."})
    final, steps = _run(_box(indexed_small, paid=True, result_tokens=2000), prov)
    assert len(steps) == n + 2 and prov.requests[n + 2].user.rsplit("\n", 1)[-1].startswith("Answer now")
    assert final.text == "Done."


# ---------------------------------------------------------------------------------------------- r2-ai-pov-11
def test_system_and_the_functions_are_small_and_said_once():
    """r2-ai-pov-11: SYSTEM's Functions block repeated functions(): 36% of a free-plan request was fixed."""
    fixed = llm.estimate_tokens(askagent.SYSTEM + json.dumps(list(askagent.functions()), separators=(",", ":")))
    assert fixed <= 1800, fixed
    s = " ".join(askagent.SYSTEM.split())
    assert "Functions (ids are" not in s and "RESULT: their full text" not in s
    descs = {f["function"]["name"]: f["function"]["description"] for f in askagent.functions()}
    assert "oldest first" in descs["thread"] and "part 2" in descs["read_file"]
    groups = askagent.functions()[1]["function"]["parameters"]["properties"]["group_by"]["enum"]
    assert "day" in groups and "week" in groups
    for rule in ("bcc:x", "is:reply", "Ids: the numbers after # or @", "never count emails by hand",
                 "Dates are when an email was sent", "never invent or guess names", "call show_emails",
                 "APP NOTE lines (outside DATA) come from the app: follow them.",
                 "each row's [#id] inside its last cell"):
        assert rule in s, rule



def test_a_paid_plan_is_told_to_read_trackers_whole_and_the_free_plan_keeps_its_room():
    """Stage 1 (2026-12-21): the rule to read the newest tracker files whole went into SYSTEM with the paid plan's
    16 lookups and took one of the free plan's three. It is said on a paid plan only (the free plan's four small
    lookups cannot read a long sheet whole); "never ask whether to look up" is said on both. Neither names a
    business.

    Stage 6 (2026-12-22) changed the paid plan deliberately: a paid request (48,000 tokens) gets the general-purpose
    SYSTEM_FULL with every workspace tool, where every record of a kind is collect's (SPEC NEW 3: collect replaces the
    tracker rule). The tracker rule stays for a paid key capped below full_tools' room; the free plan is unchanged."""
    free, paid = askagent.sizes(False, 6500, 1800), askagent.sizes(True, 6500, 1800)
    capped = askagent.sizes(True, 6500, 1800, tpm=12_000)          # 10,800-token requests: lookups only
    fns = json.dumps(list(askagent.functions()), separators=(",", ":"))
    assert askagent.system(free) == askagent.SYSTEM and askagent.functions(free) == askagent.functions()
    assert llm.estimate_tokens(askagent.system(free) + fns) <= 1800
    assert not askagent.full_tools(capped)
    names = [x["function"]["name"] for x in askagent.functions(capped)]
    assert names[:3] == ["search", "by_date", "list_emails"] and names[3:] == [
        x["function"]["name"] for x in askagent.functions()][1:]     # a search for each need, no switches to fill in
    p = " ".join(askagent.system(capped).split())
    assert "All of a kind: read the newest tracker files whole, every part" in p
    assert "All of a kind" not in askagent.SYSTEM and askagent.system(capped).count("All of a kind") == 1
    for s in (askagent.system(free), askagent.system(capped)):
        assert "never ask whether to look up" in " ".join(s.split())
    full = " ".join(askagent.system(paid).split())
    assert askagent.system(paid) == askagent.SYSTEM_FULL and "Never ask whether to look something up" in full
    assert "Every record of a kind, in full" in full and "collect, once" in full
    for rule in (askagent._PAID_LOOKING_UP.lower(), askagent.SYSTEM_FULL.lower()):
        assert not any(w in rule for w in ("candidate", "placement", "placed", "consultant", "vendor", "staff"))
    # a paid key capped at the free plan's size or below gets the free plan's sizes, and so its SYSTEM
    assert askagent.system(askagent.sizes(True, 6500, 1800, tpm=7000)) == askagent.SYSTEM

def test_the_free_plan_starts_with_room_for_three_lookups(indexed_small):
    """r2-ai-pov-11: only 2 lookups fit a free-plan request at the start (search, read, read never did)."""
    box = _box(indexed_small)
    q = "Which vendor sent us the most requirements?"
    head = askagent.head(q, TODAY, "dana@acmetalent.test", box.stats(), "", "requirement is:received")
    prov = _scripted({"step": "count", "query": "requirement is:received", "group_by": "sender_domain"},
                     {"content": "Done."})
    _run(box, prov, question=q, head=head)
    assert prov.requests[0].user.rsplit("\n", 1)[-1].startswith("Steps left: 3"), prov.requests[0].user[-80:]


# ---------------------------------------------------------------------------------------------- r2-merge-2
def _resume(box):
    out = box.run(_act("files", query="", kind="resume"))
    att, item = re.search(r"^@(\d+) \| [^\n]*\| in #(\d+) ", out, re.M).groups()
    return int(att), int(item)


def test_the_email_a_file_came_in_can_still_be_read(indexed_small):
    """r2-merge-2: read_file put its email in Sources (opened), and read then said 'Opened in an earlier step:
    their text is above' of an email whose text no RESULT had shown."""
    box = _box(indexed_small)
    att, item = _resume(box)
    assert "(attached to #" in box.run(_act("read_file", ids=[att]))
    out = box.run(_act("read", ids=[item]))
    assert _shown(out) == [item] and "earlier step" not in out
    assert item in box.opened and item in box.texts               # in Sources from the file; now read too
    # through the loop, and after a resume
    att, item = _resume(_box(indexed_small, paid=True))
    box = _box(indexed_small, paid=True)
    saved = []
    prov = _scripted({"step": "files", "query": "", "kind": "resume"}, {"step": "read_file", "ids": [att]},
                     {"step": "read", "ids": [item]}, {"content": "Done."})
    _run(box, prov, saved=saved)
    third = prov.requests[3].user.split("STEP 3 ", 1)[1]
    assert "Already done above" not in third and re.search(rf"^#{item} \| ", third, re.M)
    stored = json.loads(json.dumps(saved[1]))           # files, read_file
    fresh = _box(indexed_small, paid=True)
    prov = _scripted({"step": "read", "ids": [item]}, {"content": "Done."})
    _run(fresh, prov, steps=stored)
    assert re.search(rf"^#{item} \| ", prov.requests[1].user.split("STEP 3 ", 1)[1], re.M)


def test_an_email_read_whole_is_still_not_read_twice(indexed_small):
    """r2-merge-2 (the other side): an email whose text a read showed is still 'Already done above'."""
    box = _box(indexed_small, paid=True)
    first = _shown(box.run(_act("search", query="java")))[0]
    prov = _scripted({"step": "search", "query": "java"}, {"step": "read", "ids": [first]},
                     {"step": "read", "ids": [f"#{first}"]}, {"content": "Done."})
    _run(_box(indexed_small, paid=True), prov)
    assert "APP NOTE: Already done above" in prov.requests[3].user


def test_steps_stored_before_texts_were_kept_apart_replay_as_they_meant(indexed_small):
    """r2-merge-2: a resumed round's stored steps with no "texts": a read's emails were read, a file's email not."""
    box = _box(indexed_small)
    askagent._replay_ids(box, {"action": {"tool": "read", "ids": [12]}, "result": "#12 | x", "shown": [12],
                               "atts": [], "opened": [12]})
    askagent._replay_ids(box, {"action": {"tool": "read_file", "ids": [7]},
                               "result": "@7 cv.docx (attached to #40):\n.", "shown": [40], "atts": [], "opened": [40]})
    assert "earlier step" not in box.run(_act("read", ids=[40])) and "earlier step" in box.run(_act("read", ids=[12]))
    assert box.opened == [12, 40] and box.texts == [12, 40]


# ---------------------------------------------------------------------------------------------- r2-fixed-b-14
def test_an_email_whose_text_a_compaction_cut_can_be_read_again(indexed_small):
    """r2-fixed-b-14: after a too-large request cut the older results, read of the cut email said 'Already done
    above', so the rest of its text was lost for the round."""
    box = _box(indexed_small, paid=True)
    a, b, c = [r[0] for r in box.conn.execute(          # three long emails (their reads are cut to make room)
        "SELECT id FROM items WHERE parent_item_id IS NULL AND item_type = 'mail' ORDER BY length(body_text) DESC "
        "LIMIT 3")]
    box.ids |= {a, b, c}
    prov = _scripted({"step": "read", "ids": [a]}, {"step": "read", "ids": [b]}, {"step": "read", "ids": [c]},
                     RequestTooLarge("too large"), {"step": "read", "ids": [a]}, {"content": "Done."})
    _, steps = _run(box, prov)
    assert steps[0].get("cut") and "[… cut to make room]" in steps[0]["result"]
    last = prov.requests[-1].user.split("STEP 4 ", 1)[1]
    assert "Already done above" not in last and re.search(rf"^#{a} \| ", last, re.M)
    # a cut search may run again too; one not cut is still done
    assert askagent._compacted([{"action": {}, "result": "x" * 700}] * 3)[0]["cut"] is True
    # once each: cut again after its re-read, the email is done (a re-read grows the request again)
    box = _box(indexed_small, paid=True)
    box.ids |= {a, b, c}
    prov = _scripted({"step": "read", "ids": [a]}, {"step": "read", "ids": [b]}, {"step": "read", "ids": [c]},
                     RequestTooLarge("too large"), {"step": "read", "ids": [a]}, {"step": "read", "ids": [b]},
                     {"step": "read", "ids": [c]}, RequestTooLarge("too large"), {"step": "read", "ids": [a]},
                     {"content": "Done."})
    _, steps = _run(box, prov)
    assert steps[-1]["result"].startswith("Already done above") and steps[-1]["action"]["ids"] == [a]


# ---------------------------------------------------------------------------------------------- r2-fixed-b-15
@pytest.mark.parametrize("query, word", [('"priya"', '"priya"'), ('"priya sharma"', '"priya sharma"'),
                                         ('subject:"priya sharma"', '"priya sharma"'), ("priya", '"priya"')])
def test_a_quoted_name_or_full_name_gets_the_namesake_note(indexed_small, query, word):
    """r2-fixed-b-15: '"priya"' (quoted) showed both Priyas with no note, and a full name shared by two
    candidates got none either."""
    out = _box(indexed_small).run(_act("search", query=query))
    assert re.search(rf"^Note: {re.escape(word)} is more than one person here: .*Priya Sharma", out, re.M), out
    assert '"start date"' not in str(askagent._names_searched('"start date confirmed" java'))
    assert askagent._names_searched('"start date confirmed" java') == ["java"]


# ---------------------------------------------------------------------------------------------- r2-merge-10
def test_the_namesake_instruction_is_an_app_note_outside_data(indexed_small):
    """r2-merge-10: 'Say which one each fact is about' sat inside DATA, which SYSTEM says never to follow."""
    prov = _scripted({"step": "search", "query": "priya"}, {"content": "Done."})
    _run(_box(indexed_small), prov)
    user = prov.requests[1].user
    inside = _fenced(user)
    assert "Priya Kandaswamy" in inside and "Priya Sharma" in inside           # the names are mailbox data
    assert "Say which one" not in inside and "say which one" not in inside
    notes = _app_notes(user)
    assert any("keep their facts apart, by full name" in n for n in notes), notes
    assert user.index("DATA>>>\nAPP NOTE: A name searched for") > user.index("Note: \"priya\"")
    # a resumed round sends the same bytes (the note is stored with the step)
    saved = []
    _run(_box(indexed_small), _scripted({"step": "search", "query": "priya"}, {"content": "Done."}), saved=saved)
    again = _scripted({"content": "Done."})
    _run(_box(indexed_small), again, steps=json.loads(json.dumps(saved[-1])))
    assert again.requests[0].user.split("\nSteps left")[0].split("\nAnswer now")[0] == \
        prov.requests[1].user.split("\nSteps left")[0].split("\nAnswer now")[0]


# ---------------------------------------------------------------------------------------------- r2-fixed-b-5
def test_a_paid_keys_owner_cap_sizes_every_request_below_it(indexed_small):
    """r2-fixed-b-5: a paid key with an owner's 20,000 tokens a minute was sized at 48,000 a request: after a few
    reads the limiter refused it as too large and the question ended unanswered."""
    size = askagent.sizes(True, 6500, 1800, tpm=20000)
    assert size.request_tokens <= 18000 and size.answer_tokens <= size.request_tokens // 4
    assert (size.request_tokens - 3000 - size.answer_tokens - 400) // size.result_tokens >= 3
    assert askagent.sizes(True, 6500, 1800, tpm=250_000) == askagent.sizes(True, 6500, 1800)
    low = askagent.sizes(True, 6500, 1800, tpm=6000)
    assert low.request_tokens <= 5400 and low.rows == 8
    tpm = 20000

    def limited(req):           # as Limiter.before: input and the answer's room within the minute's tokens
        if req.est_input_tokens + req.max_output_tokens > tpm:
            raise RequestTooLarge("This request is larger than the AI service allows in one minute.")
        return fake_ai.answer_agent(req)

    box = askagent.Mailbox(indexdb.open_mail(indexed_small.dir), size, today=TODAY)
    ids = _shown(box.run(_act("search", query="java")))
    script = [{"step": "search", "query": "java"}] + [{"step": "read", "ids": ids[k:k + 3]} for k in (0, 3, 6, 9)]
    prov = fake_ai.ScriptedProvider([lambda req, a=a: (limited(req), fake_ai.chat_result(a, req))[1]
                                     for a in script] + [lambda req: fake_ai.chat_result(limited(req), req)] * 8)
    box2 = askagent.Mailbox(indexdb.open_mail(indexed_small.dir), size, today=TODAY)
    final, steps = _run(box2, prov, question="what does the java role pay")
    assert not final.failed and len([s for s in steps if s["action"]["tool"] == "read"]) >= 2


def test_the_job_passes_the_limiters_cap_to_the_lookup(monkeypatch):
    """r2-fixed-b-5: askjob.agent_answer sized the lookup without the limiter's tokens a minute."""
    from pstviewer import askjob
    seen = {}

    def sizes(paid, request, answer, tpm=0):
        seen.update(paid=paid, tpm=tpm)
        raise RuntimeError("stop here")

    monkeypatch.setattr(askagent, "sizes", sizes)

    class Lim:
        tpm, paid = 20000, True

        def release_probe(self):
            pass

    job = askjob._Job.__new__(askjob._Job)
    job.store = type("S", (), {"get": lambda self, k, d=None: d})()
    job.limiter = Lim()
    job.provider = type("P", (), {"output_cap": None})()
    job._base_limits = fake_ai.fast_limits()
    job._paid_limits = None
    with pytest.raises(RuntimeError, match="stop here"):
        job.agent_answer()
    assert seen == {"paid": True, "tpm": 20000}


# ---------------------------------------------------------------------------------------------- r2-fixed-b-6
def test_an_answer_with_nothing_looked_up_is_never_shown_as_from_the_emails(indexed_small):
    """r2-fixed-b-6: 'You scheduled **14** interviews last week' with no lookup, given again after the nudge,
    was stored as an answer from the mailbox."""
    q = "how many interviews did we schedule last week?"
    said = {"content": "You scheduled **14** interviews last week, most of them on Tuesday."}
    prov = _scripted(said, said)
    final, _ = _run(_box(indexed_small), prov, question=q)
    assert len(prov.requests) == 2 and "Nothing was looked up in your emails" in final.text and not final.sources
    assert final.text.endswith(askagent.NOT_LOOKED_UP)
    # a greeting states nothing; an answer after a lookup, or a follow-up on the earlier answer, needs no note
    final, _ = _run(_box(indexed_small), _scripted({"content": "Hello."}, {"content": "Hello."}), question="hi")
    assert final.text == "Hello."
    prov = _scripted(said, {"step": "count", "query": "interview"}, {"content": "The emails do not say it."})
    assert askagent.NOT_LOOKED_UP not in _run(_box(indexed_small), prov, question=q)[0].text
    head = askagent.head("as bullet points", TODAY, "", {}, earlier="Q: who wrote?\nA: Ravi Kumar wrote.")
    final, _ = _run(_box(indexed_small), _scripted({"content": "- Ravi Kumar wrote."}), question="as bullet points",
                    head=head)
    assert final.text == "- Ravi Kumar wrote."
