"""Answers of version 2 in a real browser (stage 7): tests/ui_v2_browser.py drives Chrome against the dev site with
every Ask route answered by a fake backend of made-up answers, and this checks what it found. Skipped where
/usr/bin/python3 has no Playwright or Chrome is missing. No AI is called and no real mailbox is read."""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
OLD_JS = os.environ.get("PSTV_OLD_APP_JS")      # the app.js from before version 2, to compare old answers with


def _has_browser() -> bool:
    py = Path("/usr/bin/python3")
    if not py.exists():
        return False
    r = subprocess.run([str(py), "-c", "import playwright.sync_api"], capture_output=True, timeout=60)
    return r.returncode == 0


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def found():
    if not _has_browser():
        pytest.skip("needs Playwright for /usr/bin/python3 and Google Chrome")
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": f"{HERE.parent}{os.pathsep}{HERE}"}
    server = subprocess.Popen([sys.executable, str(HERE / "dev_server.py"), "--size", "small", "--port", str(port),
                               "--delay", "0.05"], env=env, cwd=str(HERE.parent),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 120
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                if time.time() > deadline or server.poll() is not None:
                    pytest.fail("the dev server did not start")
                time.sleep(0.5)
        cmd = ["/usr/bin/python3", str(HERE / "ui_v2_browser.py"), f"http://127.0.0.1:{port}"]
        if OLD_JS:
            cmd += ["--old-js", OLD_JS]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 and "Executable doesn't exist" in r.stderr + r.stdout:
            pytest.skip("Google Chrome is not installed")
        assert r.returncode == 0, r.stderr[-3000:]
        return json.loads(r.stdout.strip().splitlines()[-1])
    finally:
        server.send_signal(signal.SIGINT)
        try:
            server.wait(30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(5)


def test_no_console_errors_and_no_depth_choice(found):
    assert found["errors"] == []
    for key in ("light1440", "dark1440", "light375"):
        assert found[key]["depth_toggle"] == 0
    for key in ("dark1440", "light375"):
        assert found[key]["v2_tables"] == 3 and found[key]["v2_charts"] == 7
        assert found[key]["overflow_x"] <= 1          # nothing wider than the phone's screen but inside its own box


def test_markers_place_the_blocks_and_unknown_markers_draw_nothing(found):
    d = found["light1440"]
    kinds = [x.split(":", 1)[0] if x.split(":", 1)[0] in ("table", "chart", "file") else "words" for x in d["order"]]
    blocks = [x for x in d["order"] if x.split(":", 1)[0] in ("table", "chart", "file")]
    assert blocks == ["table:People who changed client", "chart:Amount billed per month, 2025", "table:Every placement",
                      "file:Placements 2025.xlsx", "table:Placements that ended early", "chart:Emails a week"]
    assert d["order"][2] == "table:People who changed client" and d["order"][4].startswith("chart:Amount")
    # blocks no marker names come after all the words (the last of them a list): tables, then charts
    last_words = max(i for i, x in enumerate(d["order"]) if x.startswith("ul:Rates"))
    assert d["order"][last_words + 1:last_words + 3] == ["table:Placements that ended early", "chart:Emails a week"]
    assert kinds[:last_words + 1].count("table") == 2
    assert d["markers_left_as_text"] == []
    assert d["code_marker_kept"] == "[[table:rs_small]]"


def test_tables_have_sno_every_row_and_quiet_flags(found):
    d = found["light1440"]
    assert d["small_rows_before_view"] == 0            # rows load as the table comes into view
    assert d["small_head"] == ["S.No", "Name", "Company", "Email", "Rate"]
    assert [r[0] for r in d["small_rows"]] == ["1", "2", "3", "4", "5"]
    assert d["small_rows"][1] == ["2", "Ravi Kumar", "Bluepeak", "", "$65/hr"]
    assert d["flag_titles"] == ["v2-flag v2-by_name | Filled from the mailbox's contacts by name",
                                "v2-flag v2-conflict | Sources disagree on this value. Also found: $68/hr",
                                "v2-flag v2-unverified | Not found word for word in its email"]
    assert d["small_cover"].startswith("Read 1,640 rows in 21 spreadsheet versions and 185 of 185 matching emails")
    assert "Dotted underline: 1 filled from contacts by name" in d["small_cover"]


def test_ten_thousand_rows_all_reach_the_page_and_stay_smooth(found):
    d = found["light1440"]
    assert d["big_first_requests"] == [["a3", "rs_big", 0, 500]]
    assert ["a3", "rs_big", 9500, 500] in d["big_requests_after_scroll"]
    assert d["big_max_limit"] <= 2000
    assert d["big_seen"] == 10000 and d["big_missing"] == [] and d["big_wrong"] == []
    assert d["big_rows_in_page_at_first"] < 100 and d["big_most_rows_in_page"] < 150   # only rows near the view
    assert d["mid_count"] == "All 172 rows"
    assert d["big_worst_step_ms"] < 250
    assert all(t < 400 for t in d["long_tasks_ms"])


def test_a_row_click_opens_its_own_email_in_a_new_tab(found):
    d = found["light1440"]
    assert d["row_click_url"].endswith("?item=12") and "#/f/" in d["row_click_url"]
    assert d["big_row_click_sno"] == "10,000" and d["big_row_click_url"].endswith("?item=10999")


def test_charts_files_estimate_and_progress(found):
    d = found["light1440"]
    assert d["chart_legend"] == ["Northwind", "Bluepeak"]
    assert d["chart_aria"].startswith("Column chart: Amount billed per month, 2025.")
    assert d["chart_tip"].split("\n") == ["Apr 2025", "Northwind: $17,250.50", "Bluepeak: no value"]
    assert d["chart_mark_fills"] == ["rgb(37, 125, 224)", "rgb(244, 114, 48)"]       # charts.py's palette, in order
    assert d["chart_table"][0] == ["Month", "Northwind", "Bluepeak"] and len(d["chart_table"]) == 7
    assert d["chart_svg_back"] is True
    assert d["chart_kinds"] == ["Bar chart", "Pie chart", "Column chart", "Scatter chart", "Area chart"]
    assert "Placements 2025.xlsx" in d["file_card"] and "47 KB" in d["file_card"] and "Download" in d["file_card"]
    assert d["file_download_url"].endswith("/asks/a3/files/f_book")
    assert d["estimate"].startswith("Read the other 412 matching emails") and "about $0.42" in d["estimate"]
    assert ["/continue", {}] in d["posts"]
    assert "Emails read: 120 of 185" in d["working"] and "Rows read so far: 1,640" in d["working"]
    assert d["working_bar"] == "120"
    assert all("depth" not in b for b in d["message_bodies"]) and len(d["message_bodies"]) == 2


def test_old_answers_are_drawn_as_before(found):
    d = found["light1440"]
    assert d["old_pipe_rows"] == 2 and d["old_grid_rows"] == 3
    if OLD_JS:
        assert found["old_same"]["pipe"] and found["old_same"]["grid"], found["old_same"]["diff"]
