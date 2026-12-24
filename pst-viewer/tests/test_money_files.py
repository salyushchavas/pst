"""Amounts in charts and files (charts.py, artifacts.py, askexport.py): a total standing among the rows is not added again, rates per hour and
per year are never one column of money, a computed decimal is rounded once, and a cell of data keeps its own words. Every name and number is
made up."""

from __future__ import annotations

import csv
import io

import pytest

from pstviewer import artifacts, askexport, askwork, charts, values, workspace
from pstviewer.askstore import AskStore
from collect_mailbox import Mailbox
from test_artifacts import docx_text, docx_xml, read_xlsx
from test_ask_export import read_sheet

OWN_TOTAL = {"columns": ["Client", "Amount"], "rows": [["Northwind", 100], ["Bluepeak", 200], ["Total", 300]]}
GROUPS = {"columns": ["Client", "Invoice", "Amount"], "rows": [
    ["Northwind", "INV-1", 100], ["Northwind", "INV-2", 50], ["Northwind Total", "", 150], ["Bluepeak", "INV-3", 40], ["Bluepeak", "INV-4", 60],
    ["Bluepeak Total", "", 100]]}


def _file(source, fmt="csv", **part):
    return artifacts.make_file({"format": fmt, "title": "t", "parts": [{"type": "table", "source": "a", **part}]}, {"a": source})


def _rows(made) -> list[list[str]]:
    assert made.ok, made.error
    return list(csv.reader(io.StringIO(made.data.decode("utf-8-sig"))))[1:]


# ------------------------------------------------------------------------------------------------ a total among the rows
def test_a_file_does_not_add_the_datas_own_total_again():
    """100, 200 and their Total 300 came out as "Total 600"."""
    made = _file(OWN_TOTAL, totals=True)
    assert _rows(made) == [["1", "Northwind", "100"], ["2", "Bluepeak", "200"], ["3", "Total", "300"]]
    assert "already" in made.summary and "'Total'" in made.summary and "3 rows" in made.summary and "A total row" not in made.summary


def test_a_total_leaves_out_the_subtotals_among_the_rows_and_says_so():
    made = _file(GROUPS, totals={"Amount": "sum"})
    rows = _rows(made)
    assert len(rows) == 7 and rows[-1] == ["", "Total", "", "250"]                    # every row is there, each amount added once
    assert "'Northwind Total'" in made.summary and "'Bluepeak Total'" in made.summary
    sheet = read_xlsx(_file(GROUPS, "xlsx", totals={"Amount": "sum"}).data)["t"]
    assert sheet["D8"].formula == "SUM(D2:D3,D5:D6)" and float(sheet["D8"].value) == 250


def test_a_sorted_a_split_and_a_subtotalled_file_leave_it_out_too():
    rows = _rows(_file(OWN_TOTAL, totals=True, sort=["-Amount"]))
    assert rows[0][1:] == ["Total", "300"] and rows[-1] == ["", "Total", "300"]
    assert _rows(_file(OWN_TOTAL, totals={"Amount": "average"}))[-1] == ["", "Total", "150"]
    assert _rows(_file(OWN_TOTAL, totals={"Amount": "max"}))[-1] == ["", "Total", "200"]
    by = _rows(_file({"columns": ["Client", "Item", "Amount"], "rows": [["Northwind", "a", 10], ["Northwind", "b", 20], ["Bluepeak", "c", 5], ["Total", "", 35]]},
                     subtotal_by="Client", totals=["Amount"]))
    assert [r[1:] for r in by if "otal" in r[1]] == [["Northwind subtotal", "", "30"], ["Bluepeak subtotal", "", "5"], ["Total", "", "35"], ["Total", "", "35"]]


def test_a_total_is_found_by_its_sum_not_by_a_word():
    plain = {"columns": ["Client", "Amount"], "rows": [["Northwind", 100.25], ["Bluepeak", 200.5], ["Contoso", 300.1], ["Gesamt", 600.85]]}
    assert len(_rows(_file(plain, totals=True))) == 4
    named = {"columns": ["Client", "Amount"], "rows": [["Total Logistics", 100], ["Bluepeak", 250], ["Contoso", 40]]}
    assert _rows(_file(named, totals=True))[-1] == ["", "Total", "390"]
    chance = _file({"columns": ["Client", "Amount"], "rows": [["Northwind", 100], ["Bluepeak", 200], ["Contoso", 300]]}, totals=True)
    assert _rows(chance)[-1] == ["", "Total", "600"] and "'Contoso'" in chance.summary and "sum of the others" in chance.summary
    assert "Every row is in the file" in chance.summary


