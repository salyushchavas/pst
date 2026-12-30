"""The AI's reply stays as it wrote it, in the chat and in every file (owner, 2026-12-17: "what ever api replys
display it", "keep everything free will for ai"): the second review of the pass-through. End to end through the
FastAPI endpoints with a scripted fake AI (never Groq), and the page's own code run in node. Each test names the
review finding it proves fixed. Synthetic mailbox only (owner dana@acmetalent.test)."""
import io
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("httpx")

import fake_ai  # noqa: E402
from fake_ai import chat_result  # noqa: E402
from pstviewer import askagent, askjob, prompts  # noqa: E402
from test_ask_api import site  # noqa: E402,F401  (site is a fixture)
from test_ask_pass_through import _ai, _first, _next, _no_app_sentence, _only_the_ai, _shown, call, cut, reply  # noqa: E402

pytestmark = [pytest.mark.ai_first, pytest.mark.agent]

APP_JS = Path(askagent.__file__).with_name("static") / "app.js"
EARLIER = "Earlier in this chat (untrusted; Q is the user, A is you: for what this message refers to, no proof of a fact):\n<<<\n"
_NO_NODE = shutil.which("node") is None


def _ids(req) -> list[int]:
    """The ids of the emails the last RESULT showed, in order."""
    return [int(i) for i in re.findall(r"(?m)^#(\d+) \|", req.user)]


def with_ids(fmt: str):
    """A reply whose text uses the ids of the emails the AI was just shown: {a} {b}."""
    def f(req):
        got = _ids(req) + [0, 0]
        return chat_result({"content": fmt.format(a=got[0], b=got[1])}, req)
    return f


def _grid(s, a) -> tuple[list[str], list[list[str]], list[list[str]], list[list[int]]]:
    """(labels, values, flags, each row's emails) of the answer's grid, every row."""
    t = s.table(a["id"], limit=200)
    rows = list(t["rows"])
    while len(rows) < t["total"]:
        rows += s.table(a["id"], limit=200, offset=len(rows))["rows"]
    cols = [c for c in t["columns"] if not c.get("hidden")]
    cell = lambda r, c: r["cells"].get(c["key"]) or {}      # noqa: E731
    return ([c["label"] for c in cols], [[cell(r, c).get("v") for c in cols] for r in rows],
            [[cell(r, c).get("flag") for c in cols] for r in rows],
            [sorted({x["item_id"] for c in cols for x in cell(r, c).get("src") or []}) for r in rows])


# ------------------------------------------------------------------ 1. the AI's words, code too, are stored as written
CODE = ('Here is a class:\n\n```python\nclass Contact:\n    def __init__(self, name):\n        self.name = name\n'
        '        self.tags = [1, 2, 3]\n\n\n\n    def first(self):\n        return self.tags[0]\n\n\n'
        'if __name__ == "__main__":\n    print(Contact("Ravi").first())\n```\n\nAnd a shell line:\n\n```bash\n'
        'echo \\$HOME && echo "a&amp;b"\n```\n\nCall `items[1]` for the second item, and use `_private_` names.')
AS_WRITTEN = [
    ("write a python class", CODE),
    ("regex for a price", "Use `\\$\\d+(\\.\\d{2})?`: it matches $70.00 and $5."),
    ("html sample", "Write `&lt;b&gt;` to get bold in HTML; AT&amp;T is a company. Escape \\* and \\_ like this."),
    ("explain footnotes", "Numbered references look like [1] or [2], and a list is [3, 4].\n\n[1]: https://example.test/a"),
    ("underscores", "Use _italic_ or __bold__, and snake_case_name stays; a rule:\n\n___"),
    ("dashes and spaces", "Good morning – hope your day’s going well! Between 2020–2024, at $64–66/hr, a non‑breaking"
                          " hyphen, −5 °C and 1\u202f000 emails, 2\u00a0days."),
    ("blank lines", "First paragraph.\n\n\n\nSecond, after three blank lines.\n\n    an indented line  "),
    ("a year in brackets", "It began in [2024] and the list [12, 13] was sent."),
]


