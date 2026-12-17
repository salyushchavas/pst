"""The lookup's answer text, round 4 (askagent: what a draft the user asked for needs looked up, what of the earlier
answer is the user's own, which earlier answers a rework must look up first, what a heading with a value no email
shows takes with it, and the emails behind a table of counts).

Both directions, each with a table of realistic cases: a draft built from the user's own words and the earlier
checked answer is answered at once and never marked "Nothing was looked up" (a draft that adds a fact the user did
not type still is, the note then said before the draft, never inside it); a made-up rate in an In depth or
nothing-looked-up answer never passes in a later draft as the user's (a cell the user edited does); "put that in a
table" after an answer the check never read is sent back to look first; a heading whose count no email shows loses
the count, never its section of checked rows (a heading naming someone not shown still takes its section); a table
of counts opens the emails behind each number. Synthetic names only."""

from __future__ import annotations

import pytest

from pstviewer import askagent
from test_ask_agent_check2 import BLUEPEAK, KAVYA, TODAY, _box, _check, _notes, _run, _scripted

# the old check path: Check sends a reply back, drops and notes what it could not find (config.ASK_CHECK_REPAIR)
pytestmark = pytest.mark.check_repair

NLU = askagent.NOT_LOOKED_UP
LOOK = "You have not looked anything up"

KAVYA_EARLIER = ("Q: when did Kavya Raghunathan join Northwind and at what rate?\n"
                 "A: Kavya Raghunathan joined Northwind Bank on 06/03/2024 at **$66/hr C2C** [#24].")
PLACED_EARLIER = ("Q: Who did we place at Northwind Bank in May and June 2024?\n"
                  "A: Kavya Raghunathan joined Northwind Bank on 06/03/2024 at **$66/hr C2C** through Quillon Partners "
                  "[#24]. Sanjay Brightwater joined on 05/20/2024 at $69/hr C2C through Larkspur Tech [#36].")
Q_KAVYA = "when did Kavya Raghunathan join Northwind and at what rate?"
FU = askagent._FOLLOW_UP


def _glued(before: str, message: str) -> str:
    return f"{before}{FU}{message})"


# ---------------------------------------------- r4-ai-pov-5, r4-fixed-a-2, r4-fixed-b-1: drafts from the user's words
TIMESHEET = ("Subject: Timesheet for the week of June 10\n\nHi Rhea,\n\nCould you please send Arjun Castellano's "
             "timesheet for the week of June 10? We need it to process the invoice.\n\nThanks,\nDana")
THANKS_IVY = ("Hi Ivy,\n\nThanks for confirming that Kavya Raghunathan joined Northwind Bank on 06/03/2024 [#24].\n\n"
              "Best,\nDana")
OFFER_IVY = ("Subject: Kavya Raghunathan - rate from July 1\n\nHi Ivy,\n\nKavya Raghunathan has been with Northwind "
             "Bank since 06/03/2024 at $66/hr C2C [#24]. From July 1 we can offer **$70/hr C2C**.\n\nBest,\nDana")
DRAFTS_NEED_NO_LOOKUP = [
    # (question, earlier, the draft, a sentence of it that must stand)
    ("Write a short reminder to Rhea asking for Arjun Castellano's timesheet for the week of June 10", "",
     TIMESHEET, "Could you please send Arjun Castellano's timesheet for the week of June 10?"),
    ("Write to Rhea that Arjun Castellano will now start on June 24, 2024 at $70/hr", "",
     "Hi Rhea,\n\nArjun Castellano will now start on June 24, 2024 at $70/hr.\n\nThanks,\nDana",
     "Arjun Castellano will now start on June 24, 2024 at $70/hr."),
    ("Draft an email to Selma asking for two more Java profiles by Friday", "",
     "Hi Selma,\n\nCould you send us two more Java profiles by Friday?\n\nThanks,\nDana",
     "Could you send us two more Java profiles by Friday?"),
    (_glued(Q_KAVYA, "draft a reply to Ivy thanking her"), KAVYA_EARLIER, THANKS_IVY,
     "Thanks for confirming that Kavya Raghunathan joined Northwind Bank on 06/03/2024 [1]."),
    (_glued(Q_KAVYA, "draft a reply to Ivy offering $80/hr"), KAVYA_EARLIER,
     THANKS_IVY.replace(" [#24].", " [#24]. Going forward we can offer $80/hr."), "Going forward we can offer $80/hr."),
    (_glued(Q_KAVYA, "write that up as an email to Marcus Tillery"), KAVYA_EARLIER,
     THANKS_IVY.replace("Ivy", "Marcus"), "Hi Marcus,"),
    (_glued(PLACED_EARLIER.split("\n")[0][3:], "draft a reply to Ivy offering Kavya $70/hr from July 1"),
     PLACED_EARLIER, OFFER_IVY, "From July 1 we can offer **$70/hr C2C**."),
    ("Draft an email to Ivy offering Kavya $70/hr from July 1", PLACED_EARLIER, OFFER_IVY,
     "Kavya Raghunathan has been with Northwind Bank since 06/03/2024 at $66/hr C2C [1]."),
]


