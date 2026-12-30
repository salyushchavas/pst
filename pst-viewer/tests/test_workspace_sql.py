"""The read-only SQL tool (stage 2): the dataset views, helpers, provenance through queries, every escape attempt,
time limits, isolation and a 1,000,000-row result saved whole with bounded memory. Made-up mailbox: ws_mailbox.py."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import ws_mailbox as mb
from pstviewer import indexdb
from pstviewer import workspace as W


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    root = tmp_path_factory.mktemp("wsql") / "session"
    built = mb.build(root)
    mb.index(root)
    built["dir"] = root
    return built


@pytest.fixture()
def ws(box):
    chat = "chat" + os.urandom(4).hex()
    w = W.Workspace.open(box["dir"], chat)
    yield w
    w.close()
    shutil.rmtree(box["dir"] / "chats" / chat, ignore_errors=True)


def rows(ws, query, **kw):
    r = W.run_sql(ws, query, **kw)
    assert r.ok, r.error
    return [x.values for x in ws.iter_rows(r.info.name)], r


# ---------------------------------------------------------------------------------------------- views
def test_emails_view(ws):
    got, _ = rows(ws, "SELECT id, day, month, year, sender_email, folder, parent_id, has_attachments, type "
                      "FROM emails ORDER BY id")
    assert [g[0] for g in got] == [1, 2, 3, 4, 5, 6, 8]          # the duplicate copy and the contact card are out
    assert got[0][1:] == ["2024-01-15", "2024-01", 2024, "kavya@northwind.test", "Inbox", None, 1, "mail"]
    assert got[-1][6] == 6                                       # an attached email names the one it is inside
    late, _ = rows(ws, "SELECT day FROM emails WHERE id = 4", tz_min=330)
    utc, _ = rows(ws, "SELECT day FROM emails WHERE id = 4")
    assert late == [["2024-02-29"]] and utc == [["2024-02-28"]]  # the user's own day, not UTC's
    body, _ = rows(ws, "SELECT body FROM emails WHERE id = 5")
    assert body == [[mb.LONG_BODY]]                              # the whole body, from body_full
    conv, _ = rows(ws, "SELECT count(DISTINCT conversation) FROM emails WHERE id IN (1, 2)")
    assert conv == [[1]]


def test_people_attachments_and_files_views(ws, box):
    rec, _ = rows(ws, "SELECT email_id, kind, email FROM recipients WHERE email_id = 2 ORDER BY kind")
    assert rec == [[2, "cc", "ravi@bluepeak.test"], [2, "to", "kavya@northwind.test"]]
    att, r = rows(ws, "SELECT email_id, name, file_id, _src FROM attachments ORDER BY email_id, name")
    v1 = box["blobs"]["v1"]
    assert att[0][:3] == [1, "orders.xlsx", v1] and len(att) == 4
    first = next(ws.iter_rows(r.info.name))
    assert first.src == ["e:1", f"f:{v1}"]                       # an attachment cites its email and its file
    files, _ = rows(ws, "SELECT name, status FROM files ORDER BY name")
    assert files == [["list.csv", "ok"], ["orders.xlsx", "ok"], ["orders_v2.xlsx", "ok"]]
    people, _ = rows(ws, "SELECT email, kind, n_from FROM people ORDER BY email")
    assert people[0] == ["dana@fabrikam.test", "owner", 2] and len(people) == 4
    sent, _ = rows(ws, "SELECT count(*) FROM person_emails WHERE person = 'kavya@northwind.test' AND role = 'from'")
    assert sent == [[2]]
    cards, _ = rows(ws, "SELECT name, company, json_extract(emails, '$[0]'), json_extract(phones, '$.Mobile') "
                        "FROM contacts")
    assert cards == [["Ravi Kumar", "Bluepeak", "ravi@bluepeak.test", "(214) 555-0142"]]
    found, _ = rows(ws, "SELECT e.id FROM email_search s JOIN emails e ON e.id = s.id "
                        "WHERE s.terms MATCH 'shipment OR quote' ORDER BY e.id")
    assert found == [[3], [8]]


def test_spreadsheet_views_and_cells_by_column_name(ws, box):
    v1, v2 = box["blobs"]["v1"], box["blobs"]["v2"]
    tabs, _ = rows(ws, "SELECT file_name, tab, sheet, hidden, n_tables FROM sheets WHERE tab >= 0 "
                       "ORDER BY file_name, tab")
    assert tabs == [["list.csv", 0, "", 0, 1], ["orders.xlsx", 0, "Orders", 0, 2], ["orders.xlsx", 1, "Archive", 1, 1],
                    ["orders_v2.xlsx", 0, "Orders", 0, 1]]
    tables, _ = rows(ws, "SELECT table_id, header FROM sheet_tables WHERE file_id = ? AND tab = 0 ORDER BY table_id"
                         .replace("?", f"'{v1}'"))
    assert tables == [[0, '["Customer","Amount","Date"]'], [1, '["Region","Manager"]']]
    recs, r = rows(ws, "SELECT file_id, cell(cells, header, 'customer') AS customer, "
                       "num(cell(cells, header, 'Amount')) AS amount, iso_date(cell(cells, header, 'DATE')) AS day, _src "
                       "FROM sheet_rows WHERE kind = 'table' AND role IN ('data', 'summary') "
                       "AND cell(cells, header, 'Customer') IS NOT NULL ORDER BY file_id, tab, table_id, row_no")
    by_file = {}
    for f, *vals in recs:
        by_file.setdefault(f, []).append(vals)
    assert by_file[v2] == [["Northwind", 1200.5, "2024-01-15"], ["Contoso", 975, "2024-01-20"],
                           ["Bluepeak", 2000, "2024-03-01"]]
    assert by_file[v1] == [["Northwind", 1200.5, "2024-01-15"], ["Contoso", 950, "2024-01-20"],
                           ["Fabrikam", 300, None]]                 # the hidden sheet's row is there too
    srcs = [x.src for x in ws.iter_rows(r.info.name)]
    assert all(len(s) == 1 and s[0].startswith("s:") for s in srcs)
    assert f"s:{v2}:0:0:4" in [s[0] for s in srcs]                 # file, tab, table, the sheet's own row number
    cells, _ = rows(ws, f"SELECT row_no, col, column_name, value FROM sheet_cells WHERE file_id = '{v1}' AND tab = 0 "
                        "AND table_id = 1 AND role = 'data' ORDER BY row_no, col")
    assert cells == [[6, 1, "Region", "North"], [6, 2, "Manager", "Kavya Raghunathan"], [7, 1, "Region", "South"],
                     [7, 2, "Manager", "Ravi Kumar"]]


def test_a_join_of_sheet_rows_to_the_emails_that_carry_them(ws, box):
    got, r = rows(ws, "SELECT e.id AS email_id, e.day, cell(s.cells, s.header, 'Customer') AS customer, s._src, e._src "
                      "FROM sheet_rows s JOIN attachments a ON a.file_id = s.file_id JOIN emails e ON e.id = a.email_id "
                      "WHERE s.role = 'data' AND cell(s.cells, s.header, 'Customer') = 'Contoso' ORDER BY e.id, s.file_id")
    assert sorted(g[0] for g in got) == [1, 6, 6]                  # v1 is in emails 1 and 6, v2 in email 6
    assert r.provenance == "_src"
    for row in ws.iter_rows(r.info.name):                          # both sides' evidence is kept, merged
        assert row.src[0].startswith("s:") and row.src[1] == f"e:{row.values[0]}"


def test_schema_text_names_only_what_the_index_has(box, tmp_path):
    full = W.schema_text()
    for name in W.DATASET_VIEWS:
        assert f"- {name}:" in full
    assert "num(x)" in full and "src_union(_src)" in full and "_src" in full
    no_index = tmp_path / "bare"
    shutil.copytree(box["dir"], no_index, ignore=shutil.ignore_patterns("index", "chats"))
    with W.Workspace.open(no_index, "chatBARE01") as ws:
        conn, views = W.open_query_connection(ws, W._Guard(time.monotonic() + 5, None))
        conn.close()
        # "items" (every item of any kind: calendar, tasks...) was added by the verifier fixes, round 2 (V8)
        assert views == ["emails", "items", "recipients", "attachments", "email_search", "contacts"]
        r = W.run_sql(ws, "SELECT count(*) FROM files")
        assert not r.ok and "no such table: files" in r.error
        assert W.run_sql(ws, "SELECT count(*) FROM emails").ok      # the conversation falls back to the thread
    old = tmp_path / "v2"
    shutil.copytree(box["dir"], old, ignore=shutil.ignore_patterns("chats"))
    ix = sqlite3.connect(indexdb.db_path(old))
    ix.executescript("DROP TABLE sheet_rows; DROP TABLE sheet_tables; DROP TABLE sheet_tabs; "
                     "UPDATE meta SET value = '2' WHERE key = 'version';")
    ix.close()
    with W.Workspace.open(old, "chatOLD001") as ws:
        conn, views = W.open_query_connection(ws, W._Guard(time.monotonic() + 5, None))
        conn.close()
        assert "files" in views and not any(v.startswith("sheet") for v in views)


# ---------------------------------------------------------------------------------------------- results and lineage
def test_output_is_saved_whole_with_summaries_and_a_masked_preview(ws):
    hide = lambda s: s.replace("Northwind", "[hidden]")
    r = W.run_sql(ws, "SELECT cell(cells, header, 'Customer') AS customer, num(cell(cells, header, 'Amount')) AS amount, "
                      "cell(cells, header, 'Date') AS day, cell(cells, header, 'Amount') AS written, _src "
                      "FROM sheet_rows WHERE role = 'data' AND cell(cells, header, 'Amount') IS NOT NULL",
                  save_as="Amounts", title="Every amount", mask=hide, preview_rows=2)
    assert r.ok and r.info.name == "amounts" and r.info.title == "Every amount" and r.info.n_rows == 6
    assert len(r.preview) == 2 and "Northwind" not in r.text and "[hidden]" in r.text
    assert r.summaries["amount"]["numbers"] == {"n": 6, "min": 300, "max": 2000, "sum": 6626}
    assert r.summaries["day"]["dates"]["min"] == "2024-01-15" and r.summaries["written"]["numbers_as_text"] == 6
    assert "numbers written as text (use num())" in r.text and "First 2 rows:" in r.text
    assert "Row sources kept for 6 of 6 rows" in r.text
    again = W.run_sql(ws, "SELECT 1 AS x", save_as="amounts")
    assert again.info.name == "amounts_2"                          # results are never replaced


def test_saved_results_are_queried_by_name_and_keep_sources_and_lineage(ws):
    first = W.run_sql(ws, "SELECT id, sender_email, month, _src FROM emails", save_as="mail")
    assert first.ok
    by_month = W.run_sql(ws, "SELECT month, count(*) AS n, src_union(_src) AS _src FROM mail GROUP BY month "
                             "ORDER BY month", save_as="by month")
    assert by_month.ok and by_month.info.parents == ["mail"]
    got = list(ws.iter_rows("by_month"))
    assert [g.values for g in got] == [["2024-01", 2], ["2024-02", 2], ["2024-03", 3]]
    assert sorted(got[0].src) == ["e:1", "e:2"] and sorted(got[2].src) == ["e:5", "e:6", "e:8"]
    top = W.run_sql(ws, "SELECT m.month, b.n FROM mail m JOIN by_month b USING (month) WHERE m.id = 1")
    assert top.info.parents == ["mail", "by_month"]
    assert sorted(next(ws.iter_rows(top.info.name)).src) == ["e:1", "e:2"]          # not asked for, and kept
    none = W.run_sql(ws, "SELECT DISTINCT month FROM mail")
    assert "keep no sources" in none.text and next(ws.iter_rows(none.info.name)).src == []
    assert "mail" in ws.catalog_text() and "made by sql" in ws.catalog_text()


def test_id_columns_give_sources_when_there_is_no_src(ws, box):
    r = W.run_sql(ws, "SELECT email_id, name FROM attachments")
    assert r.provenance == "email_id" and next(ws.iter_rows(r.info.name)).src == ["e:1"]
    r = W.run_sql(ws, "SELECT file_id, tab, table_id, row_no FROM sheet_rows WHERE role = 'data' LIMIT 1")
    row = next(ws.iter_rows(r.info.name))
    assert r.provenance == "sheet ids" and row.src == [f"s:{row.values[0]}:{row.values[1]}:{row.values[2]}:"
                                                       f"{row.values[3]}"]
    r = W.run_sql(ws, "SELECT file_id, name FROM files")
    assert r.provenance == "file_id" and next(ws.iter_rows(r.info.name)).src[0].startswith("f:")


def test_cell_evidence_and_flags_pass_through_a_query(ws):
    with ws.create("checked", ["Name", "Phone"]) as w:
        w.add(["Ravi Kumar", "(214) 555-0142"], src="e:3", cells={"Phone": {"flag": "by_name", "src": "e:9"}})
        w.add(["Rhea Castellan", None], src="e:4", cells={"Phone": {"flag": "missing"}})
    r = W.run_sql(ws, "SELECT Name AS name, Phone AS Phone, _src, _cells FROM checked WHERE Name LIKE 'R%'")
    got = list(ws.iter_rows(r.info.name))
    assert got[0].cells == {"Phone": {"src": ["e:9"], "flag": "by_name"}} and got[1].cells == {"Phone": {"flag":
                                                                                                         "missing"}}
    assert r.info.stats["flags"] == {"by_name": 1, "missing": 1}


def test_the_callers_masker_hides_id_numbers(ws):
    from pstviewer.mask import Masker
    m = Masker()
    r = W.run_sql(ws, "SELECT 'SSN: 123-45-6789' AS note", mask=m.mask)
    assert r.ok and "123-45-6789" not in r.text and "123-45-6789" not in str(r.preview)
    assert next(ws.iter_rows(r.info.name)).values == ["SSN: 123-45-6789"]     # the saved data stays exact


# ---------------------------------------------------------------------------------------------- escapes
ESCAPES = [
    ("ATTACH DATABASE '/tmp/x.db' AS x", "Only one SELECT"),
    ("SELECT 1; ATTACH DATABASE '/tmp/x.db' AS x", "one statement"),
    ("DETACH DATABASE mail", "Only one SELECT"),
    ("PRAGMA writable_schema = 1", "Only one SELECT"),
    ("PRAGMA query_only = 0", "Only one SELECT"),
    ("SELECT * FROM pragma_database_list", "PRAGMA is not"),
    ("SELECT * FROM pragma_table_info('emails')", "PRAGMA is not"),
    ("WITH x AS (SELECT 1) INSERT INTO ws.results(name) VALUES ('x')", "writing is not"),
    ("WITH x AS (SELECT 1) UPDATE ws.results SET name = 'x'", "writing is not"),
    ("WITH x AS (SELECT 1) DELETE FROM mail.items", "writing is not"),
    ("INSERT INTO mail.items(id) VALUES (999)", "Only one SELECT"),
    ("CREATE TEMP TABLE t(x)", "Only one SELECT"),
    ("CREATE TEMP VIEW v AS SELECT 1", "Only one SELECT"),
    ("DROP VIEW emails", "Only one SELECT"),
    ("SELECT load_extension('/tmp/evil')", "load_extension"),
    ("BEGIN", "Only one SELECT"),
    ("SAVEPOINT a", "Only one SELECT"),
    ("VACUUM INTO '/tmp/copy.db'", "Only one SELECT"),
    ("SELECT readfile('/etc/passwd')", "no such function"),
    ("SELECT writefile('/tmp/x', 'y')", "no such function"),
    ("SELECT * FROM sqlite_dbpage", ("no such table", "sqlite_dbpage.pgno is prohibited")),    # Debian's SQLite has this table: refused
    ("SELECT fts3_tokenizer('simple')", "fts3_tokenizer"),
    ("SELECT zeroblob(100000000)", "grew past"),
    ("SELECT 1 WHERE 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab' REGEXP '(a+)+$'", "repeats inside repeats"),
    ("", "empty"),
    ("SELECT 1 AS _src", "reserved columns"),
    ("-- only a comment", "Only one SELECT"),
    ("SELECT 1 /* a */ ; /* b */ DELETE FROM mail.items", "one statement"),
    ("SELECT 'x\x00'", "NUL"),
]


@pytest.mark.parametrize("query, says", ESCAPES)
def test_every_escape_is_refused_and_nothing_changes(box, ws, query, says):
    def digest(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    sources = [box["dir"] / "mail.db", indexdb.db_path(box["dir"])]
    before = [digest(p) for p in sources]
    listing = sorted(p.name for p in box["dir"].iterdir())
    outside = [Path(x).exists() for x in ("/tmp/x.db", "/tmp/copy.db", "/tmp/x")]
    r = W.run_sql(ws, query, seconds=5)
    assert not r.ok and any(s in r.error for s in ((says,) if isinstance(says, str) else says)), r.error
    assert [digest(p) for p in sources] == before
    assert sorted(p.name for p in box["dir"].iterdir()) == listing
    assert ws.catalog() == []
    assert [Path(x).exists() for x in ("/tmp/x.db", "/tmp/copy.db", "/tmp/x")] == outside   # nothing made outside


def test_the_query_cannot_write_even_through_the_workspace_it_reads(ws):
    with ws.create("keep", ["x"]) as w:
        w.add([1])
    for q in ("WITH a AS (SELECT 1) DELETE FROM keep", "WITH a AS (SELECT 1) UPDATE ws.rs_1 SET x = 2",
              "WITH a AS (SELECT 1) INSERT INTO keep(x) VALUES (2)"):
        assert not W.run_sql(ws, q).ok
    assert [r.values for r in ws.iter_rows("keep")] == [[1]]


@pytest.mark.parametrize("query", [
    "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r) SELECT x FROM r",
    "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r) SELECT count(*) FROM r",
    "SELECT count(*) FROM sheet_cells a, sheet_cells b, sheet_cells c, sheet_cells d, sheet_cells e, sheet_cells f",
    "SELECT a.value || b.value FROM sheet_cells a, sheet_cells b, sheet_cells c, sheet_cells d, sheet_cells e "
    "ORDER BY 1",
])
def test_bombs_stop_at_the_time_limit_and_save_nothing(ws, query):
    t = time.monotonic()
    r = W.run_sql(ws, query, seconds=1.0)
    took = time.monotonic() - t
    assert not r.ok and "time limit (1 s)" in r.error and "nothing was saved" in r.error
    assert took < 15 and ws.catalog() == []
    assert ws.conn.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'rs_%'").fetchone()[0] == 0


def test_stop_is_obeyed(ws):
    calls = []
    r = W.run_sql(ws, "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r) SELECT count(*) FROM r",
                  seconds=60, should_stop=lambda: calls.append(1) or len(calls) > 3)
    assert not r.ok and "stopped" in r.error and ws.catalog() == []


def test_the_safety_cap_is_reported(ws):
    r = W.run_sql(ws, "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 100) SELECT x FROM r",
                  max_rows=40)
    assert r.ok and r.capped and r.info.n_rows == 40 and r.info.state == "truncated"
    assert "WARNING: Stopped at the safety cap of 40 rows" in r.text


def test_chat_b_cannot_read_chat_a(box):
    a = W.Workspace.open(box["dir"], "chatISOA01")
    b = W.Workspace.open(box["dir"], "chatISOB02")
    try:
        assert W.run_sql(a, "SELECT 'Fabrikam' AS secret_name", save_as="secret").ok
        tbl = a.info("secret").table
        for q in ("SELECT * FROM secret", f"SELECT * FROM ws.{tbl}", f"SELECT * FROM {tbl}"):
            r = W.run_sql(b, q)
            assert not r.ok and "no such table" in r.error
        assert b.catalog() == []
    finally:
        a.close()
        b.close()
        for c in ("chatISOA01", "chatISOB02"):
            shutil.rmtree(box["dir"] / "chats" / c, ignore_errors=True)


def test_only_this_sessions_databases_are_attached(ws, box):
    guard = W._Guard(time.monotonic() + 5, None)
    conn, _ = W.open_query_connection(ws, guard)
    try:
        guard.armed = False                  # look behind the authorizer: what is attached, and how
        dbs = {r[1]: r[2] for r in conn.execute("PRAGMA database_list")}
        assert set(dbs) == {"main", "temp", "mail", "ix", "ws"}
        root = str(box["dir"].resolve())
        assert all(path.startswith(root) for name, path in dbs.items() if name in ("mail", "ix", "ws"))
        for name in ("mail", "ix", "ws"):
            with pytest.raises(sqlite3.OperationalError):
                conn.execute(f"CREATE TABLE {name}.t(x)")         # read-only even with the checks off
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("ATTACH DATABASE ':memory:' AS extra")    # no room for one more database
    finally:
        conn.close()


# ---------------------------------------------------------------------------------------------- size
@pytest.mark.skipif(sys.platform == "win32", reason="memory is measured another way there")
def test_a_million_rows_are_saved_whole_with_bounded_memory(box):
    """The whole output is kept (no row cap but the safety cap) while memory stays flat: rows stream to disk."""
    code = textwrap.dedent(f"""
        import resource, sys
        from pstviewer import workspace as W
        ws = W.Workspace.open({str(box['dir'])!r}, "chatMILL01")
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        r = W.run_sql(ws, "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 1000000) "
                          "SELECT x, 'row ' || x AS label, x * 0.5 AS half, 'e:' || (x % 7 + 1) AS _src FROM r",
                      seconds=600, save_as="million")
        after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        scale = 1 if sys.platform == "darwin" else 1024              # bytes on macOS, KiB on Linux
        print(r.ok, r.info.n_rows if r.ok else r.error, (after - before) * scale // 1_000_000)
    """)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=900)
    ok, n, grew_mb = out.stdout.split()
    assert ok == "True" and n == "1000000", out.stdout + out.stderr
    assert int(grew_mb) < 150, f"memory grew by {grew_mb} MB"
    with W.Workspace.open(box["dir"], "chatMILL01") as ws:
        info = ws.info("million")
        assert info.n_rows == 1_000_000 and info.state == "ok"
        assert info.stats["columns"]["x"]["numbers"] == {"n": 1_000_000, "min": 1, "max": 1_000_000,
                                                         "sum": 500_000_500_000}
        assert info.stats["rows_with_src"] == 1_000_000
        last = ws.rows("million", offset=999_998, limit=5).rows
        assert [(r.n, r.values, r.src) for r in last] == [(999_999, [999_999, "row 999999", 499_999.5], ["e:1"]),
                                                          (1_000_000, [1_000_000, "row 1000000", 500_000.0], ["e:2"])]
    shutil.rmtree(box["dir"] / "chats" / "chatMILL01", ignore_errors=True)


def test_a_join_of_two_results_keeps_both_cells(ws):
    with ws.create("left_side", ["k", "a"]) as w:
        w.add([1, "x"], src="e:1", cells={"a": {"flag": "by_name"}})
    with ws.create("right_side", ["k", "b"]) as w:
        w.add([1, "y"], src="e:2", cells={"b": {"flag": "conflict", "also": ["z"]}})
    r = W.run_sql(ws, "SELECT l.k, l.a, r.b, l._src, r._src, l._cells, r._cells FROM left_side l JOIN right_side r USING (k)")
    row = next(ws.iter_rows(r.info.name))
    assert row.src == ["e:1", "e:2"]
    assert row.cells == {"a": {"flag": "by_name"}, "b": {"flag": "conflict", "also": ["z"]}}


def test_schema_text_of_a_workspace(ws):
    text = ws.schema_text()
    assert "- sheet_rows:" in text and "- emails:" in text and "cell(cells, header, 'Column')" in text
    assert len(text) < 7_800           # with the worked examples (workspace.SQL_EXAMPLES) and the tables of PDF files


def test_a_query_cannot_fill_the_disk(ws):
    """Big values over many rows stop at the size cap (reported), long before the disk fills."""
    r = W.run_sql(ws, "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 1000) "
                      "SELECT x, randomblob(1000000) AS junk FROM r", max_bytes=5_000_000, seconds=60)
    assert r.ok and r.capped and r.info.state == "truncated" and r.info.n_rows <= 6
    assert "safety cap of 4 MB of data" in r.text


# ---------------------------------------------------------------------------------------------- verifier fixes
SLOW_REGEX = "SELECT regexp('a*a*a*a*c', printf('%.*c', 400, 'a')) AS hit"     # allowed, but about n**5 steps


def test_a_slow_regular_expression_stops_at_the_time_limit(ws):
    """F1: a pattern the checks allow still ran far past the query's limit (re cannot be interrupted from SQLite)."""
    t = time.monotonic()
    r = W.run_sql(ws, SLOW_REGEX, seconds=1)
    assert not r.ok and "time limit (1 s)" in r.error and time.monotonic() - t < 4
    assert ws.catalog() == []


def test_a_slow_regular_expression_stops_at_the_time_limit_off_the_main_thread(ws):
    import threading
    out: dict = {}

    def run():
        t = time.monotonic()
        out["r"] = W.run_sql(ws, SLOW_REGEX, seconds=1)
        out["took"] = time.monotonic() - t
    th = threading.Thread(target=run)
    th.start()
    th.join(60)
    assert not th.is_alive()
    assert not out["r"].ok and "time limit (1 s)" in out["r"].error and out["took"] < 15


@pytest.mark.parametrize("pattern", [r"^(\w+\s?){1,10}:", "^((a|aa){0,10}){0,10}c"])
def test_exponential_patterns_are_refused_in_sql(ws, pattern):
    r = W.run_sql(ws, f"SELECT regexp('{pattern}', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab') AS hit")
    assert not r.ok and "repeats inside repeats" in r.error


def test_sources_src_union_cannot_keep_are_reported(ws, monkeypatch):
    """F2: src_union() cut past MAX_ROW_SOURCES silently (the group_concat path reported the same cut)."""
    monkeypatch.setattr(W, "MAX_ROW_SOURCES", 100)
    W.run_sql(ws, "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 150) "
                  "SELECT i AS v, 'e:' || i AS _src FROM n", save_as="many")
    r = W.run_sql(ws, "SELECT count(*) AS n, src_union(_src) AS _src FROM many", save_as="grouped")
    assert r.ok and r.info.stats["sources_cut"] == 50
    assert "WARNING: 50 sources past 100 per row were not kept" in r.text
    assert len(next(ws.iter_rows("grouped")).src) == 100


def _payees(ws):
    with ws.create("payees", ["name", "amount"], made_by={"tool": "collect"}) as w:
        w.add(["Ravi Kumar", 1200], src="e:1", cells={"amount": {"src": ["e:1"], "flag": "conflict", "also": [1250]}})
        w.add(["Rhea Castellan", 900], src="e:3", cells={"amount": {"src": ["e:3"], "flag": "by_name"}})


def test_cell_evidence_follows_a_renamed_column(ws):
    """F3: renaming a column (the most common SQL change) dropped its per-cell evidence and flags silently."""
    _payees(ws)
    r = W.run_sql(ws, 'SELECT name, p.amount AS "Amount (USD)", _src, _cells FROM payees p')
    got = [x.cells for x in ws.iter_rows(r.info.name)]
    assert got == [{"Amount (USD)": {"src": ["e:1"], "flag": "conflict", "also": [1250]}},
                   {"Amount (USD)": {"src": ["e:3"], "flag": "by_name"}}]
    assert r.info.stats["flags"] == {"by_name": 1, "conflict": 1}
    assert "Per-cell evidence kept for 2 cells (flags: by_name 1, conflict 1)." in r.text


def test_cell_evidence_a_query_drops_is_said(ws):
    _payees(ws)
    r = W.run_sql(ws, "SELECT name, amount * 2 AS doubled, _src, _cells FROM payees")
    st = r.info.stats
    assert st["cells_dropped"] == 2 and st["cells_dropped_flags"] == {"by_name": 1, "conflict": 1}
    assert st["cells_dropped_columns"] == ["amount"]
    assert "WARNING: per-cell evidence of 2 cells was not kept" in r.text and "conflict 1" in r.text


def test_a_join_of_two_results_with_the_same_columns_keeps_both_sets_of_cells(ws):
    """F3: the second result's amount becomes amount_2; its cells must follow it, not be discarded."""
    _payees(ws)
    with ws.create("payees_b", ["name", "amount"]) as w:
        w.add(["Ravi Kumar", 1250], src="e:5", cells={"amount": {"src": ["e:5"], "flag": "unverified"}})
    r = W.run_sql(ws, "SELECT a.*, b.* FROM payees a JOIN payees_b b ON a.name = b.name")
    row = next(ws.iter_rows(r.info.name))
    assert r.info.columns == ["name", "amount", "name_2", "amount_2"]
    assert row.cells == {"amount": {"src": ["e:1"], "flag": "conflict", "also": [1250]},
                         "amount_2": {"src": ["e:5"], "flag": "unverified"}}
    assert row.src == ["e:1", "e:5"] and "cells_dropped" not in r.info.stats


def test_sheet_cells_still_work_after_a_result_named_like_a_function(ws):
    """F4: a result named json_each hid SQLite's json_each for every later query of the chat."""
    with ws.create("json_each", ["x"]) as w:
        w.add([1])
    assert W.run_sql(ws, "SELECT count(*) AS n FROM sheet_cells").ok
    got, _ = rows(ws, "SELECT count(*) FROM json_each('[1,2]')")
    assert got == [[2]]
    got, _ = rows(ws, "SELECT x FROM r_json_each")
    assert got == [[1]]


def test_the_whole_query_is_kept_as_lineage(ws):
    """F5: only the first 4,000 characters were kept; the calculation log needs the query whole."""
    query = "SELECT 1 AS x -- " + "a long note " * 500
    r = W.run_sql(ws, query)
    assert r.ok and len(query) > 4_000 and r.info.made_by["args"]["query"] == query


def test_workspace_refusals_are_returned_not_raised(ws):
    """F6: too many columns, or another writer of this Workspace open, raised WorkspaceError."""
    r = W.run_sql(ws, "SELECT " + ", ".join(f"{i} AS c{i}" for i in range(W.MAX_COLUMNS + 1)))
    assert not r.ok and "at most 400 columns" in r.error
    w = ws.create("open_writer", ["x"])
    try:
        r = W.run_sql(ws, "SELECT 1 AS x")
        assert not r.ok and "being written" in r.error
    finally:
        w.abort()


def test_the_schema_text_steers_away_from_correlated_subqueries(ws):
    """F10: NOT EXISTS (... WHERE a.file_id = s.file_id) rescans the attachments view per row (minutes on a real
    mailbox) where a JOIN takes under a second."""
    assert "correlated subquer" in ws.schema_text() and "JOIN" in ws.schema_text()


# ---------------------------------------------------------------------------------------------- verifier fixes, round 2
def _run_measured(box, chat: str, body: str, timeout: int = 600) -> list[str]:
    """Run code in a fresh process (peak RSS is per process) and return what it printed, split."""
    code = textwrap.dedent(f"""
        import resource, sys, time
        from pstviewer import workspace as W
        ws = W.Workspace.open({str(box['dir'])!r}, {chat!r})
        scale = 1 if sys.platform == "darwin" else 1024              # bytes on macOS, KiB on Linux
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        t = time.monotonic()
    """) + textwrap.dedent(body) + textwrap.dedent("""
        grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) * scale // 1_000_000
        print(r.ok, round(time.monotonic() - t, 2), grew, (r.info.n_rows if r.ok else r.error).__repr__())
    """)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    try:
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=timeout)
    finally:
        shutil.rmtree(box["dir"] / "chats" / chat, ignore_errors=True)
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout.strip().split(maxsplit=3)


