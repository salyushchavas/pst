"""The Python sandbox (stage 3): code the AI writes runs in a separate locked-down process over saved result sets
and hands back output, new tables with their sources, and chart specs. These are the functional tests (the escape
attempts are in test_sandbox_escape.py, the OS-layer builders in test_sandbox_os.py). Every value is made up."""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

import pytest

from pstviewer import sandbox, sandboxos, values
from pstviewer import workspace as W

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the suite runs the POSIX sandbox")

HEX = "c3" * 32


def _run(tmp_path: Path, code: str, inputs=(), **kw) -> sandbox.Result:
    kw.setdefault("limits", sandbox.Limits(seconds=30))
    return sandbox.run(code, list(inputs), work_root=tmp_path / "runs", **kw)


def _sales() -> sandbox.InputTable:
    rows = [
        (["Northwind", "2024-01-15", "$1,200.00"], ["e:11"]),
        (["Bluepeak", "2024-01-20", "850"], ["e:12"]),
        (["Northwind", "2024-02-03", "$300.50"], ["e:13", "f:" + HEX]),
        (["Contoso", "2024-02-11", "(100)"], ["e:14"]),
        (["Bluepeak", "2024-03-01", "1,150.25"], ["e:15"]),
    ]
    return sandbox.InputTable("sales", ["client", "date", "amount"], rows, title="Invoices sent")


def test_group_and_sum_keeps_the_sources_of_each_group(tmp_path):
    code = """
from collections import defaultdict
groups = defaultdict(list)
for r in table("sales"):
    groups[r["client"]].append(r)
out = [{"client": c, "total": round(sum(num(r["amount"]) for r in rs), 2), "n": len(rs), "_src": merge_src(rs)}
       for c, rs in sorted(groups.items())]
save_table("by_client", out, title="Total by client")
print(len(out), "clients")
"""
    with _run(tmp_path, code, [_sales()]) as r:
        assert r.ok, r.error
        assert r.stdout.strip() == "3 clients"
        (t,) = r.tables
        assert t.name == "by_client" and t.title == "Total by client" and t.columns == ["client", "total", "n"]
        rows = list(t.rows())
        assert rows == [(["Bluepeak", 2000.25, 2], ["e:12", "e:15"]), (["Contoso", -100, 1], ["e:14"]),
                        (["Northwind", 1500.5, 2], ["e:11", "e:13", "f:" + HEX])]
        assert t.n_rows == 3 and t.rows_with_src == 3


def test_median_percentage_growth_and_a_linear_regression_forecast(tmp_path):
    years = [(2019, 410_000.0), (2020, 385_500.0), (2021, 452_250.0), (2022, 498_000.0), (2023, 530_125.0),
             (2024, 571_900.0)]
    inp = sandbox.InputTable("revenue", ["year", "revenue"], [([y, v], [f"e:{y}"]) for y, v in years])
    code = """
import statistics
rows = table("revenue")
vals = [r["revenue"] for r in rows]
growth = [{"year": b["year"], "growth_pct": round((b["revenue"] - a["revenue"]) / a["revenue"] * 100, 4),
           "_src": merge_src([a, b])} for a, b in zip(rows, rows[1:])]
fit = statistics.linear_regression([r["year"] for r in rows], vals)
save_table("growth", growth)
save_table("forecast", [{"year": 2025, "revenue": round(fit.slope * 2025 + fit.intercept, 2), "basis": "linear fit"}])
print(statistics.median(vals), round(statistics.mean(vals), 2))
"""
    with _run(tmp_path, code, [inp]) as r:
        assert r.ok, r.error
        med, mean = r.stdout.split()
        assert float(med) == statistics.median(v for _, v in years)
        assert float(mean) == round(statistics.mean(v for _, v in years), 2)
        growth, forecast = r.tables
        got = list(growth.rows())
        assert [v[0] for v, _ in got] == [2020, 2021, 2022, 2023, 2024]
        assert got[0][0][1] == round((385_500.0 - 410_000.0) / 410_000.0 * 100, 4)
        assert got[0][1] == ["e:2019", "e:2020"]
        fit = statistics.linear_regression([y for y, _ in years], [v for _, v in years])
        assert list(forecast.rows())[0][0] == [2025, round(fit.slope * 2025 + fit.intercept, 2), "linear fit"]
        assert list(forecast.rows())[0][1] == []


