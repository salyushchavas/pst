"""The lookup's answer text, round 3 (askagent: which requests are written, what of the earlier answer is evidence,
and how a heading, label, list item, paragraph or table is kept or left out; askjob.earlier_answer).

Both directions, each with a table of cases: the user's own values in a draft they asked for stand (a glued
follow-up "draft a reply to her offering $80/hr", "Write a summary email …"), while a lookup ("make a list of
rates", "send me the rates", "did she confirm $80/hr?") never takes them; the earlier answer is evidence only for
what the lookup showed and checked, of the people the follow-up asks about (never an In-depth answer, one with
nothing looked up, a cell the user edited, or Kavya's values for Sanjay); a paragraph after a dropped list item
stays; a table with no row left leaves no "| a | b |"; a heading of plain words ("Game Plan") keeps its section
while a heading of an unknown person stays strict; a name in _underscores_ is checked like any other.
Synthetic names only."""

from __future__ import annotations

import re

import pytest

from pstviewer import app as web
from pstviewer import askagent, askchat, askjob, table
from pstviewer.askstore import AskStore
from test_ask_agent_check2 import BLUEPEAK, STARTS, _box, _check, _run, _scripted
from test_ask_agent_product import _Lookup

KAVYA_EARLIER = ("Q: when did Kavya Raghunathan join Northwind and at what rate?\n"
                 "A: Kavya Raghunathan joined Northwind Bank on 06/03/2024 at **$66/hr C2C** [#24].")
BOTH_EARLIER = ("Q: Who joined Northwind Bank in May and June 2024?\n"
                "A: Kavya Raghunathan joined Northwind Bank on 2024-06-03 at $66/hr C2C through Quillon Partners "
                "[#24]. Sanjay Brightwater joined on 2024-05-20 at $69/hr C2C through Larkspur Tech [#36].")


def _follow_up(text: str, before: str) -> str:
    """The question app._agent_follow_up asks for a message typed after an answer in words: as typed, or glued onto
    the question before it."""
    if web._own_question(text) or not (askchat.leans(text) or web._ON_THE_ANSWER.search(text)):
        return text
    return askchat.with_context(text, before)


# ------------------------------------------------------------------------ r3-merge-5, r3-fixed-a-9, r3-fixed-b-6
WRITES = [
    # written: the user's values in it stand
    ("Write a summary email to Rhea saying we accept $80/hr for Arjun Castellano.", True),
    ("Prepare a report email to Rhea with the $80/hr offer", True),
    ("ok draft a reply offering $80/hr", True), ("now draft a reply to Ivy offering $80/hr", True),
    ("Hi, can you draft a reply offering $80/hr", True), ("write Ivy offering $80/hr", True),
    ("write that as an email to Rhea offering $80/hr", True),
    # a lookup: the values in it are the user's guesses
    ("make a list of rates above $80/hr", False), ("send me the rates above $80/hr", False),
    ("Write a summary of the emails Rhea sent about $80/hr", False),
    ("write a short summary of Kavya's emails about $80/hr", False),
    ("write that as a table of rates above $80/hr", False), ("so what did Rhea offer, $80/hr?", False),
    ("now make a list of rates above $80/hr", False),
]
GLUED = [
    # (the question before, the message typed after its answer, written)
    ("what did Rhea say about Arjun Castellano's rate?", "draft a reply to her offering $80/hr", True),
    ("what did Rhea say about Arjun Castellano's rate?", "draft a reply offering $80/hr", True),
    ("when did Kavya Raghunathan join Northwind and at what rate?",
     "draft a reply to Ivy offering $70/hr for her extension", True),
    ("what did Rhea say about Arjun Castellano's rate?", "write an email to them offering $70/hr", True),
    ("Draft a reply to Rhea offering $80/hr", "make it shorter", True),
    ("Draft a reply to Rhea offering $80/hr", "could you rephrase it?", True),
    # the follow-up asks something, or reworks a lookup: the user's values are no fact
    ("Did Bluepeak confirm $90/hr for Arjun Castellano?", "make it shorter", False),
    ("Draft a reply to Rhea offering $80/hr", "did she confirm it?", False),
    ("what did Rhea say about Arjun Castellano's rate?", "and did she confirm $80/hr?", False),
]