def test_the_email_body_helper_cannot_be_called_by_a_query(ws):
    """V1: ws_body() inflated any blob a query built (unhex/replace can make a 16 MB stream that inflates to 16 GB)
    before SQLite's length limit could look at the output: 200 MiB inflated grew memory by 606 MB."""
    for q in ("SELECT ws_body('', x'789c030000000001') AS b", "SELECT length(ws_body(body, NULL)) AS n FROM emails"):
        r = W.run_sql(ws, q)
        assert not r.ok and "no such function: ws_body" in r.error
    names = rows(ws, "SELECT group_concat(sql) FROM sqlite_temp_master WHERE name = 'emails'")[0][0][0]
    hidden = re.search(r"(ws_body_[0-9a-f]{16})\(", names).group(1)
    r = W.run_sql(ws, f"SELECT {hidden}('', x'789c030000000001') AS b")    # a name seen once is gone the next time
    assert not r.ok and "no such function" in r.error
    got, _ = rows(ws, "SELECT body FROM emails WHERE id = 5")
    assert got == [[mb.LONG_BODY]]                                           # the views still read whole bodies


def test_the_email_body_helper_inflates_within_the_length_limit(monkeypatch):
    import zlib
    monkeypatch.setattr(W, "MAX_VALUE_BYTES", 1_000_000)
    assert W._body("short", zlib.compress(b"x" * 1_000_000)) == "x" * 1_000_000
    bomb = zlib.compress(b"\x00" * 50_000_000)                      # 49 KB of input
    t = time.process_time()
    with pytest.raises(W._ValueTooBig):
        W._body("short", bomb)                                        # stops after the first 1 MB
    assert time.process_time() - t < 0.5
    assert W._body("plain text", b"not zlib") == "plain text"


