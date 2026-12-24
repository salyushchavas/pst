"""When two rows are one record of one list at two times, and when they are not: another list with the same headings may hold another
person of that name, two sheets of one file are never versions of each other, and a list is as old as the day it first came, not as
the last email that forwarded it. Made-up data."""
from __future__ import annotations

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import indexdb, rowfind

HEAD = ["Name", "Client", "Email", "Bill Rate"]


def _box(tmp_path, *files):
    """A mailbox of (file name, the days it was sent, *sheets)."""
    mb = Mailbox(tmp_path / "mb")
    sent = sorted((day, name, tabs) for name, days, *tabs in files for day in days)
    made = {name: xlsx(*tabs) for _d, name, tabs in sent}
    for day, name, _tabs in sent:
        mb.mail("List", "Attached.", date=f"{day}T10:00:00Z", files=[(name, "xlsx", made[name])])
    return indexdb.open_mail(mb.build())


def _find(conn, *words, asked=()):
    found = rowfind.find(conn, list(words), asked=list(asked))
    said = "\n".join([*rowfind.lines(found, str, lambda d: d), *rowfind.differences(found, str)])
    return found, rowfind.read_out(found, list(words), list(asked)), said


def test_another_list_with_the_same_headings_is_no_older_version(tmp_path):
    conn = _box(tmp_path, ("Dallas_Team.xlsx", ["2024-04-02"], sheet("Main", [HEAD, ["Ravi Kumar", "Fabrikam", "", 52], ["Omar Haddad", "Fabrikam", "", 50],
                                                                              ["Kenji Sato", "Fabrikam", "", 49]])),
                ("Chicago_Team.xlsx", ["2024-05-02"], sheet("Main", [HEAD, ["Ravi Kumar", "Contoso", "", 88], ["Lena Moreau", "Contoso", "", 80],
                                                                     ["Priya Nair", "Contoso", "", 81]])))
    found, told, said = _find(conn, "ravi", "kumar", asked=["ravi", "kumar", "bill", "rate"])
    assert [how for _r, how in found[0].before] == ["other"]
    assert "older version" not in said and "another row with this name; it may be another person" in said
    assert not told.settled and not told.older and [v for _n, v, _r in told.others] == ["52"]
    conn.close()


def test_two_sheets_of_one_file_are_never_versions(tmp_path):
    rows = lambda rate, more: [HEAD, ["Ravi Kumar", "Contoso", "", rate], *more]  # noqa: E731
    same = [["Lena Moreau", "Contoso", "", 80], ["Priya Nair", "Contoso", "", 81]]
    conn = _box(tmp_path, ("Teams.xlsx", ["2024-05-02"], sheet("One", rows(88, same)), sheet("Two", rows(52, same))))
    found, _told, said = _find(conn, "ravi", "kumar")
    assert [how for _r, how in found[0].before] == ["other"] and "older version" not in said
    conn.close()


ROSTER = [["Lena Moreau", "Contoso", "lena@contoso.test", 80], ["Priya Nair", "Fabrikam", "priya@fabrikam.test", 81]]


def test_the_newest_list_is_the_one_that_came_last_not_the_one_forwarded_last(tmp_path):
    ravi = lambda rate: [HEAD, ["Ravi Kumar", "Contoso", "ravi@contoso.test", rate], *ROSTER]  # noqa: E731
    conn = _box(tmp_path, ("Roster_Jan.xlsx", ["2024-01-31", "2024-06-10"], sheet("Roster", ravi(60))),
                ("Roster_May.xlsx", ["2024-05-31"], sheet("Roster", ravi(75))))
    found, told, said = _find(conn, "ravi", "kumar", asked=["ravi", "bill", "rate"])
    assert (found[0].file, found[0].date[:10]) == ("Roster_May.xlsx", "2024-05-31")
    assert told.settled and [v for _n, v in told.taken] == ["75"]
    assert [(v, r.date[:10]) for _n, v, r in told.older] == [("60", "2024-01-31")]
    assert "2024-01-31, an older version of that list" in said
    # the email shown for the older one is the one of that day
    assert conn.execute("SELECT substr(date, 1, 10) FROM items WHERE id = ?", (told.older[0][2].item,)).fetchone()[0] == "2024-01-31"
    conn.close()


@pytest.mark.parametrize("head, a, b", [
    (HEAD, ["Ravi Kumar", "Contoso", "ravi@contoso.test", 60], ["Ravi Kumar", "Contoso", "ravi.k@bluepeak.test", 75]),
    (["Name", "Client", "Phone", "Bill Rate"], ["Ravi Kumar", "Contoso", "(214) 555-0142", 60], ["Ravi Kumar", "Contoso", "(312) 555-0177", 75]),
    (["Name", "Client", "Employee ID", "Bill Rate"], ["Ravi Kumar", "Contoso", "E-1041", 60], ["Ravi Kumar", "Contoso", "E-2077", 75])])
def test_another_address_phone_or_number_in_the_row_is_another_record(tmp_path, head, a, b):
    more = [["Lena Moreau", "Contoso", "", 80], ["Priya Nair", "Fabrikam", "", 81]]
    conn = _box(tmp_path, ("Roster_Jan.xlsx", ["2024-01-31"], sheet("Roster", [head, a, *more])),
                ("Roster_May.xlsx", ["2024-05-31"], sheet("Roster", [head, b, *more])))
    found, told, said = _find(conn, "ravi", "kumar", asked=["ravi", "bill", "rate"])
    assert [how for _r, how in found[0].before] == ["other"] and "it may be another person" in said
    assert not told.settled
    conn.close()


def test_a_list_of_one_row_is_a_version_when_the_row_says_who_it_is(tmp_path):
    head = ["Name", "Email", "Bill Rate"]
    conn = _box(tmp_path, ("A.xlsx", ["2024-01-31"], sheet("S", [head, ["Ravi Kumar", "ravi@contoso.test", 60]])),
                ("B.xlsx", ["2024-05-31"], sheet("S", [head, ["Ravi Kumar", "ravi@contoso.test", 75]])))
    found, told, _said = _find(conn, "ravi", "kumar", asked=["ravi", "bill", "rate"])
    assert [how for _r, how in found[0].before] == ["version"] and told.settled
    conn.close()


def test_lists_of_other_sheets_and_of_other_months_are_no_versions(tmp_path):
    """The same people under "Active" and under "Closed", or in "May 2024" and "June 2024": two states, or two months, not one list."""
    rows = lambda rate: [HEAD, ["Ravi Kumar", "Contoso", "", rate], *ROSTER]  # noqa: E731
    conn = _box(tmp_path, ("A.xlsx", ["2024-01-31"], sheet("Closed", rows(60))), ("B.xlsx", ["2024-05-31"], sheet("Active", rows(75))))
    assert [how for _r, how in _find(conn, "ravi", "kumar")[0][0].before] == ["other"]
    conn.close()
    (tmp_path / "two").mkdir()
    conn = _box(tmp_path / "two", ("A.xlsx", ["2024-05-31"], sheet("May 2024", rows(60))), ("B.xlsx", ["2024-06-30"], sheet("June 2024", rows(75))))
    assert [how for _r, how in _find(conn, "ravi", "kumar")[0][0].before] == ["entry"]
    conn.close()
