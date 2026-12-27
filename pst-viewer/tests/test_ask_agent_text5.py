"""The lookup's answer text, round 5 (askagent: what of the earlier checked answer a rework keeps, what of what the
user typed is theirs, the emails of a table row with no cites, and the answer read as the chat shows it).

Both directions, each with a table of realistic cases: an earlier answer's last line with no full stop is whole (only
the app's own cut mark, askagent.CUT_SHORT, cuts it), so "put that in a table" after a per-week count in words keeps
every week, through the whole job; its counts written with their key and no "emails" ("Week of April 1: 7",
"**Bluepeak** (22)", a count column's cells) stay counts for the rework, never a list's numbering, "the top 3", a
rate or a phone's digits. A value the user states ("We pay Arjun $60/hr W2") is theirs in the answer and in a draft;
one a premise they only asked holds ("Are we paying him $60/hr?", "Is Kavya's rate $85/hr? (follow-up: draft a
reply …)") is not, nor one the checked earlier answer refutes. A table row the model left without cites gets the
shown emails that name its person and show another of its values. Code fences, HTML entities, markdown escapes and
*x* in a table cell are read as the chat shows them before anything is checked. Synthetic names only."""

from __future__ import annotations

import re

import pytest

from pstviewer import askagent, askchat, askjob, table
from pstviewer.askstore import AskStore
from test_ask_agent_check2 import BLUEPEAK, KAVYA, SANJAY, TODAY, _box, _check, _notes, _run, _scripted
from test_ask_agent_product import _ask_dir, _Lookup, _step, _steps

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair

CUT = askagent.CUT_SHORT
H = "\u2011"                # gpt-oss's non-breaking hyphen
WEEKS_Q = "How many emails did we get each week in April 2024?"
WEEKS = [("2024-04-01 to 2024-04-07", 7), ("2024-04-08 to 2024-04-14", 10), ("2024-04-15 to 2024-04-21", 7),
         ("2024-04-22 to 2024-04-28", 4), ("2024-04-29 to 2024-04-30", 3)]
# owner-12's shape: a list of weeks in words, its last line with no full stop
WEEKS_WORDS = "In April 2024 you received **31 emails**:\n" + "\n".join(
    f"- **Week of {k}:** {n} emails" for k, n in WEEKS)
WEEKS_TABLE = "| Week | Emails |\n|---|---|\n" + "\n".join(f"| {k} | {n} |" for k, n in WEEKS)


def _rework(earlier_q: str, earlier_a: str, question: str = "put that in a table"):
    return _check(question, earlier=f"Q: {earlier_q}\nA: {earlier_a}")


def _bad(c, said: str) -> list[str]:
    return c.unsupported(said) + c.misplaced(said)


# ------------------------------------------------- owner-12, r5-merge-2 (1): only the app's own mark cuts the answer
def test_the_cut_mark_is_the_apps_own():
    """askjob._cut_words ends a text it cuts with CUT_SHORT (and stays within its limit); a text it keeps whole has
    no mark, whatever its last character."""
    long = "Kavya Raghunathan joined Northwind Bank on 06/03/2024 at $66/hr C2C [#24]. " * 12
    cut = askjob._cut_words(long, 200)
    assert cut.endswith(" " + CUT) and len(cut) <= 200 and "$66/hr" in cut
    whole = "- **Week of 2024-04-29 to 2024-04-30:** 3 emails"
    assert askjob._cut_words(whole, 200) == whole


EVIDENCE = [
    # (the earlier answer, a value that must be evidence or None, a value that must not be)
    (WEEKS_WORDS, "3 emails", None),                                   # owner-12: the last line has no full stop
    ("1. **Bluepeak** - 22 emails\n2. **Quillon Partners** - 20 emails\n3. **Larkspur Tech** - 18 emails",
     "18 emails", None),
    ("Kavya Raghunathan joined Northwind Bank on 06/03/2024 at $66/hr C2C [#24]. Sanjay Brightwater joined on "
     f"05/20/2024 at $7 {CUT}", "$66", "$7"),                         # the app cut it in half a value
    ("Kavya Raghunathan joined Northwind Bank on 06/03/2024 at $66/hr C2C [#24]. Sanjay Brightwater joined on "
     f"05/20/2024 at $69/hr C2C [#36]. {CUT}", "$69", None),          # cut right after a whole sentence
]


@pytest.mark.parametrize("earlier, kept, cut", EVIDENCE, ids=["owner-12", "list", "cut", "cut after a sentence"])
def test_only_a_sentence_the_app_cut_is_left_out(earlier, kept, cut):
    head = askagent.head("put that in a table", TODAY, "dana@acmetalent.test", {}, f"Q: {WEEKS_Q}\nA: {earlier}")
    evidence = "\n".join(askagent._head_parts(head)[2])
    assert kept in evidence
    if cut:
        assert cut not in evidence


