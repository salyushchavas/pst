"""collect's one_per (one record per person, their rows joined), its "needs a look" set (rows of tables the AI could
not tell), and the contact finder that fills a person's own email and phone (contacts.py). Made-up names only."""
from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from pstviewer import collect, contacts, indexdb, workspace

from collect_mailbox import FakeAI, Mailbox, sheet, xlsx


def go(root: Path, sp: dict, ai, chat: str = "chat0001") -> collect.Outcome:
    return collect.run(sp, collect.Ctx(session_dir=root, chat=chat, call=ai, today=date(2026, 12, 1)))


def rows_of(root: Path, name: str, chat: str = "chat0001") -> list[workspace.Row]:
    ws = workspace.Workspace.open(root, chat, create=False)
    try:
        return list(ws.iter_rows(name))
    finally:
        ws.close()


# ------------------------------------------------------------------------------------------------ same_groups
def test_one_name_written_different_ways_is_one_group_and_numbers_never_are():
    vals = ["Kavya Raghunathan", "KAVYA  RAGHUNATHAN", "Kavya Ragunathan", "Rhea Castellan- I", "Rhea Castellan",
            "Dana Whitfield", "Danawhit Field", "Ravi Kumar", "Ravi Kumar Achebe", "Ravi Kumar Osei",
            "Order 12345", "Order 12346"]
    groups, amb = collect.same_groups(vals)
    as_names = sorted(sorted(vals[i] for i in g) for g in groups)
    assert ["KAVYA  RAGHUNATHAN", "Kavya Raghunathan", "Kavya Ragunathan"] in as_names
    assert ["Rhea Castellan", "Rhea Castellan- I"] in as_names
    assert ["Dana Whitfield", "Danawhit Field"] in as_names
    assert ["Order 12345"] in as_names and ["Order 12346"] in as_names          # never joined by one digit
    assert ["Ravi Kumar"] in as_names                                           # fits two longer names: apart
    assert [(vals[i], sorted(vals[j] for j in js)) for i, js in amb] == [
        ("Ravi Kumar", ["Ravi Kumar Achebe", "Ravi Kumar Osei"])]


# ------------------------------------------------------------------------------------------------ one_per
class _Unsure(FakeAI):
    """Cannot tell what a table with a column named Remarks holds (the engine asks twice, then keeps it apart)."""

    def _map(self, req):
        out = super()._map(req)
        data = json.loads(req.user.split("<<<DATA\n", 1)[1].rsplit("\nDATA>>>", 1)[0])
        for t, ans in zip(data["tables"], out["tables"]):
            if "Remarks" in t["columns"].values():
                ans["one_record_per_row"] = "unclear"
        return out


def _mailbox(tmp_path: Path) -> Path:
    mb = Mailbox(tmp_path / "mb")
    head = ["Name", "Company", "Start date"]
    mb.mail("January list", "attached", date="2024-01-31T10:00:00Z",
            files=[("jan.xlsx", "xlsx", xlsx(sheet("Jan", [head, ["Kavya Raghunathan", "Northwind", "2024-01-08"],
                                                           ["Ravi Kumar", "Contoso", "2024-01-15"]])))])
    mb.mail("June list", "attached", date="2024-06-30T10:00:00Z",
            files=[("jun.xlsx", "xlsx", xlsx(sheet("Jun", [head, ["KAVYA RAGHUNATHAN", "Bluepeak", "2024-06-03"],
                                                           ["Ravi Kumar", "Contoso", "2024-01-15"]])))])
    mb.mail("Waiting list", "attached", date="2024-07-01T10:00:00Z",
            files=[("wait.xlsx", "xlsx", xlsx(sheet("Wait", [["Name", "Company", "Remarks"],
                                                             ["Rhea Castellan", "Fabrikam", "call back"],
                                                             ["Ravi Kumar", "Contoso", "repeat"]])))])
    return mb.build()


