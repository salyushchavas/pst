"""The chat's drawing of answers of version 2 (docs/ask-answer-contract.md), stage 7: the marker reader and the
chart's number formats run in node on slices of app.js; the rest of the page is checked in a real browser by
tests/test_ui_v2_browser.py. Also: the Moderate/In depth choice is gone from the page (the AI decides; a big step
shows its cost first), and the words shown to people hold no em dash. Made-up data only."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "pstviewer" / "static"
JS = (STATIC / "app.js").read_text(encoding="utf-8")
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
_NO_NODE = shutil.which("node") is None


def _slice(start: str, end: str) -> str:
    a = JS.index(start)
    return JS[a:JS.index(end, a)]


def _node(code: str):
    src = _slice("  const ASK_V2_MARK", '  /** "12 KB') + _slice("  /** A value as its format writes it", "  const askV2Len")
    out = subprocess.run(["node", "-e", src + "\nconsole.log(JSON.stringify(" + code + "));"],
                         capture_output=True, text=True, timeout=30, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(_NO_NODE, reason="needs node")
def test_markers_split_the_words_and_place_the_blocks():
    text = "\n".join(["Intro **bold**.", "[[table:rs_3]]", "Between.", "  [[chart:c1]]  ", "[[file:f-1.x]]",
                      "Inline [[table:rs_3]] is words.", "```", "[[table:rs_3]]", "```", "~~~", "[[chart:c1]]", "~~~",
                      "[[video:v1]]", "End."])
    parts = _node(f"askV2Parts({json.dumps(text)})")
    assert parts == [
        {"text": "Intro **bold**."}, {"type": "table", "id": "rs_3"}, {"text": "Between."}, {"type": "chart", "id": "c1"},
        {"type": "file", "id": "f-1.x"},
        # a marker is a line of its own; inside a code block it is code, as written
        {"text": "Inline [[table:rs_3]] is words.\n```\n[[table:rs_3]]\n```\n~~~\n[[chart:c1]]\n~~~"},
        # a marker of a kind there is no block of is still a marker: it draws nothing (v2Nodes)
        {"type": "video", "id": "v1"}, {"text": "End."}]
    assert _node('askV2Parts("")') == [{"text": ""}]          # drawn as nothing: blank words are skipped


@pytest.mark.skipif(_NO_NODE, reason="needs node")
def test_values_and_axis_ticks_read_as_charts_py_writes_them():
    got = _node('[askV2Value(1250, {type: "number"}), askV2Value(1250.5, {type: "currency", symbol: "$"}), '
                'askV2Value(-3, {type: "currency", symbol: "\u20ac", decimals: 0}), askV2Value(0.25, {type: "percent"}), '
                'askV2Value(null, {}), askV2Tick(15000, {type: "currency", symbol: "$"}, 5000, 20000), '
                'askV2Tick(0, {type: "currency", symbol: "$"}, 5000, 20000), askV2Tick(2500000, {}, 500000, 3000000), '
                'askV2Tick(750, {}, 250, 1000), askV2Tick(0.2, {type: "percent"}, 0.2, 0.6), askV2Ticks(0, 17250.5)]')
    assert got[:10] == ["1,250", "$1,250.50", "-\u20ac3", "25.0%", "", "$15K", "$0", "2.5M", "750", "20%"]
    ticks = got[10]
    assert ticks["ticks"][0] == 0 and ticks["ticks"][-1] >= 17250.5 and ticks["step"] in (2500, 5000)


def test_no_depth_choice_left_in_the_page():
    """Routing is automatic (docs/ask-requirements.md, section 4): no Moderate/In depth toggle, no depth sent."""
    assert "chat-depth" not in JS and "chat-depth" not in CSS
    assert "ASK_DEPTH_NOTE" not in JS and "setDepth" not in JS and "depth: this.depth()" not in JS
    assert '"How much to read"' not in JS


def test_v2_draws_from_the_contract_routes():
    assert "${base}/results/${encodeURIComponent(id)}" in JS
    assert "${base}/files/${encodeURIComponent(id)}" in JS
    assert "if (info.d && info.d.answer && info.d.answer.v === 2) return this.v2Nodes(info, state);" in JS
    # a row opens its own email in a new tab, as every other table of the chat
    assert "askRowOpen([{ item_id: item }], opts.base)" in JS
    # no style attribute anywhere in it: the site's content security policy refuses them
    v2 = _slice("answer v2: the AI's words", "  const Chat = {")
    assert not re.search(r"\bstyle:", v2)


def test_no_em_dash_in_the_new_words():
    v2 = _slice("answer v2: the AI's words", "  const Chat = {") + _slice("    v2Nodes(info, state) {", "    citeNumbers(info) {")
    assert "\u2014" not in v2