@pytest.mark.parametrize("question, writes", WRITES, ids=[q for q, _ in WRITES])
def test_a_request_for_something_written_is_read_so(question, writes):
    c = _check(question, BLUEPEAK)
    assert c.writes is writes
    said = "We can offer Arjun Castellano $80/hr going forward."
    assert c.unsupported(said) == ([] if writes else ["$80"])


@pytest.mark.parametrize("before, message, writes", GLUED, ids=[m for _, m, _ in GLUED])
def test_a_follow_up_glued_onto_the_question_before_is_read_on_its_own(before, message, writes):
    earlier = f"Q: {before}\nA: Rhea confirmed Arjun Castellano's start on 06/10/2024 at $68/hr C2C [#98]."
    # as the chat asks it (glued when it leans on the answer: "to her", "it"), and glued in any case
    for q in {_follow_up(message, before), askchat.with_context(message, before)}:
        assert _check(q, BLUEPEAK).writes is writes
        assert _check(q, BLUEPEAK, earlier=earlier).writes is writes
    assert askchat.FOLLOW_UP in askchat.with_context(message, before)


def test_a_glued_draft_before_is_no_evidence_of_what_the_emails_say():
    """The draft the earlier follow-up asked for holds the user's $80/hr: never a fact for the next question."""
    earlier = ("Q: what did Rhea say about Arjun Castellano's rate? (follow-up: draft a reply to her offering $80/hr)\n"
               "A: Hi Rhea, thanks for confirming Arjun Castellano's start on 06/10/2024 [#98]. We would like to offer "
               "$80/hr for him going forward. Best regards, Dana")
    c = _check("did Bluepeak agree to $80/hr?", BLUEPEAK, earlier=earlier)
    assert c.unsupported("Yes, Bluepeak agreed to $80/hr for Arjun Castellano.") == ["$80"]
    assert c.unsupported("Arjun Castellano starts on 06/10/2024 [#98].") == []


@pytest.mark.parametrize("question", [
    "what did Rhea say about Arjun Castellano's rate? (follow-up: draft a reply to her offering $80/hr)",
    "Write a summary email to Rhea saying we accept $80/hr for Arjun Castellano.",
])
def test_the_draft_keeps_the_offer_the_user_asked_it_to_make(indexed_small, question):
    """The user's $80/hr was flagged, repaired and dropped: the draft lost the point it was asked to make."""
    draft = ("Hi Rhea,\n\nThanks for confirming Arjun Castellano's start on 06/10/2024 [#98]. We would like to offer "
             "$80/hr for him going forward.\n\nBest regards,\nDana")
    box = _box(indexed_small)
    prov = _scripted({"step": "read", "ids": [98]}, {"content": draft})
    final = _run(box, prov, question,
                 earlier="Q: what did Rhea say about Arjun Castellano's rate?\nA: Rhea confirmed Arjun Castellano's "
                         "start on 06/10/2024 at $68/hr C2C [#98].")
    assert "We would like to offer $80/hr for him going forward." in final.text and final.dropped == 0


# ------------------------------------------------------------------------------------------------ r3-merge-6
ITALIC_CAUGHT = [
    ("_Priya Mehta_ joined Northwind Bank on 03/18/2024 [#27].", "Priya Mehta"),
    ("_Contoso Staffing Group_ placed Rohan Talwarkar on 03/18/2024 [#27].", "Contoso Staffing Group"),
    ("Rohan Talwarkar joined Northwind Bank on _2024-03-29_ [#27].", "2024-03-29"),
    ("We received _412 emails_ in March.", "412 emails"),
    ("__Priya Mehta__ joined Northwind Bank on 03/18/2024 [#27].", "Priya Mehta"),
]
ITALIC_KEPT = [
    ("_Rohan Talwarkar_ joined Northwind Bank on _03/18/2024_ [#27].",
     "*Rohan Talwarkar* joined Northwind Bank on *03/18/2024* [1]."),
    ("Rohan Talwarkar wrote from owen_partridge@bluepeak.test [#27].",
     "Rohan Talwarkar wrote from owen_partridge@bluepeak.test [1]."),
    ("___", "___"),
]