def test_one_per_joins_a_persons_rows_with_their_history_and_keeps_unclear_rows_apart(tmp_path):
    root = _mailbox(tmp_path)
    sp = {"what": "a person who joined a company", "fields": ["Name", "Company", "Start date"], "query": "",
          "match_on": ["Name", "Company", "Start date"], "one_per": "Name"}
    out = go(root, sp, _Unsure())
    assert out.error is None, out.error
    rs = {r.values[0]: r for r in rows_of(root, out.result)}
    # one row each; the newest spelling, but not in capitals when another source writes the name normally
    assert sorted(rs) == ["Kavya Raghunathan", "Ravi Kumar"]
    k = rs["Kavya Raghunathan"]
    assert k.values[1:3] == ["Bluepeak", "2024-06-03"]                              # the newest source's values
    assert k.cells["Company"]["flag"] == "ok" and k.cells["Company"]["also"] == ["Northwind"]
    assert "older sources also say: Northwind" in k.cells["Company"]["note"]
    # each event is kept whole, one row each, for conditions on two fields at once
    assert out.events_result and out.events_result in out.result_text
    ev = sorted((r.values[0], r.values[1], r.values[2]) for r in rows_of(root, out.events_result))
    assert ("Kavya Raghunathan", "Bluepeak", "2024-06-03") in ev and ("Kavya Raghunathan", "Northwind", "2024-01-08") in ev
    assert "also written KAVYA RAGHUNATHAN" in k.cells["Name"]["note"]
    assert k.values[3] == "2 spreadsheet rows in 2 files" and k.cells[collect.FOUND_IN]["src"]
    # the waiting list's table was unclear: its rows are apart, and Ravi Kumar (found above) is not repeated there
    assert out.look_result and out.look_records == 1
    look = rows_of(root, out.look_result)
    assert [r.values[0] for r in look] == ["Rhea Castellan"]
    assert "Needs a look: 1 records" in out.result_text and out.look_result in out.result_text


# ------------------------------------------------------------------------------------------------ contacts
def test_a_contact_column_is_one_headed_only_as_a_contact():
    assert contacts.contact_column("Email ID") == "email" and contacts.contact_column("E-Mail") == "email"
    assert contacts.contact_column("DIRECT PH.NO") == "phone" and contacts.contact_column("Mobile Number") == "phone"
    for other in ("AP Email ID", "Invoicing Email id", "Manager Phone", "Recruiter E-Mails", "Name"):
        assert contacts.contact_column(other) == "", other


def _contact_box(tmp_path: Path) -> Path:
    mb = Mailbox(tmp_path / "cb")
    tab = [["Name", "Email", "Phone", "AP Email ID"],
           ["Kavya Raghunathan", "kavya.r@mailbox.test", "(202) 555-0142", "ap@northwind.test"],
           ["Ravi Kumar", "", "", "ap@northwind.test"]]
    mb.mail("Team sheet", "attached", files=[("team.xlsx", "xlsx", xlsx(sheet("Team", tab)))])
    # staff writing to each other about Ravi Kumar: their addresses are never his
    mb.mail("About Ravi Kumar", "Ravi Kumar starts Monday.", sender=("Lena Moreau", "lena@fabrikam.test"),
            to=[("Dana Whitfield", "dana@fabrikam.test")])
    # Rhea writes herself, under her full name
    mb.mail("My hours", "Attached are my hours.", sender=("Rhea Castellan", "rcastellan77@mailbox.test"))
    # a shared inbox shown under two people's names belongs to neither
    mb.mail("Invoice", "Please pay.", sender=("Omar Haddad", "billing@contoso.test"))
    mb.mail("Invoice", "Please pay.", sender=("Ines Tanaka", "billing@contoso.test"))
    mb.mail("Resume", "attached", files=[("Ines Tanaka Resume.txt", "txt",
                                          b"Ines Tanaka\nines.tanaka@mailbox.test | (303) 555-0177\n"
                                          b"Reference: Omar Haddad, omar@contoso.test, (303) 555-0100\n")])
    root = mb.build()
    ix = sqlite3.connect(indexdb.db_path(root))
    ix.execute("UPDATE att_text SET is_resume = 1 WHERE filename LIKE '%Resume%'")
    ix.commit()
    ix.close()
    return root