@pytest.mark.skipif(sys.platform == "win32", reason="memory is measured another way there")
def test_wide_rows_stop_at_the_time_limit_with_bounded_memory(box):
    """V2: fetches and the writer's buffer were 2,000 rows whatever their size, and the deadline was checked once a
    batch: 60 rows of 8 MB with a 2 s limit ran 21 s and grew memory by 2,400 MB.
    (240 rows here: a fast computer writes the 60 within the limit.)"""
    ok, took, grew, said = _run_measured(box, "chatWIDE01", """
        r = W.run_sql(ws, "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 240) "
                          "SELECT x, zeroblob(8000000) AS big FROM r", seconds=1)
    """)
    assert ok == "False" and "time limit (1 s)" in said, said
    assert float(took) < 6 and int(grew) < 400, (took, grew)


@pytest.mark.skipif(sys.platform == "win32", reason="memory is measured another way there")
def test_wide_rows_are_saved_whole_with_bounded_memory(box):
    ok, took, grew, said = _run_measured(box, "chatWIDE02", """
        r = W.run_sql(ws, "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 30) "
                          "SELECT x, zeroblob(8000000) AS big, printf('%.*c', 1000000, 'x') AS t FROM r",
                      seconds=600)
        assert ws.info(r.info.name).stats["columns"]["big"]["filled"] == 30
    """)
    assert ok == "True" and said == "30", said
    assert int(grew) < 400, grew


