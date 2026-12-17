"""Ask's chat as people use it, second round (r2): what a count in words keeps, what a lookup with no answer
says, what share of the free plan's day a read takes before it starts, how answers are laid out in the chat and in
files, and the follow-ups typed after an answer. The AI is always a stand-in (never Groq).

- A count in words ("We received 243 emails in September.") keeps the emails it counts for the files, the zips
  and "show me those emails", and shows no grid under the sentence (owner-1).
- A lookup that ended with calls and no answer says it looked, never that the AI service gave no answer (owner-2).
- "Answered from 4 of the 28 emails that match." when only some were drawn on (r2-fixed-a-7).
- The free plan: a read that takes much of the day, or of this browser's share, waits for Start, also when a typed
  change widens the table (r2-product-1, r2-product-2); a follow-up's earlier answer is cut so it keeps its
  lookups (r2-fixed-b-8).
- PLAN lists unanswered emails with is:unanswered (r2-fixed-b-2).
- Markdown in the chat and in files: numbers, nesting, italics, code, rules, quotes, line breaks, second tables
  (r2-product-3, r2-product-4, r2-product-6, r2-fixed-a-8); CSV and Excel keep the written answer (r2-product-5).
- Follow-ups: new information on an AI table is looked up again (r2-product-7); "as excel" after a table is a
  download with no AI (r2-product-8); a zip is offered only when it holds something (r2-product-9,
  r2-fixed-b-12); "show me those emails" lists the emails cited (r2-fixed-b-7); "how many placements by client"
  counts by client (r2-fixed-b-10); "did Ravi send the SOW as a pdf?" downloads nothing (r2-fixed-b-11)."""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import subprocess

import pytest

import fake_ai
import synth
from pstviewer import app as web
from pstviewer import askchat, askexport, askjob, prompts, refine, table
from pstviewer.askstore import AskStore
from test_ask_agent_product import APP_JS, _ask_dir, _Lookup, _shown, _state, _step, _steps
from test_ask_api import H, site  # noqa: F401  (site is a fixture)
from test_ask_export import read_sheet, sheet_names, table_rows, tables_of

COUNT_Q = "how many emails mention java?"