def test_the_finder_ties_each_value_to_the_person_never_to_who_wrote_about_them(tmp_path):
    root = _contact_box(tmp_path)
    conn = indexdb.open_mail(root)
    try:
        f = contacts.finder(conn, True).find({"k": ["Kavya Raghunathan"], "r": ["Ravi Kumar"],
                                              "c": ["Rhea Castellan"], "o": ["Omar Haddad"], "i": ["Ines Tanaka"]})
    finally:
        conn.close()
    e, refs, how = f["k"].best("email")
    assert e == "kavya.r@mailbox.test" and how == "own_column" and refs[0].startswith("s:")
    assert f["k"].best("phone")[0] == "+12025550142"
    assert f["r"].best("email")[0] is None and f["r"].best("phone")[0] is None       # never Lena's or Dana's or AP's
    assert f["c"].best("email")[:1] == ("rcastellan77@mailbox.test",) and f["c"].best("email")[2] == "header"
    assert f["o"].best("email")[0] is None                                           # the shared inbox is no one's
    assert f["i"].best("email")[0] == "ines.tanaka@mailbox.test" and f["i"].best("phone")[0] == "+13035550177"


def test_collect_fills_blank_contacts_by_the_finder_and_says_how(tmp_path):
    root = _contact_box(tmp_path)
    sp = {"what": "a person", "fields": ["Name", "Email", "Phone"], "query": "", "match_on": ["Name"],
          "contact": {"name": "Name", "email": "Email", "phone": "Phone"}, "one_per": "Name"}
    out = go(root, sp, FakeAI())
    assert out.error is None, out.error
    rs = {r.values[0]: r for r in rows_of(root, out.result)}
    r = rs["Ravi Kumar"]
    assert r.values[1:3] == ["", ""] and r.cells["Email"]["note"].startswith("not found: no spreadsheet row")
    k = rs["Kavya Raghunathan"]
    assert k.values[1] == "kavya.r@mailbox.test" and k.cells["Email"]["flag"] == "ok"   # its own column, as read


def test_one_sheets_odd_spelling_never_hides_the_name_the_emails_use(tmp_path):
    """Found on a real mailbox: a sheet writes "Priya Nair 1", and only that was looked for in the emails."""
    mb = Mailbox(tmp_path / "cb")
    mb.mail("New start", "NAME: PRIYA NAIR Email: priyanair14@mailbox.test Start: Monday", sender=("Lena Moreau", "lena@fabrikam.test"))
    root = mb.build()
    conn = indexdb.open_mail(root)
    try:
        f = contacts.finder(conn, True).find({"p": ["Priya Nair", "Priya Nair 1", "Priya Nair- I"]})
    finally:
        conn.close()
    assert f["p"].best("email")[0] == "priyanair14@mailbox.test"


def test_an_address_written_like_one_of_two_alike_names_is_that_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(contacts, "is_public_domain", lambda d: d == "mailbox.test")
    mb = Mailbox(tmp_path / "cb")
    mb.mail("Hours", "Mine.", sender=("omk", "omarkumarhaddad72@mailbox.test"))
    mb.mail("Hours", "Mine.", sender=("rk", "ravikumar@mailbox.test"))
    root = mb.build()
    conn = indexdb.open_mail(root)
    try:
        f = contacts.finder(conn, True).find({"h": ["Omar Kumar Haddad"], "s": ["Omar Kumar Sato"],
                                              "a": ["Ravi Kumar Mehta"], "b": ["Ravi Kumar Nair"]})
    finally:
        conn.close()
    assert f["h"].best("email")[0] == "omarkumarhaddad72@mailbox.test" and f["s"].best("email")[0] is None
    # it fits both alike: no one's, and that is known (never told as "not in the mailbox")
    assert f["a"].best("email")[0] is None and f["b"].best("email")[0] is None
    assert "email" in f["a"].shared and "email" in f["b"].shared


