"""What the app settles by code where the AI, shown the right value, gave another: two lists compared, a count by what its emails
are, what was asked read off one row, and an answer held to it. Made-up mailbox, scripted AI, no cost."""
from __future__ import annotations

from datetime import date

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from fake_ai import ScriptedProvider, chat_result
from pstviewer import askagent, askwork, comparing, indexdb, mask

pytestmark = pytest.mark.agent

DANA, OMAR = ("Dana Whitfield", "dana@northwind.test"), ("Omar Haddad", "omar@contoso.test")
HEAD = ["S.No", "Bill No", "Worker Name", "Partner Name", "Hours", "Paid To"]
MARCH = [["1", "RK_11", "Ravi Kumar", "Contoso", "160", "Ravi Kumar"], ["2", "PN_4", "Nair, Priya", "Bluepeak", "152", "Priya Nair"],
         ["3", "KS_2", "Kenji Sato", "Contoso", "90", "Kenji Sato"], ["4", "RC_1", "Rhea Castellan", "Fabrikam", "20", "Rhea Castellan"]]
APRIL = [["1", "RK_12", "Ravi Kumar", "Contoso", "168", "Ravi Kumar"], ["2", "PN_5", "Priya Nair", "Fabrikam", "152", "Arjun Mehta"],
         ["3", "LM_1", "Lena Moreau", "Contoso", "80", "Lena Moreau"], ["4", "RC_2", "Rhea Castelan", "Fabrikam", "20", "Rhea Castellan"]]
JOBS = ["Worker Name", "Partner", "Bill Rate", "Start Date"]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("bycode") / "mb")
    for day, name, rows in (("2024-04-02", "Payroll_March.xlsx", MARCH), ("2024-05-02", "Payroll_April.xlsx", APRIL)):
        mb.mail(name[:-5], "Attached.", sender=DANA, date=f"{day}T10:00:00Z", files=[(name, "xlsx", xlsx(sheet("Main", [HEAD, *rows])))])
    mb.mail("Jobs", "Attached.", sender=DANA, date="2024-02-01T10:00:00Z", files=[("jobs.xlsx", "xlsx", xlsx(
        sheet("Jobs", [JOBS, ["Inez Tanaka", "Contoso", "75", "02/19/2024"], ["Arjun Mehta", "Bluepeak", "58", "03/25/2024"]]),
        sheet("Shares", [["Worker Name", "Bill Rate", "Share"], ["Inez Tanaka", "8", "8"]])))])
    mb.mail("Note", "No table here.", sender=DANA, date="2024-02-03T10:00:00Z", files=[("note.txt", "txt", b"Only words.")])
    for n in range(9):
        mb.mail(f"Reminder: invoice {700 + n} is due", "Please pay.", sender=OMAR, date=f"2024-06-{n + 1:02d}T10:00:00Z")
    for n in range(4):
        mb.mail(f"New invoice {800 + n}", "Please pay; a reminder follows.", sender=OMAR, date=f"2024-07-{n + 1:02d}T10:00:00Z")
    for n in range(3):
        mb.mail(f"RE: Reminder: invoice {700 + n} is due", "We will pay.", sender=DANA, date=f"2024-06-2{n}T10:00:00Z")
    return mb.build()


@pytest.fixture()
def conn(built):
    c = indexdb.open_mail(built)
    yield c
    c.close()


def _at(conn, name):
    return conn.execute("SELECT id FROM attachments WHERE filename = ?", (name,)).fetchone()[0]


def _two(conn, by="", tail=""):
    return comparing.compare(comparing.side_of_file(conn, f"@{_at(conn, 'Payroll_March.xlsx')}{tail}"),
                             comparing.side_of_file(conn, "Payroll_April.xlsx"), by)


