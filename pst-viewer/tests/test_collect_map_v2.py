"""collect's MAP step describes tables and the program decides (decide, status_rows), rows a status cannot settle
are kept apart with why, split name columns are joined, a heading-less table's first row is data, judged tables
survive a stop, and a record never mixes values of two events (every event kept whole in its own set). Made-up
names and businesses only; the domains vary on purpose (no step may assume one kind of business)."""
from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

from pstviewer import collect, workspace

from collect_mailbox import FakeAI, Mailbox, sheet, xlsx


def go(root: Path, sp: dict, ai, chat: str = "chat0001", **kw) -> collect.Outcome:
    return collect.run(sp, collect.Ctx(session_dir=root, chat=chat, call=ai, today=date(2026, 12, 1), **kw))


def rows_of(root: Path, name: str, chat: str = "chat0001") -> list[workspace.Row]:
    ws = workspace.Workspace.open(root, chat, create=False)
    try:
        return list(ws.iter_rows(name))
    finally:
        ws.close()


def _tables(req) -> list[dict]:
    return json.loads(req.user.split("<<<DATA\n", 1)[1].rsplit("\nDATA>>>", 1)[0])["tables"]


class _Says(FakeAI):
    """Describes each table as scripted: by_column maps a column name found in a table to a function that edits
    the AI's answer for it (given {column name: column number} and the answer)."""

    def __init__(self, by_column: dict, **kw):
        super().__init__(**kw)
        self.by_column = by_column

    def _map(self, req):
        out = super()._map(req)
        for t, ans in zip(_tables(req), out["tables"]):
            names = {v: int(k) for k, v in t["columns"].items()}
            for col, fn in self.by_column.items():
                if col in names:
                    fn(names, ans)
        return out


# ------------------------------------------------------------------------------------------------ decide
def test_the_program_decides_from_the_description_never_the_ai():
    d = collect.decide
    assert d({"one_record_per_row": "yes", "rules_against": [1]}, "paid", 3)[0] == "no"
    assert d({"one_record_per_row": "no", "evidence": [{"column": 1, "kind": "act"}]}, "paid", 3)[0] == "no"
    assert d({"one_record_per_row": "yes"}, "", 3)[0] == "yes"                     # no fact: rows are records
    assert d({"one_record_per_row": "unclear"}, "", 3)[0] == "unsure"
    assert d({"one_record_per_row": "yes", "evidence": [{"column": 2, "kind": "act"}]}, "delivered", 3)[0] == "yes"
    assert d({"one_record_per_row": "unclear", "evidence": [{"column": 2, "kind": "act"}]}, "delivered", 3)[0] == "unsure"
    assert d({"one_record_per_row": "yes", "rules_met": [1]}, "delivered", 3)[0] == "yes"
    assert d({"one_record_per_row": "yes", "evidence": [{"column": 2, "kind": "payments"},     # pay proves nothing
              {"column": 3, "kind": "party"}]}, "hired", 3)[:2] == ("unsure", collect.PAYS_PARTY)  # by code
    use, why, only = d({"one_record_per_row": "yes", "evidence": [{"column": 2, "kind": "payments"}]}, "hired", 3)
    assert (use, why, only) == ("unsure", collect.PAYS_ONLY, None)                # the user decides those
    assert d({"one_record_per_row": "yes", "evidence": [{"column": 2, "kind": "amount"}]}, "hired", 3)[0] == "unsure"
    assert d({"one_record_per_row": "yes", "evidence": []}, "hired", 3)[0] == "no"   # nothing shows it
    use, _why, only = d({"one_record_per_row": "yes", "status_column": 3,
                         "status_values": [{"value": "Shipped", "means": "yes"}, {"value": "Cancelled", "means": "no"}]},
                        "shipped", 3)
    assert use == "yes" and only == (2, ["shipped"], ["cancelled"])
    assert d({"one_record_per_row": "yes", "status_column": 3,
              "status_values": [{"value": "Cancelled", "means": "no"}]}, "shipped", 3)[0] == "no"
    assert d({"one_record_per_row": "yes", "status_column": 9,                       # no such column: not trusted
              "status_values": [{"value": "Shipped", "means": "yes"}]}, "shipped", 3)[0] == "unsure"