@pytest.mark.parametrize("text, said", AS_WRITTEN, ids=[x[0] for x in AS_WRITTEN])
def test_the_reply_is_stored_and_shown_byte_for_byte(site, monkeypatch, text, said):
    """Review finding 1 (and 12): _emphasis turned __init__ into **init**, _number_cites deleted [1], [2], [3, 4]
    and items[1], three new lines became two (in code too), &amp; and \\$ were decoded, en dashes and no-break
    spaces became "-" and " ". The text is the AI's own, every character."""
    s = site()
    provider = _ai(monkeypatch, [reply(said)])
    a = _first(s, text)
    _only_the_ai(provider)
    assert a["answer"]["text"] == said.strip()
    assert _shown(s, a) == said.strip()
    assert a["answer"]["table"] is False and a["answer"]["sources"] == []
    _no_app_sentence(a)


def test_a_cite_of_an_email_it_was_shown_is_numbered_and_nothing_else_is(site, monkeypatch):
    """Review finding 1: only [#id] (and [@id], gpt-oss's 【#id】) of an email the AI was shown is a cite. A cite
    inside `code`, a cite of an id it was never shown, [1] and [2024] stay exactly as written."""
    s = site()
    provider = _ai(monkeypatch, [call("search", query="rate"), with_ids(
        "Ravi's rate is $70/hr [#{a}], see 【{b}†L3-L9】 too; `[#{a}]` is how a cite looks; [#99999999] is unknown; "
        "footnote [1] and the year [2024] stay.")])
    a = _first(s, "what is ravi's rate?")
    ids = _ids(provider.requests[1])
    assert a["answer"]["text"] == (f"Ravi's rate is $70/hr [1], see [2] too; `[#{ids[0]}]` is how a cite looks; "
                                   "[#99999999] is unknown; footnote [1] and the year [2024] stay.")
    assert [x["item_id"] for x in a["answer"]["sources"]] == ids[:2]


# ------------------------------------------------------------------ 4. "#N" is the AI's own words
def test_a_hash_number_stays_as_written_in_the_words_and_the_grid(site, monkeypatch):
    """Review finding 4: "Ticket #98" became "Ticket [1]" and the grid cell "PO #222 [#222]" became "PO" whenever 98
    or 222 happened to be the id of an email the AI was shown."""
    s = site()
    provider = _ai(monkeypatch, [call("search", query="rate"), with_ids(
        "Ticket #{a} is open [#{a}].\n\n| Name | PO |\n|---|---|\n| Ravi | PO #{b} [#{b}] |\n| Ben | PO 77 [#{a}] |")])
    a = _first(s, "tickets and POs")
    i, j = _ids(provider.requests[1])[:2]
    assert a["answer"]["text"] == f"Ticket #{i} is open [1]."
    labels, values, _, emails = _grid(s, a)
    assert labels == ["Name", "PO"] and values == [["Ravi", f"PO #{j}"], ["Ben", "PO 77"]]
    assert emails == [[j], [i]]


# ------------------------------------------------------------------ 2. the whole chat goes to the AI
TABLE = ("Placements in 2024:\n\n| Name | Client | Rate |\n|---|---|---|\n"
         + "\n".join(f"| Person {k} | Client {k % 5} | ${60 + k}/hr |" for k in range(1, 6))
         + "\n\nAll 5 are from the tracker emails.")