@pytest.mark.parametrize("answer, bad", ITALIC_CAUGHT, ids=[b for _, b in ITALIC_CAUGHT])
def test_a_value_in_underscore_italics_is_checked_like_any_other(indexed_small, answer, bad):
    c = _check("Who joined Northwind Bank in March 2024?", STARTS)
    assert bad in askagent.review({"tool": "answer", "answer": answer}, c)
    box = _box(indexed_small)
    box.ids |= {27, 112}
    final = askagent.finish({"tool": "answer", "answer": answer}, box, c, steps=1)
    assert final.text == "" and final.dropped == 1


@pytest.mark.parametrize("answer, shown", ITALIC_KEPT, ids=[s for _, s in ITALIC_KEPT])
def test_a_correct_value_in_italics_stays_as_the_chat_shows_it(indexed_small, answer, shown):
    c = _check("Who joined Northwind Bank in March 2024?", STARTS)
    c.add("#27 | 2024-03-19 09:10 | From: Owen Partridge <owen_partridge@bluepeak.test> | To: Dana Whitfield "
          "<dana@acmetalent.test> | Subject: Onboarding")
    box = _box(indexed_small)
    box.ids |= {27, 112}
    final = askagent.finish({"tool": "answer", "answer": answer}, box, c, steps=1)
    assert (final.text, final.dropped) == (shown, 0)


def test_an_italic_name_in_a_table_cell_is_checked(indexed_small):
    c = _check("Who joined Northwind Bank in March 2024?", STARTS)
    box = _box(indexed_small)
    box.ids |= {27, 112}
    final = askagent.finish({"tool": "answer", "answer": "", "columns": ["Consultant", "Joined"],
                             "rows": [{"cells": ["_Rohan Talwarkar_ [#27]", "03/18/2024"]},
                                      {"cells": ["_Priya Mehta_ [#27]", "03/18/2024"]}]}, box, c, steps=1)
    assert [r[0][0] for r in final.rows] == ["*Rohan Talwarkar*"] and final.dropped == 1


# ------------------------------------------------------------------------------------------------ r3-merge-7
LIST_TAILS = [
    # a line at the margin after a dropped item is a paragraph of its own (as the chat and the files show it)
    ("- Rohan Talwarkar joined on 03/18/2024 [#27].\n- Priya Mehta joined on 03/20/2024 [#27].\n"
     "All of them bill through Bluepeak Systems [#27].",
     "- Rohan Talwarkar joined on 03/18/2024 [#27].\nAll of them bill through Bluepeak Systems [#27].", 1),
    # ... checked on its own: an invented one goes too
    ("- Rohan Talwarkar joined on 03/18/2024 [#27].\n- Priya Mehta joined on 03/20/2024 [#27].\n"
     "Greta Holloway joined on 03/21/2024 [#27].", "- Rohan Talwarkar joined on 03/18/2024 [#27].", 2),
    # what is indented under the dropped item is its own: it goes with it, never left under the item before
    ("- Rohan Talwarkar joined on 03/18/2024 [#27].\n- Priya Mehta joined on 03/20/2024 [#27].\n"
     "  She bills $70/hr [#27].\n  - through Bluepeak Systems [#27]\nAll of them bill through Bluepeak Systems "
     "[#27].", "- Rohan Talwarkar joined on 03/18/2024 [#27].\nAll of them bill through Bluepeak Systems [#27].", 3),
    ("1. Rohan Talwarkar joined on 03/18/2024 [#27].\n   - Priya Mehta joined on 03/20/2024 [#27].\n"
     "     She bills $70/hr [#27].\n2. Sneha Venkatram onboarded on 03/11/2024 [#112].",
     "1. Rohan Talwarkar joined on 03/18/2024 [#27].\n2. Sneha Venkatram onboarded on 03/11/2024 [#112].", 2),
]


@pytest.mark.parametrize("answer, kept, dropped", LIST_TAILS, ids=[str(k) for k in range(len(LIST_TAILS))])
def test_a_paragraph_after_a_dropped_item_is_checked_on_its_own(answer, kept, dropped):
    c = _check("Who joined Northwind Bank in March 2024?", STARTS)
    assert askagent._drop_unsupported(answer, c) == (kept, dropped)