def test_ten_thousand_rows_in_and_out(tmp_path):
    n = 10_000
    rows = [([f"Person {i:05d}", f"2024-{1 + i % 12:02d}-{1 + i % 28:02d}", f"${(i % 997) * 1.25:,.2f}"],
             [f"e:{100_000 + i}"]) for i in range(n)]
    inp = sandbox.InputTable("big", ["name", "day", "amount"], rows)
    code = """
import statistics
rs = table("big")
amounts = [num(r["amount"]) for r in rs]
months = {}
for r, a in zip(rs, amounts):
    months.setdefault(iso_month(r["day"]), []).append(a)
save_table("by_month", [{"month": m, "total": round(sum(v), 2), "n": len(v)} for m, v in sorted(months.items())])
save_table("doubled", [{"name": r["name"], "double": a * 2, "_src": r["_src"]} for r, a in zip(rs, amounts)])
print(len(rs), round(sum(amounts), 2), statistics.median(amounts))
"""
    t0 = time.monotonic()
    with _run(tmp_path, code, [inp]) as r:
        took = time.monotonic() - t0
        assert r.ok, r.error
        count, total, median = r.stdout.split()
        amounts = [(i % 997) * 1.25 for i in range(n)]
        assert int(count) == n and float(total) == round(sum(amounts), 2)
        assert float(median) == statistics.median(amounts)
        by_month, doubled = r.tables
        assert by_month.n_rows == 12 and sum(v[2] for v, _ in by_month.rows()) == n
        got = list(doubled.rows())
        assert len(got) == n and got[7][1] == ["e:100007"] and got[7][0] == ["Person 00007", 2 * 7 * 1.25]
        assert took < 60                      # generous: the machine running the suite may be very busy


def test_unicode_survives_the_trip_both_ways(tmp_path):
    names = ["Rhea Castellan — Zürich", "Kavya Raghunathan (கவ்யா)", "Dana Whitfield 🚀", "Ravi Kumar · 東京",
             "Ægir Øvreås"]
    inp = sandbox.InputTable("people", ["name"], [([x], ["e:1"]) for x in names])
    code = """
import unicodedata
rs = table("people")
for r in rs:
    print(r["name"], len(r["name"]))
save_table("upper", [{"name": r["name"].upper(), "nfd": unicodedata.normalize("NFD", r["name"])} for r in rs])
"""
    with _run(tmp_path, code, [inp]) as r:
        assert r.ok, r.error
        assert r.stdout.splitlines() == [f"{x} {len(x)}" for x in names]
        got = [v for v, _ in r.tables[0].rows()]
        assert [g[0] for g in got] == [x.upper() for x in names]


def test_value_parsers_agree_with_sql(tmp_path):
    texts = ["$1,234.50", "(1,200)", "2.5m", "12%", "about 12 or 13", "03/11/2024", "11.03.2024", "Mar 5, 2025",
             "KUMAR, Ravi K.", "Ravi Kumar <ravi.kumar@bluepeak.example>", "$90/hr", "$110K/PA", "$85 hourly"]
    code = f"""
texts = {texts!r}
print(json.dumps([[num(t), find_num(t), percent(t), iso_date(t), iso_month(t), name_key(t), email_of(t),
                   domain_of(t), per(t)] for t in texts]))
"""
    with _run(tmp_path, "import json\n" + code) as r:
        assert r.ok, r.error
        got = json.loads(r.stdout)
    want = [[values.to_number(t), values.find_number(t), values.percent(t), values.to_date(t), values.to_month(t),
             values.name_key(t), values.email_of(t), values.domain_of(t), values.per(t)] for t in texts]
    assert [w[-1] for w in want[-3:]] == ["hour", "year", "hour"]
    assert got == json.loads(json.dumps(want))


