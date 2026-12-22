"""A chat's own memory layers (stage 2b, chatmemory.py): L5 calculations with reuse by input hash, L6 working memory
(full tool results by id, step state), L7 verbatim turns, the chat's search index, and how they live in the chat's
workspace.db next to its result sets. Every value is made up."""

from __future__ import annotations

import json
import re
import sqlite3
import threading

import pytest

from pstviewer import chatmemory as CM
from pstviewer import workspace as W
from pstviewer.chatmemory import ChatMemory, MemoryStoreError

CHAT = "askAAAA01"


@pytest.fixture()
def session(tmp_path):
    (tmp_path / "asks").mkdir()
    return tmp_path


@pytest.fixture()
def cm(session):
    with ChatMemory(session, CHAT) as m:
        yield m


def _result(session, name, rows, columns=("client", "amount")):
    with W.Workspace.open(session, CHAT) as ws:
        made = {"tool": "sql", "args": {"query": "q"}}
        with ws.create(name, list(columns), title=f"{name} title", made_by=made) as w:
            for r in rows:
                w.add(r, src="e:1")
        return ws.info(name)


# ---------------------------------------------------------------------------------------------- where it lives
def test_the_chat_layers_are_tables_of_the_chat_workspace(session, cm):
    assert cm.path == session / "chats" / CHAT / "workspace.db"
    names = {r[0] for r in cm.conn.execute("SELECT name FROM sqlite_master")}
    assert {"mem_turns", "mem_calcs", "mem_steps", "mem_ask_state", "mem_chat_fts", "results"} <= names
    # the workspace opens the same file and keeps working with its result sets
    info = _result(session, "totals", [["Northwind", 10]])
    assert info.n_rows == 1
    assert ChatMemory.open(session, "askZZZZ99", create=False) is None
    with pytest.raises(W.WorkspaceError):
        ChatMemory(session, "../evil")


# ---------------------------------------------------------------------------------------------- L7 turns
def test_turns_are_kept_verbatim_with_unicode_and_their_references(cm):
    text = "Was ist der Umsatz? 売上はいくら？ — naïve café \u200b emoji 🐊\nline two\ttab  double  space"
    answer = "Here it is:\n\n| a | b |\n|---|---|\n| 1 | 2 |\n" + "x" * 50_000
    u = cm.add_turn("askAAAA01", "user", text)
    a = cm.add_turn("askAAAA01", "assistant", answer, {"results": ["totals"], "files": ["report.xlsx"],
                                                      "charts": ["chart_1"]})
    assert cm.turn(u.id).text == text and cm.turn(a.id).text == answer
    assert cm.turn(a.id).refs == {"results": ["totals"], "files": ["report.xlsx"], "charts": ["chart_1"]}
    assert [t.role for t in cm.turns()] == ["user", "assistant"]
    assert cm.turns(last=1)[0].id == a.id


def test_writing_a_turn_again_is_idempotent_and_a_new_answer_replaces_it(cm):
    a = cm.add_turn("askAAAA01", "assistant", "first answer")
    again = cm.add_turn("askAAAA01", "assistant", "first answer")
    assert again.id == a.id and again.updated == a.updated
    new = cm.add_turn("askAAAA01", "assistant", "the answer written again")
    assert new.id == a.id and cm.turn(a.id).text == "the answer written again"
    assert cm.conn.execute("SELECT COUNT(*) FROM mem_turns").fetchone()[0] == 1
    two = cm.add_turn("askAAAA01", "assistant", "after continue", seq=1)
    assert two.id != a.id and len(cm.turns("askAAAA01")) == 2


def test_turn_checks_refuse_clearly(cm, monkeypatch):
    with pytest.raises(MemoryStoreError):
        cm.add_turn("askAAAA01", "system", "x")
    with pytest.raises(MemoryStoreError):
        cm.add_turn("askAAAA01", "user", 42)
    with pytest.raises(MemoryStoreError):
        cm.add_turn("askAAAA01", "user", "x", {"results": "totals"})
    monkeypatch.setattr(CM, "MAX_TURN_CHARS", 10)
    with pytest.raises(MemoryStoreError, match="nothing is cut"):
        cm.add_turn("askAAAA01", "user", "x" * 11)
    assert cm.turns() == []


