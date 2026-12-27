"""The app's own notes on a query over the spreadsheets, found in the paid test round (2026-12-23): a record sent
again with another value is in sheet_records once per file (a sum takes it twice), a column of rates per hour and
per year averaged together, a spreadsheet that could not be read left out silently, iso_year() compared with a
year in quotes (no row ever matches), and a block marker written inside a sentence (shown as typed, no table).
Made-up names only; no network."""

from __future__ import annotations

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import askagent
from pstviewer import workspace as W


def _contracts(tmp_path):
    head = ["Site", "Contractor", "Value", "Status"]
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Contracts January", "attached", date="2024-01-20T10:00:00Z", files=[("j.xlsx", "xlsx", xlsx(
        sheet("Jan", [head, ["Pier 4", "Bluepeak Builders", "120,000", "Quoted"],
                      ["Dock 9", "Fabrikam Works", "60,000", "Signed"]])))])
    mb.mail("Contracts March", "attached", date="2024-03-20T10:00:00Z", files=[("m.xlsx", "xlsx", xlsx(
        sheet("Mar", [head, ["Pier 4", "Bluepeak Builders", "120,000", "Signed"],
                      ["Dock 9", "Fabrikam Works", "64,000", "Signed"]])))])
    mb.mail("Contracts late", "attached", date="2024-04-01T10:00:00Z",
            files=[("late.xlsx", "xlsx", b"PK\x03\x04 this is not a whole workbook")])
    return mb.build()


def _rates(tmp_path):
    head = ["Name", "Rate", "Start"]
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Tracker", "attached", date="2024-04-01T10:00:00Z", files=[("t.xlsx", "xlsx", xlsx(sheet("T", [
        head, ["Ravi Kumar", "$90/hr", "2024-02-05"], ["Rhea Castellan", "$120,000/yr", "2024-01-15"],
        ["Omar Haddad", "$85 hourly", "2024-03-04"]])))])
    return mb.build()


def _sql(root, query, chat="chatnotes1"):
    ws = W.Workspace.open(root, chat)
    try:
        return W.run_sql(ws, query)
    finally:
        ws.close()


def test_a_sum_over_files_that_hold_one_record_with_other_values_is_told_it_takes_it_twice(tmp_path):
    root = _contracts(tmp_path)
    r = _sql(root, "SELECT sum(num(cell(cells, header, 'Value'))) AS total FROM sheet_records "
                   "WHERE cell(cells, header, 'Status') = 'Signed'")
    assert r.ok, r.error
    note = " ".join(r.notes)
    assert "come from several files" in note and '"j.xlsx" of 2024-01-20' in note and '"m.xlsx" of 2024-03-20' in note
    assert "takes it twice" in note and "collect" in note and "file_date" in note
    assert 'keep for each "Site" only its row from the newest file_date' in note and "row_hash" in note
    # showing the file a row came from is not keeping to some files: still told
    shown = _sql(root, "SELECT file_name, cell(cells, header, 'Value') AS v FROM sheet_records "
                       "WHERE cell(cells, header, 'Site') = 'Dock 9'")
    assert shown.ok and any("several files" in n for n in shown.notes)
    assert "come from several files" not in r.text              # the app's note, never inside the result's DATA
    # a query that already keeps to files is not told again
    by_file = _sql(root, "SELECT count(*) AS n FROM sheet_records WHERE file_date = '2024-03-20'")
    assert by_file.ok and not any("several files" in n for n in by_file.notes)