def _csv(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


# ---------------------------------------------------------------------------------------------- owner-1
@pytest.mark.agent
@pytest.mark.ai_first
def test_a_count_in_words_keeps_its_emails_but_shows_no_grid(indexed_small, ask_runner):
    """owner-1: "We received 243 emails in September." came with a grid of all 243 under it (table=True). Now
    the sentence is the answer; its emails are its rows for the files, the zips and "show me those emails"."""
    _, ask_dir = ask_runner(indexed_small, COUNT_Q, _Lookup(indexed_small.truth))
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        assert ans["agent"] and ans["text"].endswith("emails match.")
        assert ans["table"] is False and ans["own_text"] is True        # no grid under the sentence in the chat
        assert ans["listed"] == ans["count"] == len(st.rows()) > 2
        v = st.current_v()
        data = askexport.build_xlsx(st, v)
        assert sheet_names(data)[0] == "Answer" and "How this was made" not in sheet_names(data)
        answer = read_sheet(data, 1)
        assert any(r.get("A", ("", ""))[1].endswith("emails match.") for r in answer)
        assert len(table_rows(answer)) == ans["listed"] + 1          # every email it counts, under a header
        rows = _csv(askexport.build_csv(st, v))
        assert rows[0][0] == askexport.SNO and len(rows) == ans["listed"] + 1   # the CSV: the emails, as data
        assert len(json.loads(askexport.build_json(st, v))["tables"][0]["rows"]) == ans["listed"]
        doc = askexport.document(st, v)
        assert str(doc.blocks[0]).endswith("emails match.") and len(doc.tables[0].rows) == ans["listed"]


# ---------------------------------------------------------------------------------------------- owner-2
@pytest.mark.agent
@pytest.mark.ai_first
def test_a_lookup_that_ends_with_calls_says_it_looked(indexed_small, ask_runner):
    """owner-2: a lookup that searched and read, then kept calling where only an answer could be taken, was
    labelled "the AI service gave no answer", as if the service had done nothing."""
    def agent(req):
        return _step("search", query=f"java {len(_steps(req))}")
    _, ask_dir = ask_runner(indexed_small, "what did the vendor say about the java role?",
                            _Lookup(indexed_small.truth, agent=agent))
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        assert ans["failed"] and ans["steps"] > 0
        assert ans["text"] == askjob.NO_ANSWER_LOOKED and "AI service" not in ans["text"]
        assert st.get("list_label") == askjob.LABEL_NO_ANSWER_LOOKED
    st = _state(ask_dir)
    assert "gave no answer" not in st["label"] and "looked through the emails" in st["label"]


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_service_that_answers_nothing_at_once_is_still_said_so(indexed_small, ask_runner):
    def agent(req):
        return {"content": ""}
    _, ask_dir = ask_runner(indexed_small, "what did the vendor say about the java role?",
                            _Lookup(indexed_small.truth, agent=agent))
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        assert ans["failed"] and not ans["steps"] and ans["text"] == askjob.NO_ANSWER


# ---------------------------------------------------------------------------------------------- r2-fixed-a-7
def test_the_emails_that_match_are_read_from_the_searches_shown():
    def search(q, total, ids):
        return {"action": {"tool": "search", "query": q}, "result": f"{total:,} emails match.\n" +
                "\n".join(f"#{i} | 2024-01-0{k + 1} | From: x | Subject: s" for k, i in enumerate(ids))}
    steps = [search("java", 28, [11, 12, 13]), search("Java ", 28, [14]), search("rates", 5, [21, 22, 23, 24, 25])]
    assert askjob._matched_of(steps, {11, 14}) == 28             # one query, its pages together
    assert askjob._matched_of(steps, {21, 22}) == 0              # all 5 that match were shown
    assert askjob._matched_of(steps, {11, 99}) == 0              # an email no search showed: not "of 28"
    assert askjob._matched_of(None, {11}) == 0


@pytest.mark.agent
@pytest.mark.ai_first
def test_an_answer_from_a_few_of_many_matching_emails_says_of_how_many(indexed_small, ask_runner):
    """r2-fixed-a-7: "Answered from 2 emails." for a summary of 2 of the 85 emails that match read as complete."""
    def agent(req):
        if not _steps(req):
            return _step("search", query="java", order="newest")
        i, _, subj = _shown(req)[0]
        return {"content": f"The newest is **{subj}** [#{i}]."}
    _, ask_dir = ask_runner(indexed_small, "what is the newest java email about?",
                            _Lookup(indexed_small.truth, agent=agent))
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
        total = int(re.match(r"([\d,]+) emails? match", st.get("agent_steps")[0]["result"]).group(1).replace(",", ""))
        assert total > 8 and ans["matched"] == total
        assert st.get("list_label") == f"Answered from 1 of the {total:,} emails that match."
        out = web._answer(st)
        assert out["read_note"] == f"Answered from 1 of the {total:,} emails that match."


# ---------------------------------------------------------------------------------------------- r2-fixed-b-8
def _earlier_pair(tmp_path, text: str, follow: str):
    """An earlier answer in words (text) and a follow-up asked after it; the follow-up's ask_dir."""
    first = _ask_dir(tmp_path, "what did the vendors say about the java roles this year?",
                     answer={"text": text, "agent": True, "table": False, "items": [], "sources": [], "parts": []})
    return _ask_dir(tmp_path, follow, earlier_ask=first.name)


def _looking(counter: dict):
    """A lookup that keeps looking (count, search, then reads) until it is told to answer."""
    def agent(req):
        tail = req.user.rsplit("DATA>>>", 1)[-1]
        if "Answer now" in tail or "reply with the answer" in tail:
            return {"content": "Done."}
        counter["looks"] = counter.get("looks", 0) + 1
        n = len(_steps(req))
        if n == 0:
            return _step("count", query="java", group_by="sender")
        if n == 1:
            return _step("search", query="java", order="newest")
        ids = [i for i, _, _ in _shown(req)][2 * (n - 2):][:2]
        return _step("read", ids=ids) if ids else _step("search", query=f"java page {n}")
    return agent


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_free_plan_follow_up_keeps_its_lookups(indexed_small, ask_runner, tmp_path):
    """r2-fixed-b-8: on the free plan a follow-up's earlier answer (up to 1,900 characters) took the room of a
    lookup: 2 lookups, against 3-4 for the same question asked alone. Its words are cut first now."""
    long = " ".join(f"Vendor {k} [1] said the java role pays well and starts soon." for k in range(60))
    plain, follow = {}, {}
    q = "and which of them replied last?"
    ask_runner(indexed_small, q, _Lookup(indexed_small.truth, agent=_looking(plain)),
               ask_dir=_ask_dir(tmp_path, q))
    prov = _Lookup(indexed_small.truth, agent=_looking(follow))
    ask_runner(indexed_small, q, prov, ask_dir=_earlier_pair(tmp_path, long, q))
    first = next(r for r in prov.requests if r.purpose == "agent")
    earlier = first.user.split("Earlier in this chat", 1)[1].split("\n\n", 1)[0]
    assert plain["looks"] >= 3 and follow["looks"] >= 3
    assert len(earlier) <= 950 and "…" in earlier


# ---------------------------------------------------------------------------------------------- r2-product-1
@pytest.mark.ai_first
def test_a_free_plan_read_that_takes_much_of_the_day_waits_for_start(indexed_small, ask_runner):
    """r2-product-1: on the free plan one Moderate table question used a person's whole day of the AI without
    asking. A read estimated at more than FREE_READ_DAY_SHARE of what is left of the day waits for Start, and says
    what part of the day it takes."""
    prov = fake_ai.OracleProvider(indexed_small.truth)
    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov, limits=fake_ai.fast_limits(tpd=60_000))
    assert code == askjob.EXIT_DONE
    st = _state(ask_dir)
    assert st["state"] == "partial" and st["why"] == "confirm"
    with AskStore(ask_dir) as a:
        est = a.get("estimate")
        assert a.get("stopped") and not a.get("confirmed") and est["day_pct"] >= 1 and not a.units()
    assert "of today's AI allowance" in st["label"]
    assert not [r for r in prov.requests if r.purpose == "extract"]


@pytest.mark.ai_first
def test_a_free_plan_read_larger_than_this_browsers_share_waits_for_start(indexed_small, ask_runner, tmp_path):
    prov = fake_ai.OracleProvider(indexed_small.truth)
    ask_dir = _ask_dir(tmp_path, synth.Q_JAVA_2024, share_left=20_000)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    st = _state(ask_dir)
    assert st["why"] == "confirm" and "your share is 40%" in st["label"]
    with AskStore(ask_dir) as a:
        est = a.get("estimate")
        assert est["share_pct"] == 40 and est["share_left_pct"] > 100
        assert f"about {est['share_left_pct']}% of what your share has left." in st["label"]


@pytest.mark.ai_first
def test_a_free_plan_read_within_the_day_and_the_share_starts_at_once(indexed_small, ask_runner, tmp_path):
    prov = fake_ai.OracleProvider(indexed_small.truth)
    ask_dir = _ask_dir(tmp_path, synth.Q_JAVA_2024, share_left=5_000_000)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    assert _state(ask_dir)["state"] == "done" and [r for r in prov.requests if r.purpose == "extract"]


