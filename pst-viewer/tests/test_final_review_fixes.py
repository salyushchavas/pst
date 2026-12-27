"""Final review fixes outside the downloads: charts (F9), sheets past their caps (F1), number formats (F7),
cell whitespace (F11), read_all and collect lines (F12, req-F2, int-F*). Made-up data only; no AI runs."""

from __future__ import annotations

import pytest

from pstviewer import charts
from pstviewer.charts import build


def _t(columns, rows):
    return {"columns": columns, "rows": rows}


# ---------------------------------------------------------------------------------------------- F9 charts
def test_a_chart_reads_every_common_way_of_writing_a_number_and_counts_the_rest():
    def rows(before: str, after: str) -> list:
        return [["Jan", "(1,250)"], ["Feb", before], ["Mar", after], ["Apr", "\u22125"], ["May", "n/a"], ["Jun", ""]]

    spec = {"type": "column", "x": "Month", "y": "Amount", "agg": "none"}
    # one currency in one chart: the code is read before and after the amount for each
    for code in ("USD", "EUR"):
        chart = build(spec, _t(["Month", "Amount"], rows(f"{code} 1,250", f"1,250 {code}")))
        assert chart.series[0].values[:4] == [-1250, 1250, 1250, -5]
        assert any("1 value that is not a number left out" in n for n in chart.notes)
        assert any("1 row with no value: a gap" in n for n in chart.notes)
    with pytest.raises(charts.SpecError, match="different currencies"):
        build(spec, _t(["Month", "Amount"], rows("USD 1,250", "1,250 EUR")))
    assert charts.to_number("12%") == 0.12 and charts.to_number("5 %") == 0.05


def test_a_scatter_counts_the_rows_it_cannot_place():
    chart = build({"type": "scatter", "x": "Hours", "y": "Amount"},
                  _t(["Hours", "Amount"], [[1, "(10)"], [2, "USD 20"], [3, "lots"]]))
    assert sorted(chart.series[0].values) == [-10, 20]
    assert any("1 row without a number" in n for n in chart.notes)


# ---------------------------------------------------------------------------------------------- F1 caps, F7, F11
def _styled_xlsx(rows: list, styles: dict[str, int], fmts: dict[int, str]) -> bytes:
    """An .xlsx of one tab whose row-2 cells (by column letter) carry number formats: fmts id -> code."""
    import io
    import zipfile
    from xml.sax.saxutils import escape

    from test_sheets import SS_NS, make_xlsx
    data = make_xlsx([{"name": "Fees", "rows": rows}])
    ids = sorted(fmts)
    xfs = '<xf numFmtId="0"/>' + "".join(f'<xf numFmtId="{i}" applyNumberFormat="1"/>' for i in ids)
    custom = [i for i in ids if i >= 164]
    style = (f'<?xml version="1.0"?><styleSheet {SS_NS}><numFmts count="{len(custom)}">'
             + "".join(f'<numFmt numFmtId="{i}" formatCode="{escape(fmts[i], {chr(34): "&quot;"})}"/>'
                       for i in custom)
             + f'</numFmts><cellXfs count="{len(ids) + 1}">{xfs}</cellXfs></styleSheet>')
    zin, buf = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zout:
        for n in zin.namelist():
            b = zin.read(n).decode()
            if n == "xl/styles.xml":
                b = style
            if n == "xl/worksheets/sheet1.xml":
                for col, fid in styles.items():
                    b = b.replace(f'<c r="{col}2">', f'<c r="{col}2" s="{ids.index(fid) + 1}">')
            zout.writestr(n, b)
    return buf.getvalue()


def test_a_sheet_s_numbers_read_as_their_format_shows_them(tmp_path):
    from pstviewer import sheets
    data = _styled_xlsx([["Zip", "Share", "Fee", "Rate", "Id", "Big"], [42, 0.25, 1250.5, 4.5, 123456789, 7]],
                        {"A": 164, "B": 9, "C": 165, "D": 2, "E": 166, "F": 167},
                        {164: "00000", 9: "0%", 165: '"$"#,##0.00', 2: "0.00", 166: "000-00-0000",
                         167: "0.0E+00"})
    f = tmp_path / "fees.xlsx"
    f.write_bytes(data)
    tab = sheets.read(f, "xlsx").tabs[0]
    # zero-padded, a percent, a currency, two decimals, an id pattern; a format it cannot show: the stored number
    assert tab.rows[0][1] == ["00042", "25%", "$1,250.50", "4.50", "123-45-6789", "7"]