def test_forgetting_a_turn_is_by_id_and_keeps_its_text(cm):
    t = cm.add_turn("askAAAA01", "user", "the Contoso invoice question")
    assert cm.search(CM.fts_query("Contoso"))
    out = cm.forget_turns([t.id, 999])
    assert out == {"forgotten": [f"turn:{t.id}"], "already": [], "unknown": ["turn:999"]}
    assert cm.search(CM.fts_query("Contoso")) == []
    assert cm.turn(t.id).text == "the Contoso invoice question" and cm.turn(t.id).status == "forgotten"
    assert cm.turns() == [] and len(cm.turns(include_forgotten=True)) == 1
    assert cm.forget_turns([t.id])["already"] == [f"turn:{t.id}"]


# ---------------------------------------------------------------------------------------------- L6 working memory
def test_full_tool_results_are_stored_whole_and_read_back_by_id(cm):
    big = "row\t" * 300_000 + "the end"
    s1 = cm.record_step("ask1aaaaa", 1, "search", {"q": "Northwind"}, big, preview="first rows …")
    data = {"rows": [[1, "Ravi Kumar", 12.5, None]], "nested": {"ü": [True, False]}}
    s2 = cm.record_step("ask1aaaaa", 2, "sql", {"query": "SELECT 1"}, data)
    s3 = cm.record_step("ask1aaaaa", 3, "read_file", {"f": "x"}, b"\x00\x01binary\xff")
    assert cm.step(s1.id).result == big and cm.step(s1.id).preview == "first rows …"
    assert cm.step(s2.id).result == data and cm.step(s2.id).args == {"query": "SELECT 1"}
    assert cm.step(s3.id).result == b"\x00\x01binary\xff"
    listed = cm.steps("ask1aaaaa")
    assert [s.seq for s in listed] == [1, 2, 3] and all(s.result is None for s in listed)
    assert [s.result for s in cm.steps("ask1aaaaa", with_results=True)][1] == data


def test_steps_resume_after_a_crash_and_keep_the_asks_state(cm):
    cm.start_step("ask1aaaaa", 1, "collect", {"spec": "all rows"})
    cm.set_state("ask1aaaaa", "plan", ["collect", "chart", "answer"])
    cm.set_state("ask1aaaaa", "next", 1)
    # the process died here; the resumed ask sees the running step and its plan
    again = ChatMemory(cm.session_dir, CHAT)
    assert [(s.seq, s.state) for s in again.steps("ask1aaaaa")] == [(1, "running")]
    assert again.state("ask1aaaaa") == {"next": 1, "plan": ["collect", "chart", "answer"]}
    again.start_step("ask1aaaaa", 1, "collect", {"spec": "all rows"})
    again.finish_step("ask1aaaaa", 1, {"rows": 3})
    assert [(s.seq, s.state) for s in again.steps("ask1aaaaa")] == [(1, "done")]
    again.set_state("ask1aaaaa", "next", None)
    assert again.state("ask1aaaaa") == {"plan": ["collect", "chart", "answer"]}
    again.close()


def test_a_step_result_past_its_cap_is_refused_not_cut(cm, monkeypatch):
    monkeypatch.setattr(CM, "MAX_STEP_BYTES", 100)
    with pytest.raises(CM.MemoryFull, match="result set"):
        cm.record_step("ask1aaaaa", 1, "sql", {}, "y" * 101)
    with pytest.raises(MemoryStoreError):
        cm.record_step("ask1aaaaa", 2, "sql", {}, {"v": "y" * 200})
    with pytest.raises(MemoryStoreError):
        cm.record_step("ask1aaaaa", 3, "sql", {"bad": object()}, "x")