def test_a_status_value_the_ai_did_not_sort_is_neither_kept_nor_dropped():
    only = (1, ["paid"], ["void"])
    assert collect.status_rows(only, ["INV-1", "Paid "]) == "yes"
    assert collect.status_rows(only, ["INV-2", "VOID"]) == "no"
    assert collect.status_rows(only, ["INV-3", "disputed"]) == "look"
    assert collect.status_rows(only, ["INV-4", ""]) == "look"
    assert collect.status_rows((1, ["paid"]), ["INV-5", "disputed"]) == "no"       # a filter saved before "no" lists
    assert collect.status_rows(None, ["anything"]) == "yes"


def test_a_value_split_over_two_heading_columns_is_joined():
    assert collect.name_parts(["First Name", "Last Name", "Email"], 0) == [1]
    assert collect.name_parts(["FIRST NAME", "SURNAME"], 0) == [1]
    assert collect.name_parts(["Name", "Email"], 0) == []
    assert collect.name_parts(["Last Name", "First Name"], 1) == [0]


# ------------------------------------------------------------------------------------------------ status rows
def _status(names, ans):
    ans.update(status_column=names["Status"], evidence=[],
               status_values=[{"value": "Delivered", "means": "yes", "note": ""},
                              {"value": "Cancelled", "means": "no", "note": ""}])


def test_rows_whose_status_cannot_be_told_are_kept_apart_with_why(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    tab = [["Order", "Customer", "Status"], ["PO-101", "Northwind", "Delivered"], ["PO-102", "Contoso", "Cancelled"],
           ["PO-103", "Fabrikam", "Delivered"], ["PO-104", "Bluepeak", "Held at depot"], ["PO-105", "Contoso", ""]]
    mb.mail("Orders", "attached", files=[("orders.xlsx", "xlsx", xlsx(sheet("Orders", tab)))])
    root = mb.build()
    sp = {"what": "an order that was delivered", "fields": ["Order", "Customer"], "query": "", "match_on": ["Order"]}
    ai = _Says({"Status": _status})
    ai.fact = "delivered"
    out = go(root, sp, ai)
    assert out.error is None, out.error
    assert sorted(r.values[0] for r in rows_of(root, out.result)) == ["PO-101", "PO-103"]
    look = {r.values[0]: r.values[-1] for r in rows_of(root, out.look_result)}
    assert sorted(look) == ["PO-104", "PO-105"]                                   # never dropped, never counted
    assert '"Held at depot"' in look["PO-104"] and "empty" in look["PO-105"]
    assert "Kept apart because" in out.result_text and "not confirmed" in out.result_text
    assert out.coverage["tables"]["rows_of_other_values"] == 1                      # the cancelled one, counted


# ------------------------------------------------------------------------------------------------ payments only
def test_regular_payments_alone_are_kept_apart_and_the_user_is_asked(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    tab = [["Name", "Month", "Net pay"], ["Kavya Raghunathan", "Jan", "4,100"], ["Ravi Kumar", "Jan", "3,900"]]
    mb.mail("Payroll", "attached", files=[("pay.xlsx", "xlsx", xlsx(sheet("Pay", tab)))])
    root = mb.build()
    sp = {"what": "a person who worked on a client project", "fields": ["Name", "Net pay"], "query": "",
          "match_on": ["Name"], "one_per": "Name", "contact": {"name": "Name"}}
    ai = _Says({"Net pay": lambda n, a: a.update(evidence=[{"column": n["Net pay"], "kind": "payments"}])})
    ai.fact = "worked on a client project"
    out = go(root, sp, ai)
    assert out.n_records == 0 and out.look_records == 2
    assert {r.values[-1] for r in rows_of(root, out.look_result)} == {collect.PAYS_ONLY}
    assert "ASK:" in out.result_text and "leave them out" in out.result_text


def test_payments_with_the_other_party_named_count_only_by_the_users_own_rule(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    tab = [["Name", "Client", "Net pay"], ["Kavya Raghunathan", "Northwind", "4,100"]]
    mb.mail("Payroll", "attached", files=[("pay.xlsx", "xlsx", xlsx(sheet("Pay", tab)))])
    root = mb.build()
    sp = {"what": "a person who worked on a client project", "fields": ["Name", "Client"], "query": "",
          "match_on": ["Name"]}

    def pays(n, a):
        a.update(evidence=[{"column": n["Net pay"], "kind": "payments"}, {"column": n["Client"], "kind": "party"}])
    ai = _Says({"Net pay": pays})
    ai.fact = "worked on a client project"
    out = go(root, sp, ai)
    # no rule of the user's: the code never decides that pay proves it, the user is asked
    assert out.n_records == 0 and out.look_records == 1 and "ASK:" in out.result_text
    assert rows_of(root, out.look_result)[0].values[-1] == collect.PAYS_PARTY

    def pays_by_rule(n, a):
        pays(n, a)
        a["rules_met"] = [1]
    ai = _Says({"Net pay": pays_by_rule})
    ai.fact, ai.counts = "worked on a client project", ["pay with the client on record counts"]
    out = go(root, sp, ai, chat="chat0002", question="who worked on a client project? pay with the client on "
                                                      "record counts")
    assert [r.values for r in rows_of(root, out.result, "chat0002")] == [["Kavya Raghunathan", "Northwind"]]


def test_a_table_the_users_own_rule_leaves_out_is_not_read(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Deposits", "attached", files=[("dep.xlsx", "xlsx", xlsx(sheet("Dep", [
        ["Name", "Deposit"], ["Kavya Raghunathan", "300"]])))])
    mb.mail("Projects", "attached", files=[("prj.xlsx", "xlsx", xlsx(sheet("Prj", [
        ["Name", "Project"], ["Ravi Kumar", "Harbour bridge"]])))])
    root = mb.build()
    sp = {"what": "a person who worked on a project", "fields": ["Name"], "query": "", "match_on": ["Name"],
          "question": "who worked on a project? training deposits do not count"}
    ai = _Says({"Deposit": lambda n, a: a.update(rules_against=[1])})
    ai.fact, ai.not_counts = "worked on a project", ["training deposits"]
    out = go(root, sp, ai, question="who worked on a project? training deposits do not count")
    assert [r.values[0] for r in rows_of(root, out.result)] == ["Ravi Kumar"]
    assert not out.look_result
    # the rules travel to the MAP request, fenced, in the user's words
    m = next(r for r in ai.requests if r.schema_name == "collect_map")
    assert "RULES (the user's own)" in m.user and "<<<training deposits>>>" in m.user