# ------------------------------------------------------------------------------------------------ two lists
def test_who_is_new_who_is_gone_and_what_changed(conn):
    for by in ("Worker Name", "worker", "Worker Nmae"):
        said = comparing.told(_two(conn, by), str)
        assert "Compared by the column 'Worker Name'" in said and "4 different in 4 rows" in said
        assert "Payroll_March.xlsx: 2: Kenji Sato; Rhea Castellan" in said and "Payroll_April.xlsx: 2: Lena Moreau; Rhea Castelan" in said
        assert "In both: 2" in said and "Rhea Castellan / Rhea Castelan" in said        # perhaps one, never made one unsaid
        assert "- Partner Name: 1 of 2 (Nair, Priya: Bluepeak -> Fabrikam)" in said
    same = comparing.told(comparing.compare(*[comparing.side_of_file(conn, "Payroll_April.xlsx") for _ in "ab"], "Worker Name"), str)
    assert same.count(": none") == 2 and "Nothing else changed" in same


def test_the_column_is_never_guessed_between_two(conn):
    """By who is paid somebody is new, by the worker somebody else: the AI says which the question means."""
    for by, names in (("", ("'Worker Name'", "'Paid To'")), ("Name", ("'Worker Name'", "'Partner Name'")), ("Colour", ("'Hours'",))):
        with pytest.raises(comparing.CannotCompare) as e:
            _two(conn, by)
        assert all(n in str(e.value) for n in names), str(e.value)


def test_what_is_no_list_is_told(conn):
    with pytest.raises(comparing.CannotCompare, match="no sheet 'Mian'. Its sheets: Main"):
        _two(conn, "Worker Name", " / Mian")
    assert len(_two(conn, "Worker Name", " / main").both) == 2
    with pytest.raises(comparing.CannotCompare, match="no spreadsheet"):
        comparing.side_of_file(conn, str(_at(conn, "note.txt")))
    assert comparing.side_of_file(conn, "@999999") is None and comparing.side_of_file(conn, "no such.xlsx") is None


def _work(built, conn, tmp_path):
    kept: dict = {}
    (tmp_path / "ask").mkdir()
    return askwork.AgentWork(session_dir=built, ask_dir=tmp_path / "ask", ask="a" * 16, chat="bycode0001", conn=conn, masker=mask.Masker(),
                             call=None, cpt=4.0, tz_min=0, today=date(2024, 8, 1), room_tokens=20_000, result_chars=20_000,
                             get=lambda k, d=None: kept.get(k, d), put=kept.__setitem__)


def test_compare_is_a_tool_that_saves_its_list(built, conn, tmp_path):
    work = _work(built, conn, tmp_path)
    a, b = f"@{_at(conn, 'Payroll_March.xlsx')}", f"@{_at(conn, 'Payroll_April.xlsx')}"
    out = work.run("compare", {"left": a, "right": b, "by": "Worker Name"})
    assert "Lena Moreau" in out and "take them as they are" in work.app[0]
    rows = [r.values for r in work.ws.iter_rows("compared")]
    assert ["Lena Moreau", f"only in {b} Payroll_April.xlsx", None] in [[*r[:2], r[2] or None] for r in rows] and len(rows) == 6
    assert ["Ravi Kumar", "in both", "Bill No: RK_11 -> RK_12; Hours: 160 -> 168"] in rows
    assert all(r.src for r in work.ws.iter_rows("compared"))
    assert "None" not in out and work.run("compare", {"left": "compared", "right": b, "by": "Worker Name"}).startswith("Compared by")
    assert "find the two files first" in work.run("compare", {"left": "the march one", "right": b})


# ------------------------------------------------------------------------------------------------ a count
def test_a_count_says_what_its_emails_are(conn):
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    said = box.run(askagent._normal({"step": "count", "query": "reminder"}))
    assert "Total: 16 emails." in said and "3 are replies or forwards (Re:, Fw:); of the other 13, 0 were sent by our side and 13 by others" in said
    assert "9  Reminder: invoice 708 is due" in said and "4  New invoice 803" in said


# ------------------------------------------------------------------------------------------------ one row
def _asked(conn, said):
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    box.said = said
    return box, box.run(askagent._normal({"step": "search", "query": "inez tanaka"}))


