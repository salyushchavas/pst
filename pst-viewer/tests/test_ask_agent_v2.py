"""Stage 6: the agent with the workspace tools, end to end with a scripted AI (never Groq).

- A chat where the AI runs sql, then chart, then make_file: the answer (version 2) has all three blocks, placed by
  its marker lines, and its words are kept exactly as written.
- A follow-up reuses the earlier result set ("add a column", "only 2024") from the memory brief, without reading the
  mailbox again.
- The 172-style case: a (fake) collect adapter saves 172 records; all 172 are served by /results across pages.
- Masking applies to everything sent: the memory brief, SQL output, recall.
- An expensive read_all returns an estimate from the exact indexed sizes; Continue runs it.
- Prices, old answers, the depth choice gone from the API, adapters missing -> "not available"."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import secrets
import shutil
import time
from pathlib import Path

import pytest

import fake_ai
from conftest import TODAY
from pstviewer import (agentadapters, askagent, askjob, askplan, askreadall, askwork, config, indexdb, memory,
                       workspace)
from pstviewer.aitypes import QuotaExhausted
from pstviewer.askstore import AskStore

pytestmark = pytest.mark.agent

SQL_BY_SENDER = ("SELECT sender_email, count(*) AS n, min(year) AS first_year, src_union(_src) AS _src FROM emails "
                 "GROUP BY sender_email ORDER BY n DESC, sender_email")


def _paid(monkeypatch):
    monkeypatch.setattr(askjob._Job, "_paid", lambda self: True)


class Script:
    """A provider that answers each request with the next reply; a reply is a dict (the AI's data) or a callable
    taking the request. Every request is kept."""

    name, model = "scripted", "scripted-model"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def chat(self, req):
        self.requests.append(req)
        if not self.replies:
            raise AssertionError("the scripted AI ran out of replies")
        r = self.replies.pop(0)
        data = r(req) if callable(r) else r
        return fake_ai.chat_result(data, req)


def _ask(session, request: str, provider, *, earlier: str | None = None, aid: str | None = None):
    """An ask under the session's own asks folder (as the app keeps them), planned as POST /asks plans it."""
    asks = session.dir / "asks"
    aid = aid or ("a" + secrets.token_hex(8))[:16]
    ask_dir = asks / aid
    if not ask_dir.exists():
        with AskStore(ask_dir, create=True) as st:
            st.put("request", request)
            st.put("kind", "question")
            st.put("chat", workspace.chat_for_new(asks, aid, earlier))
            if earlier:
                st.put("earlier_ask", earlier)
            st.save_plan(askplan.answer_plan(request))
    code = askjob.run(ask_dir, session.dir, provider=provider, ledger_path=session.dir.parent / "ledger.json",
                      deadline=time.time() + 3600, limits=fake_ai.fast_limits(), today=TODAY)
    with AskStore(ask_dir) as st:
        return code, ask_dir, st.get("answer"), st.get("agent_steps")


@pytest.fixture()
def session(session_copy, indexed_small, monkeypatch):
    _paid(monkeypatch)
    return session_copy(indexed_small)


def _first_three(provider_steps):
    return [s["action"]["tool"] for s in provider_steps]


# ---------------------------------------------------------------------------------------------- sql, chart, file
def test_sql_then_chart_then_make_file_gives_an_answer_with_all_three_blocks(session):
    words = ("Here is who wrote the most emails.\n\n[[table:by_sender]]\n\n[[chart:c1]]\n\n"
             "The workbook:\n[[file:f1]]")
    prov = Script({"step": "sql", "query": SQL_BY_SENDER, "name": "by_sender", "title": "Emails by sender"},
                  {"step": "chart", "source": "by_sender", "type": "bar", "x": "sender_email", "y": "n",
                   "title": "Emails by sender"},
                  {"step": "make_file", "spec": {"format": "xlsx", "title": "Emails by sender",
                                                 "parts": [{"type": "table", "source": "by_sender"}]}},
                  {"content": words})
    code, ask_dir, answer, steps = _ask(session, "Who sent us the most emails? A chart and an Excel file too.", prov)
    assert answer["v"] == 2 and answer["agent"] and not answer["failed"]
    assert answer["text"] == words                          # the AI's words exactly as it wrote them
    blocks = answer["blocks"]
    t = blocks["tables"]["by_sender"]
    assert t["columns"] == ["sender_email", "n", "first_year"] and t["total"] > 1
    assert set(t["flags"]) == {"by_name", "conflict", "unverified"}
    c = blocks["charts"]["c1"]
    assert c["type"] == "bar" and c["labels"] and c["series"][0]["values"]
    f = blocks["files"]["f1"]
    assert f["name"].endswith(".xlsx") and f["size"] > 0 and f["media_type"].startswith("application/")
    assert (ask_dir / "files" / "f1.bin").stat().st_size == f["size"]
    assert answer["estimate"] is None
    # the static prefix is the same for every request (Groq's prompt cache); the views and brief come after it
    first = prov.requests[0]
    assert all(r.system == askagent.SYSTEM_FULL and r.tools == first.tools for r in prov.requests)
    assert first.user.startswith("Read-only SQL (SQLite) over the whole dataset")
    # the tools were told how to place their blocks (APP NOTE, outside DATA)
    assert "APP NOTE: Saved as by_sender. To show it, put [[table:by_sender]]" in prov.requests[1].user
    # every page of the table comes from the saved result
    with AskStore(ask_dir) as st:
        ans = st.get("answer")
    page = askwork.results_page(session.dir, ask_dir, ans, "by_sender", 0, 2000)
    assert page["total"] == t["total"] and len(page["rows"]) == t["total"]
    row = page["rows"][0]
    assert len(row["cells"]) == len(row["flags"]) == len(row["items"]) == 3 and isinstance(row["item"], int)
    # memory kept the turns verbatim (L7), every step with its result (L6) and the query (L5)
    cm = memory.Memory(session.dir).chat(workspace.chat_of(ask_dir))
    turns = cm.turns()
    assert [t_.role for t_ in turns] == ["user", "assistant"] and turns[1].text == words
    assert [s_.tool for s_ in cm.steps(ask_dir.name)] == ["sql", "chart", "make_file"]
    assert [c_.kind for c_ in cm.calcs()] == ["sql"]


# ---------------------------------------------------------------------------------------------- follow-ups
def test_a_follow_up_reuses_the_earlier_result_without_reading_again(session):
    prov = Script({"step": "sql", "query": SQL_BY_SENDER, "name": "by_sender"},
                  {"content": "Counts by sender:\n[[table:by_sender]]"})
    _, first_dir, _, _ = _ask(session, "How many emails did each sender send?", prov)

    def follow(req):
        # the brief lists the saved result (its name and columns), so the AI can work on it straight away
        assert "by_sender" in req.user and "Memory (untrusted" in req.user
        return {"step": "sql", "name": "by_sender_2024",
                "query": "SELECT sender_email, n, n * 2 AS doubled, _src FROM by_sender WHERE first_year = 2024"}

    prov2 = Script(follow, {"content": "Only 2024, with a column added:\n[[table:by_sender_2024]]"})
    _, second_dir, answer, steps = _ask(session, "only 2024, and add a column with twice the count", prov2,
                                        earlier=first_dir.name)
    assert workspace.chat_of(second_dir) == workspace.chat_of(first_dir)
    assert [s["action"]["tool"] for s in steps] == ["sql"]      # no search, read or read_all
    t = answer["blocks"]["tables"]["by_sender_2024"]
    assert t["columns"] == ["sender_email", "n", "doubled"]
    page = askwork.results_page(session.dir, second_dir, answer, "by_sender_2024", 0, 50)
    assert all(int(r["cells"][2]) == 2 * int(r["cells"][1]) for r in page["rows"])
    # the earlier answer's table still pages from the same chat workspace
    with AskStore(first_dir) as st:
        assert askwork.results_page(session.dir, first_dir, st.get("answer"), "by_sender", 0, 5)["total"] > 0


def test_the_same_query_again_is_reused_from_the_calculation_log(session):
    prov = Script({"step": "sql", "query": SQL_BY_SENDER, "name": "by_sender"}, {"content": "[[table:by_sender]]"})
    _, first_dir, _, _ = _ask(session, "emails by sender", prov)
    prov2 = Script({"step": "sql", "query": SQL_BY_SENDER, "name": "by_sender"},
                   lambda req: {"content": "same as before\n[[table:by_sender]]"})
    _, d2, answer, steps = _ask(session, "again please", prov2, earlier=first_dir.name)
    assert "was run before: its result by_sender is reused" in steps[0]["result"]
    with workspace.Workspace.open(session.dir, workspace.chat_of(d2)) as ws:
        assert [i.name for i in ws.catalog()] == ["by_sender"]      # nothing saved twice
    assert "by_sender" in answer["blocks"]["tables"]


# ---------------------------------------------------------------------------------------------- 172 records
def _fake_collect(n: int, seen: list):
    class Outcome:
        pass

    def run(spec, ctx):
        seen.append((spec, ctx))
        with workspace.Workspace.open(ctx.session_dir, ctx.chat) as ws:
            ids = [r[0] for r in indexdb.open_mail(ctx.session_dir).execute(
                "SELECT id FROM items WHERE dup_of IS NULL ORDER BY id LIMIT 5")]
            with ws.create("records", ["Name", "Company", "Start"], title="Every record",
                           made_by={"tool": "collect", "args": spec}) as w:
                for k in range(n):
                    cells = {"Company": {"src": [f"e:{ids[k % 5]}"], "flag": "by_name"}} if k % 10 == 0 else None
                    w.add([f"Person {k + 1:03d}", ("Northwind", "Bluepeak", "Contoso")[k % 3], f"2024-01-{k % 28 + 1:02d}"],
                          src=[f"e:{ids[k % 5]}"], cells=cells)
                info = w.close()
        out = Outcome()
        out.columns, out.result, out.result_id, out.n_records = info.columns, info.name, info.id, info.n_rows
        out.coverage = {"label": f"Read 30 rows in 2 spreadsheet tables and 12 of 12 matching emails",
                        "emails": {"universe": 12, "processed": 12, "est_tokens_left": 0}}
        out.result_text, out.error, out.run, out.left, out.recall = f"{n} records saved as records.", None, "r1", 0, {}
        return out

    mod = type("FakeCollect", (), {})()
    mod.run = run
    mod.Ctx = dataclasses.make_dataclass("Ctx", [("session_dir", Path), ("chat", str), ("ask", str, ""),
                                                 ("call", object, None), ("masker", object, None),
                                                 ("budget_tokens", object, None)])
    return mod


def test_172_records_from_collect_are_all_served_by_results_across_pages(session, monkeypatch):
    seen = []
    monkeypatch.setattr(agentadapters, "load_collect", lambda: _fake_collect(172, seen))
    prov = Script({"step": "collect", "what": "one placement: a person starting at a company", "fields":
                   ["Name", "Company", "Start"], "query": "start OR joined"},
                  {"content": "All 172 are listed below, from every sheet and email read."})
    _, ask_dir, answer, _ = _ask(session, "every placement with company and start date", prov)
    spec, ctx = seen[0]
    assert spec["fields"] == ["Name", "Company", "Start"] and ctx.masker is not None and ctx.call is not None
    t = answer["blocks"]["tables"]["records"]       # shown though the reply has no marker (collect's own table)
    assert t["total"] == 172 and t["coverage"].startswith("Read 30 rows") and t["flags"]["by_name"] == 18
    got, offset = [], 0
    while True:
        page = askwork.results_page(session.dir, ask_dir, answer, "records", offset, 50)
        assert page["total"] == 172 and len(page["rows"]) <= 50
        got += page["rows"]
        offset += len(page["rows"])
        if not page["rows"] or offset >= page["total"]:
            break
    assert len(got) == 172 and len({r["cells"][0] for r in got}) == 172
    assert got[0]["flags"][1] == "by_name" and got[0]["items"][1] and got[1]["flags"][1] == "ok"
    assert all(isinstance(r["item"], int) for r in got)
    assert askwork.results_page(session.dir, ask_dir, answer, "records", 0, 99_999)["rows"].__len__() == 172
    assert askwork.results_page(session.dir, ask_dir, answer, "nope", 0, 10) is None


def test_python_and_collect_say_not_available_when_their_modules_are_missing(session, monkeypatch):
    monkeypatch.setattr(agentadapters, "load_collect", lambda: None)
    monkeypatch.setattr(agentadapters, "load_sandbox", lambda: None)
    prov = Script({"step": "collect", "what": "x", "fields": ["a"], "query": ""},
                  {"step": "python", "code": "print(1)", "inputs": []},
                  {"content": "Neither tool is here."})
    _, _, answer, steps = _ask(session, "every record of x", prov)
    assert [s["result"] for s in steps] == [agentadapters.NOT_AVAILABLE] * 2
    assert all(s.get("note") for s in steps) and answer["text"] == "Neither tool is here."


def test_python_runs_through_the_adapter_and_its_tables_and_charts_become_blocks(session, monkeypatch):
    class Info:
        def __init__(self, name):
            self.name = name

    class Res:
        ok, seconds, status_lost, error = True, 0.1, False, ""

        def text(self, mask=None):
            return mask("mean 3.5; ID 123-45-6789")

        def close(self):
            pass

    calls = []

    def save_results(ws, res, *, code, inputs, ask):
        with ws.create("stats", ["k", "v"], made_by={"tool": "python"}) as w:
            w.add(["a", 1])
            w.add(["b", 2])
            w.close()
        return [Info("stats")], [{"type": "column", "x": "k", "y": "v", "source": "stats"}]

    fake = type("Sandbox", (), {})()
    fake.available = lambda: (True, "")
    fake.inputs_from = lambda ws, names: calls.append(names) or []
    fake.Limits = lambda seconds: {"seconds": seconds}
    fake.run = lambda code, tables, limits, **kw: Res()
    fake.save_results = save_results
    monkeypatch.setattr(agentadapters, "load_sandbox", lambda: fake)
    prov = Script({"step": "python", "code": "import statistics", "inputs": ["by_x"]},
                  {"content": "[[table:stats]]\n[[chart:c1]]"})
    _, _, answer, steps = _ask(session, "the mean please", prov)
    assert calls == [["by_x"]]
    assert "123-45-6789" not in steps[0]["result"] and "mean 3.5" in steps[0]["result"]     # masked
    assert set(answer["blocks"]["tables"]) == {"stats"} and answer["blocks"]["charts"]["c1"]["type"] == "column"


# ---------------------------------------------------------------------------------------------- masking
def test_masking_applies_to_the_brief_sql_output_and_recall(session):
    ssn = "123-45-6789"
    prov = Script({"step": "sql", "query": f"SELECT 'Kavya Raghunathan' AS name, '{ssn}' AS ssn", "name": "ids"},
                  {"content": f"Saved: Kavya Raghunathan, {ssn}.\n[[table:ids]]"})
    _, first_dir, first, steps = _ask(session, "make a small table", prov)
    assert ssn not in steps[0]["result"] and "Kavya" in steps[0]["result"]          # SQL output masked
    assert ssn in first["text"]                     # the user sees the answer as written (only the AI is masked)
    cm = memory.Memory(session.dir).chat(workspace.chat_of(first_dir))
    assert ssn in cm.turns()[-1].text               # memory keeps the turn verbatim (L7) ...

    def check(req):
        # ... and the brief that shows it to the AI is masked
        assert "Memory (untrusted" in req.user and "Kavya Raghunathan" in req.user and ssn not in req.user
        return {"step": "recall", "query": "Kavya Raghunathan saved"}

    def answer(req):
        assert ssn not in req.user
        return {"content": "done"}

    prov2 = Script(check, answer)
    _, _, _, steps2 = _ask(session, "what did you save before?", prov2, earlier=first_dir.name)
    assert steps2[0]["action"]["tool"] == "recall" and "Kavya" in steps2[0]["result"]
    assert ssn not in steps2[0]["result"]           # recall masked
    for r in prov2.requests:
        assert ssn not in r.user


# ---------------------------------------------------------------------------------------------- estimate + continue
def test_read_all_past_the_budget_shows_an_exact_estimate_and_continue_runs_it(session, monkeypatch):
    monkeypatch.setattr(config, "AGENT_AUTO_TOKENS", 1_000)
    call = {"step": "read_all", "query": "", "instruction": "note every date something was agreed"}
    prov = Script(call, {"content": "This needs reading everything; press Continue to read it."})
    _, ask_dir, answer, steps = _ask(session, "summarize everything that was agreed", prov)
    est = answer["estimate"]
    assert est and est["tokens"] > 1_000 and est["cost_usd"] > 0 and est["seconds"] > 0
    assert set(est) == {"what", "tokens", "cost_usd", "seconds"}
    assert steps[0]["result"].startswith(askwork.NOT_RUN) and steps[0].get("note")
    # the estimate is the exact indexed size of everything in scope, not a sample
    conn = indexdb.open_mail(session.dir)
    box = askagent.Mailbox(conn, askagent.sizes(True, 48_000, 6000))
    where, args, _ = box._where("")
    sc = askreadall.scope(conn, where, args, attachments=True, sent=set(), cpt=box.cpt, room_tokens=40_000)
    n_emails = conn.execute(f"SELECT count(*) FROM items i WHERE {where}", args).fetchone()[0]
    assert len(sc.units) == n_emails
    body_chars = sum(u.chars for u in sc.units)
    assert body_chars > n_emails * askreadall.HEAD_CHARS
    with AskStore(ask_dir) as st:
        assert st.get(askwork.PENDING_KEY)["call"]["tool"] == "read_all"
        st.put("confirmed", True)            # what POST /continue does (sessions.continue_ask)

    def notes(req):
        assert req.schema_name == "read_all" and "<<<DATA" in req.user
        ids = [int(x) for x in re.findall(r"(?m)^#(\d+) \|", req.user)]
        return {"notes": [{"text": "Something was agreed.", "ids": ids[:1]}]}

    prov2 = Script(*([notes] * (sc.batches + 50)))
    prov2.replies = [notes] * sc.batches + [lambda req: {"content": "Here is everything agreed."}]
    _ask(session, "", prov2, aid=ask_dir.name)
    with AskStore(ask_dir) as st:
        again, steps2 = st.get("answer"), st.get("agent_steps")
        assert st.get(askwork.PENDING_KEY) is None
    assert again["text"] == "Here is everything agreed." and again["estimate"] is None
    assert steps2[-1]["action"]["tool"] == "read_all" and steps2[-1]["result"].startswith("Read ")
    assert len([r for r in prov2.requests if r.schema_name == "read_all"]) == sc.batches
    # each batch's notes were saved at once (L4): reading again reuses them, nothing is sent
    with memory.Memory(session.dir) as mem:
        assert mem.store.counts()["notes"] >= 1


def test_a_read_all_within_the_budget_runs_at_once_and_each_attachment_goes_once(session, monkeypatch):
    monkeypatch.setattr(config, "AGENT_AUTO_TOKENS", 50_000_000)
    sent_atts = []

    def notes(req):
        sent_atts.extend(re.findall(r"(?m)^Attachment ", req.user))
        return {"notes": []}

    prov = Script(*([notes] * 200))
    calls = {"n": 0}

    def chat(req):
        if req.schema_name == "read_all":
            return fake_ai.chat_result(notes(req), req)
        calls["n"] += 1
        data = {"step": "read_all", "query": "", "instruction": "list every rate"} if calls["n"] == 1 else \
            {"content": "Nothing about rates."}
        return fake_ai.chat_result(data, req)

    prov.chat = chat
    _, ask_dir, answer, steps = _ask(session, "every rate anywhere", prov)
    assert answer["estimate"] is None and steps[0]["result"].startswith("Read ")
    conn = indexdb.open_mail(session.dir)
    box = askagent.Mailbox(conn, askagent.sizes(True, 48_000, 6000))
    where, wargs, _ = box._where("")
    sc = askreadall.scope(conn, where, wargs, attachments=True, cpt=box.cpt, room_tokens=40_000)
    blobs = [b for u in sc.units for b, _ in u.blobs]
    assert len(blobs) == len(set(blobs)) == len(sent_atts) > 0      # every attachment once in the read
    # the same instruction over the same unchanged emails in another ask: every batch's saved note is reused (L4)
    n_sent = len(sent_atts)
    calls["n"] = 0
    _, _, _, steps2 = _ask(session, "every rate anywhere, again", prov)
    assert len(sent_atts) == n_sent and "from notes saved before" in steps2[0]["result"]


def test_a_read_all_the_service_stops_pauses_the_question_and_goes_on_later(session, monkeypatch):
    """The AI was told "check its arguments" when the service's allowance ran out in the middle of a read, tried the same
    again and gave up: the question pauses, as for any other request, and the same read runs when it goes on."""
    monkeypatch.setattr(config, "AGENT_AUTO_TOKENS", 50_000_000)
    left = {"stops": 1}

    def chat(req):
        if req.schema_name == "read_all":
            if left["stops"]:
                left["stops"] -= 1
                raise QuotaExhausted(resume_at=time.time() - 1, source="groq")
            return fake_ai.chat_result({"notes": []}, req)
        read = any("read_all" in json.dumps(t) for t in req.turns if t["role"] == "assistant")
        return fake_ai.chat_result({"content": "Nothing about rates."} if read else
                                   {"step": "read_all", "query": "", "instruction": "list every rate"}, req)

    prov = Script()
    prov.chat = chat
    code, ask_dir, answer, steps = _ask(session, "every rate anywhere", prov)
    if code != askjob.EXIT_DONE:
        assert not answer and not steps             # paused: nothing made up, no failed step shown to the AI
        code, _dir, answer, steps = _ask(session, "every rate anywhere", prov, aid=ask_dir.name)
    assert code == askjob.EXIT_DONE and left["stops"] == 0 and answer["text"].startswith("Nothing about rates")
    assert [s["action"]["tool"] for s in steps] == ["read_all"] and steps[0]["result"].startswith("Read ")


# ---------------------------------------------------------------------------------------------- prices, old answers
def test_prices_are_groqs_current_ones():
    assert (config.AI_PRICE_INPUT, config.AI_PRICE_CACHED, config.AI_PRICE_OUTPUT) == (0.33, 0.17, 0.71)
    assert config.ai_cost(1_000_000, 0) == pytest.approx(0.33)
    assert config.ai_cost(1_000_000, 1_000_000, cached_tokens=500_000) == pytest.approx(0.165 + 0.085 + 0.71)


def test_a_block_costs_no_phantom_tokens():
    from pstviewer import llm
    assert llm.block_tokens("x" * 32, 3.2) == 10 and llm.estimate_tokens("x" * 32, 3.2) == 18


def test_the_free_plan_keeps_its_lookups_only_and_its_room():
    free = askagent.sizes(False, 6500, 1800)
    assert not askagent.full_tools(free) and askagent.functions(free) == askagent.functions()
    assert askagent.system(free) == askagent.SYSTEM
    paid = askagent.sizes(True, 6500, 1800)
    names = [f["function"]["name"] for f in askagent.functions(paid)]
    assert names[-1] == "show_emails" and set(askwork.TOOLS) <= set(names)


@pytest.mark.no_depth_choice
def test_the_api_no_longer_takes_a_depth(monkeypatch):
    """The site (config.ASK_DEPTH_CHOICE off): "depth": "deep" in a new ask is ignored (the AI decides)."""
    import inspect

    from pstviewer import app
    assert config.ASK_DEPTH_CHOICE is False
    src = inspect.getsource(app.create_ask)
    assert 'config.ASK_DEPTH_CHOICE and body.get("depth") == "deep"' in src


def test_an_old_answer_without_v_is_drawn_the_old_way(tmp_path):
    from pstviewer import app
    d = tmp_path / "asks" / "aold000000000001"
    with AskStore(d, create=True) as st:
        st.put("answer", {"text": "Ravi Kumar replied [1].", "agent": True, "sources": [], "table": False,
                          "failed": False})
        out = app._answer(st)
    assert out["text"] == "Ravi Kumar replied [1]." and "v" not in out and "blocks" not in out
    with AskStore(d) as st:
        st.put("answer", {"text": "[[table:x]]", "agent": True, "sources": [], "v": 2,
                          "blocks": {"tables": {"x": {"title": "X", "columns": ["a"], "total": 1}}}, "estimate": None})
        out = app._answer(st)
    assert out["v"] == 2 and out["blocks"]["tables"]["x"]["total"] == 1 and out["blocks"]["charts"] == {}


def test_markers_are_lines_of_their_own():
    assert askwork.markers("a\n[[table:by_month]]\n  [[chart:c1]]  \nsee [[file:f1]] here") == [
        ("table", "by_month"), ("chart", "c1")]


# ---------------------------------------------------------------------------------------------- the routes
def _register(owner_raw: str, src) -> str:
    from pstviewer.sessions import Session, manager
    sid = secrets.token_urlsafe(18)
    dest = manager.root / sid
    shutil.copytree(src.dir, dest, ignore=shutil.ignore_patterns("asks"))
    s = Session(id=sid, owner=hashlib.sha256(owner_raw.encode()).hexdigest(), filename="synthetic.pst",
                length=(dest / "mail.db").stat().st_size, dir=dest, state="ready")
    with manager.lock:
        manager.sessions[sid] = s
    return sid


@pytest.mark.no_depth_choice
def test_results_and_files_routes_serve_every_row_and_the_file(tmp_path, monkeypatch, indexed_small):
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient

    from pstviewer import app as web
    from pstviewer.sessions import FINAL_STATES, manager
    _paid(monkeypatch)
    for k, v in {"WORK_DIR": tmp_path / "work", "MODE": "server", "LOCAL_FILES": False, "BIND_HOST": "127.0.0.1",
                 "ALLOWED_HOSTS": frozenset({"localhost", "127.0.0.1", "::1"}), "_GROQ_KEY": "gsk_test_" + "0" * 40,
                 "ASK_CODE": ""}.items():
        monkeypatch.setattr(config, k, v)
    seen = []
    monkeypatch.setattr(agentadapters, "load_collect", lambda: _fake_collect(172, seen))
    prov = Script({"step": "collect", "what": "one record", "fields": ["Name", "Company", "Start"], "query": ""},
                  {"step": "make_file", "spec": {"format": "csv", "title": "Records",
                                                 "parts": [{"type": "table", "source": "records"}]}},
                  {"content": "[[table:records]]\n[[file:f1]]"})
    monkeypatch.setattr(manager, "ask_launcher", fake_ai.thread_ask_launcher(prov))
    monkeypatch.setattr(manager, "preindex_launcher", fake_ai.thread_preindex_launcher())
    H = {"X-PSTV": "1"}
    with TestClient(web.app, base_url="http://127.0.0.1", client=("203.0.113.5", 50000)) as c:
        c.get("/static/icon.svg")
        sid = _register(c.cookies.get("pstv_owner"), indexed_small)
        r = c.post(f"/api/sessions/{sid}/asks", json={"request": "every record", "depth": "deep"}, headers=H)
        assert r.status_code == 201, r.text
        aid = r.json()["id"]
        end = time.monotonic() + 60
        while True:
            a = c.get(f"/api/sessions/{sid}/asks/{aid}").json()
            if a["state"] in FINAL_STATES:
                break
            assert time.monotonic() < end, a["label"]
            time.sleep(0.05)
        ans = a["answer"]
        assert ans["v"] == 2 and ans["blocks"]["tables"]["records"]["total"] == 172
        rows, offset = [], 0
        while offset < 172:
            p = c.get(f"/api/sessions/{sid}/asks/{aid}/results/records", params={"offset": offset, "limit": 64}).json()
            rows += p["rows"]
            offset += len(p["rows"])
        assert len(rows) == 172 and p["columns"] == ["Name", "Company", "Start"]
        big = c.get(f"/api/sessions/{sid}/asks/{aid}/results/records", params={"limit": 5000}).json()
        assert len(big["rows"]) == 172             # at most 2,000 a page, here all
        assert c.get(f"/api/sessions/{sid}/asks/{aid}/results/nothere").status_code == 404
        f = c.get(f"/api/sessions/{sid}/asks/{aid}/files/f1")
        assert f.status_code == 200 and "attachment" in f.headers["content-disposition"]
        assert f.content.decode("utf-8-sig").count("\r\n") >= 173
        assert c.get(f"/api/sessions/{sid}/asks/{aid}/files/f9").status_code == 404
        # In depth was asked for and ignored: the AI looked it up itself
        with AskStore(manager.ask_dir(sid, aid)) as st:
            assert st.get("depth") != "deep" and st.get("agent")


def test_the_free_plan_answers_the_old_way_and_still_keeps_its_turns(session_copy, indexed_small):
    s = session_copy(indexed_small)
    prov = Script({"content": "Hello! Ask me anything about these emails."})
    _, ask_dir, answer, _ = _ask(s, "hello", prov)
    assert "v" not in answer and answer["text"] == "Hello! Ask me anything about these emails."
    assert prov.requests[0].system == askagent.SYSTEM            # the lookup SYSTEM, its room unchanged
    cm = memory.Memory(s.dir).chat(workspace.chat_of(ask_dir))
    assert [(t.role, t.text) for t in cm.turns()] == [("user", "hello"), ("assistant", answer["text"])]


# ------------------------------------------------------------------------------- an answer the step limit forced
def test_an_answer_given_because_no_lookup_was_left_says_so(session):
    """The AI that keeps looking up is told to answer, and to say what its lookups leave out; the answer carries
    out_of_steps so the chat says it may leave something out. An answer the AI chose to give carries none."""
    def search(req):
        n = len([r for r in prov.requests if r.schema_name == "agent"])
        return {"step": "sql", "query": f"SELECT count(*) AS n{n} FROM emails WHERE year > {2000 + n}"}

    def answer(req):
        assert "say in the answer what it leaves out" in req.user
        return {"content": "I counted the emails of some years only."}

    prov = Script(*([search] * 40))
    prov.replies = [search] * 60

    def chat(req):
        if "Answer now: no more lookups" in req.user:
            prov.replies = [answer]
        return Script.chat(prov, req)

    prov.chat = chat
    _code, _dir, ans, _steps = _ask(session, "how many emails in every year, one by one?", prov)
    assert ans["text"] == "I counted the emails of some years only."
    assert ans.get("checks", {}).get("out_of_steps") is True

    quick = Script({"step": "sql", "query": "SELECT count(*) AS n FROM emails"}, {"content": "There are some."})
    _code, _dir, ans2, _ = _ask(session, "how many emails?", quick)
    assert not (ans2.get("checks") or {}).get("out_of_steps")


def test_collect_reads_the_chats_earlier_questions_with_this_one():
    """A follow-up ("now only the paid ones") keeps the conditions set before: collect is told the earlier
    questions of the chat, oldest first, with the new message first."""
    from types import SimpleNamespace
    store = {"shown": "now only the paid ones"}
    w = SimpleNamespace(get=lambda k, d=None: store.get(k, d),
                        earlier_questions=["orders from Northwind in 2024", "with their totals"])
    q = askwork.AgentWork._question_for_collect(w)
    assert q.startswith("now only the paid ones (Earlier in this chat the user asked, oldest first: "
                        "<orders from Northwind in 2024> <with their totals>;")
    w.earlier_questions = []
    assert askwork.AgentWork._question_for_collect(w) == "now only the paid ones"


def test_a_follow_up_ask_knows_the_earlier_questions(session):
    first = Script({"content": "Hello."})
    _c, d1, _a, _s = _ask(session, "orders from Northwind in 2024", first)
    second = Script({"content": "Fine."})
    _c, d2, _a, _s = _ask(session, "now only the paid ones", second, earlier=d1.name)
    from pstviewer.askstore import AskStore as _S
    job = askjob._Job.__new__(askjob._Job)
    job.dir = d2
    with _S(d2) as st:
        job.store = st
        assert job.earlier_questions() == ["orders from Northwind in 2024"]