@pytest.mark.parametrize("paid", [False, True])
@pytest.mark.parametrize("question, earlier, draft, kept", DRAFTS_NEED_NO_LOOKUP,
                         ids=[q[-60:] for q, *_ in DRAFTS_NEED_NO_LOOKUP])
def test_a_draft_from_the_users_own_words_is_never_sent_back_nor_marked(indexed_small, paid, question, earlier,
                                                                        draft, kept):
    """r4-ai-pov-5 / r4-fixed-a-2 / r4-fixed-b-1: a draft whose every value the request typed (or the earlier checked
    answer gave) was sent back with 'You have not looked anything up' (an extra request, a third of the free plan's
    minute) and, written again, ended with the NOT_LOOKED_UP line inside the email the user sends."""
    box = _box(indexed_small, paid=paid)
    box.ids |= {24, 36}                         # askjob: the earlier answer's cites may be cited again
    prov = _scripted({"content": draft})
    final = _run(box, prov, question, earlier=earlier)
    assert len(prov.requests) == 1 and not any(LOOK in n for n in _notes(prov))
    assert NLU not in final.text and kept in final.text and final.dropped == 0


ADDS_A_FACT = [
    # (question, earlier, the draft: it says what the user never typed nor any checked answer gave, kept: whether
    # the check keeps that (a small number, one word of a company) or leaves it out (a date, a full name))
    ("Draft a reply to Rhea about the interviews", "",
     "Hi Rhea,\n\nThanks for setting up the 3 interviews with Northwind last week.\n\nBest,\nDana", True),
    ("Write to Ivy asking about Kavya's timesheet", "",
     "Hi Ivy,\n\nCould you send Kavya's timesheet for the 2 weeks she worked at Northwind?\n\nThanks,\nDana", True),
    # an earlier question's premise is no value the user offers (r5-fixed-b-5: nor one a draft may say as theirs)
    (_glued("Did Kavya Raghunathan get $85/hr?", "draft a reply to Ivy confirming it"),
     "Q: Did Kavya Raghunathan get $85/hr?\nA: Kavya Raghunathan bills at $66/hr C2C [#24].",
     "Hi Ivy,\n\nThanks for confirming Kavya Raghunathan at $85/hr.\n\nBest,\nDana", False),
    ("Write to Rhea that Arjun Castellano will now start at $70/hr", "",
     "Hi Rhea,\n\nArjun Castellano will now start on June 24, 2024 at $70/hr.\n\nThanks,\nDana", False),
    ("Draft a reply to Ivy about Kavya's start", "",
     "Hi Ivy,\n\nThanks for confirming Kavya Raghunathan's start at Northwind Bank on 06/03/2024.\n\nBest,\nDana",
     False),
]


@pytest.mark.parametrize("question, earlier, draft, kept", ADDS_A_FACT, ids=[q[-50:] for q, *_ in ADDS_A_FACT])
def test_a_draft_that_adds_a_fact_is_sent_back_once_and_marked_before_the_email(indexed_small, question, earlier,
                                                                                 draft, kept):
    """The other direction: a draft stating what the user never typed is sent back once (told why). Written again
    with nothing looked up, what the check keeps of it is marked, the note said before the draft on a line of its
    own, never inside the email; what the check leaves out needs no note (the rest is the user's own words)."""
    box = _box(indexed_small)
    box.ids |= {24}
    prov = _scripted({"content": draft})
    final = _run(box, prov, question, earlier=earlier)
    notes = _notes(prov)
    assert len(prov.requests) >= 2 and LOOK in notes[0] and "beyond the user's own words" in notes[0]
    if kept:
        assert final.text == f"{NLU}\n\n{draft.replace('[#24]', '[1]')}"
    else:
        assert NLU not in final.text and final.dropped >= 1 and "2024" not in final.text
    assert final.text.rstrip().endswith("Dana")         # the email itself ends as written