def test_sql_over_the_inputs_with_the_same_helpers(tmp_path):
    code = """
rows = sql("select client, round(sum(num(amount)), 2) as total, count(*) as n from sales group by client order by client")
print(rows)
c = db()
print(c.execute("select count(*) from sales where iso_date(date) >= '2024-02-01'").fetchone()[0])
"""
    with _run(tmp_path, code, [_sales()]) as r:
        assert r.ok, r.error
        first, second = r.stdout.splitlines()
        assert eval(first) == [{"client": "Bluepeak", "total": 2000.25, "n": 2},
                               {"client": "Contoso", "total": -100.0, "n": 1},
                               {"client": "Northwind", "total": 1500.5, "n": 2}]
        assert second == "3"


def test_the_sqlite3_module_works_in_memory_and_in_the_folder(tmp_path):
    code = """
import sqlite3
c = sqlite3.connect(":memory:")
c.row_factory = sqlite3.Row
c.execute("create table t(a, b)")
c.executemany("insert into t values (?, ?)", [(i, f"x{i}") for i in range(1000)])
c.create_function("twice", 1, lambda v: v * 2, deterministic=True)
row = c.execute("select count(*) as n, sum(twice(a)) as s from t").fetchone()
print(row["n"], row["s"], isinstance(c, sqlite3.Connection))
cur = c.cursor()
cur.execute("select a from t where a < 3 order by a")
print([r[0] for r in cur], cur.description[0][0])
with sqlite3.connect("scratch.db") as f:
    f.execute("create table k(v)"); f.execute("insert into k values ('kept')")
print(sqlite3.connect("scratch.db").execute("select v from k").fetchall())
print(len(list(c.iterdump())) > 1000)
def factory(cursor, row):
    return {d[0]: v for d, v in zip(cursor.description, row)}
c.row_factory = factory
print(c.execute("select 1 as one").fetchone())
"""
    with _run(tmp_path, code) as r:
        assert r.ok, r.error
        assert r.stdout.splitlines() == ["1000 999000 True", "[0, 1, 2] a", "[('kept',)]", "True", "{'one': 1}"]
        assert r.n_blocked == 0


def test_a_chart_is_checked_in_the_sandbox_and_returned(tmp_path):
    code = """
save_table("monthly", [{"month": "2024-01", "revenue": 10}, {"month": "2024-02", "revenue": 12.5}])
chart({"type": "column", "x": "month", "y": "revenue", "title": "Monthly revenue"})
try:
    chart({"type": "column", "x": "month", "y": "no such column", "source": "monthly"})
except ValueError as e:
    print("refused:", e)
"""
    with _run(tmp_path, code) as r:
        assert r.ok, r.error
        assert r.charts == [{"type": "column", "x": "month", "y": "revenue", "title": "Monthly revenue",
                             "source": "monthly"}]
        assert r.stdout.startswith("refused:") and "no such column" in r.stdout