# ---------------------------------------------------------------------------------------------- L5 calculations
def test_a_calculation_is_reused_while_its_inputs_and_outputs_are_unchanged(session, cm):
    _result(session, "orders", [["Northwind", 10], ["Contoso", 5]])
    code = "SELECT client, sum(amount) AS total FROM orders GROUP BY client"
    assert cm.find_calc("sql", code, ["orders"]) is None
    _result(session, "totals", [["Contoso", 5], ["Northwind", 10]], ("client", "total"))
    c = cm.log_calc("sql", code, ["orders"], outputs=["totals"], stdout="2 rows", seconds=0.01, ask="ask1aaaaa")
    assert c.inputs[0]["name"] == "orders" and len(c.inputs[0]["hash"]) == 64 and not c.reused
    hit = cm.find_calc("sql", code, ["orders"])
    assert hit is not None and hit.id == c.id and hit.reused and hit.outputs == c.outputs
    # other code, other params or other inputs: no reuse
    assert cm.find_calc("sql", code + " ORDER BY 1", ["orders"]) is None
    assert cm.find_calc("sql", code, ["orders"], {"tz": 60}) is None
    assert cm.find_calc("python", code, ["orders"]) is None
    # logging the same thing again makes no second record
    assert cm.log_calc("sql", code, ["orders"], outputs=["totals"], stdout="2 rows").id == c.id
    assert len(cm.calcs()) == 1


def test_a_calculation_is_not_reused_when_an_input_changed(session, cm):
    _result(session, "orders", [["Northwind", 10]])
    code = "SELECT sum(amount) FROM orders"
    cm.log_calc("sql", code, ["orders"], value=10)
    assert cm.find_calc("sql", code, ["orders"]).value == 10
    # a new table under the same name (another chat state): the content hash differs
    with W.Workspace.open(session, CHAT) as ws:
        ws.conn.execute("UPDATE results SET name='orders_old' WHERE name='orders'")
    _result(session, "orders", [["Northwind", 12]])
    assert cm.find_calc("sql", code, ["orders"]) is None
    # same content saved again under the name: same hash, reused (ids do not matter, content does)
    with W.Workspace.open(session, CHAT) as ws:
        ws.conn.execute("UPDATE results SET name='orders_12' WHERE name='orders'")
    _result(session, "orders", [["Northwind", 10]])
    assert cm.find_calc("sql", code, ["orders"]).value == 10


def test_outside_inputs_and_failed_runs(session, cm):
    stamp = {"name": "dataset", "hash": "stamp-1"}
    cm.log_calc("sql", "SELECT count(*) FROM emails", [stamp], value=8)
    assert cm.find_calc("sql", "SELECT count(*) FROM emails", [stamp]).value == 8
    assert cm.find_calc("sql", "SELECT count(*) FROM emails", [{"name": "dataset", "hash": "stamp-2"}]) is None
    cm.log_calc("python", "1/0", [], status="error", error="ZeroDivisionError")
    assert cm.find_calc("python", "1/0", []) is None
    with pytest.raises(MemoryStoreError, match="no result set"):
        cm.log_calc("sql", "SELECT 1", ["missing"])
    assert cm.find_calc("sql", "SELECT 1", ["missing"]) is None
    with pytest.raises(MemoryStoreError):
        cm.log_calc("sql", "SELECT 1", [], status="maybe")


def test_a_calculation_whose_output_is_gone_is_not_reused(session, cm):
    _result(session, "orders", [["Northwind", 10]])
    _result(session, "by_client", [["Northwind", 10]])
    cm.log_calc("sql", "q", ["orders"], outputs=["by_client"])
    with W.Workspace.open(session, CHAT) as ws:
        ws.conn.execute("UPDATE results SET name='renamed' WHERE name='by_client'")
    assert cm.find_calc("sql", "q", ["orders"]) is None