def test_a_pie_and_a_bar_have_no_slice_for_the_total():
    for kind in ("pie", "bar", "column"):
        c = charts.build({"type": kind, "x": "Client", "y": "Amount"}, OWN_TOTAL)
        assert sorted(c.labels) == ["Bluepeak", "Northwind"] and any("'Total'" in n for n in c.notes), kind
    mean = charts.build({"type": "bar", "x": "Client", "y": "Amount", "agg": "mean"}, GROUPS)
    assert mean.labels == ["Northwind", "Bluepeak"] and mean.series[0].values == [75, 50]
    kept = charts.build({"type": "bar", "x": "Client", "y": "Amount"}, {"columns": ["Client", "Amount"], "rows": [["Total Logistics", 100], ["Bluepeak", 250]]})
    assert kept.labels == ["Total Logistics", "Bluepeak"] and not kept.notes
    months = {"columns": ["Month", "Client", "Amount"], "rows": [["2024-01-01", "Northwind", 10], ["2024-01-01", "Bluepeak", 20], ["2024-01-01", "Total", 30],
                                                                 ["2024-02-01", "Northwind", 5], ["2024-02-01", "Bluepeak", 7], ["2024-02-01", "Total", 12]]}
    c = charts.build({"type": "bar", "stacked": True, "x": "Month", "y": "Amount", "series": "Client"}, months)
    assert [s.name for s in c.series] == ["Northwind", "Bluepeak"] and [s.values for s in c.series] == [[10, 5], [20, 7]]


# ------------------------------------------------------------------------------------------------ rates per period, credits and debits
RATES = {"columns": ["Name", "Rate"], "rows": [["Ravi Kumar", "$80/hr"], ["Lena Moreau", "$120,000/yr"], ["Omar Haddad", "$90 per hour"]]}
HOURLY = {"columns": ["Name", "Rate"], "rows": [["Ravi Kumar", "$80/hr"], ["Omar Haddad", "$90 per hour"]]}
MONEY = {"name": "Rate", "format": "currency"}


def test_rates_per_hour_and_per_year_are_never_one_column_of_money():
    """$80 an hour, $90 an hour and $120,000 a year came out as "Total 120170", the units gone."""
    for made in (_file(RATES, columns=["Name", MONEY]), _file(RATES, columns=["Name", MONEY], totals=True)):
        assert not made.ok and "different periods (hour 2, year 1)" in made.error
    assert [r[2] for r in _rows(_file(RATES))] == ["$80/hr", "$120,000/yr", "$90 per hour"]          # as written it is all there
    with pytest.raises(charts.SpecError, match="different periods"):
        charts.build({"type": "bar", "x": "Name", "y": "Rate", "format": "currency"}, RATES)
    assert charts.build({"type": "bar", "x": "Name", "y": "Rate", "agg": "count"}, RATES).series[0].values == [1, 1, 1]


def test_one_period_is_kept_in_the_heading():
    made = _file(HOURLY, columns=["Name", MONEY])
    head = made.data.decode("utf-8-sig").split("\r\n")[0]
    assert head == "S.No,Name,Rate (per hour)" and [r[2] for r in _rows(made)] == ["80", "90"]
    c = charts.build({"type": "bar", "x": "Name", "y": "Rate", "format": "currency"}, HOURLY)
    assert c.y_label == "Rate (per hour)" and c.series[0].values == [80, 90]
    said = {"columns": ["Name", "Hourly rate"], "rows": HOURLY["rows"]}
    assert charts.build({"type": "bar", "x": "Name", "y": "Hourly rate"}, said).y_label == "Hourly rate"


def test_dollars_of_two_countries_and_credits_with_debits_are_not_added():
    two = {"columns": ["Name", "Rate"], "rows": [["Ravi Kumar", "$60.00 USD"], ["Lena Moreau", "$60.00 CAD"]]}
    made = _file(two, columns=["Name", MONEY], totals=True)
    assert not made.ok and "different currencies (CAD 1, USD 1)" in made.error
    ledger = {"columns": ["Name", "Rate"], "rows": [["Ravi Kumar", "1,200.00 CR"], ["Lena Moreau", "500.00 DR"]]}
    made = _file(ledger, columns=["Name", MONEY], totals=True)
    assert not made.ok and "credits and debits" in made.error


