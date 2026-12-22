"""The chat workspace (stage 2): where a chat's results live, result sets (immutable, streamed, paged, with row and
cell provenance and flags), their catalog, and how they are cleaned up. The SQL tool is in test_workspace_sql.py.
Every value is made up."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from pstviewer import workspace as W
from pstviewer.askstore import AskStore

HEX_A = "a" * 64
HEX_B = "b1" * 32


@pytest.fixture()
def session(tmp_path):
    (tmp_path / "asks").mkdir()
    return tmp_path


def _ask(session: Path, aid: str, *, earlier: str | None = None, chat: str | None = None) -> Path:
    d = session / "asks" / aid
    st = AskStore(d, create=True)
    st.put("request", "a question")
    if earlier:
        st.put("earlier_ask", earlier)
    if chat:
        st.put("chat", chat)
    st.close()
    return d


# ---------------------------------------------------------------------------------------------- chats
def test_a_chat_is_its_first_ask_and_follow_ups_share_it(session):
    a = _ask(session, "askAAAA01", chat=W.chat_for_new(session / "asks", "askAAAA01", None))
    b = _ask(session, "askBBBB02", earlier="askAAAA01", chat=W.chat_for_new(session / "asks", "askBBBB02", "askAAAA01"))
    c = _ask(session, "askCCCC03", earlier="askBBBB02", chat=W.chat_for_new(session / "asks", "askCCCC03", "askBBBB02"))
    other = _ask(session, "askDDDD04", chat=W.chat_for_new(session / "asks", "askDDDD04", None))
    assert [W.chat_of(x) for x in (a, b, c, other)] == ["askAAAA01"] * 3 + ["askDDDD04"]
    ws = W.Workspace.for_ask(c)
    assert ws.dir == session / "chats" / "askAAAA01" and ws.path.exists()
    ws.close()


def test_asks_made_before_chats_were_kept_find_their_chat_by_the_chain(session):
    """Old asks have no "chat" key: the earlier_ask chain gives the same chat, and a loop cannot hang it."""
    _ask(session, "oldAAAA01")
    _ask(session, "oldBBBB02", earlier="oldAAAA01")
    c = _ask(session, "oldCCCC03", earlier="oldBBBB02")
    assert W.chat_of(c) == "oldAAAA01"
    _ask(session, "loopAAA01", earlier="loopBBB02")
    loop = _ask(session, "loopBBB02", earlier="loopAAA01")
    assert W.chat_of(loop) in ("loopAAA01", "loopBBB02")
    assert W.chat_of(session / "asks" / "missing00") is None


def test_the_stored_chat_survives_its_first_ask_being_deleted(session):
    import shutil
    _ask(session, "rootAAA01", chat="rootAAA01")
    b = _ask(session, "nextBBB02", earlier="rootAAA01", chat="rootAAA01")
    shutil.rmtree(session / "asks" / "rootAAA01")
    assert W.chat_of(b) == "rootAAA01"
    # a new follow-up of b joins the same chat although the first ask is gone
    assert W.chat_for_new(session / "asks", "nextCCC03", "nextBBB02") == "rootAAA01"


def test_the_workspace_goes_with_the_chats_last_ask(session):
    import shutil
    _ask(session, "rootAAA01", chat="rootAAA01")
    _ask(session, "nextBBB02", earlier="rootAAA01", chat="rootAAA01")
    ws = W.Workspace.open(session, "rootAAA01")
    with ws.create("totals", ["n"]) as w:
        w.add([1])
    ws.close()
    shutil.rmtree(session / "asks" / "rootAAA01")
    assert not W.remove_chat_if_unused(session, "rootAAA01")          # nextBBB02 still uses it
    assert (session / "chats" / "rootAAA01").exists()
    shutil.rmtree(session / "asks" / "nextBBB02")
    assert W.remove_chat_if_unused(session, "rootAAA01")
    assert not (session / "chats" / "rootAAA01").exists()


def test_chat_ids_cannot_leave_the_session(session):
    for bad in ("../x", "a/b", "", "ab", "x" * 41, "..", None):
        with pytest.raises(W.WorkspaceError):
            W.chat_dir(session, bad)
    assert W.Workspace.open(session, "noneYET01", create=False) is None


# ---------------------------------------------------------------------------------------------- result sets
@pytest.fixture()
def ws(session):
    w = W.Workspace.open(session, "chatAAAA01")
    yield w
    w.close()


def test_a_result_set_keeps_rows_sources_cells_and_its_catalog_row(ws):
    with ws.create("Clients by month", ["Client", "Month", "Total"], title="Totals per client",
                   made_by={"tool": "sql", "args": {"query": "SELECT ..."}}, parents=["orders"], ask="askAAAA01") as w:
        w.add(["Northwind", "2024-01", 1200.5], src=12)
        w.add(["Contoso", "2024-01", 950], src=["e:13", f"s:{HEX_A}:0:1:7"],
              cells={"Total": {"src": [f"s:{HEX_A}:0:1:7"], "flag": "conflict", "also": [975]},
                     "Client": {"flag": "by_name", "src": "e:13"}})
        w.add(["Bluepeak", None, None])
    info = ws.info("clients_by_month")
    assert (info.name, info.title, info.columns, info.n_rows, info.state) == \
        ("clients_by_month", "Totals per client", ["Client", "Month", "Total"], 3, "ok")
    assert info.made_by == {"tool": "sql", "args": {"query": "SELECT ..."}, "ask": "askAAAA01"}
    assert info.parents == ["orders"] and info.created and len(info.content_hash) == 64
    assert info.stats["rows_with_src"] == 2 and info.stats["flags"] == {"conflict": 1, "by_name": 1}
    cols = info.stats["columns"]
    assert cols["Total"]["numbers"] == {"n": 2, "min": 950, "max": 1200.5, "sum": 2150.5}
    assert cols["Month"] == {"filled": 2, "distinct": 1}          # "2024-01" is a month, not a day
    assert cols["Client"] == {"filled": 3, "distinct": 3}
    rows = ws.rows("clients_by_month").rows
    assert [r.values for r in rows] == [["Northwind", "2024-01", 1200.5], ["Contoso", "2024-01", 950],
                                        ["Bluepeak", None, None]]
    assert rows[0].src == ["e:12"] and rows[1].src == ["e:13", f"s:{HEX_A}:0:1:7"] and rows[2].src == []
    assert rows[1].cells == {"Total": {"src": [f"s:{HEX_A}:0:1:7"], "flag": "conflict", "also": [975]},
                             "Client": {"src": ["e:13"], "flag": "by_name"}}
    assert [i.name for i in ws.catalog()] == ["clients_by_month"]


def test_names_are_made_safe_and_unique(ws):
    names = []
    for raw in ("Totals", "totals", "Totals!", "select", "emails", "2024 sales", "", "num"):
        with ws.create(raw, ["x"]) as w:
            w.add([1])
        names.append(w.name)
    assert names == ["totals", "totals_2", "totals_3", "r_select", "r_emails", "r_2024_sales", "result", "r_num"]


def test_columns_reserved_blank_and_repeated(ws):
    assert W.unique_columns(["Name", "name", "", "_src", "_ROW", " Rate  (USD) "]) == \
        ["Name", "name_2", "column_3", "_src_2", "_ROW_2", "Rate (USD)"]
    with pytest.raises(W.WorkspaceError):
        ws.create("none", [])
    with pytest.raises(W.WorkspaceError):
        ws.create("wide", [f"c{i}" for i in range(W.MAX_COLUMNS + 1)])


def test_a_finished_result_set_cannot_be_written_again(ws):
    w = ws.create("fixed", ["x"])
    w.add([1])
    w.close()
    with pytest.raises(W.WorkspaceError):
        w.add([2])
    with pytest.raises(W.WorkspaceError):
        w.close()
    assert [r.values for r in ws.iter_rows("fixed")] == [[1]]


def test_an_error_while_writing_leaves_nothing_behind(ws):
    with pytest.raises(RuntimeError):
        with ws.create("broken", ["x"]) as w:
            w.add([1])
            raise RuntimeError("tool failed")
    assert ws.info("broken") is None and ws.catalog() == []
    assert ws.conn.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'rs_%'").fetchone()[0] == 0


def test_a_set_left_writing_by_a_dead_process_is_dropped_on_open(session):
    """A crash mid-write: the half-written set is never shown, and the next open drops it (name free again)."""
    code = (
        "import os, sys\n"
        "from pstviewer import workspace as W\n"
        "ws = W.Workspace.open(sys.argv[1], 'chatCRASH1')\n"
        "w = ws.create('half', ['x'])\n"
        "for i in range(5000): w.add([i])\n"
        "w._flush(); ws.conn.execute('COMMIT'); ws.conn.execute('BEGIN IMMEDIATE')\n"
        "os._exit(3)\n")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    assert subprocess.run([sys.executable, "-c", code, str(session)], env=env).returncode == 3
    raw = sqlite3.connect(session / "chats" / "chatCRASH1" / "workspace.db")
    assert raw.execute("SELECT state FROM results").fetchall() == [("writing",)]
    raw.close()
    ws = W.Workspace.open(session, "chatCRASH1")
    assert ws.catalog() == [] and ws.conn.execute("SELECT count(*) FROM results").fetchone()[0] == 0
    with ws.create("half", ["x"]) as w:
        w.add([1])
    assert w.name == "half"
    ws.close()


def test_the_safety_cap_is_reported_never_silent(ws):
    with ws.create("big", ["n"], max_rows=10) as w:
        for i in range(25):
            if not w.add([i]):
                break
    info = ws.info("big")
    assert info.n_rows == 10 and info.state == "truncated" and info.truncated
    assert "safety cap of 10 rows" in info.note
    assert "cut at the safety cap" in ws.catalog_text()


def test_paging_and_streaming_reads(ws):
    with ws.create("seq", ["n", "label"]) as w:
        for i in range(1, 5_001):
            w.add([i, f"row {i}"], src=f"e:{i}")
    page = ws.rows("seq", offset=4_990, limit=50)
    assert page.total == 5_000 and [r.n for r in page.rows] == list(range(4_991, 5_001))
    assert page.rows[-1].values == [5_000, "row 5000"] and page.rows[-1].src == ["e:5000"]
    assert ws.rows("seq", offset=10_000).rows == []
    assert sum(1 for _ in ws.iter_rows("seq", batch=333)) == 5_000
    with pytest.raises(W.WorkspaceError):
        ws.rows("nope")


def test_same_content_same_hash(ws):
    for name in ("one", "two"):
        with ws.create(name, ["a", "b"]) as w:
            w.add(["x", 1], src="e:1")
    with ws.create("three", ["a", "b"]) as w:
        w.add(["x", 2], src="e:1")
    h = {i.name: i.content_hash for i in ws.catalog()}
    assert h["one"] == h["two"] != h["three"]


def test_values_are_stored_as_sqlite_can_keep_them(ws):
    with ws.create("kinds", ["v"]) as w:
        for x in (True, 2 ** 70, {"a": 1}, [1, 2], b"\x00\x01", 1.5, None, "text"):
            w.add([x])
    assert [r.values[0] for r in ws.iter_rows("kinds")] == [1, str(2 ** 70), '{"a": 1}', "[1, 2]", b"\x00\x01", 1.5,
                                                             None, "text"]


# ---------------------------------------------------------------------------------------------- provenance
@pytest.mark.parametrize("value, refs, bad", [
    (12, ["e:12"], 0), ("12", ["e:12"], 0), ("e:12", ["e:12"], 0), (f"f:{HEX_A}", [f"f:{HEX_A}"], 0),
    (f"s:{HEX_A}:1:0:12", [f"s:{HEX_A}:1:0:12"], 0), ('["e:1", "e:2", "e:1"]', ["e:1", "e:2"], 0),
    ('["e:1"],["e:2"]', ["e:1", "e:2"], 0), ("e:1,e:2", ["e:1", "e:2"], 0), ("3, 4", ["e:3", "e:4"], 0),
    ([1, ["e:2", [3]]], ["e:1", "e:2", "e:3"], 0), (None, [], 0), ("", [], 0), ("note:12", [], 1),
    ("hello", [], 1), (-1, [], 1), (1.5, [], 1), (True, [], 1), (f"s:{HEX_A}:x:0:1", [], 1),
])
def test_parse_src(value, refs, bad):
    assert W.parse_src(value) == (refs, bad)


def test_bad_sources_and_cells_are_counted_not_kept(ws):
    with ws.create("noisy", ["a"]) as w:
        w.add(["x"], src="not a ref", cells={"a": {"flag": "made_up"}, "zzz": {"flag": "ok"}, "b": "x"})
        w.add(["y"], src=list(range(W.MAX_ROW_SOURCES + 5)))
    st = ws.info("noisy").stats
    assert st["bad_src"] == 1 and st["bad_cells"] == 3 and st["sources_cut"] == 5
    rows = list(ws.iter_rows("noisy"))
    assert rows[0].src == [] and rows[0].cells == {} and len(rows[1].src) == W.MAX_ROW_SOURCES


def test_source_emails_follow_files_to_every_email_that_carries_them(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.executescript("CREATE TABLE items(id INTEGER PRIMARY KEY, date TEXT);"
                       "CREATE TABLE attachments(item_id INTEGER, blob TEXT);")
    conn.executemany("INSERT INTO items VALUES(?,?)", [(1, "2024-01-01"), (2, "2024-03-01"), (3, "2024-02-01")])
    conn.executemany("INSERT INTO attachments VALUES(?,?)", [(2, HEX_A), (3, HEX_A), (1, HEX_B)])
    assert W.source_emails(conn, [f"s:{HEX_A}:0:0:4", "e:1"]) == [2, 3, 1]
    assert W.source_emails(conn, [f"f:{HEX_B}"]) == [1] and W.source_emails(conn, []) == []


# ---------------------------------------------------------------------------------------------- for the AI and files
def test_catalog_text_is_compact_and_bounded(ws):
    for i in range(60):
        with ws.create(f"result {i}", ["Client", "Amount"], title=f"Step {i}", parents=["orders"]) as w:
            w.add(["Northwind", i])
    text = ws.catalog_text(max_chars=1_500)
    assert len(text) <= 1_700 and text.splitlines()[1].startswith("- result_59 — Step 59: 1 rows")
    assert "older results not listed" in text and "from orders" in text


def test_a_result_set_is_a_table_source_for_make_file(ws):
    with ws.create("team", ["Name", "Client"], title="People and clients") as w:
        w.add(["Kavya Raghunathan", "Northwind"], src="e:4")
        w.add(["Ravi Kumar", "Contoso"], src=["e:5", "e:6"])
    src = ws.source("team", describe=lambda refs: f"{len(refs)} sources")
    assert src.columns == ["Name", "Client"] and src.title == "People and clients" and len(src) == 2
    assert list(src.rows()) == list(src.rows()) == [["Kavya Raghunathan", "Northwind"], ["Ravi Kumar", "Contoso"]]
    assert [p for _, p in src.rows_with_source()] == ["1 sources", "2 sources"]
    assert [p for _, p in ws.source("team").rows_with_source()] == ["e:4", "e:5; e:6"]


def test_chat_a_never_sees_chat_b(session):
    a = W.Workspace.open(session, "chatAAAA01")
    b = W.Workspace.open(session, "chatBBBB02")
    with a.create("secret", ["x"]) as w:
        w.add(["Fabrikam"])
    assert b.info("secret") is None and b.catalog() == []
    with pytest.raises(W.WorkspaceError):
        b.rows("secret")
    a.close()
    b.close()


def test_logs_carry_counts_and_ids_only(ws, caplog):
    caplog.set_level("INFO", logger="pstviewer.workspace")
    with ws.create("private", ["name"]) as w:
        w.add(["Rhea Castellan"], src="e:1")
    assert "Rhea" not in caplog.text and "private" not in caplog.text
    assert json.dumps(ws.info("private").as_dict())


def test_one_writer_at_a_time_per_workspace(ws):
    first = ws.create("alpha", ["x"])
    with pytest.raises(W.WorkspaceError):
        ws.create("beta", ["x"])
    first.add([1])
    first.close()
    with ws.create("beta", ["x"]) as w:
        w.add([2])
    assert [i.name for i in ws.catalog()] == ["alpha", "beta"]


# ---------------------------------------------------------------------------------------------- verifier fixes
def test_deleting_the_first_of_an_old_chain_keeps_the_chats_workspace(session):
    """F8: asks made before the "chat" key walk their chain. Deleting the chain's first ask must not move the chat
    to the next ask (that would drop the workspace its follow-ups still use)."""
    import shutil
    _ask(session, "oldAAAA01")
    _ask(session, "oldBBBB02", earlier="oldAAAA01")
    c = _ask(session, "oldCCCC03", earlier="oldBBBB02")
    ws = W.Workspace.for_ask(c)
    assert ws.chat_id == "oldAAAA01"
    with ws.create("totals", ["n"]) as w:
        w.add([1])
    ws.close()
    shutil.rmtree(session / "asks" / "oldAAAA01")
    assert W.chat_of(c) == "oldAAAA01"
    assert not W.remove_chat_if_unused(session, "oldAAAA01")
    again = W.Workspace.for_ask(c, create=False)
    assert again is not None and [i.name for i in again.catalog()] == ["totals"]
    again.close()
    assert W.chat_for_new(session / "asks", "oldDDDD04", "oldCCCC03") == "oldAAAA01"


@pytest.mark.parametrize("asked", ["json_each", "json_tree", "items", "fts", "pragma_table_info", "sheet_cells",
                                   "generate_series", "rs_1", "results", "att_text", "sqlite_master"])
def test_a_result_cannot_take_a_name_that_would_hide_something(ws, asked):
    """F4: a result's view named json_each would hide the function sheet_cells is built on for the whole chat."""
    with ws.create(asked, ["x"]) as w:
        w.add([1])
    assert ws.catalog()[-1].name == "r_" + asked and W.reserved_name(asked)