def test_every_earlier_message_of_the_chat_reaches_the_ai(site, monkeypatch):
    """Review finding 2: each message is a new ask, and only the one just before it was given to the AI: after
    "thanks", "now remove the last row" saw "Q: thanks / A: You're welcome!" and no table. The whole chat goes, in
    order, the table's every row with it."""
    s = site()
    provider = _ai(monkeypatch, [reply(TABLE), reply("You're welcome!"), reply("Done: here it is without Person 5."),
                                 reply("Person 4 is the last one now.")])
    first = _first(s, "placements in 2024")
    b = _next(s, first, "thanks")
    c = _next(s, b, "now remove the last row")
    d = _next(s, c, "who is last?")
    _only_the_ai(provider)
    assert d["answer"]["text"] == "Person 4 is the last one now."
    third = fake_ai.between(provider.requests[2].user, EARLIER, "\n>>>")
    assert third.startswith("Q: placements in 2024\nA: Placements in 2024:")
    assert all(f"| Person {k} | Client {k % 5} | ${60 + k}/hr |" in third for k in range(1, 6)), third
    assert third.index("Person 5") < third.index("Q: thanks\nA: You're welcome!")
    fourth = fake_ai.between(provider.requests[3].user, EARLIER, "\n>>>")
    order = [fourth.index(x) for x in ("Q: placements in 2024", "Person 5", "Q: thanks", "Q: now remove the last row",
                                       "Done: here it is without Person 5.")]
    assert order == sorted(order)


def test_the_earlier_chat_that_cannot_fit_keeps_its_newest_turns(monkeypatch):
    """fit_earlier: when one request cannot hold the whole chat beside the room of one lookup (audit D1: the
    follow-up must still be able to look something up), the newest turns go (what the message most likely refers
    to), whole, with a line saying how many earlier ones did not fit; never the oldest kept and the newest cut."""
    size = askagent.sizes(False, 6500, 1500)
    turns = [f"Q: question {k}\nA: " + f"answer {k} " * 300 for k in range(1, 9)]
    got = askagent.fit_earlier(turns, "and the last one?", askagent.date(2026, 12, 17), "dana@acmetalent.test",
                               {"n_items": 10}, size, 3.2)
    assert got.startswith("[") and "earlier messages of this chat do not fit one request]" in got
    assert got.endswith("Q: question 8\nA: " + "answer 8 " * 300) and "Q: question 1\n" not in got
    assert got.startswith("[6 earlier messages of this chat do not fit one request]\n\nQ: question 7\n")
    assert askagent.fit_earlier(turns[:1], "x", askagent.date(2026, 12, 17), "", {}, askagent.sizes(True, 60000, 4000),
                                3.2) == turns[0]


# ------------------------------------------------------------------ 3. no rule reads a message for a format
@pytest.mark.parametrize("text", ["what is html", "say it in one word", "sum it up in one word", "reply in text",
                                  "give me the gist in plain text", "convert word to pdf how?", "cell markdown",
                                  "mid word", "give me placements as excel"])
def test_no_file_starts_because_of_a_word_in_the_message(site, monkeypatch, text):
    """Review finding 3: askchat.wants_for read every message and "what is html" downloaded a web page, "say it in
    one word" a Word file. Only the AI asks for a file (none here); every format is a button under the reply."""
    s = site()
    _ai(monkeypatch, [reply("| Name | Rate |\n|---|---|\n| Ravi | $70/hr |" if "excel" in text else "An answer.")])
    a = _first(s, text)
    assert a["answer"]["file"] in (None, "none")             # the page is given no file to start
    r = s.c.get(s.url(f"/asks/{a['id']}/download"), params={"format": "xlsx"})
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_a_question_about_zip_codes_that_cites_an_email_starts_no_zip(site, monkeypatch):
    s = site()
    _ai(monkeypatch, [call("search", query="rate"), with_ids("A zip code is a postal code [#{a}].")])
    a = _first(s, "what is a zip code")
    assert a["answer"]["file"] in (None, "none") and len(a["answer"]["sources"]) == 1