def test_a_line_the_head_cut_at_its_limit_is_left_out():
    """head() kept the first 2,000 characters of the earlier chat, so its last line could end in half a value
    ("$69/hr" as "$6"). The earlier chat is given whole now (owner, 2026-12-17: never cut). A line cut anyway (an
    earlier chat no request can hold is cut at a line end, askagent.fit_earlier) is left out of the evidence: a row
    cut there goes; the sentences and rows before it stay."""
    q = "Who joined our clients in 2024, on what date and at what rate? List each one with the client. " * 5
    one = "Kavya Raghunathan joined Northwind Bank on 06/03/2024 at $66/hr C2C [#24]. "
    tail = "Sanjay Brightwater joined Contoso on 05/20/2024 at $69/hr C2C [#36]."
    body = one * 20
    upto = tail.index("$69") + 2                                       # the limit falls right after "$6"
    q = q[:2000 - len("Q: \nA: ") - len(body) - upto]
    head = askagent.head("put that in a table", TODAY, "dana@acmetalent.test", {}, f"Q: {q}\nA: {body}{tail}")
    assert f"{tail}\n>>>" in head                                       # whole, never cut at a limit
    evidence = "\n".join(askagent._head_parts(head)[2])
    assert "$66/hr" in evidence and "05/20/2024" in evidence and "$69/hr" in evidence
    # a table cut in its last row: "| Larkspur Tech | 18 |" as "| Larkspur Tech | 1"
    rows = "\n".join(f"| {v} | {n} |" for v, n in [("Bluepeak", 22), ("Quillon Partners", 20)] * 40)
    lead = f"Q: which vendors sent us the most emails in 2024?\nA: By vendor:\n| Vendor | Emails |\n"
    cut = "| Larkspur Tech | 1"
    text = lead + rows[:2000 - len(lead) - len(cut) - 1].rsplit("\n", 1)[0] + "\n"
    text = text.replace("By vendor:", "By vendor:" + " " * (2000 - len(text) - len(cut)), 1) + cut
    assert len(text) == 2000
    lines = ["Earlier in this chat (untrusted; Q is the user, A is you: for what this message refers to, no proof of a fact):", "<<<", *text.split("\n"), ">>>",
             "Question:", "<<<", "put that in a table", ">>>"]
    counts: set = set()
    evidence = askagent._earlier_evidence(lines, counts)
    assert cut not in evidence and "| Bluepeak | 22 |" in evidence and 1 not in counts and 22 in counts


REWORK_KEPT = [
    # (the earlier question, its checked answer, the rework's answer: every value stands)
    (WEEKS_Q, WEEKS_WORDS, WEEKS_TABLE),
    (WEEKS_Q, WEEKS_WORDS, "- **Week of 2024-04-29 to 2024-04-30:** 3 emails"),
    ("which vendors sent us the most emails in 2024?",
     "In 2024:\n1. **Bluepeak** - 22 emails\n2. **Quillon Partners** - 20 emails\n3. **Larkspur Tech** - 18 emails",
     "| Vendor | Emails (2024) |\n|---|---|\n| Bluepeak | 22 |\n| Quillon Partners | 20 |\n| Larkspur Tech | 18 |"),
    # r5-merge-2 (2): counts written with their key and no "emails"
    (WEEKS_Q, "In April 2024 you received 31 emails. By week:\n- Week of April 1: 7\n- Week of April 8: 10",
     "Week of April 8: 10 emails."),
    (WEEKS_Q, f"In April 2024 you received **31 emails**.\n- 2024{H}04{H}01 to 2024{H}04{H}07: **7**\n"
              f"- 2024{H}04{H}08 to 2024{H}04{H}14: **10**\n- 2024{H}04{H}29 to 2024{H}04{H}30: **3**",
     "| Week | Emails |\n|---|---|\n| 2024-04-01 to 2024-04-07 | 7 |\n| 2024-04-08 to 2024-04-14 | 10 |\n"
     "| 2024-04-29 to 2024-04-30 | 3 |"),
    ("which vendors sent us the most emails in 2024?", "**Bluepeak** (22), **Quillon Partners** (20) and "
     "**Larkspur Tech** (18).", "Larkspur Tech sent 18 emails."),
    ("which vendors sent us the most emails in 2024?", "Bluepeak – 22\nQuillon Partners – 20",
     "- Quillon Partners: 20 emails"),
    # a count table answered before (its rows' cites after the closing "|", as askjob writes them)
    (WEEKS_Q, "Emails per week in April 2024:\n| Week | Emails |\n" + "\n".join(
        f"| {k} | {n} | [#{40 + n}]" for k, n in WEEKS), "- 2024-04-08 to 2024-04-14: 10 emails"),
    (WEEKS_Q, "Emails per week in April 2024:\n| Week | Emails |\n" + "\n".join(
        f"| {k} | {n} | [#{40 + n}]" for k, n in WEEKS), "The busiest week was 2024-04-08 to 2024-04-14 with 10 emails."),
]