def test_render_number_never_drops_digits_and_leaves_what_it_cannot_show():
    from pstviewer.sheets import render_number
    assert render_number("4.567", "0.00") == "4.567"           # never rounded away: the stored digits stay
    assert render_number("12", "00000") == "00012"
    assert render_number("-3", '"$"#,##0.00') in ("-$3.00", "$-3.00")
    assert render_number("1500", "0,") is None              # scaling: stays as stored
    assert render_number("0.5", "# ?/?") is None             # a fraction
    assert render_number("abc", "0") is None


def test_a_cell_keeps_its_spaces_and_line_breaks_as_written(tmp_path):
    from pstviewer import sheets
    from test_sheets import make_xlsx
    f = tmp_path / "w.xlsx"
    f.write_bytes(make_xlsx([{"name": "Notes", "rows": [["Name", "Note"],
                                                        ["Ana  Test", {"inline": "line one\nline  two "}]]}]))
    tab = sheets.read(f, "xlsx").tabs[0]
    assert tab.rows[0][1] == ["Ana  Test", "line one\nline  two "]


def test_a_collect_over_a_sheet_cut_at_the_index_limit_says_so(tmp_path, monkeypatch):
    from datetime import date as _date

    from collect_mailbox import FakeAI, Mailbox, email_of, person, sheet, xlsx
    from pstviewer import collect, sheets
    # the header and 20 rows of 30 (the docworker child reads the cap from its environment)
    monkeypatch.setattr(sheets, "MAX_ROWS_PER_SHEET", 21)
    monkeypatch.setenv("PSTV_SHEET_MAX_ROWS", "21")
    header = ["Name", "Email", "Start date", "Company"]
    data = [[person(i), email_of(person(i)), f"2024-01-{1 + i % 28:02d}", "Northwind"] for i in range(30)]
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Roster", "Attached.", files=[("roster.xlsx", "xlsx", xlsx(sheet("People", [header] + data)))])
    mb.build()
    ctx = collect.Ctx(session_dir=mb.root, chat="chat0001", call=FakeAI(), today=_date(2026, 12, 1))
    out = collect.run({"what": "a person who started at a company", "fields": header, "query": "",
                       "match_on": ["Name", "Start date"]}, ctx)
    assert out.error is None and out.n_records == 20
    cut = out.coverage["tables"]["cut"]
    assert cut["tables"] == 1 and cut["rows_not_read"] == 10 and not cut["at_least"]
    assert "WARNING: 1 spreadsheet table(s) were read only in part" in out.result_text
    assert "10 rows of 1 sheet not read" in out.coverage["label"]


