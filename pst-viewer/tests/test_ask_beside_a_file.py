"""What an answer read off one file misses: the words of the email that brought it, newer emails about what stands in it, one person under
two forms of a name; and a code of the question that no lookup used. Made-up mailbox, no AI, no cost."""
from __future__ import annotations

import pytest

import fake_ai
from pstviewer import askagent, workspace

from collect_mailbox import Mailbox, sheet, xlsx
from test_ask_agent_v2_fixes2 import _ask, session  # noqa: F401 - a small mailbox and a question run on a paid plan
from test_ask_lookups_tell_all import RHEA, _box

pytestmark = pytest.mark.agent
DANA = ("Dana Whitfield", "dana@fabrikam.test")
SHIFTS = [["Name", "Day", "Hours"], ["Sato, Kenji", "2026-01-04", 4], ["Kenji Sato", "2026-01-11", 3], ["Ken Sato", "2026-01-18", 5], ["Lena Moreau", "2026-01-04", 6]]
JOBS = [["Job", "Unit", "What", "State"], ["J-701", "4C", "New lock", "open"], ["J-702", "9F", "Paint the hall", "open"], ["J-703", "2D", "Fix the tap", "done"]]


@pytest.fixture
def box(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Jobs", "We begin with J-702 next week.", sender=DANA, date="2026-02-01T10:00:00Z")
    mb.mail("Hours of January", "Hello, the hours are attached. Ken and Kenji Sato are the same person, he signs both ways.\n\nThanks & Regards\nRhea Castellan\nNorthwind Inc\n+1 202 555 0142\n\nFrom: Omar\nSent: Monday, January 5, 2026 9:00 AM\n"
            "To: Rhea\nSubject: hours\n\nPlease send me the list soon.", sender=RHEA, date="2026-02-02T10:00:00Z", files=[("hours.xlsx", "xlsx", xlsx(sheet("Jan", SHIFTS)))])
    mb.mail("Job list", "The list as of today.", sender=RHEA, date="2026-02-10T10:00:00Z", files=[("jobs.xlsx", "xlsx", xlsx(sheet("Jobs", JOBS)))])
    mb.mail("The hall", "The painters are through with 9F, it looks good.", sender=DANA, date="2026-02-21T10:00:00Z")
    mb.mail("Lunch", "Pizza on Friday?", sender=DANA, date="2026-02-22T10:00:00Z")
    return _box(mb, tmp_path, "what is open")


def _file(box, name: str) -> int:
    return next(r[0] for r in box.conn.execute("SELECT id FROM attachments WHERE filename = ?", (name,)))


def test_a_file_is_shown_with_the_words_of_its_email(box):
    said = box.run({"tool": "read_file", "ids": [_file(box, "hours.xlsx")]})
    assert "Ken and Kenji Sato are the same person" in said and "Please send me the list" not in said          # its own words, not what it quotes
    assert "202 555 0142" not in said and "Thanks & Regards" not in said


def test_an_email_that_was_read_is_not_shown_again_with_its_file(box):
    att = _file(box, "hours.xlsx")
    item = box.conn.execute("SELECT item_id FROM attachments WHERE id = ?", (att,)).fetchone()[0]
    box.ids.add(item)
    assert "the same person" in box.run({"tool": "read", "ids": [item]})
    assert "the same person" not in box.run({"tool": "read_file", "ids": [att]})


def test_newer_emails_that_name_what_stands_in_the_file_are_named(box):
    said = box.run({"tool": "read_file", "ids": [_file(box, "jobs.xlsx")]})
    newer = next(x for x in said.split("\n") if x.startswith("Newer emails"))
    assert "2026-02-21" in newer and "The hall" in newer and "9F" in newer
    assert "2026-02-01" not in newer and "Lunch" not in newer                                                   # older, and about nothing in it
    assert any("as of the day it was sent" in x for x in box.app)
    item = box.conn.execute("SELECT id FROM items WHERE subject = 'The hall'").fetchone()[0]
    assert "9F" in box.run({"tool": "read", "ids": [item]})                                                      # it may be opened by its number


def test_one_name_in_two_orders_is_pointed_out(box):
    said = box.run({"tool": "read_file", "ids": [_file(box, "hours.xlsx")]})
    assert '"Sato, Kenji" is also written "Kenji Sato"' in said
    assert "is also written" not in box.run({"tool": "read_file", "ids": [_file(box, "jobs.xlsx")]})


def test_the_free_plan_is_not_given_more_to_read(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Hours", "Ken and Kenji Sato are the same person.", sender=RHEA, files=[("hours.xlsx", "xlsx", xlsx(sheet("Jan", SHIFTS)))])
    box = _box(mb, tmp_path)
    box.size = askagent.sizes(False, 8_000, 1_000)
    assert "the same person" not in box.run({"tool": "read_file", "ids": [1]})


@pytest.mark.parametrize("question,codes", [
    ("7k how many ppl asked in may", []), ("9f how many ppl asked in may", ["9f"]), ("is KW-2031 paid?", ["KW-2031"]), ('who wrote "blue door"?', ["blue door"]),
    ("total of q3 2025", []), ("the 2nd invoice of 3pm, 40hrs, 1st half of sep25", []), ("how many emails in 2026-03", []), ("what did A sell?", [])])
def test_what_of_a_question_is_a_code(question, codes):
    assert askagent.codes_of(question) == codes


def test_street_numbers_products_and_amounts_of_a_file_are_no_codes():
    text = ("5465 Legacy Drive, Suite 650, Plano 75024\nHTML5, EC2, J2EE, I-9, 40hrs, 2025-10-02, 12Mar2025, $1,560.00, 88.50\nInvoice # 7104 for INV-22 of unit 6D\n"
            "Job | No | Paid\nM-322 | 71045 | 1200")
    assert askagent._codes_in(text, strict=True) == ["7104", "INV-22", "6D", "M-322", "71045"]


@pytest.mark.parametrize("used", [False, True])
def test_a_code_of_the_question_that_no_lookup_used_sends_the_answer_back_once(session, used):
    calls = [{"step": "search", "query": "budget 9f" if used else "budget"}, {"content": "Two people asked [#1]."}, {"step": "search", "query": "9f"}, {"content": "One person asked [#1]."}]
    asked = []

    class Prov:
        name, model, send_turns = "scripted", "scripted", False

        def chat(self, req):
            asked.append(req.user)
            return fake_ai.chat_result(calls[min(len(asked), 4) - 1], req)
    answer = _ask(session, "9f how many people asked?", Prov())[2]
    if used:
        assert len(asked) == 2 and answer["text"].startswith("Two people")
    else:
        assert '"9f"' in asked[2] and answer["text"].startswith("One person")


def test_a_count_of_one_way_of_writing_says_so(box):
    q = "SELECT count(DISTINCT sender_email) FROM emails WHERE lower(body) LIKE '%paint%'"
    assert "write it this way" in workspace._repeat_warning(box.conn, q)
    assert "write it this way" not in workspace._repeat_warning(box.conn, "SELECT count(*) FROM emails WHERE sender_email = 'dana@fabrikam.test'")
    assert "write it this way" not in workspace._repeat_warning(box.conn, "SELECT subject FROM emails WHERE lower(body) LIKE '%paint%'")


@pytest.mark.parametrize("by_sql", [False, True])
def test_two_open_lists_of_one_kind_are_said_to_be_one_step_apart(tmp_path, by_sql):
    mb = Mailbox(tmp_path / "mb")
    head = ["Member", "Desk", "Team"]
    for month, names in (("May", ["Lena Moreau", "Omar Haddad"]), ("June", ["Lena Moreau", "Priya Nair"])):
        mb.mail(f"Seats {month}", "Attached.", sender=RHEA, date="2026-05-02T10:00:00Z" if month == "May" else "2026-06-02T10:00:00Z",
                files=[(f"seats_{month}.xlsx", "xlsx", xlsx(sheet("Seats", [head, *([n, k, "A"] for k, n in enumerate(names))])))])
    mb.mail("Jobs", "Attached.", sender=RHEA, date="2026-06-03T10:00:00Z", files=[("jobs.xlsx", "xlsx", xlsx(sheet("Jobs", JOBS)))])
    box = _box(mb, tmp_path)
    may, june, jobs = _file(box, "seats_May.xlsx"), _file(box, "seats_June.xlsx"), _file(box, "jobs.xlsx")

    def notes(*ids) -> str:
        if by_sql:
            box.run({"tool": "sql", "args": {"query": f"SELECT cells FROM sheet_records WHERE file_id IN ({', '.join(map(str, ids))})"}})
        else:
            for i in ids:
                box.run({"tool": "read_file", "ids": [i]})
        return " ".join(box.app)
    assert "one step" not in notes(may, jobs)               # two files with other columns
    assert f'left "@{may}", right "@{june}" and by, the column that names each one' in notes(june)
    assert "one step" not in notes(may, june)               # said once