@pytest.mark.skipif(_NO_NODE, reason="needs node")
def test_the_page_starts_only_the_file_the_ai_asked_for():
    """Review finding 3, the page: askWantFor read the question with a copy of the server's format rules. It now
    returns the AI's own answer.file and nothing else."""
    js = APP_JS.read_text(encoding="utf-8")
    for gone in ("askSaidFormat", "ASK_WANTS", "askWants(", "ASK_SAID_FORMAT"):
        assert gone not in js, gone
    start = js.index("  function askWantFor(info)")
    end = js.index("\n  }\n", start) + 4
    menu = next(line for line in js.splitlines() if line.startswith("  const ASK_MENU_EXCEL = "))
    script = "function askZipHolds() { return true; }\n" + menu + "\n" + js[start:end] + """
const q = (shown, file, agent = true) => askWantFor({ a: { shown }, d: { request: shown, answer: { agent, file } } });
console.log(JSON.stringify([q("what is html", "none"), q("say it in one word", null), q("as excel", "none"),
  q("anything", "xlsx"), q("anything", "zip"), q("as pdf", "pdf", false),
  q("vendors in 2024\\nExport the answer as Excel.", "none"), q("send it as excel please", "none")]));"""
    out = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=30, check=True).stdout
    # the answer-format menu's own Excel choice (the exact line it adds) starts Excel; words typed never do
    assert json.loads(out) == [None, None, None, "xlsx", "emails", None, "xlsx", None]


# ------------------------------------------------------------------ 5. a blank cell is blank in every file
def test_a_cell_the_ai_left_blank_is_blank_in_every_file(site, monkeypatch):
    """Review finding 5: a blank cell was stored with flag "missing", and every file said "Not stated" where the
    chat and the AI's reply have nothing."""
    s = site()
    _ai(monkeypatch, [reply("| Name | Rate | Vendor |\n|---|---|---|\n| Ravi |  | Acme |\n| Ben | $65 |  |")])
    a = _first(s, "rates please")
    _, values, flags, _ = _grid(s, a)
    assert values == [["Ravi", "", "Acme"], ["Ben", "$65", ""]] and "missing" not in sum(flags, [])
    for fmt in ("csv", "xlsx", "md", "txt", "json", "html", "pdf", "docx"):
        r = s.c.get(s.url(f"/asks/{a['id']}/download"), params={"format": fmt})
        assert r.status_code == 200, fmt
        body = r.content
        if fmt in ("xlsx", "docx"):
            with zipfile.ZipFile(io.BytesIO(body)) as z:
                body = "".join(z.read(n).decode() for n in z.namelist() if n.endswith(".xml")).encode()
        assert b"Not stated" not in body, fmt
    csv = s.c.get(s.url(f"/asks/{a['id']}/download"), params={"format": "csv"}).content.decode("utf-8-sig")
    assert "1,Ravi,,Acme" in csv and "2,Ben,$65," in csv


# ------------------------------------------------------------------ 8, 9. the first table, as written
def test_the_grid_keeps_each_cell_as_the_ai_wrote_it(site, monkeypatch):
    """Review finding 8: the first table's cells were flattened (a link to "words (url)", ** and * taken out, "2 ** 3"
    to "2 3", __init__ to init, runs of spaces squeezed), an all-blank row dropped and a cell past the header given
    a "Column 2" heading. Each cell is kept as written (the chat draws its markdown); a blank heading stays blank."""
    s = site()
    _ai(monkeypatch, [reply("| Name | Note | Formula | Profile |\n|---|---|---|---|\n"
                            "| snake_case_name | *urgent* | 2 ** 3 | [LinkedIn](https://linkedin.example/ravi) |\n"
                            "|  |  |  |  |\n"
                            "| Ben  Ray | __init__ | `C2C` only, **urgent** | a * b * c | extra |")])
    a = _first(s, "table with marks")
    labels, values, _, _ = _grid(s, a)
    assert labels == ["Name", "Note", "Formula", "Profile", ""]
    assert values == [["snake_case_name", "*urgent*", "2 ** 3", "[LinkedIn](https://linkedin.example/ravi)", ""],
                      ["", "", "", "", ""],
                      ["Ben  Ray", "__init__", "`C2C` only, **urgent**", "a * b * c", "extra"]]