def test_inputs_from_the_workspace_and_saving_back_with_provenance(tmp_path):
    (tmp_path / "session").mkdir()
    ws = W.Workspace.open(tmp_path / "session", "askCHAT001")
    with ws.create("invoices", ["client", "amount"], title="Invoices", made_by={"tool": "sql"}) as w:
        w.add(["Fabrikam", 100], src=["e:1"])
        w.add(["Fabrikam", 250], src=["e:2", "s:" + HEX + ":0:1:5"])
        w.add(["Contoso", 75], src=["e:3"])
    code = """
tot = {}
for r in table("invoices"):
    tot.setdefault(r["client"], []).append(r)
save_table("totals", [{"client": k, "total": sum(x["amount"] for x in v), "_src": merge_src(v)} for k, v in tot.items()])
chart({"type": "bar", "x": "client", "y": "total"})
"""
    ins = sandbox.inputs_from(ws, ["invoices"])
    assert sandbox.calc_key(code, ins) == sandbox.calc_key(code, sandbox.inputs_from(ws, ["invoices"]))
    with _run(tmp_path, code, ins) as r:
        assert r.ok, r.error
        infos, charts = sandbox.save_results(ws, r, code=code, inputs=["invoices"], ask="askCHAT001")
    (info,) = infos
    assert info.name == "totals" and info.n_rows == 2 and info.parents == ["invoices"]
    assert info.made_by["tool"] == "python" and info.made_by["args"]["code"] == code
    assert info.made_by["ask"] == "askCHAT001"
    rows = ws.rows("totals").rows
    assert [(x.values, x.src) for x in rows] == [(["Fabrikam", 350], ["e:1", "e:2", "s:" + HEX + ":0:1:5"]),
                                                 (["Contoso", 75], ["e:3"])]
    assert charts == [{"type": "bar", "x": "client", "y": "total", "source": "totals"}]
    with pytest.raises(W.WorkspaceError):
        sandbox.inputs_from(ws, ["missing"])
    ws.close()


def test_the_code_s_error_comes_back_with_its_line(tmp_path):
    code = "a = 1\nb = {'x': 1}\nprint('before')\nc = b['missing']\n"
    with _run(tmp_path, code) as r:
        assert not r.ok and r.error_type == "KeyError"
        assert "line 4" in r.error and "c = b['missing']" in r.error and "KeyError: 'missing'" in r.error
        assert "sandboxrun" not in r.error            # the sandbox's own frames are not shown
        assert r.stdout == "before\n"
    with _run(tmp_path, "x = (1,\n") as r:
        assert not r.ok and r.error_type == "SyntaxError" and "line" in r.error


def test_output_is_kept_whole_and_the_ai_sees_its_start_and_end(tmp_path):
    code = "for i in range(5000):\n    print(f'line {i:05d} for Dana Whitfield')\n"
    with _run(tmp_path, code) as r:
        assert r.ok and r.stdout.count("\n") == 5000 and not r.stdout_cut
        text = r.text(max_chars=2_000, mask=lambda s: s.replace("Dana Whitfield", "[name]"))
        assert "line 00000 for [name]" in text and "line 04999 for [name]" in text
        assert "characters not shown" in text and "Dana Whitfield" not in text
        assert f"OS sandbox: {r.os_layer}" in text


def test_values_of_every_kind_are_stored_plainly(tmp_path):
    code = """
import datetime, decimal, fractions
save_table("kinds", [{"d": datetime.date(2024, 5, 6), "dec": decimal.Decimal("12.50"), "whole": decimal.Decimal("3"),
                      "fr": fractions.Fraction(1, 4), "nan": float("nan"), "b": b"\\x00\\x01", "l": [1, "a"],
                      "flag": True, "none": None}])
"""
    with _run(tmp_path, code) as r:
        assert r.ok, r.error
        (t,) = r.tables
        (vals, _), = list(t.rows())
        assert vals == ["2024-05-06", 12.5, 3, 0.25, "nan", b"\x00\x01", '[1, "a"]', True, None]
        assert t.counts == {"non_finite": 1, "as_json": 1}


def test_bytes_inputs_and_rows_given_as_lists(tmp_path):
    inp = sandbox.InputTable("raw", ["k", "blob"], [(["a", b"\xff\x00"], [])])
    code = "r = table('raw')[0]\nprint(type(r['blob']).__name__, r['blob'] == b'\\xff\\x00', r['_src'])\n" \
           "save_table('lists', [[1, 'x'], [2]], columns=['n', 'label'])\n"
    with _run(tmp_path, code, [inp]) as r:
        assert r.ok, r.error
        assert r.stdout.strip() == "bytes True []"
        assert list(r.tables[0].rows()) == [([1, "x"], []), ([2, None], [])]