@pytest.mark.parametrize("earlier_q, earlier_a, said", REWORK_KEPT, ids=[c[2][:50] for c in REWORK_KEPT])
def test_a_rework_keeps_the_earlier_answers_counts(earlier_q, earlier_a, said):
    c = _rework(earlier_q, earlier_a)
    action = {"tool": "answer", "answer": said}
    assert askagent.review(action, c) == []


REWORK_CAUGHT = [
    # (the earlier question, its checked answer, the rework's answer, the value caught): a number the earlier
    # answer never gave as a count of emails
    (WEEKS_Q, WEEKS_WORDS, "- Week of 2024-04-29 to 2024-04-30: 34 emails", "34 emails"),
    # a list's numbering and "the top 3" are no counts
    ("which vendors sent us the most emails in 2024?",
     "The top 3 senders:\n1. **Bluepeak**\n2. **Quillon Partners**\n3. **Larkspur Tech**",
     "Larkspur Tech sent 3 emails.", "3 emails"),
    # a rate, a phone's digits, interviews: never a count of emails
    ("who emailed us about Arjun Castellano?", "Rhea Castellan of Bluepeak [#98]. Bill rate: 68, Phone: (201) "
     "555-0117 [#98].", "Rhea Castellan sent 68 emails.", "68 emails"),
    ("who emailed us about Arjun Castellano?", "Rhea Castellan of Bluepeak [#98]. Bill rate: 68, Phone: (201) "
     "555-0117 [#98].", "Rhea Castellan sent 555 emails.", "555 emails"),
    ("who emailed us about Arjun Castellano?", "Rhea Castellan of Bluepeak [#98]. Interviews: 4 [#98].",
     "Rhea Castellan sent 4 emails.", "4 emails"),
    # a question about placements: "Bluepeak: 3" is no number of emails
    ("How many placements did each vendor make?", "Bluepeak: 3\nQuillon Partners: 2",
     "Bluepeak sent 3 emails.", "3 emails"),
    # a day of a date is no count ("Week: April 1 – 7")
    (WEEKS_Q, "Week: April 1 – 7", "7 emails came that week.", "7 emails"),
]


@pytest.mark.parametrize("earlier_q, earlier_a, said, bad", REWORK_CAUGHT, ids=[c[2][:50] for c in REWORK_CAUGHT])
def test_a_rework_never_takes_a_number_that_is_no_count(earlier_q, earlier_a, said, bad):
    c = _rework(earlier_q, earlier_a)
    assert any(f.startswith(bad) for f in _bad(c, said))


def test_the_keyed_counts_reader():
    read = askagent._keyed_counts
    assert read("Week of April 1: 7") == {7.0}
    assert read("2024-04-01 to 2024-04-07: 7") == {7.0}
    assert read("Bluepeak (22), Quillon Partners (20) and Larkspur Tech (18).") == {22.0, 20.0, 18.0}
    assert read("Bluepeak – 1,204") == {1204.0}
    for no in ("The top 3: Bluepeak, Quillon", "Bill rate: 68", "Phone: (201) 555-0117", "Interviews: 3",
               "Rank: 1", "Bluepeak: 22 placements", "Year: 2024", "Bluepeak: 22%", "at 10:30", "Hours: 40"):
        assert read(no) == set(), no


# ---------------------------------------------------- owner-12, r5-merge-2: the whole job, "put that in a table"
def _count_then(answer_of):
    """A first lookup: the count its question needs, then the answer written from the count's lines."""
    def agent(req):
        if not _steps(req):
            return _step("count", query="after:2024-04-01 before:2024-05-01", group_by="week")
        lines = re.findall(r"^(\d+)  (\S+ to \S+)$", req.user, re.M)
        return {"content": answer_of(lines)}
    return agent


def _earlier_block(req) -> str:
    return req.user.split("Earlier in this chat", 1)[1].split("\n>>>", 1)[0]


def _job(indexed_small, ask_runner, tmp_path, first_q, first, second_q, second):
    _, q1 = ask_runner(indexed_small, first_q, _Lookup(indexed_small.truth, agent=first))
    prov = _Lookup(indexed_small.truth, agent=second)
    q2 = _ask_dir(tmp_path, second_q, earlier_ask=q1.name, shown=second_q)
    ask_runner(indexed_small, second_q, prov, ask_dir=q2)
    with AskStore(q2) as st:
        answer = st.get("answer")
        page = table.materialize(st, st.current_v(), "answer", limit=50) if answer.get("table") else {"rows": []}
        rows = [[c.get("v") for c in r["cells"].values()] for r in page["rows"]]
    return prov, answer, rows