def test_long_text_rows_stop_at_the_time_limit(ws):
    """V2: 200 rows of 1,000,000 characters with a 1 s limit took 4.3 s (per-row work was never timed)."""
    t = time.monotonic()
    r = W.run_sql(ws, "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 400) "
                      "SELECT x, printf('%.*c', 1000000, 'x') AS t FROM r", seconds=1)
    assert not r.ok and "time limit (1 s)" in r.error and time.monotonic() - t < 4
    assert ws.catalog() == []


@pytest.mark.skipif(sys.platform == "win32", reason="memory is measured another way there")
def test_a_row_too_big_for_memory_fails_clearly(box):
    """One row of many 30 MB values is built whole by SQLite before any check of ours runs: SQLite's heap limit
    stops it (here lowered to 200 MB in a fresh process; the limit is process-wide and can only be lowered)."""
    ok, took, grew, said = _run_measured(box, "chatHEAP01", """
        W.MAX_SQLITE_HEAP = W.QUERY_HEAP = 200 * 1024 ** 2
        r = W.run_sql(ws, "SELECT " + ", ".join(f"randomblob(30000000) AS c{i}" for i in range(12)), seconds=60)
        assert ws.catalog() == []
    """)
    assert ok == "False" and "more memory than one query may use (about 200 MB)" in said, said
    assert int(grew) < 450, grew