def test_mistakes_with_the_helpers_are_told_to_the_code(tmp_path):
    code = """
for call in (lambda: table("nope"), lambda: save_table("", []), lambda: save_table("x", [{}]),
             lambda: chart({"type": "pie"})):
    try:
        call()
    except Exception as e:
        print(type(e).__name__)
save_table("once", [{"a": 1}])
try:
    save_table("once", [{"a": 2}])
except ValueError:
    print("ValueError")
"""
    with _run(tmp_path, code) as r:
        assert r.ok, r.error
        # the pie has no source and nothing was saved yet: refused before the chart is built
        assert r.stdout.split() == ["KeyError", "ValueError", "ValueError", "ValueError", "ValueError"]


def test_exit_codes(tmp_path):
    with _run(tmp_path, "import sys\nprint('x')\nsys.exit(0)") as r:
        assert r.ok and r.stdout == "x\n"
    with _run(tmp_path, "import sys\nsys.exit(3)") as r:
        assert not r.ok and r.error_type == "SystemExit"
    with _run(tmp_path, "import os\nos._exit(0)") as r:
        assert not r.ok and r.error_type == "ProcessEnded"


def test_the_os_layer_is_recorded_on_every_run(tmp_path):
    with _run(tmp_path, "print(1)") as r:
        assert r.ok
        if sys.platform == "darwin":
            assert r.os_layer == sandboxos.LAYER_MACOS
        assert r.os_layer in r.layers or r.os_layer == "none"
        assert "audit hook" in r.layers and r.startup_seconds is not None and r.startup_seconds < r.seconds + 0.01
    with _run(tmp_path, "print(1)", _debug={"os_layer": "off"}) as r:
        assert r.ok and r.os_layer == "none" and r.stdout == "1\n"


def test_strict_mode_refuses_without_an_os_layer_and_runs_nothing(tmp_path, monkeypatch):
    code = "open('ran.txt', 'w').write('x')\nprint('ran')\nsave_table('t', [{'a': 1}])"
    with _run(tmp_path, code, strict=True, _debug={"os_layer": "off"}) as r:
        assert not r.ok and r.error_type == "SandboxRefused" and "strict" in r.error
        assert r.stdout == "" and r.tables == [] and not (r.work_dir / "ran.txt").exists()
    monkeypatch.setattr(sandboxos, "expected", lambda: sandboxos.LAYER_NONE)
    r = _run(tmp_path, code, strict=True)
    assert not r.ok and r.error_type == "SandboxRefused" and r.work_dir is None
    monkeypatch.setattr(sandbox.config, "SANDBOX_STRICT", True)
    assert sandbox.available() == (False, "none")