NO_LOOKUP_NEEDED = [
    # (question, earlier, answer, needs no lookup)
    ("Write to Rhea that Arjun Castellano starts on June 24, 2024", "",
     "Hi Rhea, Arjun Castellano starts on June 24, 2024. Thanks, Dana", True),
    ("Write to Rhea that Arjun Castellano starts soon", "",
     "Hi Rhea, Arjun Castellano starts on June 24, 2024. Thanks, Dana", False),
    ("Draft a reply to Ivy", "", "Hi Ivy,\n\nThank you for your email.\n\nBest regards,\n[Your Name]", True),
    (_glued(Q_KAVYA, "draft a reply to Ivy offering $80/hr"), KAVYA_EARLIER,
     "Hi Ivy, Kavya Raghunathan joined Northwind Bank on 06/03/2024 [#24]. We can offer $80/hr.", True),
    (_glued(Q_KAVYA, "draft a reply to Ivy offering $80/hr"), KAVYA_EARLIER,
     "Hi Ivy, Kavya Raghunathan joined on 06/03/2024 [#24]. We can offer $80/hr from August 1.", False),
    # a rework of a draft keeps the values its own request typed
    ("make it shorter", f"Q: Draft a reply to Rhea offering $80/hr\nA: {NLU} Hi Rhea, we can offer $80/hr. Dana",
     "Hi Rhea, we can offer $80/hr.", True),
    # never a question's premise, never a lookup's typed value
    ("Did Rohan Talwarkar have 3 interviews with Northwind before he joined?", "",
     "Yes, Rohan Talwarkar had 3 interviews with Northwind before he joined.", False),
    (_glued("Did Kavya get $85/hr?", "draft a reply to Ivy confirming it"), "",
     "Hi Ivy, thanks for confirming Kavya at $85/hr.", False),
    # an earlier answer the check never read gives nothing (In depth, the rules, nothing looked up)
    ("put that in a table", f"Q: what is Arjun's rate?\nA: {askagent.UNCHECKED} Arjun Castellano starts on "
     "06/10/2024 at $68/hr C2C.", "| Candidate | Start | Rate |\n|---|---|---|\n| Arjun Castellano | 06/10/2024 | "
     "$68/hr C2C |", False),
    ("draft a reply to Ivy with Kavya's rate", f"Q: Kavya's rate?\nA: {askagent.UNCHECKED} Kavya Raghunathan's "
     "rate is $85/hr C2C.", "Hi Ivy, Kavya Raghunathan's rate is $85/hr C2C. Dana", False),
    ("put that in a table", "Q: Arjun's rate?\nA: Arjun Castellano starts on 06/10/2024 at $68/hr C2C [#98].",
     "| Candidate | Start | Rate |\n|---|---|---|\n| Arjun Castellano | 06/10/2024 | $68/hr C2C [#98] |", True),
    # a cell the user changed is their own value, for a draft they ask for
    ("draft a reply to Ivy with Kavya's rate", "Q: Kavya's rate?\nA: Here it is [#24].\n| Candidate | Rate |\n"
     f"| Kavya Raghunathan | $85/hr C2C {askagent.EDITED} | [#24]", "Hi Ivy, Kavya Raghunathan's rate is $85/hr C2C.",
     True),
]


@pytest.mark.parametrize("question, earlier, answer, needed", NO_LOOKUP_NEEDED,
                         ids=[f"{q[-40:]}|{a[:30]}" for q, _, a, _ in NO_LOOKUP_NEEDED])
def test_what_an_answer_with_nothing_looked_up_may_say(question, earlier, answer, needed):
    head = askagent.head(question, TODAY, "dana@acmetalent.test", {}, earlier)
    assert askagent._no_lookup_needed(head, answer) is needed