def test_sqlite_s_heap_is_one_budget_for_the_process_so_queries_take_turns(ws, monkeypatch):
    """SEC-5: SQLite's hard heap limit is process-wide: every user's queries share it. It is set once, sized for
    SQL_SLOTS queries at a time, and a query waits for one of those places (within its own time limit) instead of
    squeezing the others out."""
    import threading
    assert W.MAX_SQLITE_HEAP >= W.SQL_SLOTS * W.QUERY_HEAP
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(W, "_SQL_SLOTS", slots)
    assert slots.acquire(timeout=1)          # another user's query holds the only place
    try:
        r = W.run_sql(ws, "SELECT 1 AS x", seconds=0.6)
        assert not r.ok and "other queries were running" in r.error
        assert ws.catalog() == []
    finally:
        slots.release()
    r = W.run_sql(ws, "SELECT 1 AS x", seconds=5)
    assert r.ok, r.error
    c = sqlite3.connect(":memory:")
    assert c.execute("PRAGMA hard_heap_limit").fetchone()[0] == W.MAX_SQLITE_HEAP
    c.close()


def _contacts_found(ws):
    with ws.create("contacts_found", ["name", "phone", "email"], made_by={"tool": "collect"}) as w:
        w.add(["Ravi Kumar", "(214) 555-0142", None], src="e:1",
              cells={"phone": {"src": ["e:1"], "flag": "ok"}, "email": {"flag": "missing"}})
        w.add(["Rhea Castellan", None, "rhea@contoso.test"], src="e:4",
              cells={"phone": {"flag": "missing"}, "email": {"src": ["e:4"], "flag": "ok"}})


