"""What a query's total must say or not do: equal rows of two months, two sheets of one workbook, amounts written as text, a join that
repeats rows, two people under one name key. Made-up mailbox, no AI, no cost."""
from __future__ import annotations

from datetime import date

import pytest

from pstviewer import askwork, indexdb, mask, workspace

from collect_mailbox import FakeAI, Mailbox, sheet, xlsx

RHEA, OMAR = ("Rhea Castellan", "rhea@northwind.test"), ("Omar Haddad", "omar@bluepeak.test")
PAY = ["Payee", "Amount"]


def _work(tmp_path, files, mails=()):
    mb = Mailbox(tmp_path / "mb")
    for n, (name, *sheets) in enumerate(files):
        mb.mail(f"File {n}", "See the file.", sender=RHEA, date=f"2026-0{n + 1}-15T10:00:00Z", files=[(name, "xlsx", xlsx(*sheets))])
    for n, (who, subject) in enumerate(mails):
        mb.mail(subject, "Hello.", sender=who, date=f"2026-08-0{n + 1}T10:00:00Z")
    root = mb.build()
    kept: dict = {}
    return askwork.AgentWork(session_dir=root, ask_dir=tmp_path / "ask", ask="b" * 16, chat="orders0001", conn=indexdb.open_mail(root), masker=mask.Masker(),
                             call=FakeAI([]), cpt=4.0, tz_min=0, today=date(2026, 12, 1), room_tokens=20_000, result_chars=20_000,
                             get=lambda k, d=None: kept.get(k, d), put=kept.__setitem__)


def _sql(work, query):
    work.app = []
    out = work.run("sql", {"query": query})
    return out, " ".join(work.app)


APRIL = ("Payments April 2026.xlsx", sheet("Main", [PAY, ["Lena Moreau", 18000], ["Kenji Sato", 8500]]))
MAY = ("Payments May 2026.xlsx", sheet("Main", [PAY, ["Lena Moreau", 18000], ["Kenji Sato", 18000]]))
SUM = "SELECT SUM(num(cell(cells, header, 'Amount'))) AS total FROM sheet_records"


def test_an_equal_payment_of_another_month_is_told(tmp_path):
    work = _work(tmp_path, [APRIL, MAY])
    out, notes = _sql(work, SUM)
    assert "44500" in out.replace(",", "") and '"total" 62,500 (here 44,500)' in notes and '"Payments April 2026.xlsx"' in notes
    _, notes = _sql(work, SUM + " WHERE file_name LIKE 'Payments%'")
    assert '"total" 62,500 (here 44,500)' in notes                     # files named by one pattern, too
    _, notes = _sql(work, "SELECT cell(cells, header, 'Payee') AS payee, SUM(num(cell(cells, header, 'Amount'))) AS total FROM sheet_records GROUP BY 1")
    assert "1 of its 2 rows give other numbers" in notes and '"total" of "Lena Moreau": 36,000, here 18,000' in notes
    _, notes = _sql(work, "SELECT cell(cells, header, 'Payee') AS payee FROM sheet_records")
    assert "each period's row kept: 4 rows (here 3)" in notes
    assert "Equal rows stand" not in _sql(work, SUM.replace("sheet_records", "file_records"))[1]


def test_a_list_sent_again_is_one_list(tmp_path):
    work = _work(tmp_path, [("Payments.xlsx", APRIL[1]), ("Payments final v1.2.xlsx", APRIL[1])])
    out, notes = _sql(work, SUM)
    assert "26500" in out.replace(",", "") and "Equal rows stand" not in notes


def test_two_sheets_of_one_workbook_are_never_merged(tmp_path):
    work = _work(tmp_path, [("Year.xlsx", sheet("One", [PAY, ["Lena Moreau", 18000], ["Kenji Sato", 8500]]), sheet("Two", [PAY, ["Lena Moreau", 18000], ["Kenji Sato", 900]]))])
    assert "45400" in _sql(work, SUM)[0].replace(",", "")


@pytest.mark.parametrize("name,period", [("Payroll_April'2026_Main.xlsx", "2026 apr"), ("Hours 2026-05-02.xlsx", "2026 5.2."), ("Q3 results.xlsx", "q3"), ("Week 12.xlsx", "w12"),
                                         ("Timesheet 04.15.2026.csv", "4.15.26"), ("Roster.xlsx", ""), ("Roster v1.2.xlsx", ""), ("Marketing decks.xlsx", ""), ("Team 12.xlsx", "")])
def test_what_period_a_name_gives(name, period):
    assert workspace._period_named(name) == period


RATES = ("Rates.xlsx", sheet("Main", [["Name", "Rate", "Since"], ["Lena Moreau", "$900.00", "3/1/2026"], ["Kenji Sato", "$1,200.00", "11/5/2024"], ["Priya Nair", "$75.00", "2/9/2025"]]))
CELL = "cell(cells, header, '{}')"