def test_what_was_asked_is_read_off_the_row_that_holds_most_of_it(conn):
    for said in ("inez tanaka partner bill rte n strt date", "What are the partner, the bill rate and the start date of Inez Tanaka?"):
        box, out = _asked(conn, said)
        assert "read by the app from the row that holds most of them: Partner: Contoso; Bill Rate: 75; Start Date: 02/19/2024" in out
        assert "Elsewhere: Bill Rate: 8 (@" in out and box.read_out.settled
        assert "answer with the values the app read out" in " ".join(box.app) and "never one alone" not in " ".join(box.app)


def test_what_the_row_lacks_is_told_from_the_other_rows(conn):
    """The row that holds most has no share: never left out, which reads as "none on file"."""
    box, out = _asked(conn, "inez tanaka partner, start date and share")
    assert "Partner: Contoso; Start Date: 02/19/2024 (@" in out and "not in that row, as other rows give it: Share: 8 (@" in out
    assert "not in that row" not in _asked(conn, "inez tanaka partner, bill rate and start date")[1]


def test_two_values_that_nothing_settles_are_both_told(conn):
    box, out = _asked(conn, "inez tanaka bill rate")
    assert "hold more than one value: Bill Rate: " in out and "never one alone" in " ".join(box.app) and box.read_out is None


@pytest.mark.parametrize("said", ["inez tanaka bill rate and start date in may 2023", "inez tanaka bill rate and start date last month",
                                  "why did inez tanaka complain about the partner", "inez tanaka"])
def test_a_row_is_not_read_out_for_a_period_or_for_what_no_column_names(conn, said):
    box, out = _asked(conn, said)
    assert "The columns the question names" not in out and box.read_out is None


def test_an_answer_with_another_rows_value_is_seen(conn):
    told = _asked(conn, "inez tanaka partner, bill rate and start date")[0].read_out
    off = lambda t: askagent.other_than_read(t, told)  # noqa: E731
    assert [x.split(" (")[0] for x in off("Contoso, $8.00 an hour, from 2024-02-19.")] == ["Bill Rate: 75, not 8"]
    for fine in ("Contoso, $75 an hour, from 19 Feb 2024.", "Her rate is $75 (a sheet of shares says 8).", "Nothing is said.", "Row 8.5"):
        assert off(fine) == [], fine
    assert askagent.other_than_read("8", None) == []


def _loop(conn, *answers):
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    said = "inez tanaka partner, bill rate and start date"
    i = conn.execute("SELECT id FROM items WHERE subject = 'Jobs'").fetchone()[0]
    prov = ScriptedProvider([chat_result({"step": "answer", "answer": a.replace("#", f"#{i}")}) for a in answers])
    final = askagent.run(prov.chat, box, question=said, steps=[], head_text=askagent.head(said, date(2024, 8, 1), "", {}),
                         save=lambda s: None, label=lambda s: None, checkpoint=lambda: None)
    return final, prov.requests


def test_the_ai_is_told_once_and_only_the_value_is_put_right(conn, monkeypatch):
    monkeypatch.setattr(askagent, "_came_later", lambda *_a: [])        # another check, with tests of its own
    wrong, right = "Contoso, 8 an hour, 02/19/2024 [#].", "Contoso, 75 an hour, 02/19/2024 [#]."      # the sheet gives no currency
    final, reqs = _loop(conn, wrong, right)
    said = reqs[-1].turns[-1]["content"] if reqs[-1].turns else reqs[-1].user
    assert "75 an hour" in final.text and "Bill Rate: 75, not 8" in said and "change nothing else" in said and reqs[-1].tool_choice == "none"
    assert ", 8 an hour" in _loop(conn, wrong, wrong)[0].text        # what it keeps to is its answer
    n = len(reqs)
    assert len(_loop(conn, right)[1]) == n - 1              # a right answer costs nothing more
