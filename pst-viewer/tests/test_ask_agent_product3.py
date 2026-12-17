"""Ask's chat as people use it, third round (r3). The AI is always a stand-in (never Groq); every name is made up.

- A table the AI wrote stays where it was written: the label it wrote above it stays right above its grid, and a
  headline that states the answer stays first (r3-product-2, r3-ai-pov-15). One table per group ("**Larkspur
  Tech**", a table, "**Bluepeak Systems**", a table) is one grid with a Group column, so every row keeps its
  group: in the chat, in every file and in the answer a follow-up is given.
- "<br>" in a cell is a line break (r3-product-5); "[words](https://…)" and "\\$70" are clean (r3-product-8).
- Files keep an answer's headings, nested list items and quotes (r3-product-9).
- A message typed while a question waits for Start is acted on (r3-product-1); "read the rest" shows a big read's
  cost first (r3-product-4); the Start card says what the read needs of the share left (r3-product-7).
- "sort by start date" on a table the AI wrote sorts by date, a rate column by amount (r3-product-3).
- "add visa status" on a list of emails is asked with that list (r3-fixed-a-6); "did Selma send the rate sheet as
  an excel?" downloads nothing (r3-fixed-a-8); a count by client never folds two companies into one
  (r3-fixed-b-5)."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import zipfile
from datetime import date
from types import SimpleNamespace

import pytest

import fake_ai
import synth
from pstviewer import askagent, askchat, askexport, askjob, askplan, refine, table
from pstviewer.askstore import AskStore
from test_ask_agent_product import APP_JS, _ask_dir, _Lookup, _shown, _state, _step, _steps
from test_ask_agent_product2 import _chat_entry, _csv, _render_js, _visa
from test_ask_api import H, site  # noqa: F401  (site is a fixture)
from test_ask_export import read_sheet, sheet_names

MARK = "\ue001"           # askagent.TABLE_MARK (spelled out: the tests fail before it exists, never error)
_NODE = shutil.which("node") is None


def _split(text: str):
    return askagent._split_table(text)


# ---------------------------------------------------------------------------------------------- r3-ai-pov-15
def test_a_headline_with_its_value_stays_first_and_the_table_where_it_was_written():
    """r3-ai-pov-15: "Larkspur Tech sent us **12 emails** in 2023:", a table, "That is 6 fewer than in 2024 (18)."
    was shown as "That is 6 fewer …" first (a "That" that refers to nothing), the direct answer second."""
    text = ("Larkspur Tech sent us **12 emails** in 2023:\n\n| Month | Emails |\n|---|---|\n| January | 3 |\n"
            "| March | 9 |\n\nThat is 6 fewer than in 2024 (18).")
    rest, head, rows = _split(text)
    assert head == ["Month", "Emails"] and [r[0] for r in rows] == ["January", "March"]
    assert rest == f"Larkspur Tech sent us **12 emails** in 2023:\n\n{MARK}\n\nThat is 6 fewer than in 2024 (18)."


def test_the_place_of_a_table_is_kept_as_a_number_of_characters():
    """The mark never reaches the page: the stored text is the words, and table_at where the grid goes."""
    assert askjob.table_place(f"Here they are:\n\n{MARK}\n\nThat is all [1].", True) == \
        ("Here they are:\n\nThat is all [1].", len("Here they are:\n\n"))
    assert askjob.table_place(f"{MARK}\n\nThat is all.", True) == ("That is all.", 0)
    assert askjob.table_place(f"Here they are:\n\n{MARK}", True) == ("Here they are:", len("Here they are:"))
    assert askjob.table_place(f"Two rows.\n\n{MARK}\n\nDone.", False) == ("Two rows.\n\nDone.", None)
    ans = {"text": "Here they are:\n\nThat is all [1].", "table": True, "table_at": 16}
    assert askjob.split_at_table(ans) == ("Here they are:", "That is all [1].")
    assert askjob.split_at_table({**ans, "table_at": len(ans["text"])}) is None        # the grid after the words
    assert askjob.split_at_table({**ans, "table": False}) is None


# ---------------------------------------------------------------------------------------------- r3-product-2
GROUPED = ("**Larkspur Tech**\n\n| Consultant | Rate |\n|---|---|\n| Lucas Ferrante | $70/hr [#100] |\n"
           "| Noor Valencia | $76/hr [#100] |\n\n**Bluepeak Systems**\n\n| Consultant | Rate |\n|---|---|\n"
           "| Arjun Castellano | $68/hr [#98] |\n\nBluepeak's start is 06/10/2024 [#98].")


def test_one_table_per_group_is_one_grid_that_names_each_rows_group():
    """r3-product-2: the first group's table moved to the end without its bold label, so Larkspur's consultants
    showed under Bluepeak (or under nothing), and the second table stayed in the text."""
    rest, head, rows = _split(GROUPED)
    assert head == ["Consultant", "Rate", "Group"]
    assert [(r[0], r[-1]) for r in rows] == [("Lucas Ferrante", "Larkspur Tech"), ("Noor Valencia", "Larkspur Tech"),
                                             ("Arjun Castellano", "Bluepeak Systems")]
    assert rest == f"{MARK}\n\nBluepeak's start is 06/10/2024 [#98]."
    # headings work as labels too; the words before the first one stay first
    rest, head, rows = _split("Two vendors placed three consultants.\n\n" +
                              GROUPED.replace("**Larkspur Tech**", "### Larkspur Tech")
                              .replace("**Bluepeak Systems**", "### Bluepeak Systems"))
    assert head[-1] == "Group" and [r[-1] for r in rows] == ["Larkspur Tech"] * 2 + ["Bluepeak Systems"]
    assert rest.startswith(f"Two vendors placed three consultants.\n\n{MARK}\n\nBluepeak")


def test_tables_with_other_columns_are_never_made_one():
    text = ("**Larkspur Tech**\n\n| Consultant | Rate |\n|---|---|\n| Lucas Ferrante | $70/hr |\n\n"
            "**Totals**\n\n| Vendor | Consultants |\n|---|---|\n| Larkspur Tech | 1 |\n\nThat is all.")
    rest, head, rows = _split(text)
    assert head == ["Consultant", "Rate"] and rows == [["Lucas Ferrante", "$70/hr"]]
    assert rest.startswith(f"**Larkspur Tech**\n\n{MARK}\n\n**Totals**\n\n| Vendor | Consultants |")


RESULT = """#24 | 2024-06-03 10:00 | From: Selma Quist <selma@quillon.test> | To: dana@acmetalent.test | Subject: Kavya
Kavya Raghunathan joins Northwind Bank on 06/03/2024 at $66/hr C2C.