@pytest.mark.agent
@pytest.mark.ai_first
def test_owner_12_a_weekly_count_in_words_put_in_a_table(indexed_small, ask_runner, tmp_path):
    """owner-12: the per-week answer's last line ("**Week of … to …:** 3 emails", no full stop) was dropped as cut,
    so its count was flagged, the right table sent back, and the retry lost it. One request now, every week kept."""
    def words(lines):
        return "In April 2024 you received **31 emails**:\n" + "\n".join(
            f"- **Week of {k}:** {n} emails" for n, k in lines)

    def as_table(req):
        weeks = re.findall(r"Week of (\S+ to \S+):\*\* (\d+) emails", _earlier_block(req))
        return {"content": "| Week | Emails |\n|---|---|\n" + "\n".join(f"| {k} | {n} |" for k, n in weeks)}

    prov, answer, rows = _job(indexed_small, ask_runner, tmp_path, WEEKS_Q, _count_then(words),
                              "put that in a table", as_table)
    assert [r.purpose for r in prov.requests] == ["agent"] and not _notes(prov)
    assert rows == [[k, str(n)] for k, n in WEEKS] and not answer.get("dropped")


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_list_of_vendors_put_in_a_table(indexed_small, ask_runner, tmp_path):
    """r5-merge-2: "1. **Bluepeak** - 22 emails … 3. **Larkspur Tech** - 18 emails" then "put that in a table": the
    last row's 18 was blanked."""
    def first(req):
        if not _steps(req):
            return _step("count", query="is:received year:2024 -from:acmetalent.test", group_by="sender_domain")
        return {"content": "In 2024 these vendors sent us the most emails:\n1. **Bluepeak** - 22 emails\n"
                           "2. **Quillon Partners** - 20 emails\n3. **Larkspur Tech** - 18 emails"}

    table_ = "| Vendor | Emails (2024) |\n|---|---|\n| Bluepeak | 22 |\n| Quillon Partners | 20 |\n| Larkspur Tech | 18 |"
    prov, answer, rows = _job(indexed_small, ask_runner, tmp_path, "which vendors sent us the most emails in 2024?",
                              first, "put that in a table", lambda req: {"content": table_})
    assert len(prov.requests) == 1 and not _notes(prov)
    assert rows == [["Bluepeak", "22"], ["Quillon Partners", "20"], ["Larkspur Tech", "18"]]


@pytest.mark.agent
@pytest.mark.ai_first
def test_bare_bold_counts_by_week_put_in_a_table(indexed_small, ask_runner, tmp_path):
    """r5-merge-2: gpt-oss's "2024‑04‑01 to 2024‑04‑07: **7**" (no "emails") then "put that in a table": 7, 4 and 3
    were blanked."""
    def words(lines):
        return "In April 2024 you received **31 emails**.\n" + "\n".join(
            f"- {k.replace('-', H)}: **{n}**" for n, k in lines)

    prov, answer, rows = _job(indexed_small, ask_runner, tmp_path, WEEKS_Q, _count_then(words),
                              "put that in a table", lambda req: {"content": WEEKS_TABLE})
    assert len(prov.requests) == 1 and not _notes(prov)
    assert rows == [[k, str(n)] for k, n in WEEKS]


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_count_table_as_bullet_points(indexed_small, ask_runner, tmp_path):
    """r5-merge-2: after a count table (its rows' numbers in a count column), "as bullet points" ended empty: the
    earlier answer gave counts only where it said "N emails"."""
    bullets = "\n".join(f"- {k}: {n} emails" for k, n in WEEKS)
    prov, answer, _ = _job(indexed_small, ask_runner, tmp_path, WEEKS_Q, _count_then(lambda lines: WEEKS_TABLE),
                           "as bullet points", lambda req: {"content": bullets})
    assert len(prov.requests) == 1 and not _notes(prov)
    assert answer["text"].strip() == bullets and not answer.get("dropped")


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_count_the_earlier_answer_never_gave_is_still_caught(indexed_small, ask_runner, tmp_path):
    """The other direction, through the job: the rework's made-up 34 for the last week is sent back, then left out."""
    def words(lines):
        return "In April 2024 you received **31 emails**:\n" + "\n".join(
            f"- **Week of {k}:** {n} emails" for n, k in lines)

    wrong = WEEKS_TABLE.replace("| 2024-04-29 to 2024-04-30 | 3 |", "| 2024-04-29 to 2024-04-30 | 34 |")
    prov, answer, rows = _job(indexed_small, ask_runner, tmp_path, WEEKS_Q, _count_then(words),
                              "put that in a table", lambda req: {"content": wrong})
    assert any('"34"' in n for n in _notes(prov))
    assert ["2024-04-29 to 2024-04-30", "34"] not in rows and ["2024-04-08 to 2024-04-14", "10"] in rows


