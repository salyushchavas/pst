"""How answers look, in a real browser (tests/ui_answer_browser.py): what stands under a short answer, the one menu of file
types, a file that was asked for, and "Open full table" in a tab of its own, on a computer and on a phone. Skipped where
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

from test_ui_v2_browser import _free_port, _has_browser

HERE = Path(__file__).resolve().parent
SCREENS = ("light1440", "dark375", "light375")
SHORT_WHY = "This list is not complete: 10 of the 733 emails chosen for it were read."


@pytest.fixture(scope="module")
def found():
    if not _has_browser():
        pytest.skip("needs Playwright for /usr/bin/python3 and Google Chrome")
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": f"{HERE.parent}{os.pathsep}{HERE}"}
    server = subprocess.Popen([sys.executable, str(HERE / "dev_server.py"), "--size", "small", "--port", str(port), "--delay", "0.05"],
                              env=env, cwd=str(HERE.parent), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        runs = {k: subprocess.Popen(["/usr/bin/python3", str(HERE / "ui_answer_browser.py"), f"http://127.0.0.1:{port}", "--only", k],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for k in SCREENS}
        out: dict = {"errors": []}
        for k, p in runs.items():
            said, err = p.communicate(timeout=300)
            if p.returncode != 0 and "Executable doesn't exist" in err + said:
                pytest.skip("Google Chrome is not installed")
            assert p.returncode == 0, err[-3000:]
            d = json.loads(said.strip().splitlines()[-1])
            out["errors"] += d["errors"]
            out[k] = d[k]
        return out
    finally:
        server.send_signal(signal.SIGINT)
        try:
            server.wait(30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(5)


def test_nothing_breaks_and_nothing_is_wider_than_the_screen(found):
    assert found["errors"] == []
    for k in SCREENS:
        assert found[k]["overflow"] <= 0 and all(t["wide"] <= 0 for t in found[k]["tabs"]), k


def test_a_short_answer_has_one_quiet_line_under_it(found):
    for k in SCREENS:
        fact, why, *_ = found[k]["turns"]
        for t in (fact, why):
            assert t["primary"] == [] and t["foot"] <= 46          # no button louder than the answer (44 px: a finger's size)
            assert t["buttons"][0] == "Download" and t["buttons"][-1].startswith("Delete the question")
            assert t["downloads"] == 8                              # every type is still there, in the menu
        assert found[k]["menu"] == ["Excel", "PDF", "CSV", "Word", "JSON", "Text", "Web page", "Markdown"]


def test_a_file_that_was_asked_for_stays_the_one_clear_button(found):
    for k in SCREENS:
        t = found[k]["turns"][4]
        assert t["primary"] == ["Download"] and "Other formats" in t["buttons"] and "Download Excel" not in t["buttons"]


def test_every_table_opens_whole_in_a_tab_of_its_own(found):
    for k in SCREENS:
        d = found[k]
        assert [len(t["open"]) for t in d["turns"]] == [0, 0, 1, 1, 0, 1, 1]
        for t in d["turns"][2:4]:
            assert t["open"][0][0] == "Open full table" and t["open"][0][1] == "_blank"
        assert d["chat_kept"] == 7                                 # the chat stays as it was
        saved, words, _ = d["tabs"]
        assert saved["head"] == "Placements that ended early" and saved["foot"].startswith("All 172 rows")
        assert saved["columns"] == ["S.No", "Name", "Company", "Email", "Rate", "Start date", "Notes"]
        assert saved["share"] > 0.9 and saved["height"] > 0.7 and "Excel" in saved["files"] and saved["links"] == 0
        assert words["rows"] == 3 and words["columns"] == ["S.No", "", "First offer", "Final agreement"]


def test_a_list_whose_reading_ended_early_says_so_in_its_own_tab_too(found):
    """"172 rows" of 10 emails out of 733 read as everyone there is: the tab showed the count and not the warning."""
    for k in SCREENS:
        whole, _, half = found[k]["tabs"]
        assert half["warned"] == [SHORT_WHY] and half["above"] is True
        assert half["foot"].startswith("172 rows found so far") and "All 172" not in half["foot"]
        assert whole["warned"] == []
        assert found[k]["turns"][5]["warned"] == [SHORT_WHY] and "All" not in found[k]["turns"][5]["count"]      # once in the chat


def test_the_answer_is_read_comfortably(found):
    for k in SCREENS:
        p = found[k]["turns"][1]["prose"]
        size, line = float(p["size"][:-2]), float(p["line"][:-2])
        assert size >= 16 and 1.5 <= line / size <= 1.75 and p["width"] <= 720


def test_a_click_on_a_source_number_opens_that_source(found):
    """Two numbers side by side: the invisible click area of the second lay over the middle of the first, so "1" opened the second email."""
    for k in SCREENS:
        d = found[k]["links"]
        for width, seen in d.items():
            if width == "key":
                assert seen == "2"
                continue
            assert len(seen) >= 18 and {"1", "10", "12"} <= {x["want"] for x in seen}
            assert [x for x in seen if x["hit"] != [x["want"]] * 3] == [], (k, width)
            assert all(x["item"].endswith(str(40 + int(x["want"]))) or f"{40 + int(x['want'])}" in x["item"] for x in seen), seen[0]["item"]
            assert all(x["apart"] is None or x["apart"] >= 24 for x in seen), (k, width)