#36 | 2024-06-05 11:00 | From: Selma Quist <selma@quillon.test> | To: dana@acmetalent.test | Subject: Sanjay
Sanjay Brightwater joins Northwind Bank at $69/hr C2C.
Selma Quist, Quillon Partners

#100 | 2024-05-01 09:00 | From: Ivy Moss <ivy@larkspurtech.test> | To: dana@acmetalent.test | Subject: Larkspur
Lucas Ferrante at $70/hr and Noor Valencia at $76/hr start next week.
Ivy Moss, Larkspur Tech

#98 | 2024-05-20 09:00 | From: Ben Ortiz <ben@bluepeak.test> | To: dana@acmetalent.test | Subject: Arjun start
Arjun Castellano starts 06/10/2024 at $68/hr.
Ben Ortiz, Bluepeak Systems"""


def _finish(question: str, answer: str) -> askagent.Final:
    c = askagent.Check()
    c.add(question, asked=True)
    c.add(askagent.head(question, date(2024, 7, 1), "Dana <dana@acmetalent.test>",
                        {"date_from": "2023-01-02", "date_to": "2024-06-30"}, "", ""), asked=True)
    c.add(RESULT)
    box = SimpleNamespace(ids={24, 36, 100, 98}, opened=[], atts=set(), conn=None)
    return askagent.finish({"answer": answer}, box, c, steps=2)


def test_every_group_is_checked_and_kept():
    final = _finish("summarize both vendors", GROUPED)
    assert final.columns == ["Consultant", "Rate", "Group"] and final.dropped == 0 and not final.failed
    assert final.rows == [(["Lucas Ferrante", "$70/hr", "Larkspur Tech"], [100]),
                          (["Noor Valencia", "$76/hr", "Larkspur Tech"], [100]),
                          (["Arjun Castellano", "$68/hr", "Bluepeak Systems"], [98])]
    assert final.text == f"{MARK}\n\nBluepeak's start is 06/10/2024 [1]."
    # a wrong value in the second group is still caught
    final = _finish("summarize both vendors", GROUPED.replace("$76/hr", "$99/hr"))
    assert final.rows[1][0] == ["Noor Valencia", "", "Larkspur Tech"] and final.dropped == 1


def _grouped(req):
    """Search java, then the newest three emails in two groups (a table under each bold label), with words above
    and under them."""
    if not _steps(req):
        return _step("search", query="java", order="newest")
    (a, fa, sa), (b, fb, sb), (c, fc, sc) = _shown(req)[:3]
    return {"content": (
        f"The newest java emails came in two groups [#{a}].\n\n**Newest**\n\n| From | Subject |\n|---|---|\n"
        f"| {fa} | {sa} [#{a}] |\n| {fb} | {sb} [#{b}] |\n\n**Older**\n\n| From | Subject |\n|---|---|\n"
        f"| {fc} | {sc} [#{c}] |\n\nAll three are recent [#{c}].")}


@pytest.fixture()
def grouped(indexed_small, ask_runner):
    _, ask_dir = ask_runner(indexed_small, "what are the newest java emails, by group?",
                            _Lookup(indexed_small.truth, agent=_grouped))
    return ask_dir


@pytest.mark.agent
@pytest.mark.ai_first
def test_the_grid_stands_between_the_words_above_and_under_it(grouped):
    with AskStore(grouped) as st:
        ans = st.get("answer")
        assert ans["table"] is True and MARK not in ans["text"]
        above, under = askjob.split_at_table(ans)
        assert above == "The newest java emails came in two groups [1]." and under.startswith("All three are recent")
        v = st.current_v()
        page = table.materialize(st, v, "answer", limit=10)
        assert [c["label"] for c in page["columns"]][-1] == "Group"
        groups = [r["cells"][page["columns"][-1]["key"]]["v"] for r in page["rows"]]
        assert groups == ["Newest", "Newest", "Older"]
        from pstviewer import app as web
        assert web._answer(st)["table_at"] == ans["table_at"]           # the page is told where the grid goes


def _order(data: str, *parts: str) -> list[int]:
    return [data.index(p) for p in parts]


@pytest.mark.agent
@pytest.mark.ai_first
def test_every_file_shows_the_grid_where_it_was_written(grouped):
    """r3-product-2: in every file the table went after all the words, under no label. Now every file holds the
    words, the table and the words in the chat's order (the CSV the table's data only)."""
    above, under = "The newest java emails came in two groups", "All three are recent"
    with AskStore(grouped) as st:
        v = st.current_v()
        md = askexport.build_md(st, v).decode("utf-8")
        a, t, u = _order(md, above, "| S.No |", under)
        assert a < t < u
        html = askexport.build_html(st, v).decode("utf-8")
        a, t, u = _order(html, above, "<table>", under)
        assert a < t < u
        txt = askexport.build_txt(st, v).decode("utf-8")
        assert txt.index(above) < txt.index("Group") < txt.index(under)
        doc = askexport.document(st, v)
        kinds = [("table" if isinstance(b, askexport.Table) else "".join(t for t, _ in askexport._runs(b)))
                 for b in doc.blocks]
        k = kinds.index("table")
        assert kinds[0].startswith(above) and kinds[k + 1].startswith(under)
        assert not any(x.startswith(under) for x in kinds[:k])
        assert askexport.build_pdf(st, v).startswith(b"%PDF")
        with zipfile.ZipFile(io.BytesIO(askexport.build_docx(st, v))) as z:
            body = z.read("word/document.xml").decode("utf-8")
        a, t, u = _order(body, above, "<w:tbl>", under)
        assert a < t < u
        rows = _csv(askexport.build_csv(st, v))
        assert rows[0][0] == "S.No" and "Group" in rows[0]           # the CSV holds the table's data only
        assert not any(r and r[0].startswith((above, under)) for r in rows)
        data = askexport.build_xlsx(st, v)
        assert sheet_names(data) == ["Answer", "Sources"]
        first = [r.get("A", ("", ""))[1] for r in read_sheet(data, 1)]
        a = next(i for i, x in enumerate(first) if x.startswith(above))
        u = next(i for i, x in enumerate(first) if x.startswith(under))
        assert a < first.index("S.No") < u                           # the words, the table, the words
        head = read_sheet(data, 1)[first.index("S.No")]
        assert "Group" in [x[1] for x in head.values()]


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_follow_up_is_given_the_rows_where_the_grid_stood(grouped, indexed_small, ask_runner):
    """The answer a follow-up is given (earlier): the words above the grid, its rows (with their group), then
    the words under it, never the rows after all the words as if they were the closing remark's."""
    q = "and which of them replied last?"
    follow = _ask_dir(grouped.parent.parent, q, earlier_ask=grouped.name)
    assert follow.parent == grouped.parent
    prov = _Lookup(indexed_small.truth, agent=lambda req: {"content": "Done."})
    ask_runner(indexed_small, q, prov, ask_dir=follow)
    first = next(r for r in prov.requests if r.purpose == "agent")
    earlier = first.user.split("Earlier in this chat", 1)[1]
    above = earlier.index("The newest java emails came in two groups")
    head = earlier.index("| From | Subject | Group |")
    older = earlier.index("| Older |")
    under = earlier.index("All three are recent")
    assert above < head < older < under


