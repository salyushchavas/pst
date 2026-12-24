"""What a RESULT says of its own source: the day a quoted passage was written, that a file's day is no month of its rows, that a
list whose reading ended early is not whole. Made-up mailbox, scripted AI, no cost."""
from __future__ import annotations

from datetime import date

import pytest

from pstviewer import askagent, askexport, askwork, indexdb, mask, textutil, workspace
from pstviewer.aitypes import QuotaExhausted

from collect_mailbox import FakeAI, Mailbox, sheet, xlsx

RHEA, OMAR = ("Rhea Castellan", "rhea@northwind.test"), ("Omar Haddad", "omar@fabrikam.test")


@pytest.mark.parametrize("quoted,day", [
    ("From: Priya Nair\nSent: Tuesday, October 28, 2025 9:57 AM\nTo: Omar\nSubject: x\n\nThe balance is open", "2025-10-28"),
    ("From: Priya Nair\nDate: 28 Oct 2025 09:57\nThe balance is open", "2025-10-28"),
    ("On Mon, Aug 12, 2024 at 2:19 PM Priya Nair <p@x.test> wrote:\n> The balance is open", "2024-08-12"),
    ("From: P\nSent: 2025-10-28 09:57\nThe balance is open", "2025-10-28"),
    ("From: P\nSent: 03/04/2025 09:57\nThe balance is open", ""),                       # reads two ways
    ("-----Original Message-----\nThe balance is open", ""),
    ("From: P\nSent: May 6, 2026\nLater words\nFrom: Q\nSent: October 28, 2025\nThe balance is open", "2025-10-28"),      # the nearest above
])
def test_the_day_of_a_quoted_passage(quoted, day):
    assert textutil.quoted_day(quoted, quoted.index("The balance")) == day


@pytest.fixture
def box(tmp_path):
    """A balance quoted much later, and two months' rosters sent long after."""
    root = tmp_path / "mb"
    mb = Mailbox(root)
    old = "\n\nFrom: Rhea Castellan\nSent: Tuesday, October 14, 2025 9:00 AM\nTo: Omar Haddad\nSubject: Open items\n\nInvoice 9031 of Lena Moreau, 7,310.00, is still open."
    mb.mail("RE: Open items", "Please see the items of the others below." + old, sender=RHEA, date="2026-02-19T10:00:00Z")
    head = ["Consultant", "Hours"]
    mb.mail("Rosters", "Both attached.", sender=OMAR, date="2026-09-16T10:00:00Z", files=[
        ("Roster_March'2026_Main.xlsx", "xlsx", xlsx(sheet("Main", [head, ["Lena Moreau", 160], ["Kenji Sato", 150]]))),
        ("Roster_April'2026_Main.xlsx", "xlsx", xlsx(sheet("Main", [head, ["Lena Moreau", 168], ["Arjun Mehta", 152]])))])
    mb.mail("Visitors", "Attached.", sender=OMAR, date="2026-03-05T10:00:00Z", files=[
        ("visitors.xlsx", "xlsx", xlsx(sheet("Feb'2026", [["Visitor", "Badge"], ["Priya Nair", 7]])))])
    for n in range(40):
        mb.mail(f"Follow up {n}", f"We asked Northwind about the payment of Person{chr(65 + n % 26)}{chr(97 + n // 26)} Moreau. " + "The work of that week is described here at length. " * 60,
                sender=RHEA, date=f"2026-01-{n % 28 + 1:02d}T10:00:00Z")
    root = mb.build()
    conn = indexdb.open_mail(root)
    b = askagent.Mailbox(conn, askagent.sizes(True, 100_000, 4_000))
    kept: dict = {}

    def work(call=None):
        b.work = askwork.AgentWork(session_dir=root, ask_dir=tmp_path / "ask", ask="b" * 16, chat="itsfrom001", conn=conn, masker=mask.Masker(), call=call,
                                   cpt=4.0, tz_min=0, today=date(2026, 12, 1), room_tokens=20_000, result_chars=20_000, get=lambda k, d=None: kept.get(k, d), put=kept.__setitem__)
        return b.work
    b.make_work = work
    work()
    return b


def test_a_quoted_balance_carries_its_own_day(box):
    said = box.run({"tool": "search", "query": "\"Lena Moreau\" 9031"})
    assert "2026-02-19" in said and "[quoted earlier text, of 2025-10-14]" in said


def test_a_month_taken_from_file_date_names_the_files_of_that_month(box):
    def notes(query: str) -> str:
        box.app = []
        box.run({"tool": "sql", "args": {"query": query}})
        return " ".join(x for x in box.app if "file_date is" in x)
    said = notes("SELECT DISTINCT sheet FROM sheet_records WHERE strftime('%Y-%m', file_date) = '2026-04'")          # keeps nothing
    assert "Roster_April'2026_Main.xlsx\" (emailed 2026-09-16)" in said and "March" not in said
    said = notes("SELECT DISTINCT sheet FROM sheet_records WHERE file_date LIKE '2026-03%'")                          # keeps another file's rows
    assert "Roster_March'2026_Main.xlsx" in said and "visitors" not in said
    said = notes("SELECT count(*) FROM sheet_records WHERE file_date >= '2026-04-01' AND file_date < '2026-05-01'")
    assert "April" in said and "March" not in said
    assert not notes("SELECT DISTINCT sheet FROM sheet_records WHERE file_date >= '2026-04-01'")                      # what came since a day
    assert not notes("SELECT DISTINCT sheet FROM sheet_records WHERE file_name LIKE '%April%2026%'")


def test_a_list_whose_reading_ended_early_says_so_itself(box):
    """ "Here are all the people", over 12 names from 10 of 733 emails: the AI had been told and did not say it."""
    class Ends(FakeAI):
        left = 2

        def __call__(self, req):
            if req.schema_name == "collect_records":
                self.left -= 1
                if self.left < 0:
                    raise QuotaExhausted("no more today")
            return super().__call__(req)
    work = box.make_work(Ends([{"Name": f"Person{chr(65 + n % 26)}{chr(97 + n // 26)} Moreau"} for n in range(40)]))
    box.app = []
    box.run({"tool": "collect", "args": {"what": "people we asked about", "fields": ["Name"], "match_on": ["Name"], "query": "payment", "scope": {"emails": True, "sheets": False, "exhaustive": True}}})
    name, block = next(iter(work.blocks["tables"].items()))
    assert block["unfinished"].startswith("This list is not complete: ") and " emails chosen for it were read." in block["unfinished"]
    assert block["total"] < 40
    box.app = []
    box.run({"tool": "sql", "args": {"query": f"SELECT count(*) AS n FROM {name}", "name": "how_many"}})
    assert any("not complete" in x for x in box.app)                                                                  # a total over it is no total
    assert work.answer_blocks("[[table:how_many]]")["tables"]["how_many"]["unfinished"] == block["unfinished"]


def test_a_list_read_to_its_end_says_nothing(box):
    work = box.make_work(FakeAI([{"Name": f"Person{chr(65 + n % 26)}{chr(97 + n // 26)} Moreau"} for n in range(40)]))
    box.run({"tool": "collect", "args": {"what": "people we asked about", "fields": ["Name"], "match_on": ["Name"], "query": "payment", "scope": {"emails": True, "sheets": False, "exhaustive": True}}})
    assert work.blocks["tables"] and not any(b.get("unfinished") for b in work.blocks["tables"].values())