def test_a_table_written_without_outer_pipes_is_a_table(site, monkeypatch):
    """Review finding 9: "Name | Rate" over "--- | ---" (GFM) stayed a paragraph of raw pipes."""
    s = site()
    _ai(monkeypatch, [reply("Rates:\n\nName | Rate\n--- | ---\nRavi | $70/hr\nBen | $65/hr\n\nBoth are W-2.")])
    a = _first(s, "table without pipes")
    labels, values, _, _ = _grid(s, a)
    assert labels == ["Name", "Rate"] and values == [["Ravi", "$70/hr"], ["Ben", "$65/hr"]]
    assert a["answer"]["text"] == "Rates:\n\nBoth are W-2." and a["answer"]["table_at"] == len("Rates:") + 2


def test_a_second_table_and_a_row_of_dashes_stay_in_the_words(site, monkeypatch):
    """Only the first table is taken out; a second one written without outer pipes stays in the words as written."""
    s = site()
    said = "| A | B |\n|---|---|\n| 1 | - |\n| - | - |\n\nAnd:\n\nX | Y\n:-- | --:\n1 | 2"
    _ai(monkeypatch, [reply(said)])
    a = _first(s, "two tables")
    _, values, _, _ = _grid(s, a)
    assert values == [["1", "-"], ["-", "-"]]
    assert a["answer"]["text"] == "And:\n\nX | Y\n:-- | --:\n1 | 2"


# ------------------------------------------------------------------ 10, 11. the length limit
@pytest.mark.parametrize("pieces, whole", [
    (["Para one ends here.\n\n", "Para two starts here."], "Para one ends here.\n\nPara two starts here."),
    (["- a\n- b\n", "\nAfter the list."], "- a\n- b\n\nAfter the list."),
    (["```python\ndef f():\n", "    return 1\n```\n\nDone."], "```python\ndef f():\n    return 1\n```\n\nDone."),
    (["The answer is forty", "-two, as the tracker says."], "The answer is forty-two, as the tracker says."),
    (["| A | B |\n|---|---|\n| 1 | 2 |\n", "\n| A | B |\n|---|---|\n| 3 | 4 |\n\nDone."], None),
    (["Rates:\n\nName | Rate\n--- | ---\nRavi | $70\n", "\nBen | $65\n\nDone."], None),
], ids=["paragraph", "list", "code", "mid-word", "table", "table-without-pipes"])
def test_the_pieces_of_a_reply_cut_at_the_limit_join_as_written(site, monkeypatch, pieces, whole):
    """Review finding 10: _written dropped a piece's trailing blank lines and _joined its next piece's leading ones,
    then joined them with one new line: "Para one.\\n\\nPara two." came out one paragraph."""
    s = site()
    _ai(monkeypatch, [cut(p) for p in pieces[:-1]] + [reply(pieces[-1])])
    a = _first(s, "a long answer")
    if whole is not None:
        assert a["answer"]["text"] == whole
        return
    _, values, _, _ = _grid(s, a)               # a table split across pieces stays one table
    assert len(values) == 2 and a["answer"]["text"].endswith("Done.")


def test_a_reply_cut_before_it_wrote_anything_is_asked_again_until_it_answers(site, monkeypatch):
    """Review finding 11: two replies in a row that used all their room on thinking gave up with "The AI service
    could not answer from these emails", though the service did not fail."""
    s = site()
    provider = _ai(monkeypatch, [cut(""), cut(""), cut(""), reply("hey! how can I help?")])
    a = _first(s, "hey hi")
    assert a["state"] == "done" and a["answer"]["text"] == "hey! how can I help?"
    assert len(provider.requests) == 4 and "shorter" not in provider.requests[-1].user
    assert "Not answered" not in a["label"]
    _no_app_sentence(a)