# ---------------------------------------------------------------------------------------------- r3-product-5
def test_a_br_in_a_cell_is_a_line_break_never_the_tag():
    """r3-product-5: "Lucas Ferrante<br>Noor Valencia" showed as typed in the grid and in every file."""
    cells = askagent._cells("| Larkspur Tech | Lucas Ferrante<br>Noor Valencia | $70/hr<BR />$76/hr | <b>yes</b> |")
    assert cells == ["Larkspur Tech", "Lucas Ferrante" + askagent.CELL_BREAK + "Noor Valencia",
                     "$70/hr" + askagent.CELL_BREAK + "$76/hr", "yes"]
    assert askjob._cell_value(cells[1]) == "Lucas Ferrante\nNoor Valencia"
    final = _finish("Who joined Northwind Bank and at what rate?",
                    "| Vendor | Consultants | Rates |\n|---|---|---|\n| Quillon Partners | Kavya Raghunathan<br>"
                    "Sanjay Brightwater | $66/hr<br>$69/hr [#24][#36] |")
    assert final.rows[0][0][1:] == ["Kavya Raghunathan" + askagent.CELL_BREAK + "Sanjay Brightwater",
                                    "$66/hr" + askagent.CELL_BREAK + "$69/hr"] and final.dropped == 0
    # each value is checked: a wrong rate next to a right one is caught
    final = _finish("Who joined Northwind Bank and at what rate?",
                    "| Vendor | Consultants | Rates |\n|---|---|---|\n| Quillon Partners | Kavya Raghunathan<br>"
                    "Sanjay Brightwater | $66/hr<br>$99/hr [#24][#36] |")
    assert final.rows[0][0][2] == "" and final.dropped == 1