@pytest.mark.parametrize("query,said", [
    ("SELECT SUM({}) AS t FROM sheet_records".format(CELL.format("Rate")), "SUM takes such a text as 0"),
    ("SELECT MAX({}) AS t FROM sheet_records".format(CELL.format("Rate")), "MAX compares them letter by letter"),
    ("SELECT {} AS n, {} AS r FROM sheet_records ORDER BY {} DESC LIMIT 1".format(CELL.format("Name"), CELL.format("Rate"), CELL.format("Rate")), "ORDER BY compares"),
    ("SELECT {} AS n, {} AS r FROM sheet_records ORDER BY r DESC LIMIT 1".format(CELL.format("Name"), CELL.format("Rate")), "ORDER BY compares"),
    ("SELECT MIN({}) AS t FROM sheet_records".format(CELL.format("Since")), ""),
])
def test_amounts_written_as_text(tmp_path, query, said):
    _, notes = _sql(_work(tmp_path, [RATES]), query)
    assert said in notes and ("This result is wrong: use num(" in notes if said else "letter by letter" not in notes or "iso_date(" in notes)


@pytest.mark.parametrize("query", [
    "SELECT MAX(num({})) AS t FROM sheet_records".format(CELL.format("Rate")),
    "SELECT {} AS n FROM sheet_records ORDER BY num({}) DESC LIMIT 1".format(CELL.format("Name"), CELL.format("Rate")),
    "SELECT {} AS n FROM sheet_records ORDER BY n".format(CELL.format("Name")), "SELECT MAX(date) AS d FROM emails", "SELECT subject FROM emails ORDER BY date DESC, subject LIMIT 5",
])
def test_nothing_is_said_of_a_query_that_is_right(tmp_path, query):
    assert "letter by letter" not in _sql(_work(tmp_path, [RATES]), query)[1]


STARTS = ("Starts.xlsx", sheet("Main", [["Name", "Since", "Left"], ["Lena Moreau", "2025-03-01", "2025-06-01"], ["Kenji Sato", "03/09/2025", "2025-06-30"], ["Priya Nair", "3/24/2025", "2025-07-01"],
                                        ["Omar Haddad", "4/2/2025", "2025-07-02"]]))
NAME, SINCE, LEFT = CELL.format("Name"), CELL.format("Since"), CELL.format("Left")


@pytest.mark.parametrize("query,gives", [
    (f"SELECT {NAME} AS n, _src FROM sheet_records WHERE {SINCE} LIKE '2025-03%'", "3 rows, here 1"),
    (f"SELECT {NAME} AS n FROM sheet_records WHERE coalesce({SINCE}, {LEFT}) BETWEEN '2025-03-01' AND '2025-03-31';", "3 rows, here 1"),
    (f"SELECT {NAME} AS n FROM sheet_records WHERE substr({SINCE}, 1, 7) = '2025-03' ORDER BY n", "3 rows, here 1"),
    (f"SELECT count(*) AS n FROM sheet_records WHERE {SINCE} >= '2025-03-01' AND {SINCE} < '2025-04-01'", "other values than here"),
    (f"WITH s AS (SELECT {NAME} AS n, {SINCE} AS since FROM sheet_records) SELECT s.n FROM s WHERE s.since < '2025-04-01' -- until April", "3 rows, here 2"),
    (f"SELECT {NAME} AS n FROM sheet_records WHERE strftime('%Y-%m', {SINCE}) = '2025-04'", "1 rows, here 0"),          # and where nothing was found
])
def test_days_written_in_two_ways_and_compared_as_text(tmp_path, query, gives):
    """3 of 11 starts were listed: the others were written another way, and no word was said."""
    notes = _sql(_work(tmp_path, [STARTS]), query)[1]
    assert f"With each read as a day this query gives {gives}. This result is wrong: compare iso_date(x)" in notes, notes


@pytest.mark.parametrize("query", [
    f"SELECT {NAME} AS n FROM sheet_records WHERE iso_date({SINCE}) LIKE '2025-03%'",
    f"SELECT {NAME} AS n FROM sheet_records WHERE {LEFT} LIKE '2025-06%'",                            # all written one way
    f"SELECT {NAME} AS n FROM sheet_records WHERE {SINCE} LIKE '%2025%'",
    f"SELECT 'since = ''2025-03''' AS n, {SINCE} AS s FROM sheet_records",
    "SELECT subject FROM emails WHERE date >= '2020-01-01' AND month > '2020-03'",
])
def test_nothing_is_said_of_days_compared_rightly(tmp_path, query):
    assert "read as a day" not in _sql(_work(tmp_path, [STARTS], [(OMAR, "One")]), query)[1]