# ------------------------------------------------------------------------------------------------ r3-product-6
def test_a_table_with_no_row_left_leaves_no_header_or_rule(indexed_small):
    c = _check("Who joined Northwind Bank in March 2024?", STARTS)
    box = _box(indexed_small)
    box.ids |= {27, 112}
    answer = ("Two consultants joined Northwind Bank in March 2024 [#112][#27].\n\n"
              "| Consultant | Started |\n|---|---|\n| Rohan Talwarkar | 03/18/2024 [#27] |\n"
              "| Sneha Venkatram | 03/11/2024 [#112] |\n\nThe others:\n\n| Consultant | Started | Rate |\n"
              "|---|---|---|\n"
              "| Priya Mehta | 03/20/2024 | $90/hr |\n| Greta Holloway | 03/22/2024 | $95/hr |\n\nThat is all [#27].")
    final = askagent.finish({"tool": "answer", "answer": answer}, box, c, steps=1)
    assert "|" not in final.text and "The others" not in final.text
    # the grid stands where the first table was (askagent.TABLE_MARK, taken out when the answer is stored)
    assert final.text.replace(askagent.TABLE_MARK + "\n\n", "") == \
        "Two consultants joined Northwind Bank in March 2024 [1][2].\n\nThat is all [2]."
    assert final.rows == [(["Rohan Talwarkar", "03/18/2024"], [27]), (["Sneha Venkatram", "03/11/2024"], [112])]
    assert final.dropped == 2
    # a second table with a row left keeps its header and rule
    kept = answer.replace("| Priya Mehta | 03/20/2024 | $90/hr |", "| Rohan Talwarkar | 03/18/2024 | $70/hr [#27] |")
    final = askagent.finish({"tool": "answer", "answer": kept}, box, c, steps=1)
    assert ("The others:\n\n| Consultant | Started | Rate |\n|---|---|---|\n"
            "| Rohan Talwarkar | 03/18/2024 | $70/hr [2] |") in final.text


# ------------------------------------------------------------------------------------------------ r3-fixed-a-7
PLAIN_HEADINGS = ["Game Plan", "Paper Trail", "Plain English", "Fresh Starts", "Moving Parts"]
SECTION = "Rohan Talwarkar joined Northwind Bank on 03/18/2024 at $70/hr [#27]."
STRICT_HEADINGS = [
    # two shown people's name parts mixed
    "### Rohan Venkatram\nRohan Talwarkar joined Northwind Bank on 03/18/2024 [#27].",
    # a person no email shows, over a section about that person: its labels, "She …", its name again, nothing
    "### Priya Mehta\n- **Start:** 03/18/2024 [#27]\n- **Rate:** $70/hr [#27]",
    "### Priya Mehta\nShe joined Northwind Bank on 03/18/2024 [#27].",
    "### Priya Mehta\nJoined Northwind Bank on 03/18/2024 [#27].",
    "## Mahesh Patel\nMahesh Patel joined Northwind Bank on 03/18/2024 [#27].",
    "## Mahesh Patel",
    # next to a company or a role
    "## Priya Mehta – Bluepeak\nRohan Talwarkar joined Northwind Bank on 03/18/2024 [#27].",
    "## Priya Mehta (Java Developer)\nRohan Talwarkar joined Northwind Bank on 03/18/2024 [#27].",
    # a heading per person: the one no email shows goes with its section
    "### Rohan Talwarkar\nJoined Northwind Bank on 03/18/2024 [#27].\n\n### Priya Mehta\nRohan Talwarkar referred "
    "her [#27].",
    # a label of a name no email shows, over what is about it
    "**Priya Mehta:** joined Northwind Bank on 03/18/2024 [#27].",
    "**Priya Mehta:**\n- joined Northwind Bank on 03/18/2024 [#27].",
]