def test_an_address_given_for_two_people_gives_way_to_ones_own(tmp_path):
    """Found on a real mailbox: an account holder's address beside two people's names; one had her own elsewhere."""
    mb = Mailbox(tmp_path / "cb")
    mb.mail("Pay", "attached", files=[("p.xlsx", "xlsx", xlsx(sheet("P", [
        ["Name", "Account", "Email"], ["Priya Nair", "1", "zq4444@mailbox.test"], ["Arjun Mehta", "2", "zq4444@mailbox.test"],
        ["Kenji Sato", "3", "omar.haddad@mailbox.test"], ["Omar Haddad", "4", "omar.haddad@mailbox.test"]])))])
    mb.mail("Hello", "It is me.", sender=("Priya Nair", "priya.nair@mailbox.test"))
    mb.mail("Hello", "It is me.", sender=("Kenji Sato", "ksato5@mailbox.test"))
    root = mb.build()
    sp = {"what": "a person", "fields": ["Name", "Email"], "query": "", "match_on": ["Name"],
          "contact": {"name": "Name", "email": "Email"}, "one_per": "Name", "scope": {"sheets": True, "emails": False}}
    out = go(root, sp, FakeAI())
    rs = {r.values[0]: r for r in rows_of(root, out.result)}
    assert rs["Priya Nair"].values[1] == "priya.nair@mailbox.test"
    assert "zq4444@mailbox.test is given too, but for several people" in rs["Priya Nair"].cells["Email"]["note"]
    assert rs["Arjun Mehta"].values[1] == "zq4444@mailbox.test"        # nothing better: kept
    assert rs["Omar Haddad"].values[1] == "omar.haddad@mailbox.test"
    assert rs["Kenji Sato"].values[1] == "ksato5@mailbox.test"            # emptied first, then found


# ------------------------------------------------------------------------------------------------ row filter, names
class _OnlyHired(FakeAI):
    """Says a table with a Status column holds the records only on rows whose Status is "Hired" (and proves it by
    that column), as the AI does for a sheet where some rows show the fact and others do not."""

    def _map(self, req):
        out = super()._map(req)
        data = json.loads(req.user.split("<<<DATA\n", 1)[1].rsplit("\nDATA>>>", 1)[0])
        for t, ans in zip(data["tables"], out["tables"]):
            col = next((int(k) for k, v in t["columns"].items() if v == "Status"), None)
            if col:
                ans.update(evidence=[], status_column=col,
                           status_values=[{"value": "Hired", "means": "yes", "note": ""},
                                          {"value": "Waiting", "means": "no", "note": ""}])
            # the repeated values were shown: what the AI decides by
            if col:
                assert t["repeated_values"][str(col)] == {"Waiting": 3, "Hired": 2}
        return out