def test_long_lineage_stays_valid_json_with_tool_and_ask(ws):
    """F5: made_by was cut as JSON text, leaving invalid JSON that read back as {}."""
    with ws.create("spec", ["x"], made_by={"tool": "collect", "args": {"spec": "k" * 150_000, "n": 3}},
                   ask="askAAAA01") as w:
        w.add([1])
    made = ws.info("spec").made_by
    assert made["tool"] == "collect" and made["ask"] == "askAAAA01"
    assert made["args"]["_truncated"] is True and made["args"]["_chars"] > 150_000
    assert made["args"]["spec"].startswith("kkk") and len(made["args"]["spec"]) <= W.MAX_ARG_TEXT + 1
    assert "made by collect" in ws.catalog_text()


def test_distinct_counts_keep_minus_one_and_minus_two_apart(ws):
    """F7: hash(-1) == hash(-2) in CPython, so counting hashes merged them."""
    with ws.create("neg", ["v", "t"]) as w:
        for x in (-1, -2, -1, 1, 1.0):
            w.add([x, str(x)])
    cols = ws.info("neg").stats["columns"]
    assert cols["v"]["distinct"] == 3 and cols["t"]["distinct"] == 4      # 1 == 1.0 as numbers, not as text


def test_a_wide_result_counts_distinct_values_within_one_budget(ws):
    """F7: 10,001 kept values per column made a 400-column result cost hundreds of MB; now all columns together
    keep at most about DISTINCT_BUDGET values."""
    assert W.distinct_cap(1) == W.DISTINCT_CAP and W.distinct_cap(400) == W.DISTINCT_MIN
    with ws.create("wide", [f"c{i}" for i in range(400)]) as w:
        for r in range(W.DISTINCT_MIN + 100):
            w.add([r * 1000 + i if i % 2 else f"text {r} {i}" for i in range(400)])
            kept = sum(len(st.distinct) + len(st.hashes) for st in w._stats)
            assert kept <= 400 * (W.DISTINCT_MIN + 1)
    cols = ws.info("wide").stats["columns"]
    assert cols["c7"]["distinct"] == cols["c8"]["distinct"] == f"{W.DISTINCT_MIN:,}+"
    assert cols["c7"]["filled"] == W.DISTINCT_MIN + 100