def test_a_draft_citing_only_the_earlier_checked_answers_emails_is_never_marked(indexed_small):
    """r4-fixed-b-1: a draft whose cites all go to the emails the earlier checked answer cited restates checked
    facts: no NOT_LOOKED_UP, even when it words them its own way ('Northwind' for 'Northwind Bank')."""
    box = _box(indexed_small)
    box.ids |= {24}
    draft = "Hi Ivy,\n\nThanks for confirming that Kavya Raghunathan joined Northwind on 06/03/2024 [#24].\n\nDana"
    prov = _scripted({"content": draft})
    final = _run(box, prov, _glued(Q_KAVYA, "draft a reply to Ivy thanking her"), earlier=KAVYA_EARLIER)
    assert NLU not in final.text and "joined Northwind on 06/03/2024 [1]" in final.text and final.sources == [24]


# ---------------------------------------------------------------------------------------------------- r4-merge-1
Q0 = "what is Kavya Raghunathan's rate?"
CITED = "Thanks for confirming that Kavya Raghunathan joined Northwind Bank on 06/03/2024 [#24] at $85/hr C2C."
UNCITED = "Thanks for confirming Kavya's rate of $85/hr C2C."
EARLIER_OF = {
    "nothing looked up": f"Q: {Q0}\nA: {NLU} {askagent.UNCHECKED} Kavya Raghunathan's rate is $85/hr C2C.",
    "In depth": f"Q: {Q0}\nA: {askagent.UNCHECKED} Kavya Raghunathan's rate is $85/hr C2C.",
    "rules": f"Q: {Q0}\nA: {askagent.UNCHECKED} Kavya Raghunathan: $85/hr C2C (1 email).",
    "checked, another rate": f"Q: {Q0}\nA: Kavya Raghunathan's rate is $66/hr C2C [#24].",
    "edited by the user": f"Q: {Q0}\nA: Here it is [#24].\n| Candidate | Rate |\n| Kavya Raghunathan | $85/hr C2C "
                          f"{askagent.EDITED} | [#24]",
    "merged by the user": f"Q: {Q0}\nA: Here it is [#24].\n| Candidate | Rate |\n| Kavya Raghunathan | $85/hr C2C "
                          f"{askagent.MERGED} |",
    "the earlier question typed it": "Q: Can we offer Kavya Raghunathan $85/hr C2C?\nA: Kavya Raghunathan bills at "
                                     "$66/hr C2C [#24].",
}
OWN_IN_A_DRAFT = [
    # (the earlier answer, its $85 is the user's own in a draft)
    ("nothing looked up", False), ("In depth", False), ("rules", False), ("checked, another rate", False),
    ("edited by the user", True), ("merged by the user", True), ("the earlier question typed it", True),
]


@pytest.mark.parametrize("said", [CITED, UNCITED], ids=["cited", "uncited"])
@pytest.mark.parametrize("which, own", OWN_IN_A_DRAFT, ids=[w for w, _ in OWN_IN_A_DRAFT])
def test_a_value_of_an_earlier_answer_the_check_never_read_is_never_the_users_own(which, own, said):
    """r4-merge-1: In a requested draft, any value of head()'s typed part with no cite right after it passed as the
    user's own: the earlier answer's text too, so an In depth or nothing-looked-up answer's made-up $85/hr stood
    next to a cite to #24, which says $66/hr. Only what the user typed is theirs (their questions, the cells they
    changed)."""
    c = _check("draft a reply to Ivy confirming Kavya's start and rate", KAVYA, earlier=EARLIER_OF[which])
    assert c.writes
    assert c.unsupported(said) == ([] if own else ["$85"])
    assert c.unsupported(said.replace("$85", "$66")) == []      # what #24 shows stands either way


@pytest.mark.parametrize("which", ["nothing looked up", "In depth", "rules"])
def test_the_repair_note_never_calls_an_earlier_answers_value_the_users(which):
    """r4-merge-1: the note told the model to say the made-up $85 'only as the user's' (from the question)."""
    c = _check("draft a reply to Ivy confirming Kavya's start and rate", KAVYA, earlier=EARLIER_OF[which])
    assert askagent.review({"tool": "answer", "answer": UNCITED}, c) == ["$85"]
    c = _check("draft a reply to Ivy offering $85/hr C2C for Kavya", KAVYA, earlier=EARLIER_OF[which])
    assert askagent.review({"tool": "answer", "answer": "Kavya's rate is $85/hr C2C [#24]."}, c) == \
        ["$85" + askagent._YOURS_NOTE]          # the request's own $85, cited to #24: said how to say it