def test_files_sent_again_unchanged_or_holding_other_records_get_no_versions_note(tmp_path):
    head = ["Name", "Hours"]
    mb = Mailbox(tmp_path / "mb")
    week1 = [["Ana Test", "8"], ["Bo Test", "6"]]
    mb.mail("Hours", "v1", date="2024-03-01T10:00:00Z", files=[("h1.xlsx", "xlsx", xlsx(sheet("H", [head] + week1)))])
    mb.mail("Hours", "v2", date="2024-03-08T10:00:00Z",
            files=[("h2.xlsx", "xlsx", xlsx(sheet("H", [head] + week1 + [["Cy Test", "4"]])))])   # one row more
    mb.mail("Invoices", "march", date="2024-03-09T10:00:00Z", files=[("i3.xlsx", "xlsx", xlsx(sheet("I", [
        ["Invoice", "Amount"], ["INV-1", "100"]])))])
    mb.mail("Invoices", "april", date="2024-04-09T10:00:00Z", files=[("i4.xlsx", "xlsx", xlsx(sheet("I", [
        ["Invoice", "Amount"], ["INV-2", "200"]])))])                                           # other records
    root = mb.build()
    r = _sql(root, "SELECT count(*) AS n FROM sheet_records")
    assert r.ok and not any("several files" in n for n in r.notes), r.notes


def test_a_spreadsheet_that_could_not_be_read_is_named_to_the_ai(tmp_path):
    root = _contracts(tmp_path)
    r = _sql(root, "SELECT cell(cells, header, 'Site') AS site FROM sheet_records")
    assert r.ok
    assert any('could not be read' in n and '"late.xlsx"' in n and "must be told which" in n for n in r.notes), r.notes
    # a query that reads no spreadsheet view is not told
    assert not _sql(root, "SELECT count(*) AS n FROM emails").notes


def test_numbers_of_a_column_written_per_hour_and_per_year_are_told_to_keep_to_one_period(tmp_path):
    root = _rates(tmp_path)
    avg = _sql(root, "SELECT avg(num(cell(cells, header, 'Rate'))) AS a FROM sheet_records")
    assert avg.ok
    note = " ".join(avg.notes)
    assert '"Rate" holds amounts per different periods (hour 2, year 1)' in note and "per()" in note
    kept = _sql(root, "SELECT avg(num(cell(cells, header, 'Rate'))) AS a FROM sheet_records "
                      "WHERE per(cell(cells, header, 'Rate')) = 'hour'")
    assert kept.ok and not any("periods" in n for n in kept.notes)
    listed = _sql(root, "SELECT cell(cells, header, 'Rate') AS rate FROM sheet_records")     # no numbers worked
    assert listed.ok and not any("periods" in n for n in listed.notes)


@pytest.mark.parametrize("where", [
    "iso_year(iso_date(cell(cells, header, 'Start'))) = '2024'",
    "iso_year(cell(cells, header, 'Start (day)')) = '2024'",          # a ) inside quotes is not the call's end
    "'2024' = iso_year(cell(cells, header, 'Start'))",
    "iso_year(cell(cells, header, 'Start')) BETWEEN '2023' AND '2024'",
    "iso_year(cell(cells, header, 'Start')) IN ('2024')",
])
def test_iso_year_compared_with_a_year_in_quotes_is_not_run_and_says_how_to_write_it(tmp_path, where):
    root = _rates(tmp_path)
    r = _sql(root, f"SELECT count(*) AS n FROM sheet_records WHERE {where}")
    assert not r.ok and "iso_year(x) = 2024" in r.text and "keep no row" in r.text


def test_iso_year_compared_with_a_number_or_like_runs(tmp_path):
    root = _rates(tmp_path)
    ws = W.Workspace.open(root, "chatnotes2")
    try:
        for where, n in (("iso_year(iso_date(cell(cells, header, 'Start'))) = 2024", 3),
                         ("iso_year(cell(cells, header, 'Start')) LIKE '2024%'", 3),
                         ("cell(cells, header, 'Start') = '2024'", 0)):        # a text compared with a text: run
            r = W.run_sql(ws, f"SELECT count(*) AS n FROM sheet_records WHERE {where}")
            assert r.ok, (where, r.error)
            assert [x.values for x in ws.iter_rows(r.info.name)] == [[n]], where
    finally:
        ws.close()
    assert "as a number (2024)" in dict(W._HELPERS)["iso_year(x)"]