# ---------------------------------------------------------------------------------------------- F12, req-F2
def test_read_all_counts_attachments_read_in_part_and_says_what_its_scope_leaves_out(session_copy, indexed_small):
    import sqlite3

    import fake_ai
    from pstviewer import askagent, askreadall, askwork, indexdb
    s = session_copy(indexed_small)
    ix = sqlite3.connect(indexdb.db_path(s.dir))
    blob = ix.execute("SELECT blob FROM att_text WHERE chars > 0 AND status = 'ok' ORDER BY blob LIMIT 1").fetchone()[0]
    ix.execute("UPDATE att_text SET status = 'truncated' WHERE blob = ?", (blob,))
    ix.commit()
    ix.close()
    conn = indexdb.open_mail(s.dir)
    try:
        item = conn.execute("SELECT item_id FROM attachments WHERE blob = ? ORDER BY item_id LIMIT 1",
                            (blob,)).fetchone()[0]
        box = askagent.Mailbox(conn, askagent.sizes(True, 48_000, 6000))
        where, wargs, _ = box._where("")
        where, wargs = f"({where}) AND i.id = ?", [*wargs, item]
        sc = askreadall.scope(conn, where, wargs, attachments=True, cpt=box.cpt, room_tokens=40_000)
        assert blob in sc.cut_files
        out = askreadall.run(conn, sc, instruction="note every rate", mask=lambda t: t, session_dir=s.dir,
                             call=lambda req: fake_ai.chat_result({"notes": []}, req), chat="", ask="a1",
                             cpt=box.cpt, room_tokens=40_000, result_chars=10_000)
        assert out.files >= 1 and out.files_cut == 1
        # the same conversation: one more email of its thread the scope did not hold
        thread = conn.execute("SELECT thread_key FROM items WHERE id = ?", (item,)).fetchone()[0]
        others = conn.execute("SELECT COUNT(*) FROM items WHERE item_type = 'mail' AND thread_key = ? AND id != ?",
                              (thread, item)).fetchone()[0]
        recall = askwork.read_all_recall(conn, sc, "rate")
    finally:
        conn.close()
    head = askwork.read_all_head(out, recall)
    assert "1 of the attachments read is only in part" in head
    assert "Scope: the 1 email the query finds" in head
    if others:
        assert f"{others:,} more emails in 1 of the same conversations are not in it" in head
    else:
        assert "no other email of their conversations is left out" in head


# ---------------------------------------------------------------------------------------------- req-F1
def test_sheet_records_holds_each_row_once_across_files_sent_again(tmp_path):
    from collect_mailbox import Mailbox, sheet, xlsx
    from pstviewer import workspace as W
    header = ["Name", "Hours"]
    week1 = [["Ana Test", "8"], ["Bo Test", "6"], ["Bo Test", "6"]]          # Bo twice in one table: kept twice
    week2 = week1 + [["Cy Test", "4"]]                                      # the file sent again, one row more
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Hours", "v1", date="2024-03-01T10:00:00Z", files=[("hours.xlsx", "xlsx", xlsx(sheet("H", [header] + week1)))])
    mb.mail("Hours", "v2", date="2024-03-08T10:00:00Z",
            files=[("hours_v2.xlsx", "xlsx", xlsx(sheet("H", [header] + week2)))])
    mb.build()
    ws = W.Workspace.open(mb.root, "chatrecs01")
    try:
        r = W.run_sql(ws, "SELECT cell(cells, header, 'Name') AS name, copies, file_name, row_hash FROM sheet_records "
                          "ORDER BY name")
        assert r.ok, r.error
        got = [x.values for x in ws.iter_rows(r.info.name)]
        assert [g[0] for g in got] == ["Ana Test", "Bo Test", "Bo Test", "Cy Test"]
        assert [g[1] for g in got] == [2, 2, 2, 1]
        assert {g[2] for g in got} == {"hours_v2.xlsx"}                      # kept from the newest file
        assert got[1][3] == got[2][3] and got[0][3] != got[1][3]
        # a count over sheet_rows counts the repeated rows once per file, and says so
        c = W.run_sql(ws, "SELECT count(*) AS n FROM sheet_rows WHERE kind = 'table' AND role = 'data'")
        assert c.ok and [x.values for x in ws.iter_rows(c.info.name)] == [[7]]
        assert "WARNING: some spreadsheet rows are in more than one file" in c.text
        plain = W.run_sql(ws, "SELECT count(*) AS n FROM sheet_records")
        assert plain.ok and "WARNING" not in plain.text
        assert [x.values for x in ws.iter_rows(plain.info.name)] == [[4]]
    finally:
        ws.close()