@pytest.mark.skipif(_NODE, reason="needs node")
def test_the_chat_shows_a_br_as_a_line_break_and_links_as_words():
    """r3-product-5, r3-product-8 in the chat (an answer stored before, or a table in the text)."""
    out = _render_js(["| Vendor | Names |\n|---|---|\n| Larkspur Tech | Lucas Ferrante<br>Noor Valencia |",
                      "See the [vendor email](https://example.test/x) for details. Mail "
                      "[selma@quillon.test](mailto:selma@quillon.test). Note \\$70 is C2C."])
    assert "Lucas Ferrante<br></br>Noor Valencia" in out[0] and "&lt;br" not in out[0] and "<br>N" not in out[0]
    assert "See the vendor email (https://example.test/x) for details." in out[1]
    assert "Mail selma@quillon.test." in out[1] and "Note $70 is C2C." in out[1] and "](" not in out[1]


# ---------------------------------------------------------------------------------------------- r3-product-8
def test_markdown_links_and_escaped_dollars_are_read_as_their_words():
    rest, head, rows = _split("See the [vendor email](https://example.test/x) for details. Mail "
                              "[selma@quillon.test](mailto:selma@quillon.test). Note \\$70 is C2C. A cite [1] stays.")
    assert rest == ("See the vendor email (https://example.test/x) for details. Mail selma@quillon.test. "
                    "Note $70 is C2C. A cite [1] stays.") and not head
    final = _finish("Who joined Northwind Bank?", "See the [offer](https://example.test/o) for "
                                                  "Kavya Raghunathan: \\$66/hr [#24].")
    assert final.text == "See the offer (https://example.test/o) for Kavya Raghunathan: $66/hr [1]."