def test_a_frozen_app_cannot_run_code(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    r = _run(tmp_path, "print(1)")
    assert not r.ok and r.error_type == "SandboxRefused"


def test_the_folder_holds_only_the_inputs_and_is_removed(tmp_path):
    code = "import os\nprint(sorted(os.listdir('.')), sorted(os.listdir('in')), os.getcwd() == os.environ['HOME'])"
    r = _run(tmp_path, code, [_sales()])
    try:
        assert r.ok, r.error
        assert r.stdout.strip() == "['in', 'out', 'tmp'] ['i1.jsonl'] True"
        assert r.work_dir.exists()
    finally:
        r.close()
    assert not r.work_dir.exists() and list((tmp_path / "runs").iterdir()) == []
    with _run(tmp_path, "import os\nos.chmod('.', 0)\nos.chmod('out', 0)") as r2:
        pass
    assert list((tmp_path / "runs").iterdir()) == []


def test_limits_are_brought_into_range():
    lim = sandbox.Limits(seconds=10_000, memory_mb=1, threads=-4, output_chars=5).clamped()
    assert lim.seconds == sandbox.MAX_SECONDS and lim.memory_mb == 64 and lim.threads == 0
    assert lim.output_chars == 1_000 and lim.cpu_seconds == lim.seconds


def test_input_names_must_be_unique(tmp_path):
    t = sandbox.InputTable("same", ["a"], [])
    r = _run(tmp_path, "print(1)", [t, sandbox.InputTable("same", ["b"], [])])
    assert not r.ok and r.error_type == "SandboxRefused"


def test_long_code_is_refused(tmp_path):
    r = _run(tmp_path, "#" * (sandbox.MAX_CODE_CHARS + 1))
    assert not r.ok and r.error_type == "SandboxRefused"


def test_the_stdlib_the_ai_needs_is_there(tmp_path):
    code = """
import math, statistics, decimal, fractions, datetime, zoneinfo, collections, itertools, functools, re, json, csv
import sqlite3, difflib, unicodedata, calendar, textwrap, string, io, heapq, bisect, random, logging, tempfile
import xml.dom.minidom, email.utils, graphlib, threading
buf = io.StringIO(); w = csv.writer(buf); w.writerow(["a", "b, c"]); print(buf.getvalue().strip())
print(datetime.datetime(2025, 7, 1, 12, tzinfo=zoneinfo.ZoneInfo("America/New_York")).utcoffset())
print(difflib.get_close_matches("Northwnd", ["Northwind", "Bluepeak"])[0], calendar.monthrange(2024, 2)[1])
with tempfile.TemporaryDirectory() as d:
    open(d + "/x.txt", "w").write("y")
logging.warning("logged")
t = threading.Thread(target=print, args=("thread",)); t.start(); t.join()
"""
    with _run(tmp_path, code) as r:
        assert r.ok, r.error
        assert r.stdout.splitlines() == ['a,"b, c"', "-1 day, 20:00:00", "Northwind 29", "thread"]
        assert r.n_blocked == 0 and "logged" in r.stderr


def test_startup_and_a_ten_thousand_row_computation_are_quick(tmp_path):
    """Measured (also reported in ask-progress.md): best of three starts, and one 10,000-row run."""
    starts = []
    for _ in range(3):
        with _run(tmp_path, "pass") as r:
            assert r.ok
            starts.append(r.startup_seconds)
    rows = [([i, i * 3 % 101], []) for i in range(10_000)]
    with _run(tmp_path, "import statistics\nv=[r['b'] for r in table('t')]\nprint(statistics.pstdev(v))\n"
                        "save_table('o', [{'a': r['a'], 'z': r['b'] * 2} for r in table('t')])",
              [sandbox.InputTable("t", ["a", "b"], rows)]) as r:
        assert r.ok and r.tables[0].n_rows == 10_000
        compute = r.seconds
    print(f"\nsandbox startup best {min(starts):.3f} s; 10,000-row run {compute:.3f} s")
    assert min(starts) < 10 and compute < 60       # loose: only a broken sandbox is this slow


# ------------------------------------------------------------------------------------------------ verifier round 1

def test_no_value_is_lost_or_changed_without_being_said(tmp_path):
    """F6: dict rows with non-text keys lost every value; long Decimals became floats and big ints text, without a
    count; and the counts that were kept never reached the AI."""
    code = """
import decimal, fractions
save_table("intkeys", [{1: "a", 2: "b"}, {1: "c", 2: "d"}])
save_table("big", [{"exact": decimal.Decimal("12345678901234567.891"), "money": decimal.Decimal("19.99"),
                    "huge": 2 ** 70, "neg": -2 ** 63, "third": fractions.Fraction(1, 3), "quarter": fractions.Fraction(1, 4),
                    "nan": float("nan")}])
try:
    save_table("clash", [{1: "a", "1": "b"}])
except ValueError as e:
    print("clash refused")
"""
    with _run(tmp_path, code) as r:
        assert r.ok, r.error
        assert r.stdout.strip() == "clash refused"
        ints, big = r.tables
        assert ints.columns == ["1", "2"] and [v for v, _ in ints.rows()] == [["a", "b"], ["c", "d"]]
        (vals, _), = list(big.rows())
        assert vals == ["12345678901234567.891", 19.99, "1180591620717411303424", -2 ** 63, 1 / 3, 0.25, "nan"]
        assert big.counts == {"precision": 2, "rounded": 1, "non_finite": 1}
        text = r.text()
        assert "WARNING for big: 2 numbers too long or too precise" in text and "1 fractions" in text
        assert "not finite" in text and "WARNING for intkeys" not in text
    (tmp_path / "session").mkdir()
    ws = W.Workspace.open(tmp_path / "session", "askCHAT001")
    with _run(tmp_path, code) as r:
        infos, _ = sandbox.save_results(ws, r, code=code, ask="askCHAT001")
    info = {i.name: i for i in infos}["big"]
    assert info.stats["python"] == {"precision": 2, "rounded": 1, "non_finite": 1}
    assert "2 numbers too long or too precise" in info.note
    assert ws.rows("big").rows[0].values[0] == "12345678901234567.891"
    ws.close()


def test_per_cell_evidence_goes_in_and_comes_back_where_the_value_is_unchanged(tmp_path):
    """F7: an input's _cells (per-cell sources and flags such as conflict with its other values) never reached the
    code and was lost on saving back. It is now row["_cells"], kept by save_table, and saved for each cell whose
    value the code did not change (a changed value's evidence is left out and counted)."""
    (tmp_path / "session").mkdir()
    ws = W.Workspace.open(tmp_path / "session", "askCHAT001")
    with ws.create("contacts_found", ["name", "amount"], made_by={"tool": "collect"}) as w:
        w.add(["Kavya Raghunathan", 12], src=["e:1"],
              cells={"amount": {"src": ["e:1"], "flag": "conflict", "also": [15]}})
        w.add(["Ravi Kumar", 40], src=["e:2"], cells={"name": {"src": ["e:2"], "flag": "by_name"}})
        w.add(["Rhea Castellan", 7], src=["e:3"])
    code = """
rows = table("contacts_found")
print(sorted(rows[0]["_cells"]), rows[0]["_cells"]["amount"]["flag"], rows[0]["_cells"]["amount"]["also"],
      "_cells" in rows[2])
save_table("copy", rows)
changed = [dict(r) for r in rows]
changed[0]["amount"] = changed[0]["amount"] * 2
save_table("doubled", changed)
"""
    with _run(tmp_path, code, sandbox.inputs_from(ws, ["contacts_found"])) as r:
        assert r.ok, r.error
        assert r.stdout.strip() == "['amount'] conflict [15] False"
        infos, _ = sandbox.save_results(ws, r, code=code, inputs=["contacts_found"], ask="askCHAT001")
    copy = ws.rows("copy").rows
    assert copy[0].cells == {"amount": {"src": ["e:1"], "flag": "conflict", "also": [15]}}
    assert copy[1].cells == {"name": {"src": ["e:2"], "flag": "by_name"}} and copy[2].cells in ({}, None)
    doubled = ws.rows("doubled").rows
    assert doubled[0].values == ["Kavya Raghunathan", 24] and doubled[0].cells in ({}, None)
    assert doubled[1].cells == {"name": {"src": ["e:2"], "flag": "by_name"}}
    info = {i.name: i for i in infos}["doubled"]
    assert info.stats["cells_changed"] == 1 and "because the code changed the value" in info.note
    ws.close()


def test_sources_pass_through_whole_and_the_workspace_counts_its_cut(tmp_path):
    """F8: refs past 100,000 per row were dropped here without a count (so the workspace's own sources_cut was
    under-reported), and refs longer than 200 characters were cut into different refs."""
    code = ("save_table('wide', [{'k': 1, '_src': [f'e:{i}' for i in range(120_000)]},\n"
            "                    {'k': 2, '_src': ['e:7', 'e:' + '9' * 300]}])")
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=60)) as r:
        assert r.ok, r.error
        (t,) = r.tables
        rows = list(t.rows())
        assert len(rows[0][1]) == 120_000 and rows[1][1] == ["e:7", "e:" + "9" * 300]
        (tmp_path / "session").mkdir()
        ws = W.Workspace.open(tmp_path / "session", "askCHAT001")
        (info,), _ = sandbox.save_results(ws, r, code=code, ask="askCHAT001")
    assert info.stats["sources_cut"] == 120_000 - W.MAX_ROW_SOURCES
    kept = ws.rows("wide").rows
    assert len(kept[0].src) == W.MAX_ROW_SOURCES and "e:" + "9" * 200 not in kept[1].src
    ws.close()


