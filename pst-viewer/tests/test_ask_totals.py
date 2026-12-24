"""Totals over things that each come as a document of their own: sent again, forwarded, chased, corrected, credited, two in one
email, in two currencies, or as a scan nobody can read. Made-up mailbox, scripted AI, no cost."""
from __future__ import annotations

import re
from datetime import date

import pytest

from pstviewer import artifacts, askagent, askwork, charts, collect, indexdb, mask, workspace

from collect_mailbox import FakeAI, Mailbox, parse_lines, sheet, xlsx

RHEA, OMAR = ("Rhea Castellan", "rhea@northwind.test"), ("Omar Haddad", "omar@fabrikam.test")
FIELDS = ["Invoice no.", "Date", "Amount"]


class Reader(FakeAI):
    """Every invoice number of every source, with the day and the amount written beside it there (FakeAI gives each truth record
    once a request, from the first source that names it)."""

    def _extract(self, req):
        lines, recs = parse_lines(req.user), []
        known = req.user.split("KNOWN (already found", 1)[1].split("=== SOURCE", 1)[0] if "KNOWN (already found" in req.user else ""
        for source in dict.fromkeys(s for _n, s, _t in lines):
            mine = [(n, x) for n, s, x in lines if s == source and not x.startswith("Email of")]
            numbers = list(dict.fromkeys(m for _n, x in mine for m in re.findall(r"(?:INV|CN)-\d+", x)))
            if any(k.startswith("CN") for k in numbers):
                numbers = [k for k in numbers if k.startswith("CN")]
            for k in numbers:
                if f"Invoice no.={k}" in known:
                    continue
                n0 = next(n for n, x in mine if k in x)
                got = [{"field": 1, "value": k, "from": n0, "to": n0}]
                for f, pat in ((2, r"\d{4}-\d\d-\d\d"), (3, r"-?[$€][\d,.]*\d")):
                    for n, x in mine:
                        part = (x.split(k, 1)[1] if k in x else "") if len(numbers) > 1 else x
                        if m := re.search(pat, part):
                            got.append({"field": f, "value": m.group(0), "from": n, "to": n})
                            break
                recs.append({"values": got})
        return {"records": recs}


def _paper(number: str, day: str, amount: str) -> bytes:
    return f"INVOICE\nInvoice no.: {number}\nInvoice date: {day}\nTotal due: {amount}\n".encode()


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    root = tmp_path_factory.mktemp("totals") / "mb"
    mb = Mailbox(root)
    first = ("inv101.txt", "txt", _paper("INV-101", "2024-01-31", "$1,200.00"))
    mb.mail("Invoice INV-101", "Please find the invoice attached.", sender=RHEA, date="2024-02-01T10:00:00Z", files=[first])
    mb.mail("FW: Invoice INV-101", "Forwarding the same.", sender=OMAR, date="2024-02-03T10:00:00Z", files=[first])
    mb.mail("Reminder", "Invoice INV-101 for $1,200.00 is overdue, and INV-102 of $500.00 is due next week.", sender=RHEA, date="2024-03-10T10:00:00Z")
    mb.mail("Invoice INV-102", "Attached.", sender=RHEA, date="2024-02-20T10:00:00Z", files=[("inv102.txt", "txt", _paper("INV-102", "2024-02-15", "$500.00"))])
    mb.mail("Corrected invoice INV-102", "The hours were wrong, this one replaces the first.", sender=RHEA, date="2024-03-20T10:00:00Z",
            files=[("inv102r.txt", "txt", _paper("INV-102", "2024-02-15", "$450.00"))])
    mb.mail("Credit note CN-7", "Attached is our credit note for INV-101.", sender=RHEA, date="2024-04-01T10:00:00Z",
            files=[("cn7.txt", "txt", b"CREDIT NOTE\nCredit note no.: CN-7\nFor invoice: INV-101\nDate: 2024-03-31\nCredit: -$100.00\n")])
    mb.mail("Two invoices", "Two in one: INV-103 dated 2024-04-30 for $700.00 and INV-104 dated 2024-04-30 for €800.00.", sender=RHEA, date="2024-05-01T10:00:00Z")
    mb.mail("Invoice INV-105", "INV-105: see the scan.", sender=RHEA, date="2024-06-01T10:00:00Z", files=[("inv105.pdf", "pdf", b"%PDF-1.4 broken")])
    mb.mail("The rates", "attached", sender=OMAR, date="2024-06-02T10:00:00Z", files=[("rates.xlsx", "xlsx", xlsx(sheet("Rates", [
        ["Vendor", "Item", "Amount", "Currency"], ["Bluepeak", "A", 100, "USD"], ["Bluepeak", "B", 200, "EUR"], ["Contoso", "C", 300, "USD"], ["Contoso", "D", None, "USD"]])))])
    mb.build()
    out = collect.run({"what": "an invoice Northwind sent", "fields": FIELDS, "query": "invoice OR invoices", "match_on": ["Invoice no."],
                       "scope": {"sheets": False, "emails": True}},
                      collect.Ctx(session_dir=root, chat="chat0001", call=Reader([]), today=date(2026, 12, 1), batch_tokens=500))
    ws = workspace.Workspace.open(root, "chat0001", create=False)
    yield root, out, ws
    ws.close()


def _name(ws) -> str:
    return next(i.name for i in ws.catalog() if i.name.startswith("collect") and not i.name.endswith("_events"))


def test_each_document_is_one_record_and_the_corrected_one_counts(made):
    _root, out, ws = made
    assert out.error is None, out.error
    rows = {r.values[0]: r for r in ws.iter_rows(_name(ws))}
    assert {k: r.values[2] for k, r in rows.items()} == {"INV-101": "$1,200.00", "INV-102": "$450.00", "CN-7": "-$100.00", "INV-103": "$700.00",
                                                         "INV-104": "€800.00", "INV-105": ""}
    assert "$500.00" in str(rows["INV-102"].cells["Amount"])                    # and the older version's amount is kept beside it