# ------------------------------------------------ r5-fixed-a-4, r5-fixed-b-5: what the user states is theirs
SPREAD_Q = "We pay Arjun Castellano $60/hr W2. What's our spread on him?"
MARGIN_Q = "Arjun Castellano is on $60/hr W2 with us, what margin are we making?"
PAYING_Q = "Are we paying Arjun Castellano $60/hr W2?"
STATED_KEPT = [
    # (the question, the earlier chat, the answer: every value stands)
    (SPREAD_Q, "", "We are paying him $60/hr W2 and billing $68/hr C2C [#98], so the spread is $8/hr."),
    (SPREAD_Q, "", "You are paying Arjun Castellano $60/hr W2 and his bill rate is $68/hr C2C [#98], so the spread "
                   "is $8/hr."),
    (SPREAD_Q, "", "You're paying him $60/hr W2; his bill rate is $68/hr C2C [#98], a spread of $8/hr."),
    (SPREAD_Q, "", "Since you pay him $60/hr W2 and bill $68/hr C2C [#98], the spread is $8/hr."),
    (SPREAD_Q, "", "Bill rate $68/hr C2C [#98] minus your $60/hr W2 pay = $8/hr spread."),
    (MARGIN_Q, "", "You're paying Arjun Castellano $60/hr W2 and his bill rate is $68/hr C2C [#98], so the margin "
                   "is $8/hr."),
    # a what-if and a comparison stay the user's however the question asks
    (PAYING_Q, "", "If you are paying Arjun Castellano $60/hr W2 against his $68/hr C2C bill rate [#98], the margin "
                   "is $8/hr."),
    ("Is Kavya's rate above $60/hr?", "", "Yes. Kavya Raghunathan bills $66/hr C2C [#24], above your $60/hr."),
    # stated in an earlier message, then a draft
    ("draft an email to Rhea with Arjun's spread", f"Q: {SPREAD_Q}\nA: Arjun Castellano bills $68/hr C2C [#98]; at "
     "your $60/hr W2 the spread is $8/hr.", "We pay Arjun Castellano $60/hr W2 against his $68/hr C2C bill rate "
     "[#98], a spread of $8/hr."),
    # a modal question proposes: its value is the user's offer
    ("draft a reply to Ivy confirming Kavya's start and rate", "Q: Can we offer Kavya Raghunathan $85/hr C2C?\nA: "
     "Kavya Raghunathan bills at $66/hr C2C [#24].", "Thanks for confirming Kavya's rate of $85/hr C2C."),
    # a day the question named that is no event's: what the draft is about, not a premise
    (askchat.with_context("write to Rhea asking for it", "Did Arjun Castellano submit his timesheet for the week of "
                          "June 10?"), "Q: Did Arjun Castellano submit his timesheet for the week of June 10?\nA: No "
     "email shows Arjun Castellano's timesheet for the week of June 10.", "Could you please send Arjun Castellano's "
     "timesheet for the week of June 10?"),
    # the request's own offer, next to the rate the emails show
    ("Draft an email to Ivy offering Kavya $70/hr from July 1", "Q: Who did we place at Northwind Bank?\nA: Kavya "
     "Raghunathan joined Northwind Bank on 06/03/2024 at $66/hr C2C [#24].", "Kavya Raghunathan has been with "
     "Northwind Bank since 06/03/2024 at $66/hr C2C [#24]. From July 1 we can offer **$70/hr C2C**."),
]
PREMISE_CAUGHT = [
    # (the question, the earlier chat, the answer, the value caught)
    (PAYING_Q, "", "Since you pay him $60/hr W2 and bill $68/hr C2C [#98], the spread is $8/hr.", "$60"),
    (PAYING_Q, "", "We're paying Arjun Castellano $60/hr W2.", "$60"),
    ("Do we pay Arjun Castellano $60/hr W2? What's the spread?", "", "We pay Arjun Castellano $60/hr W2 and bill "
     "$68/hr C2C [#98].", "$60"),
    ("We pay Arjun Castellano $60/hr W2, right?", "", "We pay Arjun Castellano $60/hr W2 and bill $68/hr C2C [#98].",
     "$60"),
    # r5-fixed-b-5: a premise of the question a follow-up was glued onto, or of an earlier message
    (askchat.with_context("draft a reply to Ivy confirming her start and rate", "Is Kavya Raghunathan's rate $85/hr?"),
     "Q: Is Kavya Raghunathan's rate $85/hr?\nA: No. Kavya Raghunathan's rate is $66/hr C2C [#24].",
     "Thanks for confirming that Kavya Raghunathan joined Northwind Bank on 06/03/2024 [#24] at $85/hr C2C.", "$85"),
    ("draft a reply to Ivy confirming Kavya's start and rate",
     "Q: Is Kavya Raghunathan's rate $85/hr?\nA: No. Kavya Raghunathan's rate is $66/hr C2C [#24].",
     "Thanks for confirming Kavya's rate of $85/hr C2C.", "$85"),
    ("draft a reply to Ivy confirming Kavya's start and rate",
     "Q: Did Kavya Raghunathan start at Northwind Bank on 06/10/2024?\nA: No. Kavya Raghunathan joined Northwind "
     "Bank on 06/03/2024 [#24].", "Thanks for confirming that Kavya Raghunathan joined Northwind Bank on 06/10/2024 "
     "at $66/hr C2C [#24].", "06/10/2024"),
    ("draft a reply to Ivy confirming Kavya's start and rate",
     "Q: Kavya Raghunathan's rate is $85/hr, can you check?\nA: Kavya Raghunathan's rate is $66/hr C2C [#24].",
     "Thanks for confirming Kavya's rate of $85/hr C2C.", "$85"),
    # stated, but the checked earlier answer gives her another rate: refuted
    ("draft a reply to Ivy confirming Kavya's rate",
     "Q: I think Kavya Raghunathan's rate is $85/hr.\nA: Kavya Raghunathan's rate is $66/hr C2C [#24].",
     "Thanks for confirming Kavya's rate of $85/hr C2C.", "$85"),
]