# ---------------------------------------------------------------------------------------------- verifier fixes, round 2
def test_the_content_hash_covers_the_column_names(ws):
    """V4: a(amount, qty) and b(qty, amount) holding [10, 1] had one hash, so a calculation reused by input hash
    would take one for the other."""
    for name, cols in (("a", ["amount", "qty"]), ("b", ["qty", "amount"]), ("c", ["amount", "qty"])):
        with ws.create(name, cols) as w:
            w.add([10, 1], src="e:1")
    h = {i.name: i.content_hash for i in ws.catalog()}
    assert h["a"] != h["b"] and h["a"] == h["c"]


def test_wide_values_hash_by_content_whatever_the_path(ws):
    """Rows past HASH_BY_REPR are hashed value by value (no repr of megabytes); still one hash per content."""
    big = b"\x01" * (W.HASH_BY_REPR + 10)
    for name in ("w1", "w2"):
        with ws.create(name, ["k", "blob"]) as w:
            w.add([1, big], src="e:1")
            w.add([2, "small"])
    with ws.create("w3", ["k", "blob"]) as w:
        w.add([1, big + b"\x02"], src="e:1")
        w.add([2, "small"])
    h = {i.name: i.content_hash for i in ws.catalog()}
    assert h["w1"] == h["w2"] != h["w3"]


