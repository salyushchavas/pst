"""Emails written as a form of a list's own fields ("Name: …", "Vendor: …", "Rate: …", "Start date: …") are found by code
and read beside the spreadsheets (mailforms.py, collect). Made-up names only."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from pstviewer import collect, indexdb, mailforms, workspace

from collect_mailbox import FakeAI, Mailbox, sheet, xlsx

FIELDS = ["Name", "Email", "Vendor", "Rate", "Start date"]
ROLES = {"name": "Name", "email": "Email"}
FORM = """Hi team,

Please find the details below.

Name: {name}
Email id: {mail}

Client Name: Contoso
Vendor Details: {vendor}
PO Rate: {rate}
Estimated Start Date (tentative): {start}

Thanks,
Lena Moreau
Phone: (202) 555-0142
"""


def _form(**k) -> str:
    return FORM.format(**{"name": "Omar Haddad", "mail": "omar@mailbox.test", "vendor": "Bluepeak LLC", "rate": "$61/hr",
                          "start": "03/04/2024", **k})


def test_a_line_serves_the_field_its_label_names():
    s = lambda a, b: mailforms.serves(a, b, FIELDS, ROLES)  # noqa: E731
    assert s("Name", "Omar Haddad") == "Name" and s("Full Name (as per ID)", "Omar Haddad") == "Name"
    assert s("Vendor Name", "Bluepeak LLC") == "Vendor" and s("Marketing Email id", "o@mailbox.test") == "Email"
    assert s("PO Rate", "$61/hr") == "Rate" and s("Start Date", "03/04/2024") == "Start date"
    assert s("Start Date", "to be confirmed") == "" and s("Name", "Order 17") == "" and s("Subject", "Vendor rate") == ""


def test_a_form_is_one_run_of_lines_and_never_a_signature_or_a_mail_header():
    got = mailforms.form_in(_form(), FIELDS, ROLES)
    assert got == {"Name": "Omar Haddad", "Email": "omar@mailbox.test", "Vendor": "Bluepeak LLC", "Rate": "$61/hr",
                   "Start date": "03/04/2024"}
    apart = "Name: Omar Haddad\n" + "Some words.\n" * 5 + "Vendor: Bluepeak\nRate: $5\nStart date: 03/04/2024\n"
    assert "Name" not in mailforms.form_in(apart, FIELDS, ROLES)
    assert mailforms.form_in("From: Omar Haddad\nSent: 03/04/2024\nTo: x\nSubject: Vendor\n", FIELDS, ROLES) == {}
    assert [mailforms.needed(n) for n in (2, 3, 4, 5, 6, 10)] == [0, 0, 4, 4, 5, 7]


def _box(tmp_path: Path) -> Path:
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Sheet", "attached", date="2024-01-05T10:00:00Z", files=[("p.xlsx", "xlsx", xlsx(sheet("P", [
        FIELDS, ["Ravi Kumar", "ravi@mailbox.test", "Northwind", "55", "2024-01-02"],
        ["Rhea Castelan", "", "Fabrikam", "5", "2024-01-03"]])))])
    mb.mail("CONFIRMATION - RHEA CASTELLAN", _form(name="RHEA CASTELLAN", mail="rhea@mailbox.test"), date="2024-03-01T10:00:00Z", sender=("Lena Moreau", "lena@contoso.test"))
    mb.mail("RE: CONFIRMATION - RHEA CASTELLAN", "Noted.\n\n" + _form(name="RHEA CASTELLAN", mail="rhea@mailbox.test"), date="2024-05-01T10:00:00Z")   # the same form quoted
    mb.mail("CONFIRMATION - KENJI SATO", _form(name="Kenji Sato", rate="$70/hr").replace("Email id: omar@mailbox.test\n", "") +
            "Email: lena@contoso.test\n", date="2024-03-02T10:00:00Z",
            sender=("Lena Moreau", "lena@contoso.test"))
    mb.mail("Lunch", "Name: Priya Nair\nRate: $9\n", date="2024-03-03T10:00:00Z")                      # two fields: no form
    return mb.build()


def _spec(**k) -> dict:
    return {"what": "a person who works for a vendor", "fields": FIELDS, "query": "", "match_on": ["Name"], "one_per": "Name",
            "scope": {"sheets": True, "emails": False}, **k}


def test_the_finder_takes_each_form_once_the_first_time_it_was_sent(tmp_path):
    conn = indexdb.open_mail(_box(tmp_path))
    try:
        got, more = mailforms.find(conn, FIELDS, "Name", ROLES, eligible=indexdb.eligible_sql("i"))
        none, _m = mailforms.find(conn, FIELDS[:3], "Name", ROLES, eligible=indexdb.eligible_sql("i"))
    finally:
        conn.close()
    assert [(f.date[:10], f.values["Name"]) for f in got] == [("2024-03-02", "Kenji Sato"), ("2024-03-01", "RHEA CASTELLAN")]
    assert not more and none == []


def test_a_list_from_spreadsheets_also_reads_the_emails_written_as_its_form(tmp_path):
    root = _box(tmp_path)
    ai = FakeAI([{"Name": "RHEA CASTELLAN", "Email": "rhea@mailbox.test", "Vendor": "Bluepeak LLC", "Rate": "$61/hr", "Start date": "03/04/2024"},
                 {"Name": "Kenji Sato", "Email": "lena@contoso.test", "Vendor": "Bluepeak LLC", "Rate": "$70/hr", "Start date": "03/04/2024"},
                 {"Name": "Priya Nair", "Rate": "$9"}], anchor="Name", strict=True)
    out = collect.run(_spec(), collect.Ctx(session_dir=root, chat="chat0001", call=ai, today=date(2024, 12, 1)))
    assert out.error is None, out.error
    ws = workspace.Workspace.open(root, "chat0001", create=False)
    try:
        rs = {r.values[0].upper(): r for r in ws.iter_rows(out.result)}
    finally:
        ws.close()
    assert sorted(rs) == ["KENJI SATO", "RAVI KUMAR", "RHEA CASTELLAN"]               # the one only an email has is here; Priya is not
    o = rs["RHEA CASTELLAN"]                                                           # joined with the sheet's "Rhea Castelan"
    assert o.values[1:5] == ["rhea@mailbox.test", "Bluepeak LLC", "$61/hr", "03/04/2024"]
    assert o.values[5] == "1 spreadsheet row in 1 file, 1 email" and o.cells["Rate"]["src"][0].startswith("e:")
    assert rs["KENJI SATO"].values[1] == ""                                         # the writer's signature, not his address
    assert "2 emails written as a form of these fields" in out.result_text and "The other emails were not read" in out.result_text
    assert ai.kinds["collect_records"] == 1


def test_no_form_is_looked_for_when_emails_are_read_anyway_or_no_ai_can_read_them(tmp_path):
    root = _box(tmp_path)
    out = collect.run(_spec(), collect.Ctx(session_dir=root, chat="chat0002", call=None, today=date(2024, 12, 1)))
    assert out.n_records == 2
    ai = FakeAI([], anchor="Name")
    out = collect.run(_spec(scope={"sheets": True, "emails": True}), collect.Ctx(session_dir=root, chat="chat0003", call=ai, today=date(2024, 12, 1)))
    assert "written as a form" not in out.result_text