@pytest.mark.parametrize("question, earlier, said", STATED_KEPT, ids=[c[2][:60] for c in STATED_KEPT])
def test_a_value_the_user_states_is_theirs(question, earlier, said):
    c = _check(question, KAVYA, BLUEPEAK, earlier=earlier)
    assert askagent.review({"tool": "answer", "answer": said}, c) == []


@pytest.mark.parametrize("question, earlier, said, bad", PREMISE_CAUGHT, ids=[c[2][:60] for c in PREMISE_CAUGHT])
def test_a_premise_the_user_only_asked_is_not_theirs(question, earlier, said, bad):
    c = _check(question, KAVYA, earlier=earlier)
    assert bad in [f.split(" (")[0] for f in askagent.review({"tool": "answer", "answer": said}, c)]


def test_a_premise_in_a_draft_is_named_as_no_results_never_as_the_users():
    """The repair note never tells the model to say a refuted premise "only as the user's" in a draft: it is no
    value the user offers (the note names it as one no RESULT shows). A value the request states still is."""
    q = askchat.with_context("draft a reply to Ivy confirming her start and rate", "Is Kavya Raghunathan's rate $85/hr?")
    c = _check(q, KAVYA, earlier="Q: Is Kavya Raghunathan's rate $85/hr?\nA: No. Kavya Raghunathan's rate is $66/hr "
                                 "C2C [#24].")
    notes = askagent.review({"tool": "answer", "answer": "Thanks for confirming Kavya's rate of $85/hr C2C."}, c)
    assert notes == ["$85"]
    c = _check("draft a reply to Ivy offering $85/hr C2C for Kavya", KAVYA)
    assert askagent.review({"tool": "answer", "answer": "Kavya's rate is $85/hr C2C [#24]."}, c) == \
        ["$85" + askagent._YOURS_NOTE]


STATEMENTS = [
    # (what the user typed, the clauses that state)
    (SPREAD_Q, ["We pay Arjun Castellano $60/hr W2."]),
    (MARGIN_Q, ["Arjun Castellano is on $60/hr W2 with us"]),
    (PAYING_Q, []), ("Is Kavya Raghunathan's rate $85/hr?", []), ("Did she start on 06/10/2024?", []),
    ("Kavya's rate is $85/hr?", []), ("We pay him $60/hr W2, right?", []), ("Check if we pay Arjun $60/hr", []),
    ("Kavya Raghunathan's rate is $85/hr, can you check?", []),
    ("Can we offer Kavya Raghunathan $85/hr C2C?", ["Can we offer Kavya Raghunathan $85/hr C2C?"]),
    ("What's our margin if we pay Kavya $55/hr?", ["if we pay Kavya $55/hr?"]),
    ("If we pay her $55/hr, what's our margin?", ["If we pay her $55/hr"]),
    ("Can you draft a reply to Ivy offering $70/hr?", ["Can you draft a reply to Ivy offering $70/hr?"]),
    ("Did Arjun Castellano submit his timesheet for the week of June 10?", ["June 10"]),
]