def test_values_past_the_last_column_are_counted_and_said(ws):
    """V5: add([1, 2, 3]) to a one-column set kept [1] and said nothing (collect and python write through add())."""
    with ws.create("narrow", ["x"]) as w:
        w.add([1, 2, 3])
        w.add([4, None, ""])                     # trailing empty values lose nothing: not counted
        w.add([5])
    info = ws.info("narrow")
    assert [r.values for r in ws.iter_rows("narrow")] == [[1], [4], [5]]
    assert info.stats["rows_too_wide"] == 1 and info.stats["values_cut"] == 2
    assert "1 rows had more values than the 1 columns; 2 values past the last column were not kept." in info.note


def test_cell_evidence_keeps_a_fingerprint_of_its_value_that_readers_never_see(ws):
    with ws.create("contacts_found", ["name", "phone"]) as w:
        w.add(["Ravi Kumar", "(214) 555-0142"], cells={"phone": {"src": "e:1", "flag": "ok", "h": "forged"}})
    stored = json.loads(ws.conn.execute(f"SELECT _cells FROM {ws.info('contacts_found').table}").fetchone()[0])
    assert stored["phone"]["h"] == W.value_hash("(214) 555-0142") != "forged"
    assert next(ws.iter_rows("contacts_found")).cells == {"phone": {"src": ["e:1"], "flag": "ok"}}
    assert W.value_hash(None) == W.value_hash("") and W.value_hash(10) == W.value_hash(10.0) != W.value_hash("10")