# ---------------------------------------------------------------------------------------------- r3-product-9
def _rich(req):
    if not _steps(req):
        return _step("search", query="java", order="newest")
    (a, fa, sa), (b, fb, sb) = _shown(req)[:2]
    return {"content": (
        f"## Newest java emails\n\n1. **{fa}** wrote first [#{a}]\n   - Subject: {sa}\n"
        f"2. {fb} wrote next [#{b}]\n   - Subject: {sb}\n\n> {sa}\n\nThat is all [#{a}].")}


@pytest.fixture()
def rich(indexed_small, ask_runner):
    _, ask_dir = ask_runner(indexed_small, "what are the newest java emails?", _Lookup(indexed_small.truth, agent=_rich))
    return ask_dir


@pytest.mark.agent
@pytest.mark.ai_first
def test_files_keep_headings_nested_items_quotes_and_bold(rich):
    """r3-product-9: the files printed a heading as a plain line, each nested item as a paragraph of its own
    between the numbered ones (which broke the numbered list in Markdown), a quote as plain text, and no bold."""
    with AskStore(rich) as st:
        v = st.current_v()
        md = askexport.build_md(st, v).decode("utf-8")
        assert "\n## Newest java emails\n" in md
        # the cite as written ("[1]": the Markdown escapes only what would read as a link)
        assert re.search(r"\n1\. \*\*[^\n]+\*\* wrote first \\?\[1\\?\]\n   - Subject: [^\n]+\n2\. ", md), md
        assert re.search(r"\n> [^\n]+\n", md)
        html = askexport.build_html(st, v).decode("utf-8")
        assert re.search(r"<h\d>Newest java emails</h\d>", html)
        assert re.search(r"<ol>\s*<li><strong>[^<]+</strong> wrote first.*?<ul>\s*<li>Subject: ", html, re.S)
        assert "<blockquote>" in html
        txt = askexport.build_txt(st, v).decode("utf-8")
        assert "Newest java emails\r\n------------------" in txt
        assert re.search(r"\r\n1\. [^\r]+ wrote first \[1\]\r\n   – Subject: ", txt), txt
        assert re.search(r"\r\n> [^\r]+\r\n", txt)
        doc = askexport.document(st, v)
        kinds = [(b.kind, b.depth) for b in doc.blocks if not isinstance(b, askexport.Table)]
        assert ("h", 0) in kinds and ("li", 0) in kinds and ("li", 1) in kinds and ("quote", 0) in kinds
        with zipfile.ZipFile(io.BytesIO(askexport.build_docx(st, v))) as z:
            body = z.read("word/document.xml").decode("utf-8")
            styles = z.read("word/styles.xml").decode("utf-8")
        # a heading in Word's heading style (kept with what follows), items hanging under their marker, nested
        # items further in, a quote in the Quote style
        assert '<w:pStyle w:val="Heading2"/>' in body and "<w:keepNext/>" in styles
        assert 'w:ind w:left="360" w:hanging="300"' in body and 'w:ind w:left="720" w:hanging="300"' in body
        assert '<w:pStyle w:val="Quote"/>' in body
        assert askexport.build_pdf(st, v).startswith(b"%PDF")


# ---------------------------------------------------------------------------------------------- r3-product-7
def test_the_start_card_says_what_the_read_needs_of_the_share_left():
    """r3-product-7: "Your share left today: about 171% of it" read as "you have 171% left"."""
    est = {"convs": 60, "emails": 200, "atts": 3, "tokens": 90_000, "cost": 0.02, "minutes": 3, "day_pct": 30,
           "share_pct": 40, "share_left_pct": 171}
    label = askjob.confirm_label(est)
    assert "about 171% of what your share has left." in label and askjob.OVER_SHARE in label
    assert askjob.OVER_SHARE not in askjob.confirm_label({**est, "share_left_pct": 60})
    js = APP_JS.read_text(encoding="utf-8")
    assert "Your share left today" not in js
    assert '["This read needs", `about ${num(e.share_left_pct)}% of your share left today`]' in js
    assert f'const ASK_OVER_SHARE = "{askjob.OVER_SHARE}";' in js
    assert "Number(e.share_left_pct) > 100 ? h(\"p\", { class: \"chat-answer chat-confirm-over\" }, ASK_OVER_SHARE)" in js