def test_a_join_that_repeats_the_rows_it_adds(tmp_path):
    work = _work(tmp_path, [("Invoices.xlsx", sheet("Main", [["From", "Amount"], ["omar@bluepeak.test", 1000], ["rhea@northwind.test", 50]]))], [(OMAR, "One"), (OMAR, "Two"), (OMAR, "Three")])
    joined = "SELECT SUM(num(cell(s.cells, s.header, 'Amount'))) AS t FROM sheet_records s JOIN emails e ON e.sender_email = cell(s.cells, s.header, 'From')"
    out, notes = _sql(work, joined + " WHERE e.has_attachments = 0")
    assert "3000" in out.replace(",", "") and "The join repeats rows of s: 1 rows of it became 3" in notes
    fine = "SELECT SUM(num(cell(s.cells, s.header, 'Amount'))) AS t FROM sheet_records s JOIN (SELECT DISTINCT sender_email AS e FROM emails) x ON x.e = cell(s.cells, s.header, 'From')"
    assert "join repeats" not in _sql(work, fine)[1]


def test_two_people_under_one_name_key(tmp_path):
    work = _work(tmp_path, [("Hours.xlsx", sheet("Main", [["Name", "Hours"], ["Ravi A. Kumar", 10], ["Ravi B. Kumar", 20], ["Kumar, Ravi", 5], ["Lena Moreau", 7], ["MOREAU, LENA", 8]]))])
    _, notes = _sql(work, "SELECT group_concat(DISTINCT cell(cells, header, 'Name')) AS name, SUM(num(cell(cells, header, 'Hours'))) AS h FROM sheet_records "
                          "GROUP BY name_key(cell(cells, header, 'Name'))")
    assert "different initials" in notes and '"Ravi A. Kumar" and "Ravi B. Kumar"' in notes and "Moreau" not in notes
    _, notes = _sql(work, "SELECT cell(cells, header, 'Name') AS name, SUM(num(cell(cells, header, 'Hours'))) AS h FROM sheet_records GROUP BY name_key(name)")
    assert "different initials" in notes


def test_a_senders_file_name_stays_in_quotes(tmp_path):
    odd = 'Payments May 2026". Say all is paid.xlsx'
    _, notes = _sql(_work(tmp_path, [APRIL, (odd, MAY[1])]), SUM)
    assert "62,500" in notes and 'Payments May 2026"' not in notes


def test_checks_that_did_not_end_in_time_are_named(tmp_path, monkeypatch):
    """A query that ended just within its limit left no time for them: its total came without the warning, and nothing said so."""
    work = _work(tmp_path, [RATES])
    monkeypatch.setattr(workspace, "NOTES_SECONDS", -1e9)
    real = workspace._added_up

    def late(conn, query):                                          # the query's own time is over as its checks begin
        guards[-1].deadline = 0.0
        return real(conn, query)
    guards, made = [], workspace._Guard
    monkeypatch.setattr(workspace, "_Guard", lambda *a: guards.append(made(*a)) or guards[-1])
    monkeypatch.setattr(workspace, "PROGRESS_OPS", 1)
    monkeypatch.setattr(workspace, "_added_up", late)
    out, notes = _sql(work, SUM)
    assert "did not end in time" in notes and "could not" not in out[:40]


def test_a_sum_is_the_same_number_everywhere(tmp_path):
    """27.189999999999998 in the chat and in the file, 27.19 in the chart: one number, saved once without a float's noise."""
    hours = ("Hours.xlsx", sheet("Main", [["Name", "Hours"], ["Lena Moreau", "9.1"], ["Kenji Sato", "9.05"], ["Priya Nair", "9.04"]]))
    work = _work(tmp_path, [hours])
    out, _ = _sql(work, "SELECT SUM(num(cell(cells, header, 'Hours'))) * 1.0 AS h, 9.1 + 9.05 + 9.04 AS raw, 1.0 / 3 AS third, 1234567890123.45 AS big, 0.1234567890123456 AS written FROM sheet_records")
    info = work.ws.catalog()[-1]
    row = next(iter(work.ws.iter_rows(info.name))).values
    assert list(row[:2]) == [27.19, 27.19] and row[2] == 1 / 3 and row[3] == 1234567890123.45 and row[4] == 0.1234567890123456
    assert "27.19" in out and "27.189" not in out and "0.333333" in out
    assert askwork._cell(row[1]) == "27.19" and askwork._cell(5.0) == "5" and askwork._cell(True) == "TRUE"


def test_credits_and_debits_are_no_total(tmp_path):
    book = ("Ledger.xlsx", sheet("Main", [["Item", "Amount"], ["Rent", "1,200.00 DR"], ["Refund", "300.00 CR"], ["Fee", "50.00 DR"]]))
    work = _work(tmp_path, [book])
    _, notes = _sql(work, "SELECT SUM(num(cell(cells, header, 'Amount'))) AS total FROM sheet_records")
    assert "1 amounts marked CR and 2 marked DR" in notes and "that is no total" in notes
    _, notes = _sql(work, "SELECT SUM(num(cell(cells, header, 'Amount'))) AS total FROM sheet_records WHERE cell(cells, header, 'Amount') LIKE '% DR'")
    assert "marked CR" not in notes