# ---------------------------------------------------------------------------------------------- search, lifecycle
def test_chat_search_covers_turns_calculations_and_the_result_catalog(session, cm):
    cm.add_turn("ask1aaaaa", "user", "Monthly revenue for Fabrikam please")
    _result(session, "fabrikam_revenue", [["Fabrikam", 300]])
    cm.log_calc("sql", "SELECT month, sum(amount) FROM fabrikam_revenue", ["fabrikam_revenue"], value=300)
    layers = {r[0] for r in cm.search(CM.fts_query("fabrikam"))}
    assert layers == {"turn", "result", "calc"}
    # a result made later is indexed at the next search
    _result(session, "bluepeak_list", [["Bluepeak", 1]])
    assert [r[0] for r in cm.search(CM.fts_query("bluepeak"))] == ["result"]


def test_dropping_an_ask_removes_its_turns_and_steps_only(cm):
    cm.add_turn("ask1aaaaa", "user", "first question about Northwind")
    cm.add_turn("ask2bbbbb", "user", "second question about Northwind")
    cm.record_step("ask1aaaaa", 1, "search", {}, "r")
    cm.set_state("ask1aaaaa", "plan", [1])
    assert cm.drop_ask("ask1aaaaa") == {"turns": 1, "steps": 1}
    assert [t.ask for t in cm.turns()] == ["ask2bbbbb"]
    assert [r[1] for r in cm.search(CM.fts_query("Northwind"))] == [cm.turns()[0].id]
    assert cm.steps("ask1aaaaa") == [] and cm.state("ask1aaaaa") == {}