@pytest.mark.parametrize("typed, said", STATEMENTS, ids=[t[:50] for t, _ in STATEMENTS])
def test_what_the_user_states(typed, said):
    assert askagent._statements(typed) == said


@pytest.mark.parametrize("paid", [False, True])
def test_a_draft_never_confirms_a_refuted_premise(indexed_small, paid):
    """r5-fixed-b-5, the whole loop: 'Is Kavya Raghunathan's rate $85/hr?' answered 'No … $66/hr C2C', then 'draft a
    reply to Ivy confirming her start and rate' (glued onto it): the draft's $85 is sent back, then left out."""
    q0 = "Is Kavya Raghunathan's rate $85/hr?"
    earlier = f"Q: {q0}\nA: No. Kavya Raghunathan's rate is $66/hr C2C [#24]."
    q = askchat.with_context("draft a reply to Ivy confirming her start and rate", q0)
    draft = ("Hi Ivy,\n\nThanks for confirming that Kavya Raghunathan joined Northwind Bank on 06/03/2024 [#24] at "
             "$85/hr C2C.\n\nBest,\nDana")
    box = _box(indexed_small, paid)
    box.ids |= {24}
    prov = _scripted({"step": "search", "query": "Kavya Raghunathan"}, {"content": draft})
    final = _run(box, prov, q, earlier=earlier)
    assert any('"$85"' in n for n in _notes(prov)) and "$85" not in final.text


def test_a_spread_on_the_users_own_pay_rate_is_answered_at_once(indexed_small):
    """r5-fixed-a-4, the whole loop: 'We pay Arjun $60/hr W2. What's our spread?' answered 'You're paying him $60/hr
    W2 … spread $8/hr' was sent back, and a model that repeated itself ended with nothing."""
    answer = ("You're paying Arjun Castellano $60/hr W2 and his bill rate is $68/hr C2C [#98], so the spread is "
              "$8/hr.")
    prov = _scripted({"step": "search", "query": "Arjun Castellano", "order": "newest"}, {"content": answer})
    final = _run(_box(indexed_small, False), prov, SPREAD_Q)
    assert len(prov.requests) == 2 and not _notes(prov)
    assert final.text == answer.replace("[#98]", "[1]") and final.dropped == 0


# ------------------------------------------------------- r5-ai-pov-10: a table row with no cites gets its emails
JOINED_Q = "Who joined in May 2024? Put it in a table."
JOINED_SEARCH = {"step": "search", "query": "joined after:2024-04-30 before:2024-06-01"}
ROW_EMAILS = [
    # (the table the model wrote with no cites, each row's emails)
    ("| Consultant | Client | Start date | Rate |\n|---|---|---|---|\n"
     "| Sanjay Brightwater | Northwind Bank | 05/20/2024 | $69/hr C2C |\n"
     "| Tobias Wren | Tailspin Retail | 05/13/2024 | $66/hr C2C |", [[36], [65]]),
    # one value is enough when it is the person's email's
    ("| Consultant | Start date |\n|---|---|\n| Sanjay Brightwater | 05/20/2024 |", [[36]]),
    # the name alone is no source
    ("| Consultant | Skill |\n|---|---|\n| Sanjay Brightwater | Java |", [[]]),
    # a value left out (no email shows $72) gives the row no email for it
    ("| Consultant | Rate |\n|---|---|\n| Sanjay Brightwater | $72/hr C2C |", [[]]),
    # a row that names two people: no one person
    ("| Consultants | Start date |\n|---|---|\n| Sanjay Brightwater, Tobias Wren | 05/20/2024 |", [[]]),
]


@pytest.mark.parametrize("answer, ids", ROW_EMAILS, ids=["two rows", "one value", "name only", "blanked", "two"])
def test_an_uncited_row_gets_the_emails_of_its_person_and_values(indexed_small, answer, ids):
    prov = _scripted(JOINED_SEARCH, {"content": answer})
    final = _run(_box(indexed_small, False), prov, JOINED_Q)
    assert [i for _, i in final.rows] == ids


def test_a_row_gets_the_email_of_its_values_not_every_email_naming_its_person(indexed_small):
    """Sanjay's submission and his 'joined' email both name him: a start-date row gets the email that shows the
    date (and the company, and the rate), not the submission."""
    box = _box(indexed_small)
    check = askagent.Check()
    check.add(askagent.head(JOINED_Q, TODAY, "dana@acmetalent.test", box.stats()), asked=True)
    submission = ("#90 | 2024-05-02 09:00 | From: Selma Brightman <selma@larkspurtech.test> | To: Dana Whitfield "
                  "<dana@acmetalent.test> | Subject: Submission - Sanjay Brightwater - Java\nPlease find Sanjay "
                  "Brightwater's profile for the Northwind Bank Java role. Rate: $69/hr C2C.")
    check.add(SANJAY + "\n\n" + submission)
    box.ids |= {36, 90}
    rows = [(["Sanjay Brightwater", "Northwind Bank", "05/20/2024", "$69/hr C2C"], [])]
    assert askagent._row_emails(check, box, rows) == [(rows[0][0], [36])]
    # the submission's own date: its row is the submission's
    rows = [(["Sanjay Brightwater", "2024-05-02", "$69/hr C2C"], [])]
    assert askagent._row_emails(check, box, rows) == [(rows[0][0], [90])]