def test_the_share_left_is_what_this_browser_may_still_spend(tmp_path, monkeypatch):
    from pstviewer import config, ratelimit, sessions
    monkeypatch.setattr(config, "MODE", "server")
    monkeypatch.setattr(config, "ASK_USER_SHARE", 0.4)
    monkeypatch.setattr(config, "GROQ_TOKENS_PER_DAY", 100_000)
    m = sessions.Manager.__new__(sessions.Manager)
    monkeypatch.setattr(m, "ledger_path", lambda: tmp_path / "ledger.json", raising=False)
    assert m.share_left("owner-a", "203.0.113.5", 1_000.0) == 40_000
    monkeypatch.setattr(config, "MODE", "local")
    assert m.share_left("owner-a", "203.0.113.5", 1_000.0) is None


# ---------------------------------------------------------------------------------------------- r2-product-2
@pytest.mark.ai_first
def test_a_change_that_widens_a_table_shows_a_big_reads_cost_first(indexed_small, ask_runner, tmp_path,
                                                                   monkeypatch):
    """r2-product-2: Start covered what was estimated then; a typed change that widened the table ("show every
    year", "include submissions") read every conversation it found, up to the cap, without the big-read check."""
    prov = fake_ai.OracleProvider(indexed_small.truth)
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov)
    assert _state(ask_dir)["state"] == "done"
    with AskStore(ask_dir) as st:
        cur, plan = st.current_v(), st.plan()
        columns = table.materialize(st, cur, "answer", limit=1)["columns"]
        ops = table.validate_ops(refine.parse_local("include submissions", columns, plan,
                                                    filters=table.effective_filters(st, cur)), columns)
        local, _ = table.split_ops(ops)
        table.apply_local(st, cur, local)
        for t in refine.followup(ops, plan, st.get("searched") or {}):
            st.add_task(t["kind"], [], [], t["payload"], t["priority"])
        units = len(st.units())
    monkeypatch.setattr(askjob, "BIG_READ_MIN", 1)
    monkeypatch.setattr(askjob, "BIG_READ_CONVS", 1)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    st = _state(ask_dir)
    assert st["state"] == "partial" and st["why"] == "confirm"
    with AskStore(ask_dir) as a:
        est = a.get("estimate")
        assert est["widen"] is True and est["convs"] == len(a.ranked("queued")) > 0
        assert len(a.units()) == units                   # nothing more was read
        a.put("stopped", False)                          # Start reading (sessions.continue_ask)
        a.put("confirmed", True)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    assert _state(ask_dir)["state"] == "done"
    with AskStore(ask_dir) as a:
        assert len(a.units()) > units and not a.ranked("queued")


# ---------------------------------------------------------------------------------------------- r2-fixed-b-2
def test_plan_lists_emails_not_replied_to_with_is_unanswered():
    """r2-fixed-b-2: PLAN's own example for "emails I have not replied to from Northwind" was search
    "from:northwind", so the list held every email Northwind sent, answered or not."""
    sys_ = prompts.PLAN_SYSTEM
    assert "is:unanswered (sent to us, not replied to)" in sys_ and "is:awaiting" in sys_
    assert '"emails I have not replied to from Northwind" -> mails; direction received; search ' \
           '"from:northwind is:unanswered"' in sys_
    assert '"our emails Bluepeak never answered" -> mails; direction sent; search "to:bluepeak is:awaiting"' in sys_


@pytest.mark.ai_first
def test_a_list_of_emails_not_replied_to_leaves_out_the_answered_ones(indexed_small, ask_runner):
    q = "emails we received that I have not replied to"
    every = _Lookup(indexed_small.truth, plan={"route": "mails", "direction": "received", "search": ""})
    unanswered = _Lookup(indexed_small.truth, plan={"route": "mails", "direction": "received",
                                                     "search": "is:unanswered"})
    _, all_dir = ask_runner(indexed_small, q, every)
    _, open_dir = ask_runner(indexed_small, q, unanswered)
    with AskStore(all_dir) as a, AskStore(open_dir) as b:
        n_all, n_open = len(a.rows()), len(b.rows())
    assert 0 < n_open < n_all


@pytest.mark.ai_first
def test_emails_not_replied_to_in_a_mailbox_with_no_sent_mail_are_not_all_listed(indexed_small, ask_runner,
                                                                                    monkeypatch):
    monkeypatch.setattr(askjob, "_holds_sent", lambda conn: False)
    prov = _Lookup(indexed_small.truth, plan={"route": "mails", "direction": "received", "search": "is:unanswered"})
    _, ask_dir = ask_runner(indexed_small, "emails I have not replied to", prov)
    with AskStore(ask_dir) as st:
        assert not st.rows() and st.get("answer")["text"] == askjob.NO_SENT_MAIL
    assert _state(ask_dir)["state"] == "done"


# ---------------------------------------------------------------------------------------------- the chat's markdown
_NODE = shutil.which("node") is None


def _render_js(texts: list[str]) -> list[str]:
    """askAgentNodes of each text, as HTML-like markup (a stand-in DOM: tags, the start attribute, text)."""
    js = APP_JS.read_text(encoding="utf-8")
    start = js.find("  // **bold**, `code`, *italic* and _italic_ as the AI writes them")
    start = start if start >= 0 else js.index("  /** A line of an answer the AI looked up")
    end = js.index("  const Chat = {", start)
    stub = r"""
function h(tag, props, ...kids) {
  const el = { tag, props: props || {}, kids: [], append(...k) { for (const x of k.flat(Infinity)) if (x !== null && x !== undefined && x !== false) this.kids.push(x); } };
  el.append(...kids); return el;
}
const plainDates = (s) => s, plural = (n, w) => `${n} ${w}s`;
function askCite(x, n) { return x ? h("a", null, String(n)) : null; }
const ASK_BULLET = /^(?:[-*•]|\d{1,2}[.)])\s+/;
function render(n) {
  if (typeof n === "string") return n;
  const at = n.props && n.props.start ? ` start="${n.props.start}"` : "";
  return `<${n.tag}${at}>${n.kids.map(render).join("")}</${n.tag}>`;
}
"""
    script = stub + js[start:end] + f"\nconsole.log(JSON.stringify({json.dumps(texts)}.map((t) => " \
        "askAgentNodes({ text: t, sources: [{ item_id: 7 }] }, '').map(render).join(''))));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(_NODE, reason="needs node")