def test_only_rows_whose_status_shows_the_fact_are_read_and_the_rest_is_said(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    tab = [["Name", "Company", "Status"], ["Kavya Raghunathan", "Northwind", "Hired"],
           ["Ravi Kumar", "Contoso", "Waiting"], ["Rhea Castellan", "Fabrikam", "HIRED "],
           ["Dana Whitfield", "Bluepeak", "Waiting"], ["Lena Moreau", "Contoso", "Waiting"]]
    mb.mail("Pipeline", "attached", files=[("p.xlsx", "xlsx", xlsx(sheet("Pipeline", tab)))])
    root = mb.build()
    sp = {"what": "a person who was hired", "fields": ["Name", "Company"], "query": "", "match_on": ["Name"],
          "one_per": "Name", "contact": {"name": "Name"}}
    ai = _OnlyHired()
    ai.fact = "hired"
    out = go(root, sp, ai)
    assert out.error is None, out.error
    assert sorted(r.values[0] for r in rows_of(root, out.result)) == ["Kavya Raghunathan", "Rhea Castellan"]
    assert out.coverage["tables"]["rows_of_other_values"] == 3
    assert "does not show the fact: 3" in out.result_text


class _Proofless(FakeAI):
    """Says "yes" to a fact with no column that shows it (only amounts): the engine makes that "unsure"."""

    def _map(self, req):
        out = super()._map(req)
        for ans in out["tables"]:
            ans.update(one_record_per_row="yes", evidence=[{"column": 2, "kind": "amount"}])
        return out


def test_a_yes_to_a_fact_that_only_an_amount_shows_needs_a_look(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    tab = [["Name", "Deposit"], ["Kavya Raghunathan", "300"], ["Ravi Kumar", "200"]]
    mb.mail("Deposits", "attached", files=[("d.xlsx", "xlsx", xlsx(sheet("Deposits", tab)))])
    root = mb.build()
    sp = {"what": "a person who was hired", "fields": ["Name", "Deposit"], "query": "", "match_on": ["Name"],
          "one_per": "Name"}
    ai = _Proofless()
    ai.fact = "hired"
    out = go(root, sp, ai)
    assert out.n_records == 0 and out.look_records == 2                   # kept apart, never in the main list
    assert "fact" in [r.schema_name for r in ai.requests][0]               # the fact is asked once, first
    assert sum(r.schema_name == "collect_fact" for r in ai.requests) == 1


@pytest.mark.parametrize("total, adds_up", [("170", False), ("150", True)])
def test_a_total_or_adjustment_row_is_no_person_and_needs_a_look(tmp_path, total, adds_up):
    mb = Mailbox(tmp_path / "mb")
    tab = [["Name", "Company", "Amount"], ["Kavya Raghunathan", "Northwind", "100"], ["ravi kumar", "Contoso", "50"],
           ["Consolidated Total", "", total], ["June payroll Adjustment 96Hrs", "", "10"], ["", "Fabrikam", "5"],
           ["Rhea", "Bluepeak", "20"]]
    mb.mail("Amounts", "attached", files=[("a.xlsx", "xlsx", xlsx(sheet("Amounts", tab)))])
    root = mb.build()
    sp = {"what": "a person paid", "fields": ["Name", "Company", "Amount"], "query": "", "match_on": ["Name"],
          "one_per": "Name", "contact": {"name": "Name"}}
    out = go(root, sp, FakeAI())
    # a single first name and a lower-case name are names; totals, adjustments and a blank name are not
    assert sorted(r.values[0] for r in rows_of(root, out.result)) == ["Kavya Raghunathan", "Rhea", "ravi kumar"]
    look = rows_of(root, out.look_result)
    # a total that is the sum of the rows above it is left out and said; one that is not is for the user to look at
    assert sorted(r.values[0] for r in look) == ["", *([] if adds_up else ["Consolidated Total"]), "June payroll Adjustment 96Hrs"]
    assert out.coverage["tables"]["summary_rows_left_out"] == adds_up and ("left out: 1 total row" in out.result_text) == adds_up
    assert all("person's name" in r.cells["Name"]["note"] or "no name" in r.cells["Name"]["note"] for r in look)
    assert "its name is no person's name" in out.result_text
    assert collect.no_person_name("Grand Total", needed=False) and not collect.no_person_name("", needed=False)


def test_a_first_row_of_data_is_never_shown_as_column_names():
    head = ["Kavya Raghunathan", "Java Developer", "kavya.r@mailbox.test", "(202) 555-0142", "Got The Project"]
    assert collect.header_is_data(head)
    assert collect.shown_columns(head) == ["Column 1", "Column 2", "Column 3", "Column 4", "Column 5"]
    assert not collect.header_is_data(["Name", "Email", "Phone"])
    assert collect.shown_columns(["Name", "Email"]) == ["Name", "Email"]


def test_the_users_own_message_sets_the_fact_even_when_what_only_names_a_kind(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Pipeline", "attached", files=[("p.xlsx", "xlsx", xlsx(sheet("P", [["Name", "Status"],
                                                                            ["Kavya Raghunathan", "Hired"]])))])
    root = mb.build()
    ai = FakeAI()
    sp = {"what": "hiring record", "fields": ["Name", "Status"], "query": "", "match_on": ["Name"]}
    collect.run(sp, collect.Ctx(session_dir=root, chat="chat0001", call=ai, today=date(2026, 12, 1),
                                question="list everyone, but only the ones who were hired"))
    fact = [r for r in ai.requests if r.schema_name == "collect_fact"]
    assert len(fact) == 1
    assert "QUESTION: <<<list everyone, but only the ones who were hired>>>" in fact[0].user
    assert "WHAT: <<<hiring record>>>" in fact[0].user


def test_every_mapping_request_shows_the_users_own_words_beside_what(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Pipeline", "attached", files=[("p.xlsx", "xlsx", xlsx(sheet("P", [["Name", "Status"],
                                                                            ["Kavya Raghunathan", "Hired"]])))])
    root = mb.build()
    ai = FakeAI()
    sp = {"what": "a person who was hired", "fields": ["Name", "Status"], "query": "", "match_on": ["Name"]}
    collect.run(sp, collect.Ctx(session_dir=root, chat="chat0001", call=ai, today=date(2026, 12, 1),
                                question="who got a job or was hired"))
    maps = [r for r in ai.requests if r.schema_name == "collect_map"]
    assert maps and all("QUESTION: <<<who got a job or was hired>>>" in r.user for r in maps)