@pytest.mark.parametrize("heading", PLAIN_HEADINGS)
def test_a_heading_of_plain_words_keeps_its_section(heading):
    c = _check("Summarise the onboarding news from our vendors this year", STARTS, BLUEPEAK)
    answer = (f"## Short Answer\nTwo consultants joined Northwind Bank in March 2024 [#112][#27].\n\n## {heading}\n"
              f"{SECTION}")
    assert askagent._drop_unsupported(answer, c) == (answer, 0)
    assert askagent.review({"tool": "answer", "answer": answer}, c) == []
    for label in (f"**{heading}:** {SECTION}", f"**{heading}:**\n- {SECTION}\n- Sneha Venkatram onboarded at Northwind "
                                               f"Bank on 03/11/2024 [#112]."):
        assert askagent._drop_unsupported(label, c) == (label, 0)


@pytest.mark.parametrize("answer", STRICT_HEADINGS, ids=[a.split("\n")[0] for a in STRICT_HEADINGS])
def test_a_heading_or_label_of_a_person_no_email_shows_goes_with_what_is_about_it(answer):
    c = _check("Summarise the onboarding news from our vendors this year", STARTS, BLUEPEAK)
    text, dropped = askagent._drop_unsupported(answer, c)
    assert "Priya" not in text and "Mahesh" not in text and "Venkatram" not in text and dropped >= 1
    assert "Joined Northwind Bank on 03/18/2024 [#27]." not in text.replace("### Rohan Talwarkar\nJoined", "")


# ------------------------------------------------------------------------------ r3-fixed-a-2: whom it asks about
EARLIER_ABOUT = [
    # (the follow-up, the earlier answer, said, what is caught: [] when it stands)
    ("and Sanjay Brightwater?", KAVYA_EARLIER,
     "Sanjay Brightwater joined Northwind Bank on 06/03/2024 at $66/hr C2C [#24].", ["$66", "06/03/2024"]),
    ("and Sanjay Brightwater?", KAVYA_EARLIER,
     "Sanjay Brightwater joined Northwind Bank on 06/03/2024 at $66/hr C2C.", ["$66", "06/03/2024"]),
    ("when did Kavya Raghunathan join Northwind and at what rate? (follow-up: and Sanjay Brightwater?)",
     KAVYA_EARLIER, "Sanjay Brightwater joined Northwind Bank on 06/03/2024 at $66/hr C2C [#24].",
     ["$66", "06/03/2024"]),
    ("and Sanjay?", BOTH_EARLIER, "Sanjay Brightwater joined on 2024-06-03 at $66/hr C2C [#24].",
     ["$66", "2024-06-03"]),
    ("and at Bluepeak?", KAVYA_EARLIER, "Bluepeak placed someone at Northwind Bank on 06/03/2024 at $66/hr C2C.",
     ["$66", "06/03/2024"]),
    # the one it asks about, by name in any case, or no one (a rework): the earlier values stand
    ("and Sanjay?", BOTH_EARLIER, "Sanjay Brightwater joined on 05/20/2024 at $69/hr C2C [#36].", []),
    ("what about Kavya's vendor?", KAVYA_EARLIER, "Kavya Raghunathan joined on 06/03/2024 at $66/hr [#24].", []),
    ("and kavya's start?", KAVYA_EARLIER, "Kavya Raghunathan joined on 06/03/2024 [#24].", []),
    ("put that in a table", KAVYA_EARLIER, "| Kavya Raghunathan | 06/03/2024 | $66/hr C2C [#24] |", []),
    ("put that in Excel", KAVYA_EARLIER, "Kavya Raghunathan joined on 06/03/2024 at $66/hr C2C [#24].", []),
    ("and her rate?", "Q: when did Kavya Raghunathan join?\nA: She joined Northwind Bank on 06/03/2024 at $66/hr C2C "
     "[#24].", "Kavya Raghunathan's rate is $66/hr C2C [#24].", []),
    # a draft names whom it goes to, not whom it is about
    ("write that as an email to Rhea", KAVYA_EARLIER,
     "Kavya Raghunathan joined Northwind Bank on 06/03/2024 at $66/hr C2C [#24].", []),
]


@pytest.mark.parametrize("question, earlier, said, bad", EARLIER_ABOUT, ids=[f"{q} | {s[:30]}" for q, _, s, _ in
                                                                            EARLIER_ABOUT])
def test_the_earlier_answer_is_evidence_only_of_whom_the_follow_up_asks_about(question, earlier, said, bad):
    c = _check(question, earlier=earlier)
    found = c.unsupported(said) + c.misplaced(said)
    assert [b for b in bad if b not in found] == [] and (bad or found == [])


