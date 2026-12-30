"""What the conversations of 2026-12-25 got wrong with the truth in the mailbox: payments that came in after a list was sent, reminders
counted for two customers, a long conversation opened email by email, and a phone number nobody has. Made-up mailboxes, no AI, no cost."""
from __future__ import annotations

import re
import sqlite3

import pytest

from pstviewer import askagent

from collect_mailbox import Mailbox, sheet, xlsx
from test_ask_conversation import ASKED, Cites, _sql, mailbox  # noqa: F401
from test_ask_lookups_tell_all import RHEA, _box
from test_table_checks import _ask, paid  # noqa: F401

pytestmark = pytest.mark.agent
US = ("Dana Whitfield", "dana@fabrikam.test")
PLEDGES = [["Donor", "Pledged", "Paid", "Status"], ["Ravi Kumar", 2500, 0, "Open"], ["Lena Moreau", 1000, 1000, "Paid"], ["Omar Haddad", 600, 0, "Open"],
           ["Blue Lantern Bakery", 750, 0, "Open"], ["Total", 4850, 1000]]


@pytest.fixture
def pledges(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Gala money from Ravi Kumar", "$5.00 from Ravi Kumar arrived for the gala.", sender=US, date="2025-04-01T10:00:00Z")
    mb.mail("Gala pledges", "What people pledged.", sender=US, date="2025-05-12T10:00:00Z", files=[("Gala pledges.xlsx", "xlsx", xlsx(sheet("Pledges", PLEDGES)))])
    mb.mail("Money", "$1,000.00 from Ravi Kumar arrived today for the gala pledge.", sender=US, date="2025-06-03T10:00:00Z")
    mb.mail("Money", "$700.00 from Ravi Kumar arrived today for the gala pledge.", sender=US, date="2025-09-02T10:00:00Z")
    mb.mail("My promise", "I have lost my job and cannot keep what I promised at the gala.\n\nOmar Haddad", sender=("Omar Haddad", "omar@mail.test"), date="2025-08-11T10:00:00Z")
    mb.mail("Lunch", "Ravi Kumar is coming on Friday, too.", sender=US, date="2025-09-03T10:00:00Z")
    return mb


def test_what_came_in_after_a_list_of_names_is_shown_under_it(pledges, tmp_path):
    box = _box(pledges, tmp_path, "how much of it came in")
    said = box.run({"tool": "read_file", "ids": [1]})
    newer = next(x for x in said.split("\n") if x.startswith("Newer emails"))
    assert '2025-06-03 "Money" (Ravi Kumar, says "$1,000.00 from Ravi Kumar arrived today' in newer and "$700.00" in newer and "lost my job" in newer
    assert "$5.00" not in newer and "Lunch" not in newer            # older than the list; and of the same person, but not of what the list is about
    assert any("changed by the newer emails" in x for x in box.app)
    for item in re.findall(r"#(\d+) 2025", newer):
        assert int(item) in box.ids                                  # each may be opened and cited


def test_so_are_they_under_a_query_over_that_list_once(pledges, tmp_path, paid):  # noqa: F811
    root = pledges.build()
    total = "SELECT sum(num(cell(cells, header, 'Paid'))) AS paid FROM sheet_records WHERE file_name = 'Gala pledges.xlsx' AND cell(cells, header, 'Donor') <> 'Total'"
    rows = "SELECT cell(cells, header, 'Donor') AS donor, _src FROM sheet_records"
    prov = Cites(_sql(total, "paid"), _sql(rows, "donors"), {"content": "$2,700 [#?]."})
    _ask(root, "how much of the pledges came in", prov)
    assert prov.requests[1].user.count("Newer emails name things") == 1 and "$700.00 from Ravi Kumar" in prov.requests[1].user
    assert prov.requests[2].user.count("Newer emails name things") == 1             # not said again for the next query


def test_the_names_of_a_list():
    text = "[Sheet: A]\nDay | Who | Hours\n2025-01-02 | Ravi Kumar | 4\n2025-01-03 | Ravi Kumar | 5\n2025-01-04 | Ravi Kumar | 5\n2025-01-05 | Dana Whitfield | 5\n"
    assert askagent._names_in(text) == []                            # one person's hours, not a list of names
    text = "[Sheet: A]\nNo | Name | State\n1 | Kumar, Ravi | On leave\n2 | Dana Whitfield | Working\nTotal | 2 | \n"
    assert [n for n, _ in askagent._names_in(text)] == ["Kumar, Ravi", "Dana Whitfield"]
    assert askagent._names_in("Dear Ravi Kumar,\nthank you | see you") == []
    assert {"pledg", "gala"} <= askagent._topic("Gala pledges May") and "may" not in askagent._topic("Gala pledges May")


def test_a_small_count_shows_whom_its_emails_went_to(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    for k, to in enumerate([RHEA, ("Omar Haddad", "omar@contoso.test"), RHEA]):
        mb.mail("Reminder: invoice", "It is still open.", sender=US, to=[to], date=f"2025-06-0{k + 1}T10:00:00Z")
    for k in range(12):
        mb.mail("Lunch", "Pizza?", sender=US, date=f"2025-07-{k + 10}T10:00:00Z")
    box = _box(mb, tmp_path, "how many reminders did we send rhea")
    said = box.run({"tool": "count", "query": "subject:reminder"})
    assert said.startswith("Total: 3 emails") and said.count("To: Rhea Castellan") == 2 and said.count("To: Omar Haddad") == 1
    assert {1, 2, 3} <= box.ids
    assert "They are" not in box.run({"tool": "count", "query": "subject:lunch"})
    assert "They are" not in box.run({"tool": "count", "query": "subject:reminder", "group_by": "sender"})
    box.size = askagent.sizes(False, 8_000, 1_000)
    assert "They are" not in box.run({"tool": "count", "query": "subject:reminder"})


def test_a_long_conversation_opened_one_by_one_is_told_to_be_taken_whole(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    for k in range(12):
        mb.mail("RE: Damp" if k else "Damp", f"Email number {k}.", sender=US if k % 2 else RHEA, to=[RHEA if k % 2 else US], date=f"2025-06-{k + 10}T10:00:00Z", thread="t:damp")
    box = _box(mb, tmp_path, "what happened with the damp")
    box.run({"tool": "search", "query": "damp"})
    told = []
    for i in (3, 5, 7):
        box.run({"tool": "read", "ids": [i]})
        told.append(any("opened email by email" in x for x in box.app))
    assert told == [False, True, False]


# ------------------------------------------------------------------------------------------------ a contact nobody wrote
def test_a_phone_number_or_address_nobody_wrote_is_found_and_nothing_else():
    seen = ["Call me: +1 (202) 555-0142 or 020 7946 0958. dana@fabrikam.test", "Batch 482900173355610294, paid 40 000 and 22 000 on 2025-06-01"]
    text = ("Best regards, Dana, +44 20 1234 5678, dana.w@fabrikam.test\nor (202) 555 0142, 0207 946 0958, Dana@fabrikam.test\n"
            "batch 482900173355610294, 2025-06-01 2025-07-01, 40 000 22 000, bills 25-039 and 25-046, $1,200.50 900.25")
    assert askagent.contacts_not_in(text, seen) == ["+44 20 1234 5678", "dana.w@fabrikam.test"]
    assert askagent.contacts_not_in("", seen) == [] and askagent.contacts_not_in("Ref 2025-000412-77", seen) == []


def test_a_draft_signed_with_a_made_up_phone_number_is_put_right_once(mailbox, paid, monkeypatch):  # noqa: F811
    monkeypatch.setattr(askagent, "_came_later", lambda *_a: [])        # another check, with tests of its own
    draft = "Dear Ravi,\n\nplease pay invoice 2207, $900 [#?].\n\nDana Whitfield\n+44 20 1234 5678"
    prov = Cites(ASKED, {"content": draft}, {"content": draft}, {"content": draft.replace("+44 20 1234 5678", "[phone]")})
    _, a = _ask(mailbox, "draft a mail to ravi asking for the payment of 2207", prov)
    assert any("Nothing read or said gives +44 20 1234 5678" in r.user for r in prov.requests)
    assert "1234" not in a["text"] and "$900" in a["text"] and not a["checks"].get("contacts_not_in_results")
    # it stays: the answer is shown as written, and the user is told
    _, a = _ask(mailbox, "draft a mail to ravi asking for the payment of 2207", Cites(ASKED, {"content": draft}))
    assert "+44 20 1234 5678" in a["text"] and a["checks"]["contacts_not_in_results"] == ["+44 20 1234 5678"]
    # the user's own number is theirs
    prov = Cites(ASKED, {"content": draft})
    _, a = _ask(mailbox, "draft a mail to ravi asking for the payment of 2207, my phone is +44 20 1234 5678", prov)
    assert not a["checks"].get("contacts_not_in_results") and not any("Nothing read or said gives" in r.user for r in prov.requests)


STARTS = [["No", "State", "Start", "Paid by", "Skills", "Consultant"], [1, "Working", "2025-05-05", "Northwind", "Java", "Ravi Kumar"], [2, "Working", "2025-06-02", "Contoso", "Payroll", "Lena Moreau"],
          [3, "Working", "2025-06-09", "Northwind", "Testing", "Omar Haddad"], [4, "Working", "2025-06-16", "Bluepeak", "Testing", "Kenji Sato"]]


@pytest.mark.parametrize("tracker, resume", [(0, 0), (1, 0), (1, 1)])
def test_who_came_after_a_list_in_the_same_form_is_named_under_it(tmp_path, tracker, resume):
    """Starts are confirmed one by one, each by an email of one form. The one confirmed after the list was sent stands in no list, and nothing led to it: he was left out."""
    mb = Mailbox(tmp_path / "mb")
    told = "A start of a consultant is confirmed: "
    mb.mail("START CONFIRMED ---- PRIYA NAIR", told + "Priya Nair, long ago.", sender=US, date="2025-04-01T10:00:00Z")
    mb.mail("Staff list June", "The list of June.", sender=US, date="2025-06-10T10:00:00Z", files=[("Staff.xlsx", "xlsx", xlsx(sheet("June 2025", STARTS)))])
    for who, day in (("OMAR HADDAD", 20), ("ARJUN MEHTA", 21), ("KENJI SATO", 22)):
        mb.mail(f"START CONFIRMED ---- {who}", told + who.title() + ", working with Bluepeak.", sender=US, date=f"2025-06-{day}T10:00:00Z")
    mb.mail("Re: START CONFIRMED ---- ARJUN MEHTA", "Thank you.", sender=RHEA, date="2025-06-21T09:00:00Z")
    mb.mail("Start of the summer party confirmed", "At six.", sender=US, date="2025-06-23T10:00:00Z")
    box = _box(mb, tmp_path, "who started in june")
    with sqlite3.connect(tmp_path / "mb" / "index" / "index.db") as db:
        db.execute("UPDATE att_text SET is_tracker = ?, is_resume = ?", (tracker, resume))
    said = box.run({"tool": "read_file", "ids": [1]})
    newer = next(x for x in said.split("\n") if x.startswith("Newer emails"))
    first, others = newer.split("and of the same form, about whom or what does not stand in the file: ")
    assert "OMAR HADDAD" in first and "KENJI SATO" in first and "ARJUN" not in first
    assert others.count("ARJUN MEHTA") == 1 and "PRIYA" not in newer and "summer" not in newer
    assert int(re.search(r"#(\d+)", others)[1]) in box.ids


def test_one_email_of_a_form_is_no_form(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Staff list June", "The list of June.", sender=US, date="2025-06-10T10:00:00Z", files=[("Staff.xlsx", "xlsx", xlsx(sheet("June 2025", STARTS)))])
    mb.mail("Lunch with Omar Haddad", "Working lunch, java too.", sender=US, date="2025-06-20T10:00:00Z")
    mb.mail("Lunch with Arjun Mehta", "Working lunch, java too.", sender=US, date="2025-06-21T10:00:00Z")
    said = _box(mb, tmp_path, "who started in june").run({"tool": "read_file", "ids": [1]})
    assert "Omar Haddad" in said.partition("Newer emails")[2] and "of the same form" not in said