# ---------------------------------------------------------------------------------------------- r3-product-1
@pytest.mark.ai_first
def test_a_message_typed_while_a_question_waits_for_start_is_asked_at_once(site):
    """r3-product-1: the message was queued behind a read that had not started, never made, and showed "Working
    on it…" for good. It is a new question now (with this one when it leans on it); this one keeps waiting."""
    s = site(ASK_AI_FIRST=True)
    q = "what about the invoice?"
    r = s.c.post(s.url("/asks"), json={"request": q, "kind": "question", "depth": "deep"}, headers=H)
    aid = r.json()["id"]
    a = s.wait(aid)
    assert a["state"] == "partial" and a["stopped"] and a["confirm"], a
    j = s.post(aid, "/refine", {"text": "only the ones in 2024", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new" and j["question"] == askchat.with_context("only the ones in 2024", q)
    e = _chat_entry(s, aid, "only the ones in 2024", timeout=2)
    assert e["state"] == "new"
    j = s.post(aid, "/refine", {"text": "who sent the most emails?", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new" and j["question"] == "who sent the most emails?"
    a = s.get(aid)
    assert a["state"] == "partial" and a["stopped"] and a["confirm"]          # still waits for Start


@pytest.mark.ai_first
def test_a_change_typed_while_a_widened_read_waits_is_made_before_the_cost_is_shown_again(
        indexed_small, ask_runner, monkeypatch):
    """r3-product-1: on a read that waits for Start for what a typed change found, the next message's REFINE task
    was only handled after Start (in task_loop): it said "Working on it…" until then."""
    prov = fake_ai.OracleProvider(indexed_small.truth)
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov)
    with AskStore(ask_dir) as st:
        cur, plan = st.current_v(), st.plan()
        columns = table.materialize(st, cur, "answer", limit=1)["columns"]
        ops = table.validate_ops(refine.parse_local("include submissions", columns, plan,
                                                    filters=table.effective_filters(st, cur)), columns)
        local, _ = table.split_ops(ops)
        table.apply_local(st, cur, local)
        for t in refine.followup(ops, plan, st.get("searched") or {}):
            st.add_task(t["kind"], [], [], t["payload"], t["priority"])
    monkeypatch.setattr(askjob, "BIG_READ_MIN", 1)
    monkeypatch.setattr(askjob, "BIG_READ_CONVS", 1)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    assert _state(ask_dir)["why"] == "confirm"
    with AskStore(ask_dir) as st:
        units = len(st.units())
        tid = st.add_task("refine", [], [], {"text": "how many are there?", "base_v": st.current_v()}, -100)
        n = st.add_chat("how many are there?", "", "working", task_id=tid)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    st_ = _state(ask_dir)
    assert st_["state"] == "partial" and st_["why"] == "confirm"
    with AskStore(ask_dir) as st:
        assert st.chat_entry(n)["state"] != "working"
        assert st.get("estimate")["widen"] is True and len(st.units()) == units      # still waits; nothing read


def test_the_page_looks_at_a_busy_message_again_once_the_work_has_ended():
    js = APP_JS.read_text(encoding="utf-8")
    assert "if (!detail && ASK_FINAL.has(now) && this.chatBusy(info) && Date.now() - (info.busyAt || 0) >= 3000) " \
           "detail = true;" in js


# ---------------------------------------------------------------------------------------------- r3-product-4
def test_the_ais_read_the_rest_is_at_most_a_typed_read_mores():
    plan = SimpleNamespace(route="table", row_kind="placement", columns=[])
    tasks = refine.followup([{"op": "read_more", "n": 5000}], plan, {})
    assert tasks == [{"kind": "read_more", "payload": {"n": refine.READ_MORE_MAX}, "priority": -40}]
    assert refine.READ_MORE_MAX == 400


@pytest.mark.ai_first
def test_read_the_rest_shows_a_big_reads_cost_first(indexed_small, ask_runner, monkeypatch):
    """r3-product-4: "read the rest" queued every conversation over the cap and read them at once, with no
    Start card (the free plan's check never ran)."""
    prov = fake_ai.OracleProvider(indexed_small.truth)
    limits = fake_ai.fast_limits(max_units=5)
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov, limits=limits)
    with AskStore(ask_dir) as st:
        assert st.ranked_counts()["over_cap"] > 0
        units = len(st.units())
        st.add_task("read_more", [], [], {"n": 100}, -40)
    monkeypatch.setattr(askjob, "BIG_READ_MIN", 1)
    monkeypatch.setattr(askjob, "BIG_READ_CONVS", 1)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir, limits=limits)
    st_ = _state(ask_dir)
    assert st_["state"] == "partial" and st_["why"] == "confirm", st_
    with AskStore(ask_dir) as st:
        est = st.get("estimate")
        assert est["more"] is True and est["widen"] is True and len(st.units()) == units
        st.put("stopped", False)                         # Start reading (sessions.continue_ask)
        st.put("confirmed", True)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir, limits=limits)
    assert _state(ask_dir)["state"] == "done"
    with AskStore(ask_dir) as st:
        assert len(st.units()) > units