def _find(root: Path, people: dict) -> dict:
    conn = indexdb.open_mail(root)
    try:
        return contacts.finder(conn, True).find(people)
    finally:
        conn.close()


def test_an_address_written_right_after_a_full_name_is_that_persons(tmp_path):
    """Found on a real mailbox: "Name: … / Marketing Email id: …" and quoted "From: … [mailto:…]" lines were not read."""
    mb = Mailbox(tmp_path / "cb")
    mb.mail("New start", "Full Name (as per ID)   :  Omar Haddad\n\nMarketing Email id   :  omar.z81@mailbox.test\n",
            sender=("Lena Moreau", "lena@fabrikam.test"))
    mb.mail("Fwd", "See below.\n\nFrom: Kenji Sato [mailto:quiet.fox@mailbox.test]\nSent: Monday\nHello\n",
            sender=("Lena Moreau", "lena@fabrikam.test"))
    # about someone, and another party's address after the name: never theirs
    mb.mail("Priya", "Please ask Priya Nair. Email: dana@bluepeak.test\nName: Arjun Mehta  Manager Email: rhea@bluepeak.test\n"
            "Cc: Priya Nair; omarh@bluepeak.test", sender=("Lena Moreau", "lena@fabrikam.test"))
    mb.mail("Work order", "attached", files=[("order.txt", "txt", b"Contractor Personnel: Ravi Kumar\n"
                                              b"Contractor Personnel Email: blue.kite@mailbox.test\nClient contact: Ines Tanaka\n")])
    f = _find(mb.build(), {"o": ["Omar Haddad"], "k": ["Kenji Sato"], "p": ["Priya Nair"], "a": ["Arjun Mehta"],
                           "r": ["Ravi Kumar"], "d": ["Ines Tanaka"]})
    assert f["o"].best("email")[0::2] == ("omar.z81@mailbox.test", "written")
    assert f["k"].best("email")[0] == "quiet.fox@mailbox.test" and f["r"].best("email")[0] == "blue.kite@mailbox.test"
    assert f["p"].best("email")[0] is None and f["a"].best("email")[0] is None and f["d"].best("email")[0] is None


def test_a_very_long_emails_whole_text_is_searched():
    import sqlite3
    import zlib
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE items (id INTEGER, body_text TEXT, body_full BLOB)")
    conn.executemany("INSERT INTO items VALUES (?, ?, ?)", [
        (1, "first part", zlib.compress(b"first part ... Omar Haddad <omar.z81@mailbox.test>")), (2, "short", None)])
    assert contacts.email_text(conn, 1).endswith("<omar.z81@mailbox.test>")
    assert contacts.email_text(conn, 2) == "short" and contacts.email_text(conn, 3) == ""


def test_an_address_under_another_spelling_is_taken_only_when_it_can_be_no_one_elses(tmp_path, monkeypatch):
    monkeypatch.setattr(contacts, "is_public_domain", lambda d: d == "mailbox.test")
    mb = Mailbox(tmp_path / "cb")
    tab = [["Name", "Email"], ["Danamaria Whitfield", "danamaria.w@mailbox.test"], ["Omar Haddad", "omarhaddad5@mailbox.test"],
           ["Kenji Sato", "kenjisato@contoso.test"], ["Ravi Kumar", "ravikumar3@mailbox.test"], ["Ravi Kumar Mehta", ""],
           ["Ravi Kumar Nair", ""]]
    mb.mail("Team", "attached", files=[("team.xlsx", "xlsx", xlsx(sheet("T", tab)))])
    # a sheet with no heading row: its first row is a person too
    mb.mail("Bench", "attached", files=[("bench.xlsx", "xlsx", xlsx(sheet("B", [
        ["1", "Ines Tanakka", "Java", "inestanaka8@mailbox.test"], ["2", "Rhea Castelan", "Java", "rhea.c@mailbox.test"]])))])
    f = _find(mb.build(), {"d": ["Dana Maria Whitfield"], "o": ["Omar Kumar Haddad"], "k": ["Kenji Ren Sato"], "m": ["Ravi Kumar Mehta"],
                           "l": ["Ines Tanaka"], "r": ["Rhea Castellan"]})
    assert f["d"].best("email")[0::2] == ("danamaria.w@mailbox.test", "spelling") and f["d"].spelled == "Danamaria Whitfield"
    assert f["o"].best("email")[0] == "omarhaddad5@mailbox.test"
    assert f["k"].best("email")[0] is None                    # a company's address: another person of a like name, maybe
    assert f["m"].best("email")[0] is None                    # "Ravi Kumar" may be Ravi Kumar Nair as well
    assert f["l"].best("email")[0] == "inestanaka8@mailbox.test" and f["r"].best("email")[0] == "rhea.c@mailbox.test"