def test_the_chat_keeps_list_numbers_and_nests_items():
    """r2-product-3: "1." "2." "3." items with a blank line between them showed as 1. 1. 1., and items indented
    under another were flattened."""
    loose, start, nested = _render_js([
        "1. Ravi Kumar\n\n2. Kavya Raghunathan\n\n3. Priya",
        "The rest:\n\n3. Northwind\n4. Contoso",
        "1. Ravi Kumar\n   - Java\n   - $85/hr\n2. Kavya\n   continued here",
    ])
    assert loose == "<ol><li>Ravi Kumar</li><li>Kavya Raghunathan</li><li>Priya</li></ol>"
    assert start == '<p>The rest:</p><ol start="3"><li>Northwind</li><li>Contoso</li></ol>'
    assert nested == "<ol><li>Ravi Kumar<ul><li>Java</li><li>$85/hr</li></ul></li><li>Kavya<br></br>continued here</li></ol>"


@pytest.mark.skipif(_NODE, reason="needs node")
def test_the_chat_shows_italics_code_rules_and_quotes():
    """r2-product-4: *italic*, _italic_, `code`, --- and "> " showed raw in the chat."""
    marks, blocks = _render_js([
        "It is *urgent* and _final_: see `rate_terms` [1]; snake_case_name and 5 * 3 stay.",
        "Before\n\n---\n\n> Please confirm the start.\n> Thanks\n\nAfter",
    ])
    assert marks == ("<p>It is <em>urgent</em> and <em>final</em>: see <code>rate_terms</code> <a>1</a>; "
                     "snake_case_name and 5 * 3 stay.</p>")
    assert blocks == "<p>Before</p><hr></hr><blockquote>Please confirm the start.\nThanks</blockquote><p>After</p>"


@pytest.mark.skipif(_NODE, reason="needs node")
def test_a_table_in_the_text_keeps_every_cell_and_escaped_pipes():
    """r2-fixed-a-8: a row wider than the header lost its last cells, and "a \\| b" was split into two cells."""
    (grid,) = _render_js(["| Name | Terms |\n|---|---|\n| Ravi | C2C \\| W2 | extra |"])
    assert "<td>C2C | W2</td>" in grid and "<td>extra</td>" in grid and grid.count("<th>") == 3


def test_the_sticky_second_column_is_only_for_tables_with_a_row_number():
    """r2-fixed-a-8: the bold, sticky second column applied to every table in an answer's text too."""
    css = (APP_JS.parent / "app.css").read_text(encoding="utf-8")
    assert ".chat-table:has(.chat-sno) :is(th, td):nth-child(2) { position: sticky;" in css
    assert ".chat-table :is(th, td):nth-child(2) {" not in css


# ---------------------------------------------------------------------------------------------- the files
def _draft_and_two_tables(req):
    """Search java, then a drafted reply, a rule, a quote and two tables of the emails shown, each row cited."""
    if not _steps(req):
        return _step("search", query="java", order="newest")
    (a, fa, sa), (b, fb, sb), (c, fc, sc) = _shown(req)[:3]
    return {"content": (
        f"Here is a draft reply [#{a}]:\n\nHi there,\nThanks for *{sa}*.\nRegards\n\n---\n\n> Sent by `{fa}`\n\n"
        f"The newest emails:\n\n| From | Subject |\n|---|---|\n| {fa} | {sa} [#{a}] |\n| {fb} | {sb} [#{b}] |\n\n"
        f"And one more:\n\n| From | Subject |\n|---|---|\n| {fc} | {sc} [#{c}] |")}


@pytest.fixture()
def two_tables(indexed_small, ask_runner):
    _, ask_dir = ask_runner(indexed_small, "draft a reply to the newest java email and list the newest ones",
                            _Lookup(indexed_small.truth, agent=_draft_and_two_tables))
    return ask_dir


@pytest.mark.agent
@pytest.mark.ai_first
def test_files_keep_a_drafts_lines_and_drop_markdown_marks(two_tables):
    """r2-product-4: "---", "> ", *italic* and `code` were written into every file as typed, and a drafted email's
    lines were run together into one."""
    with AskStore(two_tables) as st:
        v = st.current_v()
        ans = st.get("answer")
        assert ans["table"] is True and "Hi there,\nThanks for" in ans["text"]
        lines = [str(b) for b in askexport.document(st, v).blocks if not isinstance(b, askexport.Table)]
        assert "Hi there,\nThanks for " in "\n".join(lines) and not any(re.search(r"^-{3}|`|^> |\*", x) for x in lines)
        txt = askexport.build_txt(st, v).decode("utf-8")
        assert "Hi there,\r\nThanks for " in txt and "\r\n---\r\n" not in txt and "|---|" not in txt
        md = askexport.build_md(st, v).decode("utf-8")
        assert "Hi there,  \nThanks for " in md and "\\-\\-\\-" not in md and "\n---\n" not in md
        html = askexport.build_html(st, v).decode("utf-8")
        assert "Hi there,<br>Thanks for " in html
        import pypdf
        pdf = "\n".join(pg.extract_text() for pg in pypdf.PdfReader(io.BytesIO(askexport.build_pdf(st, v))).pages)
        assert "Hi there," in pdf and "Regards" in pdf and "`" not in pdf
        import zipfile
        with zipfile.ZipFile(io.BytesIO(askexport.build_docx(st, v))) as z:
            body = z.read("word/document.xml").decode("utf-8")
        assert re.search(r"Hi there,</w:t></w:r><w:r>(?:<w:rPr>.*?</w:rPr>)?<w:br/>", body)


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_second_table_is_a_table_in_files_never_raw_pipes(two_tables):
    """r2-product-6, r2-fixed-a-8: the table after the first was written into files as "| a | b |" lines with its
    "|---|---|" rule."""
    with AskStore(two_tables) as st:
        v = st.current_v()
        blocks = askexport.agent_blocks(st.get("answer")["text"])
        second = [b for b in blocks if isinstance(b, list)]
        assert len(second) == 1 and second[0][0] == ["From", "Subject"] and len(second[0]) == 2
        md = askexport.build_md(st, v).decode("utf-8")
        heads = [ln for ln in md.split("\n") if ln.startswith("| ")]
        # both tables are Markdown tables with their S.No; the Sources follow as a table of their own
        assert heads.count("| S.No | From | Subject |") == 2 and "| From | Subject |" not in heads
        assert md.count("\n|:---:|---|---|\n") == 2
        html = askexport.build_html(st, v).decode("utf-8")
        assert html.count("<table>") == 3 and "<h2>Sources</h2>" in html
        txt = askexport.build_txt(st, v).decode("utf-8")
        data = json.loads(askexport.build_json(st, v))
        assert [t["columns"] for t in data["tables"]] == [["S.No", "From", "Subject"]] * 2
        assert "|---|" not in txt and "| From |" not in txt and "S.No   From" in txt
        assert data["answer"].count("| S.No | From | Subject |") == 2       # Markdown: tables where they stand
        doc = askexport.document(st, v)
        assert [len(t.rows) for t in doc.tables] == [2, 1] and doc.tables[1].title == "And one more"