# ------------------------------------------------------------------------------------------------ layouts
def test_first_and_last_name_columns_are_joined_into_one_name(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Crew", "attached", files=[("crew.xlsx", "xlsx", xlsx(sheet("Crew", [
        ["First Name", "Last Name", "Site"], ["Kavya", "Raghunathan", "Pier 4"], ["Ravi", "Kumar", "Pier 9"]])))])
    mb.mail("Crew B", "attached", files=[("crewb.xlsx", "xlsx", xlsx(sheet("B", [
        ["Given", "Family", "Site"], ["Lena", "Moreau", "Dock 2"]])))])
    root = mb.build()
    sp = {"what": "a worker on a site", "fields": ["Name", "Site"], "query": "", "match_on": ["Name"]}

    def given(n, a):                                   # the AI says the rest of the name is in another column
        for c in a["columns"]:
            if c["field"] == 1:
                c.update(column=n["Given"], and_column=n["Family"])
    ai = _Says({"Given": given}, aliases={"First Name": "Name"})
    out = go(root, sp, ai)
    assert sorted(r.values[0] for r in rows_of(root, out.result)) == ["Kavya Raghunathan", "Lena Moreau",
                                                                      "Ravi Kumar"]


def test_a_table_without_a_heading_row_reads_its_first_row_as_data(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    # text only, so the sheet reader takes the first record for headings: the AI says they are a record
    mb.mail("Sites", "attached", files=[("s.xlsx", "xlsx", xlsx(sheet("Sites", [
        ["Pier Four", "Bluepeak Builders", "Open"], ["Dock Two", "Fabrikam Works", "Closed"],
        ["Yard Seven", "Contoso Civil", "Open"]])))])
    root = mb.build()
    sp = {"what": "a building site", "fields": ["Site", "Contractor"], "query": "", "match_on": ["Site"]}

    def cols(n, a):
        a["one_record_per_row"], a["column_names"] = "yes", "a record"
        a["columns"] = [{"field": 1, "column": n["Pier Four"], "and_column": None, "kind": "site name"},
                        {"field": 2, "column": n["Bluepeak Builders"], "and_column": None, "kind": "contractor"}]
    ai = _Says({"Pier Four": cols})
    out = go(root, sp, ai)
    got = sorted(r.values[0] for r in rows_of(root, out.result))
    assert got == ["Dock Two", "Pier Four", "Yard Seven"], got                    # the first row too
    assert "site name" in out.result_text                                          # the kind of value, said
    # without that verdict the first row is headings, as before (nothing guessed by the program)
    # (memory off: the same question again would reuse the first answer)
    out = go(root, sp, FakeAI(aliases={"Pier Four": "Site"}), chat="chat0002", memory=False)
    assert sorted(r.values[0] for r in rows_of(root, out.result, "chat0002")) == ["Dock Two", "Yard Seven"]


def test_tables_described_before_a_stop_are_kept_and_never_asked_again(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    for i in range(14):                         # 14 different layouts: more than one mapping request
        head = ["Name", f"Col{i}", f"Extra{i}"]
        mb.mail(f"Sheet {i}", "attached", files=[(f"s{i}.xlsx", "xlsx", xlsx(sheet("S", [
            head, [f"Person {i}", "x", "y"]])))])
    root = mb.build()
    sp = {"what": "a person", "fields": ["Name"], "query": "", "match_on": ["Name"]}
    ai = FakeAI()
    stop = {"now": False}

    class _StopAfterOne(FakeAI):
        def __call__(self, req):
            r = ai(req)
            if req.schema_name == "collect_map":
                stop["now"] = True
            return r
    out = go(root, sp, _StopAfterOne(), should_stop=lambda: stop["now"])
    first = sum(len(_tables(r)) for r in ai.requests if r.schema_name == "collect_map")
    assert 0 < first < 14
    db = sqlite3.connect(str(root / "chats" / "chat0001" / "workspace.db"))
    kept = db.execute("SELECT COUNT(*) FROM col_sigs WHERE use != ''").fetchone()[0]
    assert kept == first and db.execute("SELECT COUNT(*) FROM col_log WHERE event='map_kept'").fetchone()[0] == 1
    db.close()
    ai.requests.clear()
    out = go(root, {**sp, "continue": True}, ai)
    again = sum(len(_tables(r)) for r in ai.requests if r.schema_name == "collect_map")
    assert again == 14 - first                                                    # only the rest is asked
    assert out.n_records == 14


# ------------------------------------------------------------------------------------------------ events
def _two_projects(tmp_path: Path) -> Path:
    mb = Mailbox(tmp_path / "mb")
    head = ["Name", "Project", "Skill", "Lead", "Rate", "Start"]
    mb.mail("2022 starts", "attached", date="2022-03-01T10:00:00Z", files=[("a.xlsx", "xlsx", xlsx(sheet("A", [
        head, ["Ravi Kumar", "Ledger", "Java", "Dana Whitfield", "70/hr", "2022-02-01"],
        ["Lena Moreau", "Ledger", "Java", "Dana Whitfield", "85/hr", "2022-02-14"]])))])
    mb.mail("2024 starts", "attached", date="2024-03-01T10:00:00Z", files=[("b.xlsx", "xlsx", xlsx(sheet("B", [
        head, ["Ravi Kumar", "Harbour", "Python", "", "90/hr", "2024-02-05"]])))])
    return mb.build()


HEAD6 = ["Name", "Project", "Skill", "Lead", "Rate", "Start"]


def test_a_value_from_another_event_is_said_and_every_event_is_kept_whole(tmp_path):
    root = _two_projects(tmp_path)
    for one_per in (None, "Name"):
        chat = f"chat{'1' if one_per else '0'}000"
        out = go(root, {"what": "a person who started a project", "fields": HEAD6, "query": "",
                        "match_on": ["Name"], "one_per": one_per}, FakeAI(), chat=chat)
        ravi = next(r for r in rows_of(root, out.result, chat) if r.values[0] == "Ravi Kumar")
        # newest per field (an update stays right); the lead is the 2022 project's, and its cell says so
        assert tuple(ravi.values[1:6]) == ("Harbour", "Python", "Dana Whitfield", "90/hr", "2024-02-05")
        assert ravi.cells["Lead"].get("other_event") is True
        assert "may belong to another event" in ravi.cells["Lead"]["note"]
        assert "Project" in ravi.cells["Lead"]["note"]                           # what it disagrees on
        ev = sorted(tuple(r.values[:6]) for r in rows_of(root, out.events_result, chat))
        assert ("Ravi Kumar", "Harbour", "Python", "", "90/hr", "2024-02-05") in ev              # nothing borrowed
        assert ("Ravi Kumar", "Ledger", "Java", "Dana Whitfield", "70/hr", "2022-02-01") in ev
        assert len(ev) == 3 and "Events: 1 records hold more than one event" in out.result_text


def test_with_event_on_a_record_never_mixes_values_of_two_events(tmp_path):
    root = _two_projects(tmp_path)
    out = go(root, {"what": "a person who started a project", "fields": HEAD6, "query": "", "match_on": ["Name"],
                    "one_per": "Name", "event_on": ["Project"]}, FakeAI())
    ravi = next(r for r in rows_of(root, out.result) if r.values[0] == "Ravi Kumar")
    assert tuple(ravi.values[1:6]) == ("Harbour", "Python", "", "90/hr", "2024-02-05")      # the newest, whole
    assert "Dana Whitfield" in ravi.cells["Lead"]["note"] and ravi.cells["Lead"]["flag"] == "missing"
    assert "told apart by Project" in out.result_text
    # "Java under Dana above 80 an hour" on the events set: only Lena, never Ravi (his Java rate is 70)
    ev = rows_of(root, out.events_result)
    hits = sorted({r.values[0] for r in ev if r.values[2] == "Java" and r.values[3] == "Dana Whitfield"
                   and float(r.values[4].split("/")[0]) > 80})
    assert hits == ["Lena Moreau"]
    # changing event_on asks the AI nothing again
    ai = FakeAI()
    go(root, {"what": "a person who started a project", "fields": HEAD6, "query": "", "match_on": ["Name"],
              "one_per": "Name"}, ai)
    assert not [r for r in ai.requests if r.schema_name in ("collect_map", "collect_records")]


def test_a_later_status_updates_the_same_event(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    head = ["Invoice", "Customer", "Amount", "Status"]
    mb.mail("Invoice sent", "attached", date="2024-01-05T10:00:00Z", files=[("i.xlsx", "xlsx", xlsx(sheet("I", [
        head, ["INV-7", "Northwind", "5,000.00", "Open"]])))])
    mb.mail("Paid", "attached", date="2024-02-05T10:00:00Z", files=[("p.xlsx", "xlsx", xlsx(sheet("P", [
        ["Invoice", "Status"], ["INV-7", "Paid"]])))])
    root = mb.build()
    out = go(root, {"what": "an invoice", "fields": head, "query": "", "match_on": ["Invoice"]}, FakeAI())
    (rec,) = rows_of(root, out.result)
    assert rec.values == ["INV-7", "Northwind", "5,000.00", "Paid"], rec.values          # never "Open"
    # a field cannot both name the record and tell its events apart: said back, nothing run
    out = go(root, {"what": "an invoice", "fields": head, "query": "", "match_on": ["Invoice"],
                    "event_on": ["Invoice"]}, FakeAI(), chat="chat0002")
    assert out.result is None and "cannot both say which record it is" in out.result_text


def test_with_event_on_a_blank_of_the_newest_event_stays_blank_and_says_what_other_events_hold(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    head = ["Site", "Contractor", "Budget", "Finished"]
    mb.mail("2023 jobs", "attached", date="2023-05-01T10:00:00Z", files=[("a.xlsx", "xlsx", xlsx(sheet("A", [
        head, ["Pier 4", "Bluepeak Builders", "120,000", "2023-04-30"]])))])
    mb.mail("2024 jobs", "attached", date="2024-05-01T10:00:00Z", files=[("b.xlsx", "xlsx", xlsx(sheet("B", [
        head, ["Pier 4", "Fabrikam Works", "95,000", ""]])))])
    root = mb.build()
    out = go(root, {"what": "a construction contract", "fields": head, "query": "", "match_on": ["Site"],
                    "event_on": ["Contractor"]}, FakeAI())
    (rec,) = rows_of(root, out.result)
    assert rec.values == ["Pier 4", "Fabrikam Works", "95,000", ""]           # the 2024 contract is not finished
    assert "2023-04-30" in rec.cells["Finished"]["note"]
    ev = sorted(tuple(r.values) for r in rows_of(root, out.events_result))
    assert ev == [("Pier 4", "Bluepeak Builders", "120,000", "2023-04-30"), ("Pier 4", "Fabrikam Works", "95,000", "")]


def test_a_file_sent_again_later_is_as_old_as_its_first_email(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    old = xlsx(sheet("T", [["Name", "Client"], ["Kavya Raghunathan", "Northwind"]]))
    mb.mail("Tracker", "attached", date="2024-01-10T10:00:00Z", files=[("t.xlsx", "xlsx", old)])
    mb.mail("Update", "attached", date="2024-03-10T10:00:00Z", files=[("t2.xlsx", "xlsx", xlsx(sheet("T", [
        ["Name", "Client", "Note"], ["Kavya Raghunathan", "Bluepeak", "moved"]])))])
    mb.mail("Fwd: Tracker", "old one again", date="2024-06-10T10:00:00Z", files=[("t.xlsx", "xlsx", old)])
    root = mb.build()
    out = go(root, {"what": "a person", "fields": ["Name", "Client"], "query": "", "match_on": ["Name"]}, FakeAI())
    (rec,) = rows_of(root, out.result)
    assert rec.values == ["Kavya Raghunathan", "Bluepeak"]                    # the March file is the newer data


def test_the_same_event_written_in_two_sources_stays_one(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    head = ["Name", "Client", "Start"]
    mb.mail("Tracker", "attached", date="2024-02-01T10:00:00Z", files=[("t.xlsx", "xlsx", xlsx(sheet("T", [
        head, ["Kavya Raghunathan", "Northwind", "2024-01-08"]])))])
    mb.mail("Tracker copy", "attached", date="2024-03-01T10:00:00Z", files=[("t2.xlsx", "xlsx", xlsx(sheet("T", [
        ["Name", "Client", "Start", "Phone"], ["Kavya Raghunathan", "", "2024-01-08", "555-0101"]])))])
    root = mb.build()
    sp = {"what": "a person who started", "fields": ["Name", "Client", "Start", "Phone"], "query": "",
          "match_on": ["Name"], "contact": {"name": "Name", "phone": "Phone"}}
    out = go(root, sp, FakeAI())
    (rec,) = rows_of(root, out.result)
    assert rec.values == ["Kavya Raghunathan", "Northwind", "2024-01-08", "555-0101"]   # one event: filled
    assert not out.events_result


def test_records_found_are_never_said_to_be_none(tmp_path):
    root = _two_projects(tmp_path)
    out = go(root, {"what": "a person", "fields": ["Name"], "query": "", "match_on": ["Name"]}, FakeAI())
    assert out.n_records == 2 and "No record of this kind was found" not in out.result_text
    out = go(root, {"what": "an invoice", "fields": ["Invoice number"], "query": "", "match_on": ["Invoice number"]},
             FakeAI(), chat="chat0002")
    assert out.n_records == 0 and "No record of this kind was found" in out.result_text


# ------------------------------------------------------------------------------------------------ identity
def test_one_per_a_contact_field_most_rows_lack_joins_by_name_and_says_so(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("List A", "attached", files=[("a.xlsx", "xlsx", xlsx(sheet("A", [
        ["Name", "Email", "Site"], ["Kavya Raghunathan", "", "Pier 4"], ["Ravi Kumar", "", "Pier 9"],
        ["Lena Moreau", "lena@contoso.test", "Dock 2"]])))])
    mb.mail("List B", "attached", files=[("b.xlsx", "xlsx", xlsx(sheet("B", [
        ["Name", "Email", "Site"], ["Kavya Raghunathan", "", "Pier 4"], ["Ravi Kumar", "", "Pier 9"]])))])
    root = mb.build()
    sp = {"what": "a worker", "fields": ["Name", "Email", "Site"], "query": "", "match_on": ["Email"],
          "one_per": "Email", "contact": {"name": "Name", "email": "Email"}}
    out = go(root, sp, FakeAI())
    names = sorted(r.values[0] for r in rows_of(root, out.result))
    assert names == ["Kavya Raghunathan", "Lena Moreau", "Ravi Kumar"], names          # not 5 rows
    assert "Records were joined by name" in out.result_text


# ------------------------------------------------------------------------------------------------ names
def test_two_names_that_are_different_people_are_never_joined():
    vals = ["Dan Lee", "Ed Lane", "Mary Ann", "Myra Ann", "Kavya Raghunathan", "Kavya Ragunathan",
            "Dana Whitfield", "Danawhit Field", "KUMAR Ravi", "Ravi Kumar", "Lena Moreaux", "Lena Moreaus"]
    groups, _amb = collect.same_groups(vals)
    as_names = sorted(sorted(vals[i] for i in g) for g in groups)
    for one in ("Dan Lee", "Ed Lane", "Mary Ann", "Myra Ann"):
        assert [one] in as_names, one                                            # letters are never sorted
    assert ["Kavya Raghunathan", "Kavya Ragunathan"] in as_names                 # a dropped letter: one name
    assert ["Lena Moreaus", "Lena Moreaux"] in as_names                          # one changed: a spelling (the
    # contact details tell two such people apart: see the next tests)
    assert ["Dana Whitfield", "Danawhit Field"] in as_names                      # spacing: one name
    assert ["KUMAR Ravi", "Ravi Kumar"] in as_names                              # word order: one name


def test_containment_joins_people_but_never_other_things():
    people, _ = collect.same_groups(["Priya Nair", "Anu Priya Nair"])
    assert sorted(map(sorted, people)) == [[0, 1]]
    orgs, _ = collect.same_groups(["Acme Corp", "Acme Corp East", "Premium Plan", "Premium Plan Annual"],
                                  names=False)
    assert sorted(map(sorted, orgs)) == [[0], [1], [2], [3]]


def test_a_one_letter_spelling_with_other_contact_details_is_two_people(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Staff", "attached", files=[("s.xlsx", "xlsx", xlsx(sheet("S", [
        ["Name", "Email"], ["Sara Jansen", "sara.jansen@northwind.test"], ["Sara Jensen", "sjensen@contoso.test"],
        ["Kavya Raghunathan", "kavya@bluepeak.test"], ["Kavya Ragunathan", ""]])))])
    root = mb.build()
    sp = {"what": "a worker", "fields": ["Name", "Email"], "query": "", "match_on": ["Name"], "one_per": "Name",
          "contact": {"name": "Name", "email": "Email"}}
    out = go(root, sp, FakeAI())
    got = sorted(r.values[0] for r in rows_of(root, out.result))
    assert got == ["Kavya Raghunathan", "Sara Jansen", "Sara Jensen"], got


def test_one_name_with_other_contact_details_is_two_records_and_said(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Staff", "attached", files=[("s.xlsx", "xlsx", xlsx(sheet("S", [
        ["Name", "Email", "Site"], ["Ravi Kumar", "ravi.k@northwind.test", "Pier 4"],
        ["Ravi Kumar", "rkumar@contoso.test", "Dock 2"], ["Lena Moreau", "", "Yard 7"]])))])
    mb.mail("Staff 2", "attached", files=[("s2.xlsx", "xlsx", xlsx(sheet("S", [
        ["Name", "Email", "Site"], ["Ravi Kumar", "", "Pier 4"], ["Lena Moreau", "lena@fabrikam.test", "Yard 7"]])))])
    root = mb.build()
    sp = {"what": "a worker", "fields": ["Name", "Email", "Site"], "query": "", "match_on": ["Name", "Site"],
          "one_per": "Name", "contact": {"name": "Name", "email": "Email"}}
    out = go(root, sp, FakeAI())
    got = sorted((r.values[0], r.values[1]) for r in rows_of(root, out.result))
    assert got == [("Lena Moreau", "lena@fabrikam.test"), ("Ravi Kumar", "ravi.k@northwind.test"),
                   ("Ravi Kumar", "rkumar@contoso.test")], got
    assert "kept apart: two people of one name" in out.result_text