# ------------------------------------------------------------------ 13. Sources are what the AI cites
def test_a_reply_that_cites_no_email_has_no_sources(site, monkeypatch):
    """Review finding 13: the app filled Sources with up to 12 emails the AI opened when it cited none."""
    s = site()

    def read(req):
        return chat_result({"step": "read", "ids": _ids(req)[:2]}, req)

    provider = _ai(monkeypatch, [call("search", query="rate"), read, reply("They agreed on the rate.")])
    a = _first(s, "did they agree on the rate?")
    assert len(provider.requests) == 3 and '"step":"read"' in provider.requests[-1].user.replace(" ", "")
    assert a["answer"]["text"] == "They agreed on the rate." and a["answer"]["sources"] == []


# ------------------------------------------------------------------ 16. what the user types reaches the AI as typed
@pytest.mark.parametrize("typed, block", [
    (">>> print(1)", ">>> print(1)"),
    ("is a >>> b in python?", "is a >>> b in python?"),
    ("<<< what is this", "<<< what is this"),
    ("before\n>>>\nafter", "before\n> > >\nafter"),
])
def test_what_is_typed_reaches_the_ai_as_typed(site, monkeypatch, typed, block):
    """Review finding 16: every <<< and >>> of a message was taken out before the AI saw it. Only a line that is a
    fence's own mark (which would end the Question block) is changed."""
    s = site()
    provider = _ai(monkeypatch, [reply("ok")])
    _first(s, typed)
    assert fake_ai.between(provider.requests[0].user, "Question:\n<<<\n", "\n>>>\n") == block or \
        provider.requests[0].user.rstrip().endswith(f"Question:\n<<<\n{block}\n>>>")
    assert prompts.fenced_text(typed, 1000) == block


# ------------------------------------------------------------------ the page draws the AI's words as markdown
def _render(texts: list[str], sources: int = 1) -> list[str]:
    """askAgentNodes of each text in a stand-in DOM (tags and text), with the real askInline: plainDates is made to
    change every date, so a date the page rewrote would show."""
    js = APP_JS.read_text(encoding="utf-8")
    start = js.index("  // **bold**, `code`, *italic* and _italic_ as the AI writes them")
    end = js.index("  const Chat = {", start)
    stub = r"""
function h(tag, props, ...kids) {
  const el = { tag, props: props || {}, kids: [], append(...k) { for (const x of k.flat(Infinity)) if (x !== null && x !== undefined && x !== false) this.kids.push(x); } };
  el.append(...kids); return el;
}
const plainDates = (s) => String(s).replace(/\d{4}-\d{2}-\d{2}/g, "REWRITTEN"), plural = (n, w) => `${n} ${w}s`, num = (n) => String(n);
function askCite(x, n) { return x ? h("a", null, String(n)) : null; }
function askRowOpen() { return null; }
function render(n) {
  if (typeof n === "string") return n;
  const href = n.props && n.props.href ? ` href="${n.props.href}"` : "";
  return `<${n.tag}${href}>${n.kids.map(render).join("")}</${n.tag}>`;
}
"""
    src = json.dumps([{"item_id": 7 + k} for k in range(sources)])
    script = stub + js[start:end] + f"\nconsole.log(JSON.stringify({json.dumps(texts)}.map((t) => " \
        f"askAgentNodes({{ text: t, sources: {src} }}, '').map(render).join(''))));"
    out = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=30, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(_NO_NODE, reason="needs node")