@pytest.mark.skipif(_NODE, reason="needs node")
def test_the_card_for_read_the_rest_says_so():
    js = APP_JS.read_text(encoding="utf-8")
    assert ': e.more ? "Waiting for you: reading the rest is a big read"' in js


# ---------------------------------------------------------------------------------------------- r3-product-3
def _ai_table(tmp_path, columns: list[str], rows: list[list[str]]) -> AskStore:
    """An answer the AI wrote as a table, stored as store_agent_answer stores it."""
    cols, built = askjob._agent_table(askagent.Final(columns=columns, rows=[(r, [7]) for r in rows]))
    st = AskStore(_ask_dir(tmp_path, "what were the start dates of those who joined?"), create=True)
    for r, rid in zip(built, st.row_ids_for([[r.row_key] for r in built]), strict=True):
        r.row_id = rid
    st.replace_rows(built, [])
    plan = askplan.answer_plan("start dates")
    plan.columns = cols
    st.save_plan(plan)
    st.put("columns", cols)
    st.put("agent_table", True)
    return st


def _column(st: AskStore, v: int, key: str) -> list[str]:
    return [r["cells"][key]["v"] for r in table.materialize(st, v, "answer", limit=50)["rows"]]


def test_a_sort_on_a_table_the_ai_wrote_is_by_date_or_by_amount(tmp_path):
    """r3-product-3: "sort by start date" sorted 05/06/2024, 06/10/2024, 09/18/2023, 12/04/2023 (as text), and
    "$100/hr" came before "$68/hr"; "remove the second row" then removed the wrong person."""
    st = _ai_table(tmp_path, ["Consultant", "Start date", "Rate"],
                   [["Lucas Ferrante", "05/06/2024", "$70/hr"], ["Arjun Castellano", "06/10/2024", "$68/hr"],
                    ["Noor Valencia", "09/18/2023", "$100/hr C2C"], ["Kavya Raghunathan", "12/04/2023", "$9/hr"]])
    with st:
        cols = table.columns(st, st.current_v())
        assert [c.get("kind") for c in cols] == [None, "date", "number"]
        v = table.apply_local(st, st.current_v(), [{"op": "sort", "column": "c2", "order": "asc"}])
        assert _column(st, v, "c2") == ["09/18/2023", "12/04/2023", "05/06/2024", "06/10/2024"]
        assert table.describe([{"op": "sort", "column": "c2", "order": "asc"}], cols) == \
            "Sorted by Start date, oldest first"
        second = table.materialize(st, v, "answer", limit=50)["rows"][1]["id"]
        v2 = table.apply_local(st, v, [{"op": "delete_rows", "rows": [second]}])
        assert _column(st, v2, "c1") == ["Noor Valencia", "Lucas Ferrante", "Arjun Castellano"]
        v3 = table.apply_local(st, v2, [{"op": "sort", "column": "c3", "order": "desc"}])
        assert _column(st, v3, "c3") == ["$100/hr C2C", "$70/hr", "$68/hr"]
        assert table.describe([{"op": "sort", "column": "c3", "order": "desc"}], cols) == \
            "Sorted by Rate, highest first"


def test_dates_and_amounts_are_read_as_people_write_them():
    assert table.cell_day("May 6, 2024") == "2024-05-06" and table.cell_day("Apr 1, 2024") == "2024-04-01"
    assert table.cell_day("05/06/2024") == "2024-05-06" and table.cell_day("2024-05-06") == "2024-05-06"
    assert table.cell_day("Lucas Ferrante") is None
    assert table.cell_amount("$100/hr C2C") == 100 and table.cell_amount("$1,250") == 1250
    assert table.cell_amount("Larkspur Tech") is None
    assert table.column_kind(["May 6, 2024", "Apr 1, 2024", "not stated"]) == "date"
    assert table.column_kind(["Lucas", "Noor", "$70"]) is None