def test_joined_by_name_two_people_of_one_name_stay_two_and_one_person_written_two_ways_is_one(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    head = ["Name", "Email", "City"]
    mb.mail("A", "attached", date="2024-01-10T10:00:00Z", files=[("a.xlsx", "xlsx", xlsx(sheet("A", [
        head, ["Arjun Mehta", "arjun.mehta@northwind.test", "Austin"], ["Kavya Raghunathan", "kavya@bluepeak.test", "Denver"]])))])
    mb.mail("B", "attached", date="2024-02-10T10:00:00Z", files=[("b.xlsx", "xlsx", xlsx(sheet("B", [
        head, ["Arjun Mehta", "amehta@contoso.test", "Boston"], ["Raghunathan Kavya", "kavya@bluepeak.test", "Denver"],
        ["Tomas Berg", "", "Oslo"]])))])
    mb.mail("C", "attached", date="2024-03-10T10:00:00Z", files=[("c.xlsx", "xlsx", xlsx(sheet("C", [
        head, ["Tomas Berg", "tomas@fabrikam.test", "Oslo"], ["Tomas Bergg", "", "Bergen"]])))])
    root = mb.build()
    out = go(root, {"what": "a person", "fields": head, "query": "", "match_on": ["Name"],
                    "contact": {"name": "Name", "email": "Email"}}, FakeAI())
    recs = rows_of(root, out.result)
    arjun = sorted(r.values[1] for r in recs if r.values[0] == "Arjun Mehta")
    assert arjun == ["amehta@contoso.test", "arjun.mehta@northwind.test"]          # two people: never one row
    assert all("other contact details" in r.cells["Name"]["note"] for r in recs if r.values[0] == "Arjun Mehta")
    kavya = [r for r in recs if "Kavya" in r.values[0]]
    assert len(kavya) == 1 and "joined by the same contact details" in kavya[0].cells["Name"]["note"]
    # a row without an email joins its name's record; a name one letter apart with no shared detail stays apart
    tomas = sorted((r.values[0], r.values[1]) for r in recs if r.values[0].startswith("Tomas"))
    assert tomas == [("Tomas Berg", "tomas@fabrikam.test"), ("Tomas Bergg", "")]
    assert "People: 1 name(s) had rows with other contact details" in out.result_text
    assert "1 record(s) of one name written another way with the same email or phone were joined" in out.result_text


def test_a_spreadsheet_that_could_not_be_read_is_named_in_the_summary(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Orders", "attached", date="2024-01-10T10:00:00Z", files=[("orders.xlsx", "xlsx", xlsx(sheet("O", [
        ["Order", "Customer"], ["O-1", "Northwind"]])))])
    mb.mail("Orders late", "attached", date="2024-01-11T10:00:00Z",
            files=[("orders-late.xlsx", "xlsx", b"PK\x03\x04 broken")])
    root = mb.build()
    out = go(root, {"what": "an order", "fields": ["Order", "Customer"], "query": "", "match_on": ["Order"]}, FakeAI())
    assert out.n_records == 1
    assert "Files not read: 1 spreadsheet(s) in scope could not be read" in out.result_text
    assert "orders-late.xlsx (failed)" in out.result_text


def test_two_rows_of_one_table_are_never_joined_by_their_contact_details(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    head = ["Name", "Email", "Project"]
    mb.mail("T", "attached", date="2024-01-10T10:00:00Z", files=[("t.xlsx", "xlsx", xlsx(sheet("T", [
        head, ["Kavya Raghunathan", "kavya@bluepeak.test", "Atlas"], ["Raghunathan Kavya", "kavya@bluepeak.test", "Beacon"]])))])
    root = mb.build()
    out = go(root, {"what": "a person on a project", "fields": head, "query": "", "match_on": ["Name"],
                    "contact": {"name": "Name", "email": "Email"}}, FakeAI())
    assert sorted(r.values[2] for r in rows_of(root, out.result)) == ["Atlas", "Beacon"]      # two rows, two records