def test_cell_evidence_follows_values_through_swapped_names(ws):
    """V3: evidence went to the output column with the source column's NAME: with `email AS phone, phone AS email`
    Ravi's email column held his phone number but said 'missing', and his empty phone column claimed e:1."""
    _contacts_found(ws)
    r = W.run_sql(ws, "SELECT name, email AS phone, phone AS email, _src, _cells FROM contacts_found")
    ravi, rhea = list(ws.iter_rows(r.info.name))
    assert ravi.values == ["Ravi Kumar", None, "(214) 555-0142"]
    assert ravi.cells == {"email": {"src": ["e:1"], "flag": "ok"}, "phone": {"flag": "missing"}}
    assert rhea.cells == {"phone": {"src": ["e:4"], "flag": "ok"}, "email": {"flag": "missing"}}
    assert "cells_dropped" not in r.info.stats


def test_cell_evidence_is_not_kept_on_a_value_from_elsewhere(ws):
    """V3: coalesce() from another table and a literal named like the source column kept the source's evidence."""
    _contacts_found(ws)
    r = W.run_sql(ws, "SELECT c.name, coalesce(c.email, p.email) AS email, c._src, c._cells FROM contacts_found c "
                      "LEFT JOIN people p ON name_key(p.name) = name_key(c.name)")
    ravi, rhea = list(ws.iter_rows(r.info.name))
    assert ravi.values == ["Ravi Kumar", "ravi@bluepeak.test"] and ravi.cells == {}     # filled from people
    assert rhea.cells == {"email": {"src": ["e:4"], "flag": "ok"}}                       # her own value: kept
    st = r.info.stats
    assert st["cells_dropped"] == 3 and st["cells_dropped_flags"] == {"missing": 2, "ok": 1}
    r = W.run_sql(ws, "SELECT name, 'unknown' AS phone, _src, _cells FROM contacts_found")
    ravi, rhea = list(ws.iter_rows(r.info.name))
    assert ravi.cells == {} and rhea.cells == {}
    assert r.info.stats["cells_dropped"] == 4 and "WARNING: per-cell evidence of 4 cells was not kept" in r.text


