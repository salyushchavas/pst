"""Values and lists compared exactly: nothing lost between two versions of a sheet, no list cut in silence, no number that only looks
like another taken for it, no two people made one, and no answer known to be wrong shown as if it were checked. Made-up data."""
from __future__ import annotations

import json
from datetime import date

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from fake_ai import ScriptedProvider, chat_result
from pstviewer import askagent, comparing, indexdb, rowfind, values

pytestmark = pytest.mark.agent

DANA, OMAR = ("Dana Whitfield", "dana@northwind.test"), ("Omar Haddad", "omar@contoso.test")
JOBS = ["Worker Name", "Partner", "Bill Rate", "Start Date", "Status"]


def _side(name, header, rows):
    return comparing.side_of_result(name, header, [(r, "") for r in rows])


def _told(left, right, by=""):
    return comparing.told(comparing.compare(left, right, by), str)


# ------------------------------------------------------------------------------------------------ A. the same headings, another value
@pytest.fixture(scope="module")
def versions(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("versions") / "mb")
    for day, name, rate, status, more in (("2024-02-02", "jobs_feb.xlsx", "70", "Active", "61"), ("2024-06-02", "jobs_jun.xlsx", "75", "Inactive", "64")):
        mb.mail(name[:-5], "Attached.", sender=DANA, date=f"{day}T10:00:00Z", files=[(name, "xlsx", xlsx(sheet("Jobs", [
            JOBS, ["Inez Tanaka", "Contoso", rate, "02/19/2024", status], ["Arjun Mehta", "Bluepeak", more, "03/25/2024", "Active"]])))])
    for month, hours in (("04", "160"), ("05", "152")):
        mb.mail(f"Hours {month}", "Attached.", sender=DANA, date=f"2024-{month}-28T10:00:00Z", files=[(f"hours_{month}.xlsx", "xlsx", xlsx(
            sheet("Main", [["Worker Name", "Period Start", "Hours"], ["Lena Moreau", f"2024-{month}-01", hours], ["Kenji Sato", f"2024-{month}-01", "8"]])))])
    return mb.build()


def _search(session, said, query):
    conn = indexdb.open_mail(session)
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    box.said = said
    out = box.run(askagent._normal({"step": "search", "query": query}))
    conn.close()
    return box, out


def test_two_versions_of_one_sheet_show_both_values(versions):
    _box, out = _search(versions, "inez tanaka", "inez tanaka")
    assert "Bill Rate" in out and "75" in out and "70" in out                         # the older list's rate is not lost
    differ = out[out.index("What is not the same"):]
    assert "Active" in differ and "Inactive" in differ and "2024-02-02" in differ     # and where, and of when, each one is


def test_the_newest_version_is_read_out_and_the_older_one_told(versions):
    box, out = _search(versions, "inez tanaka partner, bill rate and start date", "inez tanaka")
    assert "Bill Rate: 75" in out and box.read_out is not None and box.read_out.settled
    assert "an older version" in out and "Bill Rate: 70" in out


def test_two_months_of_one_sheet_are_two_entries_not_a_correction(versions):
    box, out = _search(versions, "lena moreau hours", "lena moreau")
    assert "160" in out and "152" in out and "more than one value" in out and box.read_out is None


@pytest.mark.parametrize("a, b", [("Active", "Inactive"), ("Paid", "Not Paid"), ("Approved", "Unapproved"), ("Paid", "Partially Paid"),
                                  ("£30", "$30"), ("$75/hr", "$75/yr"), ("$75/hour", "$75/year"), ("00123", "123"), ("INV-1-23", "INV-12-3"),
                                  ("1.5 hrs", "15 hrs"), ("12345678901234567", "12345678901234568"), ("-5", "5"), ("(1,200)", "1,200"),
                                  ("5%", "5"), ("C++", "C"), ("A+", "A-"), ("2024-03-04", "2024-04-03"), ("", "0"), ("#REF!", ""),
                                  ("Ravi K. Kumar", "Ravi S. Kumar"), ("10 days", "10 weeks"), ("Contoso East", "Contoso West")])
def test_different_values_are_never_taken_for_one(a, b):
    assert values.compare(a, b) == values.compare(b, a) == "other"
    assert not rowfind._same(a, b)


@pytest.mark.parametrize("a, b, how", [("60", "60.00", "same"), ("$1,200.50", "$1200.5", "same"), ("03/04/2024", "2024-03-04", "same"), ("$30", "30", "form"),
                                       ("ravi kumar", "Ravi Kumar", "same"), ("Contoso, Inc.", "Contoso Inc", "same"), ("$75/hr", "$75 per hour", "same"),
                                       ("$75/hr", "$75", "form"), ("5%", "0.05", "form"), ("Kumar, Ravi", "Ravi Kumar", "form"), ("USD 40", "$40", "same"),
                                       ("00123", "00123", "same"), ("", "", "same"), ("8 hrs", "8 hours", "same")])