@pytest.mark.parametrize("which, kept", [("nothing looked up", False), ("In depth", False),
                                         ("edited by the user", True)])
def test_a_draft_after_a_lookup_never_keeps_an_unchecked_earlier_rate(indexed_small, which, kept):
    """r4-merge-1 in the loop: the AI searches, then drafts with the earlier answer's $85 beside a cite to #24."""
    box = _box(indexed_small)
    box.ids |= {24}
    draft = f"Hi Ivy,\n\n{CITED}\n\nBest,\nDana"
    prov = _scripted({"step": "search", "query": "Kavya Raghunathan"}, {"content": draft})
    final = _run(box, prov, "draft a reply to Ivy confirming Kavya's start and rate", earlier=EARLIER_OF[which])
    assert ("$85" in final.text) is kept
    assert final.text.startswith("Hi Ivy") and final.text.rstrip().endswith("Dana")


RULES_EARLIER = ("Q: When did Rhea Castellan last email us and how many emails did she send?\nA: "
                 f"{askagent.UNCHECKED} Rhea Castellan sent you 21 emails; the last one was on 2024-06-28.")
RHEA_ROWS = [
    # (the table after a count and a search of her emails, the row kept): the rules answer's 21 and 2024-06-28 are
    # no email's and no value the user typed; the count's 19 and the newest email's day are
    ("| Sender | Emails | Last email |\n|---|---|---|\n| Rhea Castellan | 21 | 2024-06-28 |", ["Rhea Castellan", "", ""]),
    ("| Sender | Emails | Last email |\n|---|---|---|\n| Rhea Castellan | 19 | 2024-06-03 |",
     ["Rhea Castellan", "19", "2024-06-03"]),
]


@pytest.mark.parametrize("table, row", RHEA_ROWS, ids=["the rules answer's values", "the lookup's values"])
def test_an_unchecked_earlier_answers_date_is_no_day_the_user_asked_about(indexed_small, table, row):
    """r4-merge-1 / r4-merge-3: the rules answer's date passed in a row that says how many emails, read as a day the
    user typed (the earlier answer's text was in what the user typed): it is neither."""
    q = RULES_EARLIER.split("\n")[0][3:]
    prov = _scripted({"step": "count", "query": "from:rhea@bluepeak.test"},
                     {"step": "search", "query": "from:rhea@bluepeak.test", "order": "newest"}, {"content": table})
    final = _run(_box(indexed_small, paid=False), prov, _glued(q, "put that in a table"), earlier=RULES_EARLIER)
    assert final.rows and final.rows[0][0] == row


# ---------------------------------------------------------------------------------------------------- r4-merge-3
TABLE = ("| Candidate | Start date | Rate | Vendor |\n|---|---|---|---|\n"
         "| Arjun Castellano | 06/10/2024 | $68/hr C2C | Bluepeak Systems |")
LOOKED = ("| Candidate | Start date | Rate | Vendor |\n|---|---|---|---|\n"
          "| Arjun Castellano | 06/10/2024 | $68/hr C2C | Bluepeak Systems [#98] |")
Q_ARJUN = "what is Arjun Castellano's rate and start date?"
UNREAD = {
    "In depth": f"Q: {Q_ARJUN}\nA: {askagent.UNCHECKED} Arjun Castellano starts on 06/10/2024 at $68/hr C2C through "
                "Bluepeak Systems.",
    "rules": "Q: When did Rhea Castellan last email us?\nA: (not checked against the emails) Arjun Castellano starts "
             "on 06/10/2024 at $68/hr C2C through Bluepeak Systems.",
    "nothing looked up": f"Q: {Q_ARJUN}\nA: {NLU} {askagent.UNCHECKED} Arjun Castellano starts on 06/10/2024 at "
                         "$68/hr C2C through Bluepeak Systems.",
}