@pytest.mark.agent
@pytest.mark.ai_first
def test_csv_and_excel_of_a_table_with_words_keep_the_words_and_sources(two_tables):
    """r2-product-5: CSV and Excel of an answer in words that came with a table held the table alone: the written
    answer and its numbered Sources were dropped. Now the Excel Answer sheet holds the words and both tables where
    they stand (each table also on a sheet of its own) and a Sources sheet; the CSV is the main table's data."""
    with AskStore(two_tables) as st:
        v = st.current_v()
        n_rows = len(table.materialize(st, v, "answer", limit=50)["rows"])
        rows = _csv(askexport.build_csv(st, v))
        assert rows[0] == [askexport.SNO, "From", "Subject"] and len(rows) == n_rows + 1   # the main table, as data
        data = askexport.build_xlsx(st, v)
        assert sheet_names(data) == ["Answer", "The newest emails", "And one more", "Sources"]
        answer = read_sheet(data, 1)
        words = [r.get("A", ("", ""))[1] for r in answer]
        assert any(x.startswith("Here is a draft reply [1]") for x in words)
        assert len(tables_of(answer)) == 2                                     # both tables where they stand
        assert len(table_rows(read_sheet(data, 2))) == n_rows + 1
        sources = table_rows(read_sheet(data, 4))
        assert [r["A"][1] for r in sources[1:]] == [str(i) for i in range(1, len(sources))]


@pytest.mark.agent
@pytest.mark.ai_first
def test_csv_of_a_table_alone_is_the_table_alone(indexed_small, ask_runner):
    def agent(req):
        if not _steps(req):
            return _step("search", query="java", order="newest")
        (a, fa, sa), (b, fb, sb) = _shown(req)[:2]
        return {"content": f"| From | Subject |\n|---|---|\n| {fa} | {sa} [#{a}] |\n| {fb} | {sb} [#{b}] |"}
    _, ask_dir = ask_runner(indexed_small, "the two newest java emails", _Lookup(indexed_small.truth, agent=agent))
    with AskStore(ask_dir) as st:
        rows = _csv(askexport.build_csv(st, st.current_v()))
        assert rows[0][0] == askexport.SNO and len(rows) == 3
        assert sheet_names(askexport.build_xlsx(st, st.current_v()))[:2] == ["Answer", "Sources"]


# ---------------------------------------------------------------------------------------------- follow-ups
def _chat_entry(s, aid: str, text: str, states=("new", "said", "done", "file", "error"),
                timeout: float = 20.0) -> dict:
    """The chat entry of the message `text` typed after answer aid, once it is answered."""
    import time
    end = time.monotonic() + timeout
    while True:
        e = next((x for x in reversed(s.get(aid)["chat"]) if x.get("text") == text), None)
        if e and e["state"] in states:
            return e
        assert time.monotonic() < end, e
        time.sleep(0.05)


def _visa(req):
    return fake_ai.chat_result({"ops": [fake_ai.full_op(op="add_field", field="col_1", label="Visa status")],
                                "reply": "Adding a Visa status column."}, req)


@pytest.mark.agent
@pytest.mark.ai_first
def test_new_information_on_a_table_the_ai_wrote_is_asked_as_a_new_question(indexed_small, ask_runner):
    """r2-product-7: "add their visa status" on a table the AI wrote (or a list of emails) ended in "Part of that
    could not be done.": add_field is not possible there, and nothing asked it anew."""
    from test_ask_agent_product import _table_answer
    q = "what are the two newest java emails?"
    _, ask_dir = ask_runner(indexed_small, q, _Lookup(indexed_small.truth, agent=_table_answer))
    with AskStore(ask_dir) as st:
        assert st.get("answer")["table"] is True
        base = st.current_v()
        tid = st.add_task("refine", [], [], {"text": "add their visa status", "base_v": base}, -70)
        n = st.add_chat("add their visa status", "", "working", task_id=tid)
        refine.run_ai_refine(st, st.next_task(), fake_ai.ScriptedProvider([_visa]).chat, st.plan())
        e = st.chat_entry(n)
        assert e["state"] == "new" and e["reply"] == askchat.with_context("add their visa status", q)
        assert refine.chat_notes(st)[str(n)]["lookup"] is True and st.current_v() == base


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_question_of_its_own_after_a_table_the_ai_wrote_is_planned_as_any(indexed_small, ask_runner):
    """A question that leans on nothing ("Java placements in 2024 …") typed after an AI table is planned as any
    question is (a table of its own), never looked up again with that answer."""
    from test_ask_agent_product import _table_answer
    _, ask_dir = ask_runner(indexed_small, "what are the two newest java emails?",
                            _Lookup(indexed_small.truth, agent=_table_answer))
    nothing = lambda req: fake_ai.chat_result({"ops": [], "reply": "I could not change the table that way."}, req)  # noqa: E731
    with AskStore(ask_dir) as st:
        tid = st.add_task("refine", [], [], {"text": synth.Q_JAVA_2024, "base_v": st.current_v()}, -70)
        n = st.add_chat(synth.Q_JAVA_2024, "", "working", task_id=tid)
        refine.run_ai_refine(st, st.next_task(), fake_ai.ScriptedProvider([nothing]).chat, st.plan())
        e = st.chat_entry(n)
        assert e["state"] == "new" and e["reply"] == synth.Q_JAVA_2024
        assert "lookup" not in (refine.chat_notes(st).get(str(n)) or {})