def test_an_address_that_holds_two_short_words_or_another_surname_is_not_theirs(tmp_path, monkeypatch):
    """Found on a real mailbox: a recruiter's "samlee@company" given to a person of a longer name."""
    monkeypatch.setattr(contacts, "is_public_domain", lambda d: d == "mailbox.test")
    has = contacts._holds_name
    assert has("omarkumar.haddad@mailbox.test", ["omar", "kumar", "haddad"]) and has("ravi.kumar@contoso.test", ["ravi", "kumar"])
    assert has("omarhaddad.dev@mailbox.test", ["omar", "kumar", "haddad"])
    assert not has("samlee@contoso.test", ["sam", "lee", "carter"]) and not has("samlee@mailbox.test", ["sam", "lee", "carter"])
    assert not has("omarkumarsatoh72@mailbox.test", ["omar", "kumar", "haddad"])           # goes on with another surname
    assert has("samleecartter@mailbox.test", ["sam", "lee", "carter"])                      # their own, a letter off


def _one_list(root: Path, ai=None):
    sp = {"what": "a person", "fields": ["Name", "Email", "Company"], "query": "", "match_on": ["Name"],
          "contact": {"name": "Name", "email": "Email"}, "one_per": "Name", "scope": {"sheets": True, "emails": False}}
    out = go(root, sp, ai or FakeAI())
    assert out.error is None, out.error
    return out, {r.values[0]: r for r in rows_of(root, out.result)}


def test_two_spellings_with_one_address_are_one_person_and_two_addresses_are_both_said(tmp_path, monkeypatch):
    monkeypatch.setattr(contacts, "is_public_domain", lambda d: d == "mailbox.test")
    mb = Mailbox(tmp_path / "cb")
    mb.mail("A", "attached", date="2024-01-05T10:00:00Z", files=[("a.xlsx", "xlsx", xlsx(sheet("A", [
        ["Name", "Email", "Company"], ["Mohd. Omar Haddad", "omarh7@mailbox.test", "Contoso"], ["Kenji Sato", "", "Fabrikam"],
        ["Anu Priya Nair", "family@mailbox.test", "Northwind"], ["Rhea Castellan", "family@mailbox.test", "Northwind"]])))])
    mb.mail("B", "attached", date="2024-06-05T10:00:00Z", files=[("b.xlsx", "xlsx", xlsx(sheet("B", [
        ["Name", "Email", "Company"], ["Mohammed Omar Haddad", "omarh7@mailbox.test", "Bluepeak"]])))])
    mb.mail("Hi", "Mine.", date="2024-02-01T10:00:00Z", sender=("Kenji Sato", "kenjisato1@mailbox.test"))
    mb.mail("Hi", "Mine.", date="2024-03-01T10:00:00Z", sender=("Kenji Sato", "sato.kenji2@mailbox.test"))
    out, rs = _one_list(mb.build())
    assert sorted(rs) == ["Anu Priya Nair", "Kenji Sato", "Mohammed Omar Haddad", "Rhea Castellan"]
    o = rs["Mohammed Omar Haddad"]
    assert o.values[2] == "Bluepeak" and o.cells["Company"]["also"] == ["Contoso"]
    assert "also written Mohd. Omar Haddad: one person, by the same email address" in o.cells["Name"]["note"]
    assert "Mohd" not in out.result_text.split("Names that may be one person", 1)[-1] or "Names that may be" not in out.result_text
    k = rs["Kenji Sato"]
    assert k.values[1] == "sato.kenji2@mailbox.test" and "kenjisato1@mailbox.test" in k.cells["Email"]["note"]