@pytest.mark.parametrize("glued", [False, True], ids=["typed", "glued"])
@pytest.mark.parametrize("which", list(UNREAD))
def test_put_that_in_a_table_after_an_unchecked_answer_looks_first(indexed_small, which, glued):
    """r4-merge-3: 'put that in a table' after an In depth or rules answer was taken at once as a rework; the check
    then blanked its date and rate (no email shown holds them) with no note and no lookup. It is sent back, told
    why, and the table it makes after looking keeps every value."""
    question = _glued(UNREAD[which].split("\n")[0][3:], "put that in a table") if glued else "put that in a table"
    prov = _scripted({"content": TABLE}, {"step": "search", "query": "Arjun Castellano start"},
                     {"step": "read", "ids": [98]}, {"content": LOOKED})
    final = _run(_box(indexed_small), prov, question, earlier=UNREAD[which])
    assert "not checked against the emails" in _notes(prov)[0] and LOOK in _notes(prov)[0]
    assert final.rows == [(["Arjun Castellano", "06/10/2024", "$68/hr C2C", "Bluepeak Systems"], [98])]
    assert NLU not in final.text and final.dropped == 0


def test_a_table_made_again_from_an_unchecked_answer_says_nothing_was_looked_up(indexed_small):
    """r4-merge-3: when it still looks nothing up, the user is told why its cells are empty."""
    prov = _scripted({"content": TABLE})
    final = _run(_box(indexed_small), prov, "put that in a table", earlier=UNREAD["In depth"])
    assert final.text.endswith(NLU) and final.rows[0][0][1:3] == ["", ""]


def test_a_table_of_a_checked_answer_is_still_a_rework(indexed_small):
    box = _box(indexed_small)
    box.ids |= {98}
    prov = _scripted({"content": LOOKED})
    earlier = f"Q: {Q_ARJUN}\nA: Arjun Castellano starts on 06/10/2024 at $68/hr C2C through Bluepeak Systems [#98]."
    final = _run(box, prov, "put that in a table", earlier=earlier)
    assert len(prov.requests) == 1 and final.rows[0][0][1:3] == ["06/10/2024", "$68/hr C2C"] and NLU not in final.text


# --------------------------------------------------------------------------------------------------- r4-product-2
H = "\u2011"
GROUPED = f"""Here are the confirmed placements, grouped by client.

## Placements by client

**Northwind Bank**

| Candidate | Start date | Rate | Vendor |
|---|---|---|---|
| Arjun Castellano | 2024{H}06{H}10 | \\$68/hr C2C | Bluepeak Systems 【#98】 |
| Sofia Delacroix | 2024{H}06{H}17 | \\$72/hr C2C | Bluepeak Systems 【#98】 |

**Tailspin Retail**

| Candidate | Start date | Rate | Vendor |
|---|---|---|---|
| Lucas Ferrante | 2024{H}05{H}06 | \\$70/hr | Larkspur Tech 【#100】 |
| Noor Valencia | 2024{H}05{H}13 | \\$76/hr | Larkspur Tech 【#100】 |

**Contoso Health**

| Candidate | Start date | Rate | Vendor |
|---|---|---|---|
| Fatima Zahrani | 2024{H}04{H}01 | \\$64/hr C2C | Larkspur Tech 【#30】 |
| Greta Solberg | 2024{H}02{H}12 | \\$69/hr C2C | Larkspur Tech 【#89】 |

### Notes
- **Bluepeak Systems** placed both Northwind Bank consultants 【#98】.
  - Arjun Castellano reports to the payments platform team lead 【#98】.
- *Larkspur Tech* placed the other four 【#100】【#30】【#89】.

Rates are hourly; C2C means corp‑to‑corp."""
NUMBERED = GROUPED.replace("**Northwind Bank**", "### 1. Northwind Bank").replace(
    "**Tailspin Retail**", "### 2. Tailspin Retail").replace("**Contoso Health**", "### 3. Contoso Health")
HEADINGS = [
    # (the answer, the heading as kept: None when it goes; what the check names)
    # (merge: a count of the answer's own rows, "6 consultants", is not a value of the emails; owner-8 checks it
    # against the rows listed. These cases name counts no RESULT gives.)
    (NUMBERED.replace("## Placements by client", "## Placements by client (12 emails)"),
     "## Placements by client", "12 emails"),
    (GROUPED.replace("## Placements by client", "## Placements by client (6 consultants, from 9 emails)"),
     "## Placements by client", "9 emails"),
    (GROUPED.replace("### Notes", "### Notes (as of 2024-08-15)"), "### Notes", "2024-08-15"),
    (GROUPED.replace("### Notes", "### Notes - 9 emails"), "### Notes", "9 emails"),
    (GROUPED.replace("### Notes", "### 9 emails of notes"), None, "9 emails"),
]