def test_cell_evidence_written_by_hand_in_a_query_is_not_kept(ws):
    """Per-cell evidence a query makes up (json_object) has no fingerprint of a stored value: it is not evidence."""
    r = W.run_sql(ws, "SELECT 'Ravi Kumar' AS name, '555' AS phone, "
                      "json_object('phone', json_object('src', json_array('e:1'), 'flag', 'ok')) AS _cells")
    assert r.ok and next(ws.iter_rows(r.info.name)).cells == {} and r.info.stats["cells_dropped"] == 1


def test_a_query_waits_for_another_writer_only_within_its_time_limit(box):
    """V7: another Workspace of the same chat saving a result made run_sql wait the 30 s busy timeout whatever its
    own limit, then say only 'database is locked'."""
    a = W.Workspace.open(box["dir"], "chatLOCK01")
    b = W.Workspace.open(box["dir"], "chatLOCK01")
    try:
        writer = a.create("held", ["x"])
        t = time.monotonic()
        r = W.run_sql(b, "SELECT 1 AS x", seconds=1)
        assert not r.ok and "Another result of this chat is being saved" in r.error, r.error
        assert time.monotonic() - t < 4
        writer.abort()
        assert W.run_sql(b, "SELECT 1 AS x").ok
        assert b.conn.execute("PRAGMA busy_timeout").fetchone()[0] == W.BUSY_MS      # given back after the query
    finally:
        a.close()
        b.close()
        shutil.rmtree(box["dir"] / "chats" / "chatLOCK01", ignore_errors=True)