def test_one_value_written_two_ways_is_one(a, b, how):
    assert values.compare(a, b) == values.compare(b, a) == how


# ------------------------------------------------------------------------------------------------ B. every row
def test_a_long_list_is_compared_whole(monkeypatch):
    """100,000 against 100,001 said "none" for the one that is new."""
    n = 120_001
    left = _side("a", ["Order No", "Amount"], ([f"SO-{k:07d}", "5"] for k in range(n - 1)))
    right = _side("b", ["Order No", "Amount"], ([f"SO-{k:07d}", "5" if k != 110_007 else "6"] for k in range(n)))
    c = comparing.compare(left, right, "Order No")
    said = comparing.told(c, str)
    assert len(c.only_right) == 1 and f"SO-{n - 1:07d}" in said and "SO-0110007: 5 -> 6" in said and "120,000 different in 120,000 rows" in said
    assert len(list(comparing.rows(c)[1])) == n


def test_the_sheet_is_chosen_before_its_rows_are_read(tmp_path):
    """The rows of a first sheet used up the limit, and the sheet that was asked for came out short."""
    mb = Mailbox(tmp_path / "mb")
    long = [["Order No", "Amount"], *([f"A-{k}", "1"] for k in range(700))]
    mb.mail("Orders", "Attached.", sender=DANA, files=[("orders.xlsx", "xlsx", xlsx(
        sheet("Old", long), sheet("New", [["Order No", "Amount"], *([f"B-{k}", "1"] for k in range(30))])))])
    conn = indexdb.open_mail(mb.build())
    side = comparing.side_of_file(conn, "orders.xlsx / New")
    c = comparing.compare(side, comparing.side_of_file(conn, "orders.xlsx / Old"), "Order No")
    assert len(c.only_left) == 30 and len(c.only_right) == 700
    conn.close()


# ------------------------------------------------------------------------------------------------ C, D. numbers that name something, currencies, units
def test_long_numbers_and_leading_zeros_stay_what_they_are():
    head = ["Account", "Badge", "Amount"]
    said = _told(_side("a", head, [["12345678901234567", "00412", "5"], ["98765432109876543", "00500", "5"]]),
                 _side("b", head, [["12345678901234568", "00412", "5"], ["98765432109876543", "500", "5"]]), "Account")
    assert "Only in a: 1: 12345678901234567" in said and "Only in b: 1: 12345678901234568" in said and "In both: 1" in said
    assert "Badge: 1 of 1 (98765432109876543: 00500 -> 500)" in said


def test_a_currency_and_a_unit_are_part_of_the_value():
    head = ["Worker Name", "Rate", "Fee"]
    said = _told(_side("a", head, [["Ravi Kumar", "$75/hour", "$30"], ["Lena Moreau", "$40/hour", "$12"]]),
                 _side("b", head, [["Ravi Kumar", "$75/year", "£30"], ["Lena Moreau", "$40 per hour", "12"]]))
    assert "Rate: 1 of 2 (Ravi Kumar: $75/hour -> $75/year)" in said and "Fee: 1 of 2 (Ravi Kumar: $30 -> £30)" in said
    assert "written another way" in said and "Fee: 1" in said                      # "$12" and "12": said, not called a change


# ------------------------------------------------------------------------------------------------ E. what is missing
def test_blank_cells_missing_columns_and_unreadable_cells_are_told_apart():
    a = _side("a", ["Worker Name", "Email", "Phone", "Site"], [["Ravi Kumar", "ravi@northwind.test", "", "Oslo"], ["Lena Moreau", "lena@northwind.test", "555", "Oslo"],
                                                               ["", "", "7", "Oslo"]])
    b = _side("b", ["Worker Name", "Email", "Phone", "Team"], [["Ravi Kumar", "", "555", "Red"], ["Lena Moreau", "", "#REF!", "Red"]])
    said = _told(a, b, "Worker Name")
    assert "Email: 2 of 2" in said and "ravi@northwind.test -> (blank)" in said         # every one of them blank now: not "no such column"
    assert "Ravi Kumar: (blank) -> 555" in said and "Lena Moreau: 555 -> #REF! (unreadable)" in said
    assert "Columns only in a: Site" in said and "Columns only in b: Team" in said
    assert "1 row of a has nothing in this column" in said