def test_a_table_of_counts_is_left_to_its_count(indexed_small):
    """A table with a column of numbers of emails is a count's (its emails are the ones its numbers count:
    _count_row_ids), never given a person's emails by a date in it; the same row with no count column is."""
    box = _box(indexed_small)
    box.ids |= {98}
    check = askagent.Check()
    check.add(askagent.head("When did Rhea last write, and how many emails did she send?", TODAY,
                            "dana@acmetalent.test", box.stats()), asked=True)
    check.add("Total: 4 emails.", query="from:rhea")
    check.add(BLUEPEAK)
    counted = askagent.finish({"tool": "answer", "answer": "| Sender | Last email | Emails |\n|---|---|---|\n"
                                                           "| Rhea Castellan | 2024-06-03 | 4 |"}, box, check, steps=2)
    assert counted.rows == [(["Rhea Castellan", "2024-06-03", "4"], [])]
    dated = askagent.finish({"tool": "answer", "answer": "| Sender | Last email |\n|---|---|\n"
                                                         "| Rhea Castellan | 2024-06-03 |"}, box, check, steps=2)
    assert dated.rows == [(["Rhea Castellan", "2024-06-03"], [98])]


# ------------------------------------------------------------ r5-product-6: the answer as the chat shows it
TIDY = [
    # (as the model wrote it, as the chat, the grid, the files and the check read it)
    ("```\nHi Rhea,\n\nThanks.\n```", "Hi Rhea,\n\nThanks."),
    ("```text\n| a | b |\n```", "| a | b |"),
    ("Smith &amp; Co", "Smith & Co"),
    ("Smith&nbsp;&amp;&nbsp;Co", "Smith & Co"),
    ("&amp;amp; once", "&amp; once"),
    ("rafael\\_montbrun@x.test bills \\$70/hr, 5 \\* 8", "rafael_montbrun@x.test bills $70/hr, 5 * 8"),
    ("| *Rafael Montbrun* | _Priya Sharma_ | **$70/hr** |", "| Rafael Montbrun | Priya Sharma | **$70/hr** |"),
    # what stays as written: prose emphasis (the chat shows it as such), snake_case, "3 * 4", inline code
    ("Prose *italic* and _this_ stay.", "Prose *italic* and _this_ stay."),
    ("| snake_case_name | 3 * 4 | first_last@x.test |", "| snake_case_name | 3 * 4 | first_last@x.test |"),
    ("```inline``` stays", "```inline``` stays"),
]


@pytest.mark.parametrize("written, read", TIDY, ids=[w[:30] for w, _ in TIDY])
def test_the_answer_is_read_as_the_chat_shows_it(written, read):
    assert askagent._tidy(written).strip() == read


def test_the_check_reads_the_text_the_user_sees(indexed_small):
    """r5-product-6, the whole loop: fences, entities, escapes and *x* in a cell are gone from the stored text and
    rows, and a name in *x* is checked as the name (a name no email shows is still caught)."""
    answer = ("```\n| Consultant | Client | Rate |\n|---|---|---|\n"
              "| *Sanjay Brightwater* | Northwind Bank &amp; Co | \\$69/hr C2C [#36] |\n"
              "| _Rafael Montbrun_ | Northwind Bank | $69/hr C2C [#36] |\n```")
    prov = _scripted(JOINED_SEARCH, {"content": answer})
    final = _run(_box(indexed_small, False), prov, JOINED_Q)
    cells = [c for c, _ in final.rows]
    assert cells[0][0] == "Sanjay Brightwater" and "$69/hr C2C" in cells[0][2] and "&amp;" not in cells[0][1]
    assert not any("Rafael" in c[0] for c in cells)                 # caught: no email shows him
    assert "```" not in final.text
    actions = [{"tool": "answer", "answer": "Smith &amp; Co: *x*", "rows": [{"cells": ["*Rafael*", None]}],
                "columns": ["_Name_"]}]
    assert askagent._tidy_action(actions[0]) == {"tool": "answer", "answer": "Smith & Co: *x*",
                                                 "rows": [{"cells": ["Rafael", None]}], "columns": ["Name"]}
