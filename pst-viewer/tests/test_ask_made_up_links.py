"""The owner's problem list #2: an answer never shows a download link the AI made up as a link to open. The server
lists the web links an answer writes that no RESULT of its ask holds (askagent.links_not_in_results); the chat shows
each as its words with a warning, never as a link. The AI's words stay as written; a real link stays a link."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from pstviewer import askagent

APP_JS = Path(__file__).resolve().parents[1] / "pstviewer" / "static" / "app.js"
REAL = "https://files.contoso.example/share/report-2024.pdf?id=77"
FAKE = "https://downloads.northwind.example/get/report.pdf"


def test_a_link_in_no_result_is_listed_and_a_real_one_is_not():
    seen = [f"From: Dana Whitfield\nPlease download the report here: {REAL}\n", "Ravi Kumar sent 3 files."]
    text = (f"The report is here: [Download the report]({REAL}) [1]\n\nA copy: {FAKE}\n\n"
            "Write to [Ravi](mailto:ravi@fabrikam.example).\n[[table:people]]")
    assert askagent.links_not_in_results(text, seen) == [FAKE]
    assert askagent.links_not_in_results(f"See {REAL.rstrip('7')}7/", seen) == []      # a trailing / is the same
    assert askagent.links_not_in_results("No links at all.", seen) == []


def _render(href: str, words: str, unseen: list[str]) -> dict:
    js = APP_JS.read_text(encoding="utf-8")
    m = re.search(r"  const ASK_LINK_UNSEEN = [\s\S]*?\n  function askLink\(words, href, ans\) \{[\s\S]*?\n  \}\n", js)
    assert m, "askLink with its made-up link rule"
    h = ("const h = (tag, attrs, ...kids) => ({ tag, cls: attrs && attrs.class, href: attrs && attrs.href, "
         "text: kids.flat().map((k) => (typeof k === 'string' ? k : k.text)).join('') });\n")
    ans = {"checks": {"links_not_in_results": unseen}}
    script = h + m.group(0) + f"\nconsole.log(JSON.stringify(askLink({json.dumps(words)}, {json.dumps(href)}, " \
                              f"{json.dumps(ans)})));"
    return json.loads(subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=30,
                                     check=True).stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_chat_shows_a_made_up_link_as_words_with_a_warning_and_a_real_one_as_a_link():
    fake = _render(FAKE, "Download", [FAKE])
    assert fake["tag"] == "span" and fake.get("href") is None
    assert FAKE in fake["text"] and "not found in the emails Ask read" in fake["text"]
    real = _render(REAL, "Download the report", [FAKE])
    assert real["tag"] == "a" and real.get("href") == REAL and real.get("cls") == "chat-link-out"
    mail = _render("mailto:ravi@fabrikam.example", "Ravi", ["mailto:ravi@fabrikam.example"])
    assert mail["tag"] == "a"                   # only web links are checked