# ---------------------------------------------------------------------------------------------- r3-fixed-b-5
def test_a_count_by_client_never_folds_two_companies_into_one(monkeypatch):
    """r3-fixed-b-5: "Apex Systems" x4, "Apex Technologies" x3 and "Apex" x1 were counted as "Apex Systems 8"."""
    def run(values):
        rows = [{"id": k, "cells": {"end_client": {"v": x}}} for k, x in enumerate(values)]
        monkeypatch.setattr(table, "materialize", lambda store, v, tab, **kw: {"rows": rows})
        return table.count_by(None, 1, "end_client")[0]
    assert run(["Apex Systems"] * 4 + ["Apex Technologies"] * 3 + ["Apex", "Insight Global"]) == \
        [("Apex Systems", 4), ("Apex Technologies", 3), ("Apex", 1), ("Insight Global", 1)]
    # one longer name only: the same company, counted once
    assert run(["Northwind Bank"] * 2 + ["Northwind", "Northwind Bank Group"]) == [("Northwind Bank", 4)]
    assert run(["Apex Systems", "Apex Systems Inc", "Apex Technologies", "Apex"]) == \
        [("Apex Systems", 2), ("Apex", 1), ("Apex Technologies", 1)]


# ---------------------------------------------------------------------------------------------- r3-fixed-a-6
@pytest.mark.ai_first
def test_add_visa_status_on_a_list_of_emails_is_asked_with_that_list(indexed_small, ask_runner):
    """r3-fixed-a-6: "add the visa status each email mentions" on a list of emails was asked alone, with no word
    of the list it was about."""
    q = "list all emails from Ravi Kumar"
    prov = _Lookup(indexed_small.truth, plan={"route": "mails", "direction": "received", "search": "java"})
    _, ask_dir = ask_runner(indexed_small, q, prov)
    for text in ("add the visa status each email mentions", "add visa status"):
        with AskStore(ask_dir) as st:
            assert st.plan().route == "mails"
            tid = st.add_task("refine", [], [], {"text": text, "base_v": st.current_v()}, -70)
            n = st.add_chat(text, "", "working", task_id=tid)
            refine.run_ai_refine(st, st.next_task(), fake_ai.ScriptedProvider([_visa]).chat, st.plan())
            e = st.chat_entry(n)
            assert e["state"] == "new" and e["reply"] == f"{q}{askchat.FOLLOW_UP}{text})", e


# ---------------------------------------------------------------------------------------------- r3-fixed-a-8
SENT_AS = ["did Selma send the rate sheet as an excel?", "did they send the onboarding packet as a pdf?",
           "did Ben share the job description as a word doc?", "is the tracker in excel format?",
           "who sent the skills matrix in excel format?", "did Ivy send the H1B approval notice as a pdf?"]
WANTED = ["which consultants started in 2024 in excel?", "what did Ravi say about the rate, as a pdf",
          "what did Ravi say about the rate? as a pdf", "summarize the offer letter as a pdf",
          "send me the SOW as a pdf", "what did Ravi send about the rate as a pdf?"]


def test_asking_how_a_document_was_sent_downloads_nothing():
    """r3-fixed-a-8: the sending verb was looked for only in the last three words, and sheet, packet, tracker,
    matrix, notice and description were not read as documents: each question downloaded the answer."""
    assert [askchat.wants_for(q, "answer") for q in SENT_AS] == [None] * len(SENT_AS)
    assert [askchat.wants_for(q, "answer") for q in WANTED] == ["xlsx", "pdf", "pdf", "pdf", "pdf", "pdf"]


@pytest.mark.skipif(_NODE, reason="needs node")
def test_the_page_reads_how_a_document_was_sent_as_the_server_does():
    js = APP_JS.read_text(encoding="utf-8")
    start = js.index("  const ASK_AS_FORMAT = ")
    end = js.index("  /** askWants of an answer's question", start)
    qs = SENT_AS + WANTED
    out = subprocess.run(["node", "-e", js[start:end] + f"\nconsole.log(JSON.stringify({json.dumps(qs)}"
                          ".map((q) => askSaidFormat(q))));"], capture_output=True, text=True, timeout=30,
                         check=True).stdout
    assert json.loads(out) == [askchat._said_as_answer(q) for q in qs] == [False] * len(SENT_AS) + [True] * 6