def test_two_connections_write_turns_at_once(session):
    """Several asks of one chat write at once (WAL, busy timeout, short transactions): nothing lost."""
    ChatMemory(session, CHAT).close()
    errors = []

    def writer(k):
        try:
            with ChatMemory(session, CHAT) as m:
                for i in range(40):
                    m.add_turn(f"ask{k}xxxxx", "user", f"message {k} {i}", seq=i)
                    m.record_step(f"ask{k}xxxxx", i, "search", {"i": i}, f"result {i}")
        except Exception as exc:               # pragma: no cover - reported below
            errors.append(repr(exc))

    threads = [threading.Thread(target=writer, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with ChatMemory(session, CHAT) as m:
        assert m.conn.execute("SELECT COUNT(*) FROM mem_turns").fetchone()[0] == 160
        assert m.conn.execute("SELECT COUNT(*) FROM mem_steps").fetchone()[0] == 160


def test_writes_are_committed_when_the_call_returns(session, cm):
    cm.add_turn("ask1aaaaa", "user", "durable?")
    other = sqlite3.connect(session / "chats" / CHAT / "workspace.db")
    assert other.execute("SELECT text FROM mem_turns").fetchall() == [("durable?",)]
    other.close()
    assert cm.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert not cm.conn.in_transaction


def test_the_chat_budget_refuses_writes_clearly(session, cm, monkeypatch):
    monkeypatch.setattr(W, "MAX_CHAT_BYTES", 1)
    with pytest.raises(CM.MemoryFull, match="storage budget"):
        cm.add_turn("ask1aaaaa", "user", "x")


def test_fts_query_never_passes_syntax_through():
    q = CM.fts_query('"Kavya" AND (NEAR(a b) OR c*) -d ^e col:f \' " ') or ""
    assert q.count('"') % 2 == 0 and " AND " not in q.replace('"and"', "")
    assert CM.fts_query("") is None and CM.fts_query("*** ()") is None
    assert CM.fts_query("the and of") is not None              # only common words: they are kept then
    terms = q.split(" OR ")
    assert all(re.fullmatch(r'"\w+"\*?', t) for t in terms)            # every term is a quoted word
    assert [w for w, _ in CM.query_words(q)] == json.loads("[" + ",".join(t.rstrip("*") for t in terms) + "]")
    assert CM.fts_query("invoice for March") == '"invoice"* OR "march"*'


@pytest.mark.parametrize("call", ["turn", "refs", "step_text", "step_json", "args", "state", "calc", "preview",
                                  "outside"])
def test_text_with_a_lone_surrogate_is_refused_clearly(cm, call):
    bad = "x\ud800"
    with pytest.raises(MemoryStoreError, match="broken character"):
        if call == "turn":
            cm.add_turn("ask1", "user", bad)
        elif call == "refs":
            cm.add_turn("ask1", "user", "ok", {"results": [bad]})
        elif call == "step_text":
            cm.record_step("ask1", 1, "sql", {}, bad)
        elif call == "step_json":
            cm.record_step("ask1", 1, "sql", {}, {"v": bad})
        elif call == "args":
            cm.start_step("ask1", 1, "sql", {"q": bad})
        elif call == "state":
            cm.set_state("ask1", "plan", [bad])
        elif call == "calc":
            cm.log_calc("sql", "select '" + bad + "'")
        elif call == "preview":
            cm.record_step("ask1", 1, "sql", {}, "ok", preview=bad)
        else:
            cm.log_calc("sql", "select 1", [{"name": bad, "hash": "h"}])
    assert cm.turns() == [] and cm.calcs() == []
    assert cm.steps("ask1") == [] or [s.state for s in cm.steps("ask1")] == ["running"]


# ---------------------------------------------------------------------------------------------- verifier round 2 (m3)
EXACT = [
    {1: "a", 2.5: "b", None: "c", True: "d", (1, "x"): "e", frozenset({1}): "f"},
    (1, 2, (3, [4, (5,)])),
    float("nan"), float("inf"), float("-inf"), -0.0,
    {"x": float("inf"), "rows": [[1, float("nan")], [2, -float("inf")]]},
    {"$t": "tuple", "v": [1, 2]},                 # data that looks like the typed encoding stays data
    [{"$t": "bytes", "v": "AAEC"}, "$t"],
    {"blob": b"\x00\xff", "set": {3, 1, 2}, "frozen": frozenset({"Ravi Kumar"})},
    [True, 1, 1.0, "1", None, 2 ** 70, -2 ** 63],
    {"plain": ["json", {"stays": "plain"}]},
]


def _same(a, b) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return (a != a and b != b) or (a == b and str(a) == str(b))
    if type(a) is not type(b):
        return False
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return list(map(repr, a)) == list(map(repr, b)) and all(_same(a[k], b[k]) for k in a if k == k)
    return a == b


@pytest.mark.parametrize("value", EXACT, ids=[f"v{i}" for i in range(len(EXACT))])
def test_a_tool_result_comes_back_with_the_same_types_and_values(cm, value):
    st = cm.record_step("ask1aaaaa", 1, "python", {"code": "x"}, value)
    assert st.rtype == "json" and _same(cm.step(st.id).result, value)
    calc = cm.log_calc("python", "x = 1", value=value)
    assert _same(cm.calc(calc.id).value, value)
    cm.set_state("ask1aaaaa", "last", value)
    assert _same(cm.state("ask1aaaaa")["last"], value)


def test_plain_json_is_stored_as_plain_json_and_other_objects_are_refused_clearly(cm):
    data = {"rows": [[1, "Northwind", 12.5, None, True]], "n": -0.0}
    st = cm.record_step("ask1aaaaa", 1, "sql", {}, data)
    raw = cm.conn.execute("SELECT result FROM mem_steps WHERE id=?", (st.id,)).fetchone()[0]
    assert json.loads(raw) == data and "$t" not in raw                  # readable as JSON by the SQL tool
    import datetime
    for bad in (object(), datetime.date(2024, 5, 1), [1, {"when": datetime.datetime(2024, 5, 1)}]):
        with pytest.raises(MemoryStoreError, match="cannot be kept exactly"):
            cm.record_step("ask1aaaaa", 2, "python", {}, bad)
    loop: list = []
    loop.append(loop)
    with pytest.raises(MemoryStoreError, match="refers to itself"):
        cm.record_step("ask1aaaaa", 3, "python", {}, loop)