@pytest.mark.parametrize("answer, heading, named", HEADINGS, ids=["count", "count and emails", "date", "dash",
                                                                   "in its words"])
def test_a_heading_with_a_value_no_email_shows_keeps_its_section(indexed_small, answer, heading, named):
    """r4-product-2: '## Placements by client (6 consultants)' flagged its count, and every checked row, table and
    note under it went with it ('19 details were left out: no email showed them'). Only the value goes (or the
    heading): what is under it is checked line by line."""
    box = _box(indexed_small, paid=False)
    box.ids |= {98, 100, 30, 89}
    prov = _scripted({"step": "search", "query": "start date OR offer OR joined OR onboarding", "order": "best"},
                     {"step": "read", "ids": [98, 100]}, {"step": "read", "ids": [30, 89]}, {"content": answer})
    final = _run(box, prov, "summarize the start confirmations per client")
    drafts = [ln for r in prov.requests for ln in r.user.split("\n") if "no RESULT shows" in ln or "numbers of" in ln]
    assert drafts and named in drafts[0]
    assert final.dropped == 1
    lines = final.text.split("\n")
    assert (heading in lines) if heading else not any(ln.startswith("###") and "notes" in ln.lower() for ln in lines)
    assert "Arjun Castellano reports to the payments platform team lead [" in final.text
    assert "Rates are hourly; C2C means corp-to-corp." in final.text
    rows = len(final.rows) + sum(1 for ln in lines if ln.startswith("| ") and "[" in ln)
    assert rows == 6


def test_a_heading_naming_someone_no_email_shows_still_takes_its_section():
    """The other direction: rows filed under a person or company no email shows are not shown under it."""
    check = _check("who starts at Northwind Bank?", BLUEPEAK)
    text = ("Two starts are confirmed.\n\n## Priya Mehta – her consultants\n\n| Candidate | Start |\n|---|---|\n"
            "| Arjun Castellano | 06/10/2024 [#98] |\n| Sofia Delacroix | 06/17/2024 [#98] |\n\nBoth via Bluepeak "
            "Systems [#98].")
    kept, dropped = askagent._walk(text, check)
    assert kept == "Two starts are confirmed."
    assert dropped == 4             # the heading, both rows and the line under them: never the header or the rule


HEADING_WITHOUT = [
    ("Placements by client (6 consultants)", ["6 consultants (an email count)"], "Placements by client"),
    ("Placements by client (6 consultants, from 4 emails)", ["4 emails"], "Placements by client"),
    ("Northwind Bank – 2 placements", ["2 placements (an email count)"], "Northwind Bank"),
    ("Northwind Bank - 2 placements - Bluepeak", ["2 placements"], "Northwind Bank - Bluepeak"),
    ("Notes: as of 2024-08-15", ["2024-08-15"], "Notes"),
    ("6 placements by client", ["6 placements"], ""),
    ("2024-08-15", ["2024-08-15"], ""),
    ("Placements (in June)", ["9 emails"], ""),           # what was found is not in it as written
]


@pytest.mark.parametrize("title, found, words", HEADING_WITHOUT, ids=[t for t, _, _ in HEADING_WITHOUT])
def test_a_headings_words_without_its_values(title, found, words):
    assert askagent._heading_without(title, found) == words


# ---------------------------------------------------------------------------------------------------- r4-ai-pov-10
BY_MONTH = {"step": "count", "query": "is:received year:2024", "group_by": "month"}
BY_DOMAIN = {"step": "count", "query": "is:received year:2024", "group_by": "sender_domain"}
MONTHS = [("January 2024", 15), ("February 2024", 20), ("March 2024", 20), ("April 2024", 17), ("May 2024", 13),
          ("June 2024", 6)]


def _grid(head: str, rows: list[tuple[str, int]]) -> str:
    return f"| {head} | Emails |\n|---|---|\n" + "\n".join(f"| {k} | {n} |" for k, n in rows)