def test_a_chat_cannot_take_more_than_its_storage_budget(ws, monkeypatch):
    """V9: each result was capped, but not their sum: a chat (or the chats of one upload) could fill the disk that
    other sessions share."""
    monkeypatch.setattr(W, "MAX_CHAT_BYTES", W._tree_bytes(ws.dir) + 3_000_000)
    with ws.create("blobs_one", ["blob"]) as w:
        for _ in range(10):
            w.add([b"\x00" * 1_000_000])
    info = ws.info("blobs_one")
    assert info.state == "truncated" and info.n_rows < 10
    assert info.note.startswith("Stopped at this chat's storage budget for saved results")
    ws.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    monkeypatch.setattr(W, "MAX_CHAT_BYTES", W._tree_bytes(ws.dir))
    with pytest.raises(W.WorkspaceError, match="storage budget"):
        ws.create("second", ["x"])
    assert [i.name for i in ws.catalog()] == ["blobs_one"]


def test_all_chats_of_an_upload_share_one_storage_budget(session, monkeypatch):
    a = W.Workspace.open(session, "chatBUDA01")
    b = W.Workspace.open(session, "chatBUDB02")
    try:
        with a.create("big", ["blob"]) as w:
            w.add([b"\x00" * 2_000_000])
        a.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        monkeypatch.setattr(W, "MAX_SESSION_CHAT_BYTES", W._tree_bytes(session / W.CHATS_DIR) + 10_000)
        assert b.storage_room()[1] == "session"
        with pytest.raises(W.WorkspaceError, match="all chats of this upload"):
            with b.create("more", ["blob"]) as w:
                w.add([b"\x00" * 100_000])
                w.add([b"\x00" * 100_000])
            b.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            b.create("again", ["x"])
        info = b.info("more")
        assert info.state == "truncated" and info.n_rows == 1 and "upload's storage budget" in info.note
    finally:
        a.close()
        b.close()