@pytest.mark.parametrize("text,want", [
    ("The total is **289,000**. [[table:totals]]", "The total is **289,000**.\n[[table:totals]]"),
    ("See [[table:a]].", "See.\n[[table:a]]"),
    ("Two: [[table:g]] [[chart:c1]] done", "Two:\n[[table:g]]\n[[chart:c1]]\ndone"),
    ("Total `x` then [[table:c]] and more", "Total `x` then\n[[table:c]]\nand more"),
    ("Total `x [[table:b]]` stays", "Total `x [[table:b]]` stays"),          # inside a code span: code
    ("| a | [[table:d]] |", "| a | [[table:d]] |"),                          # a markdown table row
    ("```\nfoo [[table:f]]\n```", "```\nfoo [[table:f]]\n```"),              # a code block
    ("[[table:e]]", "[[table:e]]"),
])
def test_a_marker_inside_a_sentence_goes_on_a_line_of_its_own(text, want):
    assert askagent._own_line_markers(text) == want


@pytest.mark.agent
@pytest.mark.ai_first
@pytest.mark.no_depth_choice
def test_through_the_agent_the_note_is_an_app_note_and_an_inline_marker_draws_its_table(tmp_path, monkeypatch):
    import types

    from test_ask_agent_v2 import Script, _ask, _paid
    _paid(monkeypatch)
    root = _contracts(tmp_path)
    prov = Script({"step": "sql", "name": "signed_total",
                   "query": "SELECT sum(num(cell(cells, header, 'Value'))) AS total FROM sheet_records "
                            "WHERE cell(cells, header, 'Status') = 'Signed'"},
                  {"content": "The total of the signed contracts is\u202f**184,000**. [[table:signed_total]]"},
                  {"content": "The total of the signed contracts is\u202f**184,000**. [[table:signed_total]]"})      # no RESULT holds it: asked once more
    _c, _d, ans, _steps = _ask(types.SimpleNamespace(dir=root), "What is the total of all signed contracts?", prov)
    second = prov.requests[-1].user
    after = second[second.rindex("DATA>>>"):]
    assert "APP NOTE:" in after and "come from several files" in after and '"late.xlsx"' in after
    assert ans["text"] == "The total of the signed contracts is **184,000**.\n[[table:signed_total]]"
    assert "signed_total" in ans["blocks"]["tables"]


def test_a_fact_that_holds_a_number_is_a_condition_on_values_and_keeps_every_record(tmp_path):
    """The paid round's FACT step read "Which matters have a hearing after 1 June 2024?" as the fact "hearing after
    1 June 2024": no column shows such a happening, so every table was set aside and the answer was "none"."""
    from datetime import date

    from collect_mailbox import FakeAI
    from pstviewer import collect
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Docket", "attached", date="2024-05-02T10:00:00Z", files=[("d.xlsx", "xlsx", xlsx(sheet("D", [
        ["Matter", "Client", "Next hearing"], ["M-101", "Northwind", "2024-07-15"],
        ["M-102", "Bluepeak", "Mar 5, 2024"]])))])
    root = mb.build()
    ai = FakeAI()
    ai.fact = "hearing after 1 June 2024"
    out = collect.run({"what": "a legal matter", "fields": ["Matter", "Client", "Next hearing"], "query": "",
                       "match_on": ["Matter"]},
                      collect.Ctx(session_dir=root, chat="chatfact01", call=ai, today=date(2026, 12, 1),
                                  question="Which matters have a hearing after 1 June 2024?"))
    assert out.n_records == 2 and not out.look_records
    assert not any("\nFACT: " in r.user for r in ai.requests if r.schema_name == "collect_map")


def _invoices(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Invoices Q1", "attached", date="2024-04-02T10:00:00Z", files=[("q1.xlsx", "xlsx", xlsx(sheet("Q1", [
        ["Invoice", "Customer", "Amount", "Status"], ["INV-1", "Northwind", "5,000.00", "Paid"],
        ["INV-2", "Northwind", "2,500.00", "Open"], ["INV-3", "Bluepeak", "7,200.00", "Overdue"],
        ["INV-5", "Contoso", "900.00", "Void"], ["CN-1", "Northwind", "(500.00)", "Credit"]])))])
    return mb.build()