COUNT_TABLES = [
    # (the count, the answer, its emails_query, each row's emails: as many as its number)
    (BY_MONTH, f"Emails received in 2024, by month:\n\n{_grid('Month', MONTHS)}\n\nTotal: **91 emails**.",
     "is:received year:2024", True),
    (BY_MONTH, _grid("Month", [(f"2024{H}{k:02d}", n) for k, (_, n) in enumerate(MONTHS, 1)]),
     "is:received year:2024", True),
    (BY_MONTH, _grid("Month", [(m.split()[0][:3], n) for m, n in MONTHS]), "is:received year:2024", True),
    (BY_MONTH, _grid("Month", [(m, f"{n} emails") for m, n in MONTHS] + [("**Total**", "91 emails")]),
     "is:received year:2024", True),
    (BY_DOMAIN, _grid("Vendor domain", [("bluepeak.test", 22), ("quillonpartners.test", 20),
                                        ("larkspurtech.test", 18)]) + "\n\nThe top 3 of the 91 emails we got.",
     "is:received year:2024", True),
    # the top 3 alone: its numbers are not all the count's emails, so no list of them
    (BY_DOMAIN, _grid("Vendor domain", [("bluepeak.test", 22), ("quillonpartners.test", 20),
                                        ("larkspurtech.test", 18)]), "", False),
    # a row cites its email: its own Sources say where it comes from
    (BY_MONTH, _grid("Month", MONTHS).replace("| 6 |", "| 6 [#98] |"), "", False),
]


@pytest.mark.parametrize("count, answer, query, opened", COUNT_TABLES, ids=["months", "iso months", "short months",
                                                                            "a total row", "domains with total",
                                                                            "top 3", "a cite"])
def test_a_count_answered_as_a_table_opens_its_emails(indexed_small, count, answer, query, opened):
    """r4-ai-pov-10: a Month | Emails table answering 'how many emails each month?' had no Sources and no list of
    its emails (the same answer in a sentence had both): its count's query is its emails_query, and each row's
    number opens exactly the emails it counts."""
    prov = _scripted(count, {"content": answer})
    final = _run(_box(indexed_small, paid=False), prov, "how many emails did we get each month in 2024, and from whom?")
    assert final.emails_query == query
    numbers = [int(cells[1].split()[0]) for cells, _ in final.rows]
    if opened:
        assert final.dropped == 0 and len(final.rows) in (3, 6, 7)
        assert [len(ids) for _, ids in final.rows] == numbers[:6] + [0] * (len(numbers) - 6)    # a total opens none
    elif "[#98]" not in answer:
        assert all(not ids for _, ids in final.rows)


def test_numbers_two_counts_give_open_nothing():
    """r4-ai-pov-10's trap: numbers that fit the counts of more than one query are no one count's emails."""
    result = "Total: 35 emails.\nBy month:\n15  2024-01\n20  2024-02"
    steps = [{"action": {"tool": "count", "query": q, "group_by": "month"}, "result": result}
             for q in ("is:received year:2024", "from:bluepeak.test")]
    answer = _grid("Month", [("January 2024", 15), ("February 2024", 20)])
    assert askagent._counted(steps, answer) == ""
    assert askagent._counted(steps[:1], answer) == "is:received year:2024"
    assert askagent._counted(steps[:1], answer.replace("| 20 |", "| 21 |")) == ""      # not that count's numbers


KEY_DAYS = [
    ("January 2024", 0, ("2024-01-01", "2024-01-31")), ("Feb", 2024, ("2024-02-01", "2024-02-29")),
    ("2024-03", 0, ("2024-03-01", "2024-03-31")), ("2024-04-01 to 2024-04-07", 0, ("2024-04-01", "2024-04-07")),
    ("Week of 2024-04-01", 0, ("2024-04-01", "2024-04-07")), ("2024-06-05", 0, ("2024-06-05", "2024-06-05")),
    ("Q2 2024", 0, ("2024-04-01", "2024-06-30")), ("2023", 0, ("2023-01-01", "2023-12-31")),
    ("Feb", 0, None), ("Bluepeak Systems", 2024, None),
]


@pytest.mark.parametrize("key, year, days", KEY_DAYS, ids=[k for k, _, _ in KEY_DAYS])
def test_the_days_a_count_tables_key_names(key, year, days):
    got = askagent._key_days(key, year)
    assert (tuple(d.isoformat() for d in got) if got else None) == days