def test_a_scan_that_came_with_the_emails_is_named(made):
    """Its invoice stood in the list with a blank amount, under "Read: 8 of 8 emails"."""
    out = made[1]
    assert re.search(r"Not read: 1 file\(s\) that came with these emails .*inv105\.pdf in #8", out.result_text)


def test_a_sum_says_what_makes_it_no_total(made):
    ws = made[2]
    name = _name(ws)
    def notes(q: str) -> str:
        r = workspace.run_sql(ws, q)
        assert r.ok, r.text
        return " ".join(r.notes)
    both = notes(f"SELECT SUM(num(Amount)) AS total FROM {name}")
    assert "different currencies (USD: 4 rows, 2,250.00, EUR: 1 row, 800.00): that is no total" in both
    assert "1 of the 6 rows it adds have no number there" in both
    assert "added twice" in notes(f"SELECT SUM(num(Amount)) AS total FROM {name}_events") and "added twice" not in both
    assert "drops which is which" in notes(f"SELECT \"Invoice no.\", num(Amount) AS amount FROM {name}")
    fine = notes(f"SELECT currency(Amount) AS money, SUM(num(Amount)) AS total FROM {name} WHERE Amount <> '' GROUP BY currency(Amount)")
    assert "no total" not in fine and "have no number" not in fine
    with_it = notes(f"WITH a AS (SELECT Amount AS paid FROM {name}) SELECT SUM(num(paid)) AS total FROM a")
    assert "USD: 4 rows" in with_it
    # the currency in a column of its own beside plain numbers
    of_sheet = "cell(cells, header, 'Amount')"
    assert "USD: 2 rows, 400.00, EUR: 1 row, 200.00" in notes(f"SELECT SUM(num({of_sheet})) FROM sheet_records")
    assert "no total" not in notes(f"SELECT SUM(num({of_sheet})) FROM sheet_records WHERE cell(cells, header, 'Vendor') = 'Contoso'")


def test_a_name_written_nowhere_is_said_when_a_sum_finds_nothing(made, tmp_path):
    """A misspelled company gave one empty row, and the AI read it as "no invoices"."""
    root, _out, _ws = made
    conn = indexdb.open_mail(root)
    kept: dict = {}
    (tmp_path / "ask").mkdir()
    box = askagent.Mailbox(conn, askagent.sizes(True, 250_000, 8_000))
    box.work = askwork.AgentWork(session_dir=root, ask_dir=tmp_path / "ask", ask="b" * 16, chat="nowhere001", conn=conn, masker=mask.Masker(), call=None,
                                 cpt=4.0, tz_min=0, today=date(2026, 12, 1), room_tokens=20_000, result_chars=20_000, get=lambda k, d=None: kept.get(k, d), put=kept.__setitem__)

    def notes(where: str, what: str = "SUM(num(cell(cells, header, 'Amount'))) AS total") -> str:
        box.app, box._found_words = [], {}              # each as the first thing asked
        box.run({"tool": "sql", "args": {"query": f"SELECT {what} FROM sheet_records WHERE {where}"}})
        return " ".join(box.app)
    vendor = "cell(cells, header, 'Vendor')"
    for where in (f"{vendor} = 'Bluepaek'", f"{vendor} LIKE '%bluepaek%'", f"lower({vendor}) IN ('bluepaek', 'contosso')"):
        said = notes(where)
        assert "written nowhere" in said and "paek (nearest spelling here: bluepeak)" in said.lower(), said
        assert "Vendor" not in said.split("written nowhere:")[1].split(".")[0]          # a column's name is no word looked for
    assert "written nowhere" in notes(f"{vendor} = 'Bluepaek'", "row_no, _src")                # no row at all
    assert "written nowhere" not in notes(f"{vendor} = 'Bluepeak'")
    conn.close()


TWO = {"columns": ["Invoice no.", "Amount", "Vendor"], "rows": [["INV-1", "$450.00", "Northwind"], ["INV-2", "€800.00", "Northwind"], ["INV-3", "$100.00", "Contoso"]]}
ONE = {"columns": TWO["columns"], "rows": [["INV-2", "€800.00", "Northwind"], ["INV-5", "€200.50", "Contoso"]]}


def _csv(source, column, **more):
    return artifacts.make_file({"format": "csv", "title": "t", "parts": [{"type": "table", "source": "a", "columns": ["Invoice no.", column], **more}]}, {"a": source})


def test_a_file_never_writes_euros_under_a_dollar_sign():
    money = {"name": "Amount", "format": "currency"}
    assert _csv(TWO, "Amount").ok                                               # as written: each keeps its sign
    for made_ in (_csv(TWO, money), _csv(TWO, money, totals={"Amount": "sum"}), _csv(TWO, money, sort=[{"column": "Amount"}])):
        assert not made_.ok and "different currencies (USD 2, EUR 1)" in made_.error
    fine = _csv(ONE, money, totals={"Amount": "sum"})
    assert fine.ok and b"1000.5" in fine.data and "is in EUR, so it is shown with that sign" in fine.summary


def test_a_chart_is_of_one_currency():
    spec = {"type": "bar", "x": "Vendor", "y": "Amount", "agg": "sum", "format": "currency"}
    with pytest.raises(charts.SpecError, match="different currencies"):
        charts.build(spec, TWO)
    c = charts.build(spec, ONE)
    assert c.y_format.symbol == "€"
    assert charts.build({**spec, "agg": "count", "format": None}, TWO).series[0].values == [2, 1]