# ------------------------------------------------------------------------------------------------ F. who is who
def test_two_people_of_one_name_are_not_made_one_in_silence():
    head = ["Worker Name", "Email", "Project"]
    said = _told(_side("a", head, [["Ravi Kumar", "ravi.k@northwind.test", "Alpha"], ["Ravi Kumar", "ravi.kumar@contoso.test", "Beta"], ["Lena Moreau", "lena@northwind.test", "Alpha"],
                                   ["Lena Moreau", "lena@northwind.test", "Beta"]]),
                 _side("b", head, [["Ravi Kumar", "ravi.k@northwind.test", "Alpha"], ["Lena Moreau", "lena@northwind.test", "Alpha"]]), "Worker Name")
    assert "may be different people or things under one name" in said and "ravi.k@northwind.test" in said and "ravi.kumar@contoso.test" in said
    assert "Lena Moreau (" not in said.split("under one name")[1].split("\n")[0]        # one person on two projects: one email


def test_a_number_of_ones_own_tells_two_of_one_name_apart_and_hours_do_not():
    head = ["Worker Name", "Badge", "Hours", "Account"]
    a = [["Ravi Kumar", "B-101", "176", "1234567890"], ["Ravi Kumar", "B-207", "160", "2234567890"], ["Lena Moreau", "B-103", "176", "3234567890"],
         ["Lena Moreau", "B-103", "8", "4234567890"], ["Omar Haddad", "B-104", "160", "5"], ["Omar Haddad", "B-104", "160", "5"], ["Priya Nair", "B-105", "176", "6"],
         ["Priya Nair", "B-105", "176", "6"], ["Kenji Sato", "B-106", "176", "7"], ["Kenji Sato", "B-106", "176", "7"]]
    said = _told(_side("a", head, a), _side("b", head, a[2:]), "Worker Name")
    line = said.split("under one name")[1].split("\n")[0]
    assert "Ravi Kumar (Badge B-101 / B-207; in a)" in line and "Lena" not in line and "Hours" not in line


def test_spellings_joined_are_told_and_middle_initials_kept_apart():
    head = ["Worker Name", "Rate"]
    c = comparing.compare(_side("a", head, [["Kumar, Ravi", "5"], ["Ravi K. Nair", "6"], ["Ravi S. Nair", "7"], ["Bob Smith", "1"]]),
                          _side("b", head, [["Ravi Kumar", "5"], ["Ravi K. Nair", "6"], ["Robert Smith", "1"]]))
    said = comparing.told(c, str)
    assert "Taken as one: Kumar, Ravi = Ravi Kumar" in said and "Only in a: 2: Ravi S. Nair; Bob Smith" in said and "Only in b: 1: Robert Smith" in said


# ------------------------------------------------------------------------------------------------ G. an answer known to be wrong
@pytest.fixture(scope="module")
def shares(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("shares") / "mb")
    mb.mail("Jobs", "Attached.", sender=DANA, date="2024-02-01T10:00:00Z", files=[("jobs.xlsx", "xlsx", xlsx(
        sheet("Jobs", [JOBS, ["Inez Tanaka", "Contoso", "75", "02/19/2024", "Active"], ["Arjun Mehta", "Bluepeak", "58", "03/25/2024", "Active"]]),
        sheet("Shares", [["Worker Name", "Bill Rate", "Share"], ["Inez Tanaka", "8", "8"]])))])
    return mb.build()


def _loop(session, *answers, said="inez tanaka partner, bill rate and start date"):
    conn = indexdb.open_mail(session)
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    prov = ScriptedProvider([chat_result({"step": "answer", "answer": a}) if isinstance(a, str) else a for a in answers])
    final = askagent.run(prov.chat, box, question=said, steps=[], head_text=askagent.head(said, date(2024, 8, 1), "", {}),
                         save=lambda s: None, label=lambda s: None, checkpoint=lambda: None)
    conn.close()
    return final, prov.requests


def test_an_answer_that_stays_wrong_is_not_shown_as_if_it_were_checked(shares):
    wrong = "Contoso, $8, 02/19/2024 [#1]."
    final, _ = _loop(shares, wrong, wrong)
    assert "$8" in final.text                                       # its words stay its own
    said = json.dumps(final.checks)
    assert "Bill Rate" in said and "75" in said and "jobs.xlsx" in said           # and what the data says is told under them
    assert not _loop(shares, wrong, "Contoso, $75, 02/19/2024 [#1].")[0].checks.get("unsettled")


def test_a_correction_that_loses_right_facts_is_not_taken(shares):
    wrong = "Partner Contoso, bill rate $8, started 02/19/2024 [#1]."
    final, _ = _loop(shares, wrong, "The bill rate is $75.")
    assert "Contoso" in final.text and "02/19/2024" in final.text and "75" in json.dumps(final.checks.get("unsettled"))