def test_calendar_items_and_other_kinds_are_in_the_items_view(ws):
    """V8: appointments (and tasks, notes...) were in no described view; meetings had no start, end or place."""
    got, r = rows(ws, "SELECT id, type, subject, start_at, end_at, location, recurrence, "
                      "json_extract(details, '$.show_as'), body, _src FROM items WHERE type = 'appointment'")
    assert got == [[mb.APPOINTMENT_ID, "appointment", "Quarterly review with Northwind", "2024-04-02T09:00:00Z",
                    "2024-04-02T10:30:00Z", "Room 4B", "Every 3 months", "Busy", "Agenda: orders and the Q2 plan."]]
    assert next(ws.iter_rows(r.info.name)).src == [f"e:{mb.APPOINTMENT_ID}"]
    kinds, _ = rows(ws, "SELECT type, count(*) FROM items GROUP BY type ORDER BY type")
    assert kinds == [["appointment", 1], ["contact", 1], ["mail", 7]]          # the duplicate copy is left out
    body, _ = rows(ws, "SELECT body FROM items WHERE id = 5")
    assert body == [[mb.LONG_BODY]]
    assert "- items:" in ws.schema_text() and "appointment" in ws.schema_text()


def test_a_query_reaching_the_chats_storage_budget_is_told(ws, monkeypatch):
    """V9: the chat's budget shows as a WARNING in the AI's text, and once full a query is refused clearly."""
    monkeypatch.setattr(W, "MAX_CHAT_BYTES", W._tree_bytes(ws.dir) + 3_000_000)
    r = W.run_sql(ws, "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 20) "
                      "SELECT x, zeroblob(1000000) AS b FROM r")
    assert r.ok and r.capped and r.info.state == "truncated" and r.info.n_rows < 20
    assert "WARNING: Stopped at this chat's storage budget" in r.text
    ws.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    monkeypatch.setattr(W, "MAX_CHAT_BYTES", W._tree_bytes(ws.dir))
    r = W.run_sql(ws, "SELECT 1 AS x")
    assert not r.ok and "storage budget" in r.error


def test_a_column_name_no_table_has_gets_the_closest_real_names(ws):
    _, r = rows(ws, "SELECT cell(cells, header, 'Client Name') AS c, cell(cells, header, 'Amount') AS a "
                    "FROM sheet_rows WHERE kind = 'table'")
    assert "No spreadsheet table has a column named 'Client Name'" in r.text
    assert "'Customer'" in r.text.split("Client Name", 1)[1]          # listed among the real column names
    _, r2 = rows(ws, "SELECT cell(cells, header, 'Custmer') AS c FROM sheet_rows WHERE kind = 'table'")
    assert "(closest column names: 'Customer'" in r2.text            # a misspelling: the close name first
    assert "named 'Amount'" not in r.text                            # a real column: no hint
    _, ok = rows(ws, "SELECT cell(cells, header, 'customer') AS c FROM sheet_rows WHERE kind = 'table'")
    assert "No spreadsheet table has a column named" not in ok.text


def test_per_is_a_sql_helper_and_its_use_is_said(ws):
    got, _ = rows(ws, "SELECT per('$90/hr'), per('$110K/PA'), per('Rs 50,000 per month'), per('5000')")
    assert got == [["hour", "year", "month", None]]
    assert "per(x)" in W.helper_text() if hasattr(W, "helper_text") else any(h[0] == "per(x)" for h in W._HELPERS)