# ---------------------------------------------------------------------------------------------- req-F3
@pytest.mark.agent
def test_the_automatic_budget_is_per_question_not_per_read(session_copy, indexed_small, monkeypatch):
    import fake_ai
    from pstviewer import askagent, askreadall, askwork, config, indexdb
    from pstviewer.askstore import AskStore
    from test_ask_agent_v2 import Script, _ask, _paid
    _paid(monkeypatch)
    s = session_copy(indexed_small)
    monkeypatch.setattr(config, "AGENT_AUTO_TOKENS", 50_000_000)

    def script(*instructions):
        calls = {"n": 0}

        def chat(req):
            if req.schema_name == "read_all":
                return fake_ai.chat_result({"notes": []}, req)
            calls["n"] += 1
            if calls["n"] <= len(instructions):
                return fake_ai.chat_result({"step": "read_all", "query": "",
                                            "instruction": instructions[calls["n"] - 1]}, req)
            return fake_ai.chat_result({"content": "Done."}, req)
        prov = Script()
        prov.chat = chat
        return prov

    code, first, ans0, steps = _ask(s, "note every rate", script("note every rate"))
    assert steps, (code, ans0)
    assert steps[0]["result"].startswith("Read ")
    with AskStore(first) as st:
        spent = int(st.get(askwork.AUTO_SPENT_KEY))
    assert spent > 0
    conn = indexdb.open_mail(s.dir)
    try:
        box = askagent.Mailbox(conn, askagent.sizes(True, 48_000, 6000))
        where, wargs, _ = box._where("")
        one = askreadall.estimate(askreadall.scope(conn, where, wargs, attachments=True, cpt=box.cpt,
                                                   room_tokens=40_000))["tokens"]
    finally:
        conn.close()
    # each read alone is within the budget; the second one of the same question is not
    monkeypatch.setattr(config, "AGENT_AUTO_TOKENS", one + spent // 2)
    _, ask_dir, answer, steps = _ask(s, "every date and every name", script("note every date", "note every name"))
    assert steps[0]["result"].startswith("Read ")
    assert steps[1]["result"].startswith(askwork.NOT_RUN) and "earlier steps used" in steps[1]["result"]
    assert answer["estimate"] and answer["estimate"]["tokens"] <= config.AGENT_AUTO_TOKENS


# ---------------------------------------------------------------------------------------------- req-F4
@pytest.mark.agent
def test_a_follow_up_s_markers_draw_the_chart_and_file_an_earlier_ask_made(session_copy, indexed_small, monkeypatch):
    from pstviewer import memory, workspace
    from test_ask_agent_v2 import SQL_BY_SENDER, Script, _ask, _paid
    _paid(monkeypatch)
    s = session_copy(indexed_small)
    prov = Script({"step": "sql", "query": SQL_BY_SENDER, "name": "by_sender", "title": "Emails by sender"},
                  {"step": "chart", "source": "by_sender", "type": "bar", "x": "sender_email", "y": "n",
                   "title": "Emails by sender"},
                  {"step": "make_file", "spec": {"format": "csv", "title": "Emails by sender",
                                                 "parts": [{"type": "table", "source": "by_sender"}]}},
                  {"content": "Here:\n[[chart:c1]]\n[[file:f1]]"})
    _, first, answer, _ = _ask(s, "who sent the most? a chart and a csv", prov)
    c1, f1 = answer["blocks"]["charts"]["c1"], answer["blocks"]["files"]["f1"]
    # memory keeps what each made (the chart's type, title and source; the file's name), for recall and fetch
    cm = memory.Memory(s.dir).chat(workspace.chat_of(first))
    kept = {st.tool: st for st in cm.steps(first.name, with_results=True)}
    assert set(kept) >= {"chart", "make_file"}
    assert kept["chart"].result["title"] == "Emails by sender" and kept["chart"].result["source"] == "by_sender"
    assert kept["make_file"].result["name"] == f1["name"] and kept["make_file"].result["ask"] == first.name
    follow = Script({"content": "The same chart again:\n[[chart:c1]]\nand the file:\n[[file:f1]]\n[[chart:c9]]"})
    _, second, again, _ = _ask(s, "show that chart again", follow, earlier=first.name)
    assert again["blocks"]["charts"]["c1"]["title"] == c1["title"]
    assert again["blocks"]["charts"]["c1"]["series"] == c1["series"]
    assert again["blocks"]["files"]["f1"]["name"] == f1["name"]
    assert (second / "files" / "f1.bin").read_bytes() == (first / "files" / "f1.bin").read_bytes()
    assert "c9" not in again["blocks"]["charts"]                              # names nothing anywhere: nothing


# ---------------------------------------------------------------------------------------------- req-F9
def test_the_quiet_prose_check_counts_numbers_no_result_showed():
    from pstviewer import askagent
    seen = ["by_sender: 3 rows. alpha@x.test 1,250; beta@x.test 40.50", "how many emails in 2024?"]
    out = askagent.prose_numbers("In 2024 alpha sent 1250 [1] and beta 40.5 emails; together 1,290.50.\n"
                                 "[[table:by_sender]]", seen)
    assert out == {"numbers": 4, "numbers_not_in_results": 1, "examples": ["1,290.50"]}
    assert askagent.prose_numbers("Hello! Nothing to count.", seen) == {}


@pytest.mark.agent
def test_a_v2_answer_carries_its_prose_check(session_copy, indexed_small, monkeypatch):
    from test_ask_agent_v2 import Script, _ask, _paid
    _paid(monkeypatch)
    s = session_copy(indexed_small)
    prov = Script({"step": "sql", "query": "SELECT count(*) AS n FROM emails", "name": "n_emails"},
                  {"content": "There are 987654 emails."}, {"content": "There are 987654 emails."})      # asked once more, it stays with it
    _, _, answer, _ = _ask(s, "how many emails are there?", prov)
    assert answer["v"] == 2 and answer["text"] == "There are 987654 emails."      # the words never changed
    assert answer["checks"]["numbers_not_in_results"] == 1 and answer["checks"]["examples"] == ["987654"]


# ---------------------------------------------------------------------------------------------- int-F*: collect
def test_collect_progress_uses_the_contract_s_keys():
    from pstviewer import askwork
    assert askwork._progress_counts("Reading emails…", {"done": 3, "of": 9, "x": None}) == {
        "emails_done": 3, "emails_total": 9, "step": "Reading emails"}
    assert askwork._progress_counts("Reading spreadsheet tables", {"done": 1, "of": 2}) == {
        "done": 1, "of": 2, "step": "Reading spreadsheet tables"}


@pytest.mark.agent
def test_real_collect_through_the_agent_sends_a_conflict_s_other_values_and_its_note(tmp_path, monkeypatch):
    """int-F11 / int-F3 / int-F7: the real engine, a contact conflict: /results gives the cell's other values
    (also) and their emails; the block's note says what recall checks ran."""
    import types

    from collect_mailbox import FakeAI, Mailbox, sheet, xlsx
    from pstviewer import askwork
    from test_ask_agent_v2 import Script, _ask, _paid
    from test_ask_collect_real import Router
    _paid(monkeypatch)
    f4 = ["Name", "Email", "Phone", "Company"]
    tab = [f4, ["Rhea Castellan", "rhea@contoso.test", "", "Contoso"],
           ["Tomas Lindqvist", "tomas@fabrikam.test", "+1 555 0100", "Fabrikam"]]
    mb = Mailbox(tmp_path / "sess")
    mb.mail("People", "List.", files=[("people.xlsx", "xlsx", xlsx(sheet("People", tab)))])
    mb.contact("Rhea Castellan", ["rhea@contoso.test"], {"mobile": "+1 555 0102"})
    mb.contact("Rhea Castellan", ["rhea.c@contoso.test"], {"mobile": "+1 555 0199"})
    root = mb.build()
    spec = {"step": "collect", "what": "a person", "fields": f4, "query": "", "match_on": ["Name"],
            "contact": {"name": "Name", "email": "Email", "phone": "Phone"}}
    agent = Script(spec, {"content": "Every person:\n[[table:records]]"})
    _, ask_dir, ans, steps = _ask(types.SimpleNamespace(dir=root), "every person with their phone",
                                  Router(agent, FakeAI()))
    assert steps[0]["action"]["tool"] == "collect"
    tables = ans["blocks"]["tables"]
    assert len(tables) == 1
    name, block = next(iter(tables.items()))
    assert block.get("coverage")
    page = askwork.results_page(root, ask_dir, ans, name, 0, 50)
    cols = page["columns"]
    rhea = next(r for r in page["rows"] if r["cells"][cols.index("Name")] == "Rhea Castellan")
    k = cols.index("Phone")
    assert rhea["flags"][k] == "conflict"
    assert sorted(rhea["also"][k]) == ["+1 555 0102", "+1 555 0199"]
    assert rhea["items"][k]                              # the emails (contacts) of the other values


def _collect_module(results: list[dict]):
    """A stand-in collect engine: each run saves the next set (name, rows) and says what it replaced."""
    import dataclasses
    from pathlib import Path

    from pstviewer import workspace

    class Outcome:
        pass

    def run(spec, ctx):
        r = results.pop(0)
        with workspace.Workspace.open(ctx.session_dir, ctx.chat) as ws:
            with ws.create(r["name"], ["Name"], made_by={"tool": "collect", "args": spec}) as w:
                for n in r["rows"]:
                    w.add([n])
                info = w.close()
        out = Outcome()
        out.columns, out.result, out.result_id, out.n_records = info.columns, info.name, info.id, info.n_rows
        out.coverage = {"label": f"Read {len(r['rows'])} rows in 1 spreadsheet table", "emails": {}}
        out.result_text, out.run, out.left = f"{len(r['rows'])} records saved as {info.name}.", "r1", 0
        out.error = r.get("error")
        out.recall = r.get("recall", {})
        out.superseded = r.get("superseded", [])
        out.unverified_records, out.unverified_result = r.get("held", 0), r.get("held_in")
        return out

    mod = type("FakeCollect", (), {})()
    mod.run = run
    mod.Ctx = dataclasses.make_dataclass("Ctx", [("session_dir", Path), ("chat", str), ("ask", str, ""),
                                                 ("call", object, None), ("masker", object, None),
                                                 ("budget_tokens", object, None)])
    return mod


@pytest.mark.agent
def test_a_continued_collect_shows_one_table_and_a_failed_check_keeps_the_saved_set(session_copy, indexed_small,
                                                                                    monkeypatch):
    """int-F1: the set a Continue replaces is no longer shown (no record twice); int-F5: a failed record check
    still shows the saved set, with a WARNING to the AI and the failure under the table (int-F7)."""
    from pstviewer import agentadapters
    from test_ask_agent_v2 import Script, _ask, _paid
    _paid(monkeypatch)
    s = session_copy(indexed_small)
    mod = _collect_module([
        {"name": "people_a", "rows": ["Ana Test", "Bo Test"], "recall": {"expansion": {"rounds": 2}}},
        {"name": "people_b", "rows": ["Ana Test", "Bo Test", "Cy Test"], "superseded": ["people_a"],
         "error": "validation: identities_match", "held": 1, "held_in": "people_b_held"}])
    monkeypatch.setattr(agentadapters, "load_collect", lambda: mod)
    call = {"step": "collect", "what": "a person", "fields": ["Name"], "query": "", "match_on": ["Name"]}
    prov = Script(call, dict(call, **{"continue": True}), {"content": "Everyone."})
    _, _, ans, steps = _ask(s, "every person", prov)
    assert set(ans["blocks"]["tables"]) == {"people_b"}
    assert "WARNING" in steps[1]["result"] and "could not be run" not in steps[1]["result"]
    note = ans["blocks"]["tables"]["people_b"].get("note") or ""
    assert "a record check failed: identities_match" in note and "1 record held out for checking" in note


def test_the_collect_schema_takes_continue_and_scope():
    import json

    from pstviewer import askagent
    fn = next(f for f in askagent._work_functions() if "collect" in json.dumps(f)[:200])
    props = json.loads(json.dumps(fn))
    text = json.dumps(props)
    assert '"continue": {"type": ["boolean", "null"]}' in text and '"scope": {"type": ["object", "null"]' in text


def test_python_says_how_to_use_a_dataset_view(tmp_path):
    from pstviewer import agentadapters
    from pstviewer import workspace as W
    ok, _ = agentadapters.python_available()
    if not ok:
        pytest.skip("no sandbox here")
    (tmp_path / "chats").mkdir()
    ws = W.Workspace.open(tmp_path, "chatpy0001")
    try:
        out = agentadapters.run_python(ws, "print(1)", ["emails"], mask=lambda t: t)
    finally:
        ws.close()
    assert not out.ok and "save what you need from it with sql first" in out.text