def test_a_follow_up_about_another_person_answered_from_the_earlier_values_is_left_out(indexed_small):
    """r3-fixed-a-2: 'and Sanjay Brightwater?' answered with no lookup from Kavya's values, cited to her email."""
    for said in ("Sanjay Brightwater joined Northwind Bank on 06/03/2024 at **$66/hr C2C** [#24].",
                 "Sanjay Brightwater joined Northwind Bank on 06/03/2024 at $66/hr C2C."):
        box = _box(indexed_small, paid=False)
        box.ids |= {24}
        final = _run(box, _scripted({"content": said}), "and Sanjay Brightwater?", earlier=KAVYA_EARLIER)
        assert "$66" not in final.text and "06/03/2024" not in final.text and final.dropped >= 1


# --------------------------------------------------------------- r3-fixed-b-4: what the check never read
def test_an_answer_the_check_never_read_is_no_evidence(tmp_path):
    with AskStore(tmp_path / "indepth", create=True) as st:
        st.put("answer", {"text": "His start date is 2024-06-12 and his rate is $90/hr.", "parts": [], "convs": 3})
        text, rows, ids = askjob.earlier_answer(st)
    assert text == f"{askagent.UNCHECKED} His start date is 2024-06-12 and his rate is $90/hr." and rows == ids == []
    with AskStore(tmp_path / "rules", create=True) as st:
        st.put("answer", {"text": "243 emails from Northwind Bank.", "parts": [], "count": 243})
        assert askjob.earlier_answer(st)[0].startswith(askagent.UNCHECKED)
    with AskStore(tmp_path / "nolookup", create=True) as st:
        st.put("answer", {"text": f"You scheduled **14** interviews last week.\n\n{askagent.NOT_LOOKED_UP}",
                          "agent": True, "items": []})
        assert askjob.earlier_answer(st)[0].startswith(askagent.UNCHECKED)
    with AskStore(tmp_path / "agent", create=True) as st:
        st.put("answer", {"text": "Arjun Castellano starts on 06/10/2024 [1].", "agent": True, "items": [98]})
        assert askjob.earlier_answer(st)[0] == "Arjun Castellano starts on 06/10/2024 [#98]."
    said = "Arjun Castellano's rate is $90/hr and his start date is 2024-06-12 [#98]."
    q = "what is Arjun Castellano's rate and start date?"
    unchecked = f"Q: {q}\nA: {askagent.UNCHECKED} His start date is 2024-06-12 and his rate is $90/hr."
    assert _check(q, BLUEPEAK, earlier=unchecked).unsupported(said) == ["$90", "2024-06-12"]
    # a long one cut short keeps its mark (it leads)
    assert _check(q, BLUEPEAK, earlier=unchecked[:-20] + "…").unsupported(said) == ["$90", "2024-06-12"]
    nothing = (f"Q: how many interviews last week?\nA: {askagent.UNCHECKED} You scheduled **14** interviews last week "
               f"on 2024-06-25.\n\n{askagent.NOT_LOOKED_UP}")
    assert "2024-06-25" in _check("put that in a table", earlier=nothing).unsupported("| Interviews | 2024-06-25 |")
    # the same text from the lookup, checked when it was given: evidence for a rework
    looked = f"Q: {q}\nA: Arjun Castellano starts on 06/10/2024 at $68/hr C2C [#98]."
    assert _check("put that in a table", earlier=looked).unsupported("| Arjun Castellano | 06/10/2024 | $68/hr C2C "
                                                                     "[#98] |") == []


