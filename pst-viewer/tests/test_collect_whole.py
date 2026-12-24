"""One row per person shows one of their events whole: never one company beside another's rate, the job that started last,
and the right day where a sheet swapped day and month. Made-up names only."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from pstviewer import collect

from collect_mailbox import FakeAI, Mailbox, sheet, xlsx
from test_collect_one_per import go, rows_of

FIELDS = ["Name", "Vendor", "Rate", "Start date", "Email"]
VENDORS = ["Northwind", "Contoso", "Fabrikam", "Bluepeak", "Tailspin", "Adatum", "Litware", "Proseware"]


def _d(day: str, sent: str = "2026-03-06", vendor: str = "Northwind", look: str = "") -> collect.Draft:
    d = collect.Draft(f"s:{day}{sent}{vendor}", "sheet", "t:a", {"Vendor": vendor, "Start date": day}, {}, ["s:a"], sent + "T10:00:00Z", 0)
    d.look = look
    return d


def _right(ms, elsewhere=(), about=None) -> str:
    ms = sorted(ms, key=lambda m: m.date, reverse=True)
    m, why = collect._right_day(about or ms, ms, list(elsewhere), "Start date")
    return (m.vals["Start date"] if m else "") + ("*" if why else "")


def test_a_day_is_the_newest_sources_unless_it_is_a_slip():
    assert _right([_d("2026-03-01", "2026-09-11"), _d("2026-02-20")]) == "2026-03-01"                  # an update: it stands
    # in December for a job a sheet of March already lists: day and month swapped, another row has them right
    assert _right([_d("2026-12-01", "2026-09-11"), _d("2026-12-01"), _d("2026-01-12", "2026-05-29")]) == "2026-01-12*"
    # both could be: the one just before the first row that lists it
    assert _right([_d("2025-02-09", "2026-01-05"), _d("2025-02-09", "2025-12-10"), _d("2025-09-02", "2025-09-10")]) == "2025-09-02*"
    assert _right([_d("2025-09-01", "2026-05-22"), _d("2025-01-09", "2025-10-10")]) == "2025-09-01"
    # the month the rows name in words; then the one written twice as often; else the newest
    assert _right([_d("2026-02-07", "2026-09-11"), _d("June", "2026-08-24"), _d("2026-07-02", "2026-08-24")]) == "2026-07-02*"
    assert _right([_d("2025-02-03", "2026-09-11"), *[_d("2025-03-02", f"2026-05-{n}") for n in (10, 11, 12)]]) == "2025-03-02*"
    assert _right([_d("2025-02-03", "2026-09-11"), _d("2025-03-02", "2026-05-10")]) == "2025-02-03"
    # the day of another event, copied beside this one
    other = [_d("2025-01-08", "2025-11-18", "Contoso")]
    assert _right([_d("2025-01-08", "2026-09-16"), _d("2026-03-20", "2026-08-27"), _d("2026-03-20", "2026-05-29")], other) == "2026-03-20*"
    assert _right([_d("2025-01-08", "2026-09-16"), _d("2026-03-20", "2026-08-27")], other) == "2025-01-08"     # one row alone: no proof
    assert _right([_d("2028-12-03", "2026-03-06")]) == "" and _right([_d("soon")]) == ""


def test_the_words_of_one_company_and_of_two():
    one = collect.one_party
    assert one("Bluepeak Tech", "Bluepeak Technologies LLC") and one("Northwind", "Northwind / Contoso") and one("IDX", "IDX Inc.")
    assert one("Contoso, lnc.", "CONTOSO INC") and one("Tail Spin", "Tailspin")
    assert not one("Contoso Software Corp", "Contoso Global Services") and not one("Northwind", "Fabrikam")


def _box(tmp_path: Path) -> Path:
    mb = Mailbox(tmp_path / "cb")
    # enough other people that a company is told from a status by its many values
    people = ["Kenji Sato", "Priya Nair", "Lena Moreau", "Dana Whitfield", "Arjun Mehta", "Rhea Castellan"]
    fill = [[p, VENDORS[k], str(60 + k), "2026-02-02"] for k, p in enumerate(people)]
    mb.mail("Consolidated", "attached", date="2026-04-01T10:00:00Z", files=[("c.xlsx", "xlsx", xlsx(sheet("C", [
        FIELDS, *fill,
        ["Omar Haddad", "Northwind", "70", "2025-12-17"], ["Omar Haddad", "Contoso", "72", "2026-03-18"],
        ["Ravi Kumar", "Fabrikam", "62", "2025-06-17"],
        ["Ines Tanaka", "Litware", "81", "2024-06-10"], ["Ines Tanaka", "Tailspin", "64", "2024-08-19"]])))])
    # the newest file still lists the job before; and a flat sum beside a job is not its rate
    mb.mail("Invoices", "attached", date="2026-09-16T10:00:00Z", files=[("i.xlsx", "xlsx", xlsx(sheet("I", [
        FIELDS, ["Omar Haddad", "Northwind", "70", "2025-12-17", "omar.h@mailbox.test"],
        ["Ines Tanaka", "Litware", "81", "2024-06-10"]])))])
    mb.mail("Consolidated again", "attached", date="2026-09-11T10:00:00Z", files=[("c2.xlsx", "xlsx", xlsx(sheet("C", [
        FIELDS, *fill, ["Omar Haddad", "Contoso", "72", "2026-03-18"], ["Ravi Kumar", "Adatum", "66", "2025-05-02"]])))])
    mb.mail("Bonus", "attached", date="2026-09-12T10:00:00Z", files=[("b.xlsx", "xlsx", xlsx(sheet("B", [
        ["Name", "Vendor", "Bonus", "Start date"], ["Ravi Kumar", "Fabrikam", "1500", "2025-06-17"],
        ["Kenji Sato", "Northwind", "3000", "2026-02-02"]])))])
    return mb.build()


def test_a_row_is_the_job_that_started_last_whole(tmp_path):
    root = _box(tmp_path)
    out = go(root, {"what": "a placed person", "fields": FIELDS, "query": "", "match_on": ["Name"], "one_per": "Name",
                    "scope": {"sheets": True, "emails": False}}, FakeAI(aliases={"Bonus": "Rate"}))
    assert out.error is None, out.error
    got = {r.values[0]: r for r in rows_of(root, out.result)}
    row = lambda n: got[n].values[1:4]  # noqa: E731
    assert row("Omar Haddad") == ["Contoso", "72", "2026-03-18"]           # not Northwind, which the newest file still lists
    assert "Northwind" in got["Omar Haddad"].cells["Vendor"]["note"]
    assert got["Omar Haddad"].values[4] == "omar.h@mailbox.test"            # the person's own, whichever job is shown
    assert row("Ravi Kumar") == ["Fabrikam", "62", "2025-06-17"]           # not Fabrikam beside Adatum's 66, nor the bonus
    assert row("Ines Tanaka") == ["Litware", "81", "2024-06-10"]           # the later job is not written of any more
    assert "3 records have events of more than one Vendor" in out.result_text


def test_which_fields_say_with_whom_an_entry_was_is_told_by_their_values_in_a_list_of_any_size():
    import types
    fields = ["Name", "Company", "State", "Remark", "Rate", "Start date"]
    me = types.SimpleNamespace(spec=types.SimpleNamespace(fields=fields))

    def recs(n: int, companies: int) -> list:
        out = []
        for i in range(n):
            v = {"Name": f"P{i}", "Company": f"{VENDORS[i % 8]} {'abcdefghijklmnopq'[i % companies // 8]}", "State": ["Open", "Paid", "Late"][i % 3],
                 "Remark": f"called on day {i} and the office will write again when the papers are signed", "Rate": str(50 + i % 40),
                 "Start date": f"2026-0{i % 9 + 1}-15"}
            out.append(collect.build_record([collect.Draft(f"s:{i}", "sheet", "t:a", v, {}, [f"s:{i}"], "2026-09-01", i)], fields, (i,)))
        return out
    for n, companies in ((12, 8), (166, 100), (6000, 100)):
        assert collect._Run._event_fields(me, recs(n, companies), {"Name"}) == (["Company"], "Start date", ["Rate"]), n