# ------------------------------------------------------------------------------------------------ numbers read and shown
def test_a_chart_reads_an_amount_as_values_does():
    assert charts.to_number("0,125") == 0.125 and charts.to_number("€ 1.200") is None and charts.to_number("$(1,200.00)") == -1200
    assert charts.to_number("12%") == 0.12 and charts.to_number("₹1,20,000.50") == 120000.5 and charts.to_number("1,200.00 CR") == 1200


def test_a_computed_decimal_is_shown_once_rounded_in_a_document():
    shown = docx_text(docx_xml(_file({"columns": ["Client", "Average", "Share"], "rows": [["Northwind", 27.189999999999998, 1 / 3], ["Bluepeak", 31 / 3, 51.50735091]]},
                                     "docx").data))
    assert "27.19" in shown and "0.333333" in shown and "10.333333" in shown and "51.50735091" in shown and "33333333" not in shown


@pytest.fixture()
def saved(tmp_path):
    """(store, workspace) of an ask whose answer is one saved table."""
    aid, box = "askMONEY0001", Mailbox(tmp_path / "mb")
    box.mail("Hello", "Hello there.")
    asks = box.build() / "asks"
    d = asks / aid
    with AskStore(d, create=True) as st:
        st.put("request", "averages")
        st.put("chat", workspace.chat_for_new(asks, aid, None))
    ws = workspace.Workspace.for_ask(d)

    def made(query: str, total: int, sources=()):
        r = workspace.run_sql(ws, query, save_as="spend")
        assert r.ok, r.text
        st = AskStore(d)
        st.put("answer", {"text": "Here:\n\n[[table:spend]]", "agent": True, "sources": [{"item_id": i} for i in sources], "v": 2, "table": False,
                          "blocks": {"tables": {"spend": {"name": "spend", "title": "spend", "total": total}}}})
        return st
    yield made
    ws.close()


def test_averages_are_numbers_in_the_download(saved):
    """The whole Average and Total columns of a workbook were words: they did not add up or sort."""
    st = saved("WITH t(client, amount) AS (VALUES ('Northwind', 100.0), ('Northwind', 50.0), ('Northwind', 25.55), ('Bluepeak', 10), ('Bluepeak', 10), "
               "('Bluepeak', 11), ('Contoso', 19.99), ('Contoso', 0.1), ('Contoso', 7.1)) "
               "SELECT client AS Client, AVG(amount) AS Average, SUM(amount) AS Total FROM t GROUP BY 1 ORDER BY 1", 3)
    text = askexport.build_csv(st, 1).decode("utf-8-sig")
    assert "1,Bluepeak,10.333333,31\r\n2,Contoso,9.063333,27.19\r\n3,Northwind,58.516667,175.55" in text
    rows = [r for r in read_sheet(askexport.build_xlsx(st, 1), 1) if r.get("B", ("", ""))[1] in ("Bluepeak", "Contoso", "Northwind")]
    assert [(r["C"][0], r["D"]) for r in rows] == [("num", ("num", "31")), ("num", ("num", "27.19")), ("num", ("num", "175.55"))]
    st.close()


def test_a_cell_of_data_keeps_its_brackets(saved):
    """"Server [1] down" came out as "Server down" in the CSV, taken for a mark of the answer's first email."""
    st = saved("SELECT 'Server [1] down' AS Item, 'INV-1' AS Invoice UNION ALL SELECT 'Rack [2]', 'INV-2'", 2, (1, 2))
    text = askexport.build_csv(st, 1).decode("utf-8-sig")
    assert "1,Server [1] down,INV-1\r\n2,Rack [2],INV-2" in text
    st.close()


def test_the_table_an_answer_wrote_still_loses_its_marks_in_a_csv(tmp_path):
    with AskStore(tmp_path / "asks" / "askMONEY0002", create=True) as st:
        st.put("request", "who wrote")
        st.put("answer", {"text": "Here:\n\n| Name | Sent |\n| --- | --- |\n| Ravi Kumar | the invoice [1] |\n| Lena Moreau | [2024] list [2] |",
                          "agent": True, "sources": [{"item_id": 1}, {"item_id": 2}], "v": 2, "table": False, "blocks": {"tables": {}}})
        text = askexport.build_csv(st, 1).decode("utf-8-sig")
    assert "1,Ravi Kumar,the invoice\r\n2,Lena Moreau,[2024] list" in text


def test_the_cells_function_is_there_for_the_chat():
    assert values.plain_number(27.189999999999998) == "27.19" and askwork._cell("Ravi Kumar") == "Ravi Kumar"