# ------------------------------------------------------------------------------------------------ verifier round 2 (m3)


def test_the_row_counts_told_to_the_ai_are_counted_from_the_saved_file(tmp_path):
    """m3: Result.text() said the counts the child claimed, and the code could change them (save_table.__self__ is
    the helpers' state): the AI was told 999,999 rows for a one-row table. The parent counts them now."""
    code = """
save_table("wide", [{"a": 1, "_src": ["e:1"]}, {"a": 2}])
save_table.__self__.saved["wide"]["n_rows"] = 999999
save_table.__self__.saved["wide"]["rows_with_src"] = 999999
"""
    with _run(tmp_path, code) as r:
        assert r.ok, r.error
        (t,) = r.tables
        assert (t.n_rows, t.rows_with_src) == (2, 1)
        assert "Saved table wide: 2 rows (1 with sources)" in r.text() and "999,999" not in r.text()


def test_a_saved_table_cannot_take_an_input_s_name(tmp_path):
    """m3: saving under an input's name hid the input for the rest of the run, and db()/sql() then failed with
    'table already exists'. The name is refused, and the input stays as it was."""
    code = """
try:
    save_table("sales", [{"client": "Fabrikam"}])
except ValueError as e:
    print("refused:", e)
print(len(table("sales")), sql("select count(*) as n from sales")[0]["n"])
"""
    with _run(tmp_path, code, [_sales()]) as r:
        assert r.ok, r.error
        assert "refused: 'sales' is the name of an input table" in r.stdout and r.stdout.endswith("5 5\n")
        assert r.tables == []