def test_src_union_beside_a_plain_column_without_group_by_is_not_run(tmp_path):
    """The paid round: "SELECT Customer, Amount, Status, src_union(_src) FROM sheet_records" made one row (a void
    invoice of Contoso) and the answer said Contoso owes the most."""
    root = _invoices(tmp_path)
    r = _sql(root, "SELECT cell(cells, header, 'Customer') AS Customer, num(cell(cells, header, 'Amount')) AS Amount, "
                   "src_union(_src) AS src FROM sheet_records")
    assert not r.ok and "src_union() is an aggregate" in r.text and "GROUP BY" in r.text
    for ok_query in ("SELECT count(*) AS n, src_union(_src) AS src FROM sheet_records",          # all aggregates
                     "SELECT cell(cells, header, 'Customer') AS c, sum(num(cell(cells, header, 'Amount'))) AS t, "
                     "src_union(_src) AS src FROM sheet_records GROUP BY c",
                     "SELECT 'all' AS label, src_union(_src) AS src FROM sheet_records"):          # a constant
        got = _sql(root, ok_query)
        assert got.ok, (ok_query, got.error)


def test_a_filter_on_a_column_of_a_few_states_is_shown_every_state_it_holds(tmp_path):
    root = _invoices(tmp_path)
    r = _sql(root, "SELECT sum(num(cell(cells, header, 'Amount'))) AS t FROM sheet_records "
                   "WHERE lower(cell(cells, header, 'Status')) NOT IN ('paid')")
    assert r.ok
    note = " ".join(r.notes)
    assert '"Status" holds' in note and '"Void" 1' in note and '"Credit" 1' in note and "exactly the values" in note



def test_a_column_of_many_different_values_is_not_listed(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    rows = [["Invoice", "Status"]] + [[f"INV-{i}", "Paid" if i % 2 else "Open"] for i in range(40)]
    mb.mail("Invoices", "attached", date="2024-04-02T10:00:00Z", files=[("i.xlsx", "xlsx", xlsx(sheet("I", rows)))])
    root = mb.build()
    r = _sql(root, "SELECT count(*) AS n FROM sheet_records WHERE cell(cells, header, 'Invoice') = 'INV-1' "
                   "OR cell(cells, header, 'Status') = 'Open'")
    assert r.ok
    assert not any('"Invoice" holds' in n for n in r.notes) and any('"Status" holds' in n for n in r.notes)


def test_a_query_that_keeps_no_row_while_it_filters_by_a_sheet_is_shown_the_files_and_sheets(tmp_path):
    """The paid round: the March rows were asked of the January file, none came back, and the answer said March
    held no contracts."""
    root = _contracts(tmp_path)
    r = _sql(root, "SELECT cells FROM sheet_records WHERE file_name LIKE '%j.xlsx%' AND sheet = 'Mar'")
    assert r.ok and r.info.n_rows == 0
    note = " ".join(r.notes)
    assert "kept no row" in note and '"j.xlsx" (sheets "Jan")' in note and '"m.xlsx" (sheets "Mar")' in note
    assert '"late.xlsx" (not read)' in note
    hit = _sql(root, "SELECT cells FROM sheet_records WHERE sheet = 'Mar'")
    assert hit.ok and hit.info.n_rows == 2 and not any("kept no row" in n for n in hit.notes)


@pytest.mark.agent
def test_the_unread_tool_names_the_files_it_could_not_read(tmp_path):
    from pstviewer import askwork
    root = _contracts(tmp_path)
    work = askwork.AgentWork.__new__(askwork.AgentWork)
    work.session_dir, work.mask = root, (lambda s: s)
    text = askwork.AgentWork.t_unread(work, {})
    assert '"late.xlsx"' in text and "Name these files" in text