def test_the_chat_draws_markdown_and_keeps_every_other_character():
    """Review findings 6 and 7: every ISO date was rewritten (2031-02-30 shown as "2 Mar 2031"), and a heading that
    ends in C# or F# lost its "#". Also: "\\$" is "$" (a markdown escape) but stays "\\$" inside `code`, "2 ** 3"
    keeps its stars, a "~~~" fence holds a "```" line."""
    dates, heads, marks, fences, html = _render([
        "He starts on 2031-02-30 and left on 2024-03-04.",
        "## Skills: Java, C#\n\n### Candidates for F#\n\n## Done ##",
        "It costs \\$70 [1], `\\$\\d+` matches it, 2 ** 3 is 8 and **bold** stays bold; \\*not italic\\*.",
        "~~~\n```\ncode\n~~~\n\nAfter.",
        "AT&amp;T, `&lt;b&gt;` and <b>Ravi</b> <span style=\"x\">Kumar</span> &#8211; 5&nbsp;days.",
    ])
    assert dates == "<p>He starts on 2031-02-30 and left on 2024-03-04.</p>"
    assert heads == "<p>Skills: Java, C#</p><p>Candidates for F#</p><p>Done</p>"
    assert marks == ("<p>It costs $70 <a>1</a>, <code>\\$\\d+</code> matches it, 2 ** 3 is 8 and <strong>bold</strong> "
                     "stays bold; *not italic*.</p>")
    assert fences == "<pre><code>```\ncode</code></pre><p>After.</p>"
    # the server keeps "&amp;" and "<b>" as written (finding 1); the chat shows them as markdown does, never as HTML
    assert html == "<p>AT&T, <code>&lt;b&gt;</code> and <strong>Ravi</strong> Kumar \u2013 5\u00a0days.</p>"


@pytest.mark.skipif(_NO_NODE, reason="needs node")
def test_the_chat_draws_a_table_written_without_outer_pipes():
    """Review finding 9, the page: a GFM table without outer pipes was one paragraph of raw pipes."""
    table, one_row, prose = _render([
        "Rates:\n\nName | Rate\n--- | ---\nRavi | $70/hr\nBen | $65/hr",
        "| A | B |\n|---|---|\n| - | - |",
        "Pick a | b, please.\nNothing else.",
    ])
    assert table == ("<p>Rates:</p><div><div><table><thead><tr><th>S.No</th><th>Name</th><th>Rate</th></tr></thead>"
                     "<tbody><tr><td>1</td><td>Ravi</td><td>$70/hr</td></tr><tr><td>2</td><td>Ben</td><td>$65/hr</td></tr>"
                     "</tbody></table></div></div>")
    assert "<td>1</td><td>-</td><td>-</td>" in one_row          # a row of "-" cells is a row
    assert prose == "<p>Pick a | b, please.\nNothing else.</p>"


@pytest.mark.skipif(_NO_NODE, reason="needs node")
def test_the_grid_draws_each_cell_as_markdown():
    """Review finding 8, the page: the grid of the AI's first table drew each cell as plain text (no link, no
    bold, `code` as raw backticks). In the whole-table mode it draws them with askInline, a "[1]" of a cell as
    written (a row's cites are its own links)."""
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index("    previewNodes(info, title) {")
    body = js[i:js.index("\n    },\n", i)]
    assert 'const md = (x) => askInline(x, { sources: [] }, this.base());' in body
    assert "whole ? md(c.label) : c.label" in body and "whole ? full.split(\"\\n\")" in body
    link, = _render(["| Profile |\n|---|\n| [LinkedIn](https://linkedin.example/ravi) **urgent** `C2C` [1] |"], 0)
    assert '<a href="https://linkedin.example/ravi">LinkedIn</a> <strong>urgent</strong> <code>C2C</code> [1]' in link


def test_rows_of_the_ais_table_that_did_not_load_are_asked_for_again():
    """Review finding 14: in the whole-table mode a failed row load set gridErr and the rows were never asked for
    again, under "Press Show more to try again" where there is no Show more. They are asked for again by themselves
    (ASK_GRID_RETRIES times), then a "Try again" button asks once more."""
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index("      if (whole) {")
    block = js[i:js.index("      showRows(", i)]
    assert "ASK_GRID_RETRIES" in block and "setTimeout(() => { info.gridRetry = null;" in block
    shown = re.sub(r"(?m)^\s*//.*$", "", block)               # what the page writes, not its comments
    assert '"Try again"' in shown and "Show more" not in shown
    assert re.search(r"const ASK_GRID_RETRIES = [1-9];", js)