def test_column_names_that_would_collide_are_refused(tmp_path):
    """m3 (found while checking it): column names were cut to 200 characters by the parent, so two long names
    that differ only at the end became one name twice. Names past 200 characters and repeated names are refused
    by save_table, with a message the AI can act on."""
    long_a, long_b = "Bluepeak amount " + "x" * 200 + " A", "Bluepeak amount " + "x" * 200 + " B"
    code = f"""
for cols in ([{long_a!r}, {long_b!r}], ["Total", "Total"]):
    try:
        save_table("t", [[1, 2]], columns=cols)
    except ValueError as e:
        print("refused:", str(e)[:40])
"""
    with _run(tmp_path, code) as r:
        assert r.ok, r.error
        assert r.stdout.count("refused:") == 2 and r.tables == []


def test_input_columns_with_reserved_names_are_renamed_and_said(tmp_path):
    """m3: an input column named _src or _cells had its values replaced by the row's sources inside. Such columns
    are renamed as a result set would store them (workspace.unique_columns), and the run's notes say so."""
    t = sandbox.InputTable("people", ["name", "_src", "_cells", "amount"],
                           [(["Kavya Raghunathan", "column value 1", "column value 2", 10], ["e:1"]),
                            (["Ravi Kumar", "column value 3", "column value 4", 20], ["e:2"])])
    code = "r = table('people')[0]\nprint(columns('people'))\nprint(r['_src'], r['_src_2'], r['_cells_2'])"
    with _run(tmp_path, code, [t]) as r:
        assert r.ok, r.error
        assert r.stdout.splitlines() == ["['name', '_src_2', '_cells_2', 'amount']",
                                         "['e:1'] column value 1 column value 2"]
        assert any("'_src' is '_src_2'" in n for n in r.notes) and "'_src' is '_src_2'" in r.text()