@pytest.mark.agent
@pytest.mark.ai_first
def test_the_new_question_is_looked_up_with_the_table_not_planned_alone(site):
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    _looked_up(s)                                     # looked up by the AI, as a table
    q = "what did the vendor say about the java role? put it in a table"
    aid = s.ask(q).json()["id"]
    a = s.wait(aid)
    assert a["answer"]["agent"] and a["answer"]["table"] is True
    s.post(aid, "/refine", {"text": "add their visa status", "base_v": a["current_v"], "open": True})
    e = _chat_entry(s, aid, "add their visa status")
    assert e["state"] == "new", e
    n0 = len(s.provider.requests)
    r = s.c.post(s.url("/asks"), json={"request": e["reply"], "shown": "add their visa status",
                                       "from": {"ask": aid, "n": e["n"]}}, headers=H)
    b = s.wait(r.json()["id"])
    assert b["route"] == "answer" and b["answer"]["agent"]
    purposes = {x.purpose for x in s.provider.requests[n0:]}
    assert purposes == {"agent"}                    # looked up with the answer before: no PLAN, no table read


@pytest.mark.ai_first
def test_as_excel_after_a_table_downloads_with_no_ai(site):
    """r2-product-8: "as excel" typed after a table or a list cost an AI call (REFINE read it first) and never
    started the download, unlike after an answer in words."""
    s = site(ASK_AI_FIRST=True)
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    a = s.wait(aid)
    assert a["state"] == "done" and a["route"] == "table"
    n0 = len(s.provider.requests)
    j = s.post(aid, "/refine", {"text": "as excel please", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "file" and j["download"]["format"] == "xlsx" and j["download"]["v"] == a["current_v"]
    assert len(s.provider.requests) == n0
    r = s.c.get(j["download"]["url"])
    assert r.status_code == 200 and r.content[:2] == b"PK"


def _cites_nothing(req):
    if not _steps(req):
        return _step("search", query="zebra xylophone quartz")
    return {"content": "No email in this mailbox mentions a zebra xylophone."}


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_zip_of_an_answer_that_cites_no_email_is_never_offered(site, monkeypatch):
    """r2-product-9, r2-fixed-b-12: "Emails (.zip)" and "Attachments (.zip)" were offered under every answer, and
    "as a zip" after an answer that cites no email promised a file that then failed (404)."""
    monkeypatch.setattr(fake_ai, "answer_agent", _cites_nothing)
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    _looked_up(s)
    aid = s.ask("which email mentions a zebra xylophone?").json()["id"]
    a = s.wait(aid)
    assert a["answer"]["agent"] and not a["answer"]["sources"]
    assert a["zips"] == {"emails": 0, "attachments": 0}
    for text in ("as a zip", "zip of the attachments"):
        j = s.post(aid, "/refine", {"text": text, "base_v": a["current_v"], "open": True}).json()
        assert j["kind"] == "said" and j["reply"] == web.NO_EMAILS_TO_ZIP and "download" not in j


@pytest.mark.agent
@pytest.mark.ai_first
def test_the_zip_counts_match_what_the_zips_hold(site):
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    aid = s.ask("what did the vendor say about the java role?").json()["id"]
    a = s.wait(aid)
    z = a["zips"]
    assert z["emails"] == len(a["answer"]["sources"]) > 0
    for fmt in ("emails", "attachments"):
        r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": fmt, "v": a["current_v"], "tab": "answer"})
        assert (r.status_code == 200) == (z[fmt] > 0), (fmt, z, r.status_code)


def test_the_page_hides_a_zip_that_holds_nothing():
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index("    fileButtons(info, want")
    body = js[i:i + 1600]
    assert "askZipHolds(d, fmt)" in body
    assert "!askZipHolds(this.d, fmt)" in js                 # the answer's own page too
    assert 'if (err.final) return [h("p", { class: "chat-error" }, err.msg)];' in js   # no Try again on share_used


@pytest.mark.agent
@pytest.mark.ai_first
def test_show_me_those_emails_lists_exactly_the_emails_cited(site):
    """r2-fixed-b-7: "show me those emails" after an answer citing 2 emails was asked again, and the lookup could
    only list everything a search matched (120 emails). Now the 2 it cites, listed with no AI."""
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    q = "what did the vendor say about the java role?"
    aid = s.ask(q).json()["id"]
    a = s.wait(aid)
    cited = [x["item_id"] for x in a["answer"]["sources"]]
    assert len(cited) == 2 and a["answer"]["table"] is False
    n0 = len(s.provider.requests)
    j = s.post(aid, "/refine", {"text": "show me those emails", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new" and j["question"].startswith(f"The 2 emails the answer to “{q}” cites")
    r = s.c.post(s.url("/asks"), json={"request": j["question"], "shown": "show me those emails",
                                       "from": {"ask": aid, "n": j["n"]}}, headers=H)
    b = s.wait(r.json()["id"])
    assert b["route"] == "mails" and b["state"] == "done"
    assert b["answer"]["text"] == "2 emails: the ones the answer it was asked after cites."
    rows = s.table(b["id"], tab="answer", limit=50)["rows"]
    with AskStore(s_dir(s, b["id"])) as st:
        assert sorted(askexport._row_item(r.info) for r in st.rows()) == sorted(cited)
    assert len(rows) == 2 and len(s.provider.requests) == n0          # no AI


@pytest.mark.agent
@pytest.mark.ai_first
def test_show_me_those_emails_after_a_count_lists_the_emails_counted(site):
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    _looked_up(s)
    aid = s.ask(COUNT_Q).json()["id"]
    a = s.wait(aid)
    assert a["answer"]["table"] is False
    j = s.post(aid, "/refine", {"text": "list them", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new" and " lists" in j["question"]
    r = s.c.post(s.url("/asks"), json={"request": j["question"], "shown": "list them",
                                       "from": {"ask": aid, "n": j["n"]}}, headers=H)
    b = s.wait(r.json()["id"])
    with AskStore(s_dir(s, aid)) as first, AskStore(s_dir(s, b["id"])) as second:
        assert len(second.rows()) == first.get("answer")["listed"] > 2


def s_dir(s, aid: str):
    return web.manager.ask_dir(s.sid, aid)


def _looked_up(s) -> None:
    """Every question the site is asked is planned as one the AI looks up itself (route "answer")."""
    plan = s.provider._plan
    s.provider._plan = lambda req: {**plan(req), "route": "answer"}


# ---------------------------------------------------------------------------------------------- r2-fixed-b-10
_COLS = [{"key": "candidate_name", "label": "Candidate", "field": "candidate_name"},
         {"key": "end_client", "label": "Client", "field": "end_client"},
         {"key": "vendor", "label": "Vendor", "field": "vendor"},
         {"key": "event_date", "label": "Date", "field": "event_date"},
         {"key": "folder", "label": "Folder", "field": "folder", "hidden": True}]


@pytest.mark.parametrize("text,key,period", [
    ("how many placements, by client", "end_client", None),
    ("how many by client?", "end_client", None),
    ("count them by vendor", "vendor", None),
    ("group by client", "end_client", None),
    ("how many per clients", "end_client", None),
    ("how many per month?", "event_date", "month"),
    ("and how many per year", "event_date", "year"),
    ("count them by folder", "folder", None),
    ("how many emails did Ravi send by March", None, None),
    ("how many clients", None, None),
    ("how many are there?", None, None),
])
def test_a_count_by_a_column_is_read_from_the_message(text, key, period):
    by = refine.parse_count_by(text, _COLS)
    assert (by["col"]["key"] if by else None) == key and (by["period"] if by else None) == period


@pytest.mark.parametrize("text,key", [
    ("how many placements did we make in 2024, by client?", "end_client"),
    ("How many placements in March (by vendor)", "vendor"),
    ("how many emails did Ravi send by March", None),
])
def test_a_count_by_a_column_is_read_from_the_question(text, key):
    by = refine.parse_count_by(text, _COLS, question=True)
    assert (by["col"]["key"] if by else None) == key


def _by_client(st) -> dict[str, int]:
    rows = table.materialize(st, st.current_v(), "answer", limit=10_000)["rows"]
    out: dict[str, int] = {}
    for r in rows:
        v = ((r["cells"].get("end_client") or {}).get("v") or "").strip()
        if v and v != table.NOT_STATED:
            out[v] = out.get(v, 0) + 1
    return out


@pytest.mark.ai_first
def test_how_many_placements_by_client_counts_them_by_client(indexed_small, ask_runner):
    """r2-fixed-b-10: "how many placements, by client" gave one row per placement and no per-client counts."""
    q = "how many placements did we make in 2024, by client"
    prov = fake_ai.OracleProvider(indexed_small.truth)
    _, ask_dir = ask_runner(indexed_small, q, prov)
    assert _state(ask_dir)["state"] == "done"
    with AskStore(ask_dir) as st:
        text = st.get("count_by")
        groups, blank, total = table.count_by(st, st.current_v(), "end_client")
        assert total == len(table.materialize(st, st.current_v(), "answer", limit=10_000)["rows"]) > 1
        assert text.startswith(f"{total:,} placement{'s' if total != 1 else ''} by Client: ")
        assert sum(n for _, n in groups) + blank == total
        seen = _by_client(st)
        for name, n in groups:
            assert f"{name} {n:,}" in text
            # a company named with a generic word after it counts with the same name alone, never apart
            assert n >= seen.get(name, 0)
        assert sum(seen.values()) == total - blank


def test_a_company_named_with_bank_after_it_counts_with_its_name_alone(monkeypatch):
    """r2-fixed-b-10's notes: "Northwind Bank" and "Northwind" are one client; a row with no client, or one that
    needs review, is never counted under a client."""
    cells = [{"v": "Northwind Bank"}, {"v": "Northwind Bank"}, {"v": "Northwind"}, {"v": "northwind  bank"},
             {"v": "Contoso"}, {"v": "", "flag": "missing"}, {"v": table.NOT_STATED}]
    rows = [{"id": k, "cells": {"end_client": c}} for k, c in enumerate(cells)]
    monkeypatch.setattr(table, "materialize", lambda store, v, tab, **kw: {"rows": rows})
    monkeypatch.setattr(table, "counts", lambda store, v: {"review": 3})
    assert table.count_by(None, 1, "end_client") == ([("Northwind Bank", 4), ("Contoso", 1)], 2, 7)
    col = {"key": "end_client", "label": "Client"}
    assert table.count_by_text(None, 1, col, noun=("placement", "placements")) == (
        "7 placements by Client: Northwind Bank 4, Contoso 1. 2 have no Client. 3 more need review and are not "
        "counted.")


@pytest.mark.ai_first
def test_how_many_by_client_after_a_table_is_counted_with_no_ai(site):
    s = site(ASK_AI_FIRST=True)
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    a = s.wait(aid)
    n0 = len(s.provider.requests)
    j = s.post(aid, "/refine", {"text": "how many by client?", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "said" and " by Client: " in j["reply"] and len(s.provider.requests) == n0
    with AskStore(s_dir(s, aid)) as st:
        assert j["reply"] == table.count_by_text(st, st.current_v(), next(
            c for c in table.columns(st, st.current_v()) if c["key"] == "end_client"), noun=("row", "rows"))


# ---------------------------------------------------------------------------------------------- r2-fixed-b-11
SAID = [("did Ravi send the SOW as a pdf?", None), ("was the resume attached in word?", None),
        ("did they send it in pdf format?", None), ("is the invoice attached as a pdf or excel", None),
        ("the timesheets Kavya sent as excel", None),
        ("summarize the offer letter as a pdf", "pdf"), ("what did Rhea say about the timesheet? as a pdf", "pdf"),
        ("what did Rhea say about the timesheet, as a pdf", "pdf"), ("emails from Ravi about the invoice as a pdf", "pdf"),
        ("give me the timesheets in excel", "xlsx"), ("send me the SOW as a pdf", "pdf"),
        ("did Kavya sign the offer? as a word doc please", "docx"), ("what did Northwind say about rates as a pdf", "pdf")]


@pytest.mark.parametrize("question,want", SAID)
def test_a_format_a_document_was_sent_in_is_not_the_answers_format(question, want):
    """r2-fixed-b-11: "did Ravi send the SOW as a pdf?" downloaded a PDF of the answer by itself."""
    assert askchat.wants_for(question, "answer") == want


@pytest.mark.skipif(_NODE, reason="needs node")
def test_the_page_reads_a_format_a_document_was_sent_in_as_the_server_does():
    js = APP_JS.read_text(encoding="utf-8")
    start = js.index("  const ASK_AS_FORMAT = ")
    end = js.index("  /** askWants of an answer's question", start)
    stub = "const ASK_WANTS = []; function askWants() { return null; }\n"
    questions = [q for q, _ in SAID]
    script = stub + js[start:end] + f"\nconsole.log(JSON.stringify({json.dumps(questions)}.map((q) => askSaidFormat(q))));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == [askchat._said_as_answer(q) for q in questions]
    assert json.loads(out) == [want is not None for _, want in SAID]


@pytest.mark.ai_first
def test_a_tables_zip_of_emails_holds_the_emails_its_rows_came_from(site):
    """r2-product-9: a table's cells name facts, not emails, so its "Emails (.zip)" held nothing and failed; it is
    offered, and holds the emails behind its rows."""
    import zipfile
    s = site(ASK_AI_FIRST=True)
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    a = s.wait(aid)
    assert a["route"] == "table" and a["zips"]["emails"] > 0
    r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "emails", "v": a["current_v"], "tab": "answer"})
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert len([n for n in z.namelist() if n.endswith(".eml")]) == a["zips"]["emails"]


@pytest.mark.agent
@pytest.mark.ai_first
def test_show_me_those_emails_after_a_table_the_ai_wrote_lists_its_rows_emails(site, monkeypatch):
    from test_ask_agent_product import _table_answer
    monkeypatch.setattr(fake_ai, "answer_agent", _table_answer)
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    _looked_up(s)
    aid = s.ask("what are the two newest java emails?").json()["id"]
    a = s.wait(aid)
    assert a["answer"]["table"] is True
    n0 = len(s.provider.requests)
    j = s.post(aid, "/refine", {"text": "show me those emails", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new" and j["question"].startswith("The 2 emails the answer to") and len(s.provider.requests) == n0


@pytest.mark.agent
@pytest.mark.ai_first
def test_show_me_those_emails_after_two_tables_lists_every_email_cited(site, monkeypatch):
    """Its words cite two emails (one only in the table they hold); its table's rows came from two (one only
    there): all three are listed, and zipped."""
    monkeypatch.setattr(fake_ai, "answer_agent", _draft_and_two_tables)
    s = site(ASK_AGENT=True, ASK_AI_FIRST=True)
    _looked_up(s)
    aid = s.ask("draft a reply to the newest java email and list the newest ones").json()["id"]
    a = s.wait(aid)
    cited = {x["item_id"] for x in a["answer"]["sources"]}
    assert len(cited) == 2 and a["zips"]["emails"] == 3
    j = s.post(aid, "/refine", {"text": "show me those emails", "base_v": a["current_v"], "open": True}).json()
    assert j["question"].startswith("The 3 emails the answer to")


@pytest.mark.ai_first
def test_a_question_about_how_a_document_was_sent_is_never_this_tables_file(indexed_small, ask_runner):
    """r2-fixed-b-11, after a table: REFINE read "did Ravi send the SOW as a pdf?" as "this table as a PDF"."""
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, fake_ai.OracleProvider(indexed_small.truth))
    as_file = lambda req: fake_ai.chat_result({"action": "file", "format": "pdf", "ops": [], "reply": ""}, req)  # noqa: E731
    with AskStore(ask_dir) as st:
        for text, state in (("did Ravi send the SOW as a pdf?", "new"), ("can you make it a pdf?", "file")):
            tid = st.add_task("refine", [], [], {"text": text, "base_v": st.current_v()}, -70)
            n = st.add_chat(text, "", "working", task_id=tid)
            refine.run_ai_refine(st, st.next_task(), fake_ai.ScriptedProvider([as_file]).chat, st.plan())
            assert st.chat_entry(n)["state"] == state, text