# ------------------------------------------------------------- r3-merge-1: a cell the user edited, rows merged
def _table_answer(req):
    if not re.findall(r"^STEP \d+ (\{.*\})$", req.user, re.M):
        return {"step": "search", "query": "submission java", "order": "newest"}
    return {"content": "The two newest Java submissions:\n\n| Candidate | Rate |\n|---|---|\n"
                       "| Bianca Holtz | $74/hr [#85] |\n| Sofia Delacroix | $72/hr C2C [#97] |"}


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_cell_the_user_edited_is_never_what_the_rows_email_says(indexed_small, ask_runner):
    _, q1 = ask_runner(indexed_small, "what are the rates of the two newest java submissions?",
                       _Lookup(indexed_small.truth, agent=_table_answer))
    with AskStore(q1) as st:
        rows = table.materialize(st, st.current_v(), "answer", limit=10)["rows"]
        sofia = next(r for r in rows if "Sofia" in str(r["cells"]["c1"]["v"]))
        table.apply_local(st, st.current_v(), [{"op": "edit_cell", "row": sofia["id"], "column": "c2",
                                                "value": "$95/hr C2C"}])
        text, lines, ids = askjob.earlier_answer(st)
    assert lines == ["| Candidate | Rate |", "| Bianca Holtz | $74/hr | [#85]",
                     f"| Sofia Delacroix | $95/hr C2C {askagent.EDITED} | [#97]"]
    earlier = "\n".join(["Q: what are the rates of the two newest java submissions?", f"A: {text}", *lines])
    read = ("#97 | 2024-05-08 09:00 | From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield "
            "<dana@acmetalent.test> | Subject: Submission - Sofia Delacroix - Java\nRate: $72/hr C2C.")
    asked = _check("and what does Sofia's submission email say her rate is?", read, earlier=earlier)
    assert "$95" in asked.unsupported("Sofia Delacroix's submission email gives her rate as **$95/hr C2C** [#97].")
    assert asked.unsupported("Sofia Delacroix's submission email gives her rate as **$72/hr C2C** [#97].") == []
    # a rework keeps the other cells' values (still their emails'); the user's own value is never #97's
    rework = _check("put that in a table", earlier=earlier)
    assert rework.unsupported("| Bianca Holtz | $74/hr [#85] |") == []
    assert "$95" in rework.unsupported("| Sofia Delacroix | $95/hr C2C [#97] |")
    # a draft the user asks for may restate it as theirs
    draft = _check("write that as an email to Rhea", earlier=earlier)
    assert draft.writes and draft.unsupported("Sofia Delacroix's rate is now $95/hr C2C.") == []


def _two_rows_of_one_person(req):
    done = re.findall(r"^STEP \d+ (\{.*\})$", req.user, re.M)
    if not done:
        return {"step": "search", "query": "Sofia Delacroix"}
    if len(done) == 1:
        return {"step": "read", "ids": [97, 98]}
    return {"content": "Sofia Delacroix:\n\n| Candidate | Rate | Start |\n|---|---|---|\n"
                       "| Sofia Delacroix | $72/hr C2C [#97] | |\n| Sofia Delacroix | | 06/17/2024 [#98] |"}


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_merged_rows_cells_cite_their_own_emails(indexed_small, ask_runner):
    """Two rows of one person merged by the user: each value keeps its own email, never both rows' (the rate is
    #97's, the start #98's); a value the two rows gave differently is no one email's."""
    _, q1 = ask_runner(indexed_small, "what is Sofia Delacroix's rate and start?",
                       _Lookup(indexed_small.truth, agent=_two_rows_of_one_person))
    with AskStore(q1) as st:
        rows = table.materialize(st, st.current_v(), "answer", limit=10)["rows"]
        assert len(rows) == 2
        table.apply_local(st, st.current_v(), [{"op": "merge_rows", "rows": [r["id"] for r in rows]}])
        text, lines, ids = askjob.earlier_answer(st)
    assert lines == ["| Candidate | Rate | Start |",
                     "| Sofia Delacroix [#97] [#98] | $72/hr C2C [#97] | 06/17/2024 [#98] |"]
    earlier = "\n".join(["Q: what is Sofia Delacroix's rate and start?", f"A: {text}", *lines])
    c = _check("put that in a sentence", earlier=earlier)
    assert c.unsupported("Sofia Delacroix starts on 06/17/2024 at $72/hr C2C [#97][#98].") == []
    assert c.misplaced("Sofia Delacroix's rate is $72/hr C2C [#98].") == ["$72 (in #97, not in #98)"]
    # a value two rows gave differently
    with AskStore(q1) as st:
        st_rows = table.materialize(st, st.current_v(), "answer", limit=10)["rows"]
    assert st_rows and all(c.get("flag") != "changed" for c in st_rows[0]["cells"].values())
