"""The fixes of the end-to-end and audit review of the pass-through (2026-12-17): the chat shows what the AI wrote,
and every download holds what the chat shows, laid out neatly. One test (or more) per finding, named in its
docstring. End to end through the FastAPI endpoints with a scripted fake AI (never Groq), the lookup loop driven
directly where a request's size is the point, and the page's own code run in node. Made-up names only (Kavya
Raghunathan, Ravi Kumar, Northwind, Bluepeak, Contoso, Rhea Castellan)."""
import csv
import html as htmllib
import io
import json
import re
import shutil
import subprocess
import zipfile
from datetime import date
from pathlib import Path

import pypdf
import pytest

pytest.importorskip("httpx")

import fake_ai  # noqa: E402
from fake_ai import chat_result  # noqa: E402
from pstviewer import askagent, askexport, askjob, config, indexdb, llm, pdfdoc  # noqa: E402
from pstviewer import app as web  # noqa: E402
from pstviewer.aitypes import OutputTruncated, RequestTooLarge  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.ratelimit import Ledger, Limiter  # noqa: E402
from test_ask_agent_product import _ask_dir, _Lookup  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)
from test_ask_export import read_sheet, sheet_names  # noqa: E402
from test_ask_pass_through import _ai, _first, _next, _shown, call, cut, reply  # noqa: E402

APP_JS = Path(askagent.__file__).with_name("static") / "app.js"
EARLIER = "Earlier in this chat (untrusted; Q is the user, A is you: for what this message refers to, no proof of a fact):\n<<<\n"
TODAY = date(2024, 7, 1)
_NO_NODE = shutil.which("node") is None
FORMATS = ("xlsx", "csv", "pdf", "docx", "html", "md", "txt", "json")


def _ids(req) -> list[int]:
    return [int(i) for i in re.findall(r"(?m)^#(\d+) \|", req.user)]


def with_ids(fmt: str):
    """A reply whose text uses the ids of the emails the AI was just shown: {a} {b}."""
    def f(req):
        got = _ids(req) + [0, 0]
        return chat_result({"content": fmt.format(a=got[0], b=got[1])}, req)
    return f


def _files(s, a: dict, formats=FORMATS) -> dict[str, bytes]:
    out = {}
    for fmt in formats:
        r = s.c.get(s.url(f"/asks/{a['id']}/download"), params={"format": fmt})
        assert r.status_code == 200, (fmt, r.text[:300])
        out[fmt] = r.content
    return out


def _docx_xml(data: bytes) -> str:
    return zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")


def _pdf_text(data: bytes) -> str:
    return "\n".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages)


def _csv(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


def _cells(data: bytes, sheet: int = 1) -> list[tuple[str, str]]:
    return [v for row in read_sheet(data, sheet) for v in row.values()]


def _text_of(data: bytes, fmt: str) -> str:
    if fmt == "pdf":
        return _pdf_text(data)
    if fmt == "docx":
        return htmllib.unescape(re.sub(r"<[^>]+>", "", _docx_xml(data)))
    if fmt == "xlsx":
        return "\n".join(v for _, v in _cells(data))
    return data.decode("utf-8-sig")


# ------------------------------------------------------------------ E2E-2, audit-C5, qspace-files-rewrite-ai-dates
DATED = ("Ravi Kumar joined Bluepeak on 2024-03-04 and his contract ends 2031-02-30.\n\n"
         "| Name | Joined | Note |\n|---|---|---|\n| Ravi Kumar | 2024-03-04 | renewed 2025-01-15 |\n"
         "| Kavya Raghunathan | Jun 2, 2024 | started 2024-06-03 |\n\nBoth are at Northwind.")


@pytest.mark.ai_first
@pytest.mark.agent
def test_every_file_keeps_the_dates_as_the_ai_wrote_them(site, monkeypatch):
    """E2E-2 / audit-C5: the chat keeps "2024-03-04" as written, but the files turned it into "Mar 4, 2024" (and an
    Excel date) in the words and in the table. Every file holds the date as the AI wrote it."""
    s = site()
    _ai(monkeypatch, [reply(DATED)])
    a = _first(s, "when did they join?")
    assert _shown(s, a).count("2024-03-04") == 2
    got = _files(s, a)
    for fmt in ("md", "txt", "html", "json", "docx", "pdf"):
        text = _text_of(got[fmt], fmt)
        for d in ("2024-03-04", "2031-02-30", "2025-01-15", "2024-06-03", "Jun 2, 2024"):
            assert d in text, (fmt, d)
        assert "Mar 4, 2024" not in text and "4 Mar 2024" not in text, fmt
    rows = _csv(got["csv"])
    assert rows[0] == ["S.No", "Name", "Joined", "Note"]
    assert rows[1] == ["1", "Ravi Kumar", "2024-03-04", "renewed 2025-01-15"]
    assert rows[2][2] == "Jun 2, 2024"
    cells = _cells(got["xlsx"])
    assert ("str", "2024-03-04") in cells and ("str", "Jun 2, 2024") in cells
    assert not any(kind == "n" and v.isdigit() and 40000 < int(v) < 60000 for kind, v in cells), "an Excel date"


# ------------------------------------------------------------------ E2E-3, audit-C6
DRAFT = ("# Draft\n\nHere is a *short* **draft** ([our site](https://acmetalent.test/jobs)), use `C2C`:\n\n"
         "```python\nclass Contact:\n    def __init__(self, name):\n        self.name = name\n\n\n"
         "    def first(self):\n        return self.name\n```\n\nThanks.")


@pytest.mark.ai_first
@pytest.mark.agent
def test_a_code_block_italic_code_and_links_are_kept_in_every_file(site, monkeypatch):
    """E2E-3 / audit-C6: in the files a code block lost its indentation and blank lines (or became a list or a
    table), *italic* and `code` kept their marks as raw characters, and a link lost its address. Each file keeps
    the block line for line (fenced in Markdown, indented in text, <pre> in HTML, Consolas in Word and Excel,
    Courier in PDF), and the words read as the chat shows them."""
    s = site()
    _ai(monkeypatch, [reply(DRAFT)])
    a = _first(s, "write a class")
    got = _files(s, a)
    md = got["md"].decode("utf-8")
    assert "```python\nclass Contact:\n    def __init__(self, name):\n        self.name = name\n\n\n    def first" in md
    assert md.count("```") == 2
    assert "*short*" in md and "**draft**" in md and "`C2C`" in md and "[our site](https://acmetalent.test/jobs)" in md
    txt = got["txt"].decode("utf-8-sig").replace("\r\n", "\n")
    assert "    class Contact:\n        def __init__(self, name):\n            self.name = name" in txt
    assert "a short draft (our site (https://acmetalent.test/jobs)), use C2C:" in txt
    assert "*short*" not in txt and "`C2C`" not in txt and "C2C" in txt
    html = got["html"].decode("utf-8")
    assert "<pre><code>class Contact:\n    def __init__(self, name):" in html
    assert '<a href="https://acmetalent.test/jobs"' in html and "<em>short</em>" in html and "<code>C2C</code>" in html
    docx = _docx_xml(got["docx"])
    assert "Consolas" in docx and "    def __init__(self, name):" in docx
    pdf = _pdf_text(got["pdf"])
    assert "class Contact:" in pdf and "def __init__(self, name):" in pdf
    assert b"/Courier" in got["pdf"]
    xl = "\n".join(v for _, v in _cells(got["xlsx"]))
    assert "    def __init__(self, name):" in xl
    js = json.loads(got["json"])
    assert "```python\nclass Contact:\n    def __init__(self, name):" in js["answer"]


def test_a_code_block_is_laid_out_line_for_line_in_markdown_and_text():
    """audit-C6, the reader: a fence (```, ~~~, longer fences) holds every line as written, an unclosed fence runs
    to the end, and a "| a | b |" or "- x" line inside it is code, never a table or a list."""
    blocks = askexport._words("Before.\n\n~~~~\n```\n| a | b |\n|---|---|\n- item\n~~~~\n\nAfter.")
    kinds = [getattr(b, "kind", type(b).__name__) for b in blocks]
    assert kinds == ["p", "code", "p"], kinds
    assert str(blocks[1]) == "```\n| a | b |\n|---|---|\n- item"
    open_ = askexport._words("Start:\n\n```\nx = 1\n\n  y = 2")
    assert [getattr(b, "kind", "") for b in open_] == ["p", "code"] and str(open_[1]) == "x = 1\n\n  y = 2"


# ------------------------------------------------------------------ E2E-4, audit-C4
SNO = ["#", "No.", "S.No", "S. No.", "S/N", "SN", "Sr", "Sr. No", "Sl", "Sl. No.", "Serial", "Serial #", "Serial No.",
       "Number", "Num", "Row", "Row #", "Row No.", "Rank", "#.", "**#**", "**S.No**", "**Rank**", "No", "S.N."]
NOT_SNO = ["ID", "Name", "Emails", "Count", "No. of emails", "#emails", "Number of emails", "Total", "Job #",
           "Ticket No.", "Position", "Year", "Ref"]


@pytest.mark.parametrize("head", SNO)
def test_a_numbering_column_by_any_common_name_is_the_tables_one_s_no(head):
    """E2E-4 / audit-C4: the server, the page and the files each had their own list of S.No names, and the files'
    was the narrowest: "Number", "S/N", "Row #", "Rank", "**#**" left two number columns (S.No and the AI's own).
    One rule (askagent.sno_head) for all of them, the page's a copy of it."""
    assert askagent.sno_head(head)
    assert askagent.own_sno(head, ["1", "2", "3."])
    assert not askagent.own_sno(head, ["1", "3", "4"])          # not 1, 2, 3 …: the AI's own numbers, kept


@pytest.mark.parametrize("head", NOT_SNO)
def test_a_column_that_only_looks_like_a_number_is_kept(head):
    assert not askagent.sno_head(head)
    assert not askagent.own_sno(head, ["1", "2", "3"])


@pytest.mark.skipif(_NO_NODE, reason="needs node")
def test_the_page_reads_s_no_names_with_the_same_rule():
    """E2E-4: the page's askSnoHead and askOwnSno give what the server's sno_head and own_sno give."""
    js = APP_JS.read_text(encoding="utf-8")
    start = js.index("  const ASK_SNO_WORDS = ")
    end = js.index("  /** \"| a | b |\" lines the AI wrote as a table", start)
    heads = SNO + NOT_SNO
    script = js[start:end] + f"\nconsole.log(JSON.stringify({json.dumps(heads)}.map((x) => " \
        "[askSnoHead(x), askOwnSno([x, 'Vendor'], [['1', 'a'], ['2)', 'b'], ['**3**', 'c']])])));"
    out = json.loads(subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=30,
                                    check=True).stdout)
    want = [[askagent.sno_head(x), askagent.own_sno(x, ["1", "2)", "**3**"])] for x in heads]
    assert out == want


@pytest.mark.ai_first
@pytest.mark.agent
@pytest.mark.parametrize("head", ["Rank", "Number", "S/N", "Row #", "**#**"])
def test_a_table_numbered_by_the_ai_has_one_s_no_in_the_chat_and_the_files(site, monkeypatch, head):
    """E2E-4 end to end: the AI's own numbering column is dropped once, everywhere: the grid shows Vendor and
    Emails (the chat adds its S.No), the CSV has one S.No first."""
    s = site()
    _ai(monkeypatch, [reply(f"| {head} | Vendor | Emails |\n|---|---|---|\n| 1 | Bluepeak | 12 |\n"
                            "| 2 | Northwind | 7 |\n| 3 | Contoso | 4 |")])
    a = _first(s, "emails by vendor")
    t = s.table(a["id"])
    assert [c["label"] for c in t["columns"] if not c.get("hidden")] == ["Vendor", "Emails"]
    got = _files(s, a, ("csv", "md", "xlsx"))
    rows = _csv(got["csv"])
    assert rows[0] == ["S.No", "Vendor", "Emails"] and rows[1] == ["1", "Bluepeak", "12"]
    md = got["md"].decode("utf-8")
    assert "| S.No | Vendor | Emails |" in md and head.strip("*") not in md.split("| S.No |")[1].split("\n")[0]


# ------------------------------------------------------------------ E2E-5
@pytest.mark.ai_first
@pytest.mark.agent
def test_the_earlier_table_reaches_the_ai_as_the_chat_shows_it(site, monkeypatch):
    """E2E-5: a follow-up was given the earlier table with no S.No column, no "|---|" line, no blank line around it
    and each row's cites after its last pipe, so "remove row 2" meant counting. It is given as the chat shows it."""
    s = site()
    provider = _ai(monkeypatch, [
        call("search", query="rate"),
        with_ids("Their rates:\n\n| Name | Rate |\n|---|---|\n| Ravi Kumar | $70/hr [#{a}] |\n"
                 "| Kavya Raghunathan | $66/hr [#{b}] |\n\nBoth are current."),
        reply("Row 2 is Kavya Raghunathan."),
    ])
    first = _first(s, "rates of Ravi and Kavya")
    a, b = _ids(provider.requests[1])[:2]
    _next(s, first, "who is in row 2?")
    earlier = fake_ai.between(provider.requests[2].user, EARLIER, "\n>>>")
    assert earlier.startswith("Q: rates of Ravi and Kavya\nA: Their rates:\n\n| S.No | Name | Rate |\n|---|---|---|\n")
    assert f"| 1 | Ravi Kumar | $70/hr [#{a}] |\n| 2 | Kavya Raghunathan | $66/hr [#{b}] |\n\nBoth are current." in earlier


# ------------------------------------------------------------------ audit-C1, qspace-file-table-cells-show-asterisks
@pytest.mark.ai_first
@pytest.mark.agent
def test_the_cells_of_the_first_table_read_as_the_chat_shows_them(site, monkeypatch):
    """audit-C1 / qspace-file-table-cells-show-asterisks: the files showed "**Bluepeak**", "`C2C`" and
    "[site](https://…)" in the first table's cells, where the chat shows bold, code and a link. Plain files hold the
    words; Markdown keeps the marks; HTML draws them."""
    s = site()
    _ai(monkeypatch, [reply("| Vendor | Terms | Site |\n|---|---|---|\n| **Bluepeak** | `C2C` only | "
                            "[jobs](https://bluepeak.test/jobs) |\n| *Contoso* | W-2 &amp; C2C | none |")])
    a = _first(s, "vendor terms")
    got = _files(s, a)
    rows = _csv(got["csv"])
    assert rows[1] == ["1", "Bluepeak", "C2C only", "jobs (https://bluepeak.test/jobs)"] or \
        rows[1][:3] == ["1", "Bluepeak", "C2C only"], rows
    assert rows[2][:3] == ["2", "Contoso", "W-2 & C2C"]
    for fmt in ("csv", "txt", "xlsx", "docx", "pdf"):
        text = _text_of(got[fmt], fmt)
        assert "**" not in text and "`" not in text and "&amp;" not in text, fmt
        assert "Bluepeak" in text and "C2C only" in text, fmt
    md = got["md"].decode("utf-8")
    assert "| 1 | **Bluepeak** | `C2C` only | [jobs](https://bluepeak.test/jobs) |" in md
    html = got["html"].decode("utf-8")
    assert "<strong>Bluepeak</strong>" in html and "<code>C2C</code>" in html and 'href="https://bluepeak.test/jobs"' in html


# ------------------------------------------------------------------ audit-C2
@pytest.mark.ai_first
@pytest.mark.agent
def test_a_second_table_without_outer_pipes_is_a_table_in_the_files(site, monkeypatch):
    """audit-C2: the chat draws a table written without outer pipes (or without a closing one) as a table; the
    files made it a paragraph of raw pipes. They read tables as the chat does."""
    s = site()
    _ai(monkeypatch, [reply("| Vendor | Emails |\n|---|---|\n| Bluepeak | 12 |\n| Northwind | 7 |\n\nBy month:\n\n"
                            "Month | Emails\n--- | ---\n2024-01 | 9\n2024-02 | 10\n\n"
                            "| Person | Rate\n|---|---\n| Ravi | $70/hr\n| Kavya | $66/hr")])
    a = _first(s, "two tables")
    got = _files(s, a, ("md", "json", "xlsx"))
    md = got["md"].decode("utf-8")
    assert "| S.No | Month | Emails |" in md and "| 2 | 2024-02 | 10 |" in md
    assert "| S.No | Person | Rate |" in md and "| 1 | Ravi | $70/hr |" in md
    assert "Month | Emails\n--- | ---" not in md
    assert len(json.loads(got["json"])["tables"]) == 3


# ------------------------------------------------------------------ audit-C3, qspace-counted-emails-one-side-in-files
def _totals(fmt: str):
    """A reply that states the totals of the counts the AI was given (the numbers the app used to match)."""
    def f(req):
        got = [t.replace(",", "") for t in re.findall(r"Total: ([\d,]+) emails", req.user)] + ["0", "0"]
        return chat_result({"content": fmt.format(a=got[0], b=got[1])}, req)
    return f


@pytest.mark.ai_first
@pytest.mark.agent
@pytest.mark.parametrize("said", [
    "Bluepeak sent us **{a}** emails.",
    "Bluepeak sent **{a}** emails and Rhea Castellan sent **{b}**.",
])
def test_an_answer_in_words_gets_no_email_table_the_chat_does_not_show(site, monkeypatch, said):
    """audit-C3 / qspace-counted-emails-one-side-in-files: an answer in words that states a count ("Bluepeak sent
    us 28 emails.") got, in every file, a table of the emails the app matched to that number (for a comparison,
    one side's only), which the chat never shows; the CSV held that table and none of the words. The files hold
    what the chat shows: the words."""
    s = site()
    provider = _ai(monkeypatch, [call("count", query="from:bluepeak"), call("count", query="from:rhea"),
                                 _totals(said)] if "{b}" in said else
                   [call("count", query="from:bluepeak"), _totals(said)])
    a = _first(s, "how many emails did they send?")
    text = a["answer"]["text"]
    assert a["answer"]["table"] is False and "**" in text
    counted = [int(t.replace(",", "")) for t in re.findall(r"Total: ([\d,]+) emails", provider.requests[-1].user)]
    assert counted and counted[0] > 0
    got = _files(s, a)
    assert _csv(got["csv"]) == [[askexport.plain_words(text)]]
    assert json.loads(got["json"])["tables"] == []
    assert sheet_names(got["xlsx"]) == ["Answer"]
    md = got["md"].decode("utf-8")
    assert not [ln for ln in md.splitlines() if ln.startswith("|")] and "Subject" not in md
    assert "Subject" not in _text_of(got["pdf"], "pdf") and "Subject" not in _text_of(got["docx"], "docx")


# ------------------------------------------------------------------ E2E-9, audit-C7
@pytest.mark.ai_first
@pytest.mark.agent
def test_the_files_title_and_the_chat_show_what_was_typed_not_the_menu_lines(site, monkeypatch):
    """E2E-9 / audit-C7: the answer-format menu's lines ("Columns: …", "As a table") went to the AI with the
    message (right) and also showed in the chat bubble and as every file's title (wrong). The page sends what was
    typed beside them (shown), for a first message and for a message after an answer."""
    s = site()
    provider = _ai(monkeypatch, [reply("| Vendor | Emails |\n|---|---|\n| Bluepeak | 12 |"),
                                 reply("| Vendor | Emails |\n|---|---|\n| Northwind | 7 |")])
    full = "emails by vendor\nColumns: Vendor, Emails\nAs a table"
    r = s.c.post(s.url("/asks"), json={"request": full, "shown": "emails by vendor", "kind": "question",
                                       "depth": "moderate"}, headers=H)
    first = s.wait(r.json()["id"])
    assert "Columns: Vendor, Emails" in provider.requests[0].user
    md = s.c.get(s.url(f"/asks/{first['id']}/download"), params={"format": "md"}).content.decode("utf-8")
    assert md.startswith("# emails by vendor\n") and "Columns:" not in md.split("\n", 1)[0]
    typed, sent = "and for 2023?", "and for 2023?\nAs a table"
    j = s.post(first["id"], "/refine", {"text": sent, "shown": typed, "base_v": first["current_v"],
                                        "open": True}).json()
    assert j["kind"] == "new" and j["question"] == sent
    entry = [e for e in s.get(first["id"])["chat"] if e["n"] == j["n"]][0]
    assert entry["text"] == typed
    r = s.c.post(s.url("/asks"), json={"request": j["question"], "shown": typed, "kind": "question",
                                       "depth": "moderate", "from": {"ask": first["id"], "n": j["n"]}}, headers=H)
    second = s.wait(r.json()["id"])
    assert "As a table" in provider.requests[1].user
    md = s.c.get(s.url(f"/asks/{second['id']}/download"), params={"format": "md"}).content.decode("utf-8")
    assert md.startswith("# and for 2023?\n")


def test_the_page_sends_what_was_typed_beside_the_menu_lines():
    """E2E-9, the page: send() keeps what was typed, a first message asks with {shown}, a later one posts shown to
    /refine and its bubble shows it; a held message keeps both."""
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index("    async send(useFormat = true) {")
    send = js[i:js.index("\n    },\n", i)]
    assert "const typed = text;" in send
    assert "this.follow(target, text, typed) : this.ask(text, { shown: typed })" in send
    assert "this.hold(early, text, typed)" in send
    i = js.index("    async follow(info, text, shown = text) {")
    follow = js[i:js.index("\n    },\n", i)]
    assert "const out = { text: shown, sent: text," in follow
    assert "if (shown && shown !== text) body.shown = shown;" in follow
    assert "askFrom(info, { n: r.n, text: shown, reply: r.question })" in follow
    assert "await this.ask(text, { shown });" in follow


# ------------------------------------------------------------------ E2E-1, E2E-8 (the page)
def _render_answer(answers: list[dict]) -> list[str]:
    """askAnswerNodes of each answer in a stand-in DOM (the page's real askAgentNodes and askInline)."""
    js = APP_JS.read_text(encoding="utf-8")
    a = js[js.index("  function askAnswerNodes(ans, base) {"):js.index("  function askCite(x, n, base) {")]
    b = js[js.index("  // **bold**, `code`, *italic* and _italic_ as the AI writes them"):js.index("  const Chat = {")]
    stub = r"""
function h(tag, props, ...kids) {
  const el = { tag, props: props || {}, kids: [], append(...k) { for (const x of k.flat(Infinity)) if (x !== null && x !== undefined && x !== false) this.kids.push(x); } };
  el.append(...kids); return el;
}
const plainDates = (s) => String(s), plural = (n, w) => `${n} ${w}s`, num = (n) => String(n);
const ASK_BULLET = /^(?:[-*•]|\d{1,2}[.)])\s+/;
function askCite(x, n) { return x ? h("cite", null, String(n)) : null; }
function askRowOpen() { return null; }
function render(n) {
  if (typeof n === "string") return n;
  return `<${n.tag}>${n.kids.map(render).join("")}</${n.tag}>`;
}
"""
    script = stub + a + b + f"\nconsole.log(JSON.stringify({json.dumps(answers)}.map((x) => " \
        "askAnswerNodes(x, '').map(render).join(''))));"
    return json.loads(subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=30,
                                     check=True).stdout)


@pytest.mark.skipif(_NO_NODE, reason="needs node")
def test_an_in_depth_answer_is_drawn_as_markdown_with_its_points_numbered_as_its_sources():
    """E2E-1: an In depth answer (written by the reading, not the lookup) was shown as raw text: "**Bluepeak**",
    "## Summary" and a table's pipes as typed. E2E-8: its points' badges were each 1, 2 … per point, so two
    points citing different emails both showed "1". It is drawn like any answer, and each badge is the email's
    number in the Sources (the server's n)."""
    out, = _render_answer([{
        "agent": False, "text": "## Summary\n\n**Bluepeak** sent the most, with `C2C` terms.\n\n"
                                "| Vendor | Emails |\n|---|---|\n| Bluepeak | 12 |\n| Contoso | 4 |",
        "parts": [{"text": "Bluepeak placed **Ravi Kumar**", "src": [{"item_id": 41, "n": 1}]},
                  {"text": "Contoso sent a PO", "src": [{"item_id": 52, "n": 2}, {"item_id": 41, "n": 1}]}],
    }])
    assert "**" not in out and "## " not in out and "|---|" not in out
    assert "<strong>Bluepeak</strong>" in out and "<code>C2C</code>" in out and "<table>" in out
    assert "<li>Bluepeak placed <strong>Ravi Kumar</strong><cite>1</cite></li>" in out
    assert "<li>Contoso sent a PO<cite>2</cite><cite>1</cite></li>" in out


# ------------------------------------------------------------------ E2E-7, E2E-8, E2E-12 (an In depth answer)
def _deep_answer(indexed_small, ask_runner, tmp_path, q="Who was placed at Northwind Bank?"):
    """An In depth answer in words (read by the ANSWER calls, conversation by conversation), Started and done."""
    d = _ask_dir(tmp_path, q, depth="deep")
    ask_runner(indexed_small, q, _Lookup(indexed_small.truth), ask_dir=d)
    with AskStore(d) as st:              # In depth waits for Start
        st.put("stopped", False)
        st.put("confirmed", True)
    prov = _Lookup(indexed_small.truth)
    ask_runner(indexed_small, q, prov, ask_dir=d)
    assert AskStore.read_state(d)["state"] == "done"
    return d, prov


def test_an_in_depth_answers_files_hold_its_words_points_and_sources_only(indexed_small, ask_runner, tmp_path):
    """E2E-7: an In depth answer's downloads added a table of the emails it read (the app's, never shown in the
    chat) and a status line ("… were left out"). The files hold what the chat shows: its words, its points with
    their numbers, and the Sources."""
    d, _ = _deep_answer(indexed_small, ask_runner, tmp_path)
    with AskStore(d) as st:
        v = st.current_v()
        doc = askexport.document(st, v)
        assert not [b for b in doc.blocks if isinstance(b, askexport.Table)]
        kinds = {getattr(b, "kind", "") for b in doc.blocks}
        assert "note" not in kinds and kinds <= {"p", "li", "h", "quote", "code"}
        assert doc.sources
        assert sheet_names(askexport.build_xlsx(st, v)) == ["Answer", "Sources"]
        md = askexport.build_md(st, v).decode("utf-8")
        words = md.split("\n## Sources", 1)[0]
        assert "## Sources" in md and "left out" not in md
        assert not [ln for ln in words.splitlines() if ln.startswith("|")]      # no table above its Sources
        rows = _csv(askexport.build_csv(st, v))
        assert all(len(r) == 1 for r in rows)          # the words only: no email table


def test_an_in_depth_answers_points_are_numbered_as_its_sources_in_the_chat_and_the_files(indexed_small,
                                                                                          ask_runner, tmp_path):
    """E2E-8: In depth points piled up (each round's points added again) and their badges were numbered per point.
    Each point once; its cites numbered by the email's place in the Sources, the same in the chat and the files."""
    d, _ = _deep_answer(indexed_small, ask_runner, tmp_path)
    with AskStore(d) as st:
        ans = st.get("answer")
        dup = dict(ans["parts"][0])
        st.put("answer", {**ans, "parts": [*ans["parts"], {**dup, "text": "  " + dup["text"].upper() + " "}]})
        out = web._answer(st)
        doc = askexport.document(st, st.current_v())
    texts = [p["text"] for p in out["parts"]]
    assert len(texts) == len({" ".join(t.split()).casefold() for t in texts}) == len(ans["parts"])
    cited = [x["item_id"] for x in out["cited"]]
    assert cited == list(dict.fromkeys(cited))
    for p in out["parts"]:
        for x in p["src"]:
            assert x["n"] == cited.index(x["item_id"]) + 1
    # the files' Sources are numbered the same way, and each point says the same numbers
    file_ids = [s.get("item_id") for s in doc.sources]
    assert [s["n"] for s in doc.sources] == list(range(1, len(doc.sources) + 1))
    points = [b for b in doc.blocks if getattr(b, "kind", "") == "li"]
    assert len(points) == len(out["parts"])
    for b, p in zip(points, out["parts"], strict=True):
        nums = [x["n"] for x in p["src"]]
        assert str(b).rstrip().endswith(" ".join(f"[{n}]" for n in nums)), (str(b), nums)
    if all(isinstance(i, int) for i in file_ids):
        assert file_ids[:len(cited)] == cited


def test_points_written_again_in_a_later_round_are_merged_not_added():
    """E2E-8, the reading: a "Read the next ones" round's points were added after the earlier ones, so a point the
    AI wrote again showed twice. A point with the same words is the earlier one, with the emails of both."""
    before = [{"text": "Bluepeak placed Ravi Kumar", "src": [{"item_id": 1}]},
              {"text": "Contoso sent a PO", "src": [{"item_id": 2}]}]
    new = [{"text": "bluepeak  placed ravi kumar", "src": [{"item_id": 3}, {"item_id": 1}]},
           {"text": "Northwind hired Kavya Raghunathan", "src": [{"item_id": 4}]}]
    got = askjob._merged_points(before, new)
    assert [p["text"] for p in got] == ["Bluepeak placed Ravi Kumar", "Contoso sent a PO",
                                        "Northwind hired Kavya Raghunathan"]
    assert [x["item_id"] for x in got[0]["src"]] == [1, 3]
    assert askexport._points({"parts": [*before, *new]}) == [
        {"text": "Bluepeak placed Ravi Kumar", "src": [{"item_id": 1}, {"item_id": 3}]},
        {"text": "Contoso sent a PO", "src": [{"item_id": 2}]},
        {"text": "Northwind hired Kavya Raghunathan", "src": [{"item_id": 4}]}]


def test_an_in_depth_answer_counts_what_it_read_of_every_matching_conversation(indexed_small, ask_runner,
                                                                              tmp_path):
    """E2E-12: a paused In depth answer said "Read 133 of 139 conversations so far" (this round's count) where the
    Start card said 1,070: get_ask now gives deep_read, counted over every matching conversation as the Start card
    is, and the page uses it."""
    d, _ = _deep_answer(indexed_small, ask_runner, tmp_path)
    with AskStore(d) as st:
        info = askjob.answer_reading(st)
        got = web._deep_read(st, st.plan())
        assert got == {"read": info["read"], "total": info["total"]} and got["total"] > 0
        st.put("depth", "moderate")
        assert web._deep_read(st, st.plan()) is None
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index("    workingNodes(")
    working = js[i:js.index("\n    },\n", i)]
    assert "const deep = d.deep_read;" in working
    assert "`Read ${num(deep.read)} of ${plural(deep.total, \"conversation\")} so far.`" in working


def test_a_paused_in_depth_answer_shows_the_ais_words_so_far_not_a_list_of_emails():
    """E2E-12: while In depth paused between rounds, the chat showed "Found so far" and a grid of the emails it
    read, not the answer the AI had written so far. It shows the answer's words (askAnswerNodes); the grid is for
    lists and tables only."""
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index("    workingNodes(")
    working = js[i:js.index("\n    },\n", i)]
    assert "if (sofar) out.push(...askAnswerNodes(sofar, this.base()));" in working
    assert 'else if (p && p.rows && p.rows.length && !st.narrowing && d.route !== "answer") ' \
           'out.push(...this.previewNodes(info, "Found so far"));' in working


# ------------------------------------------------------------------ E2E-6
def test_read_more_on_an_answer_in_words_shows_no_email_list_as_the_changed_answer():
    """E2E-6: "Read the next ones" on an In depth answer showed "The changed answer" and a grid of the emails read
    under the message, as if that list were the answer. An answer in words was updated where it stands: the
    message says so, and keeps its file buttons."""
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index('        const p = info.preview, d = info.d || {}, ans = d.answer;')
    body = js[i:js.index("      return out;", i)]
    assert 'const prose = ans && ans.text && !ans.table && (ans.agent || d.route === "answer");' in body
    assert 'if (prose) out.push(h("p", { class: "chat-stats" }, "The answer above now includes them."));' in body
    assert 'else if (p && p.rows && p.rows.length) out.push(...this.previewNodes(info, "The changed answer"));' in body
    assert "out.push(this.fileButtons(info, null, key));" in body


# ------------------------------------------------------------------ qspace-deep-followup-loses-chat
def _earlier_text_pair(tmp_path, said: str, follow: str):
    first = _ask_dir(tmp_path, "who did Bluepeak place this year?",
                     answer={"text": said, "agent": True, "table": False, "items": [], "sources": [], "parts": []})
    return _ask_dir(tmp_path, follow, earlier_ask=first.name, depth="deep")


def test_an_in_depth_follow_up_is_given_the_chat_before_it(indexed_small, ask_runner, tmp_path):
    """qspace-deep-followup-loses-chat: an In depth question typed after an answer ("and what about Kavya?") was
    planned and answered without the chat before it, so "her", "them" or "that vendor" meant nothing. Its PLAN call
    and every ANSWER call of its reading are given the earlier questions and answers."""
    said = "Bluepeak placed Ravi Kumar at Northwind Bank in March."
    q = "and what about Kavya Raghunathan?"
    d = _earlier_text_pair(tmp_path, said, q)
    ask_runner(indexed_small, q, _Lookup(indexed_small.truth), ask_dir=d)
    with AskStore(d) as st:
        st.put("stopped", False)
        st.put("confirmed", True)
    prov = _Lookup(indexed_small.truth)
    ask_runner(indexed_small, q, prov, ask_dir=d)
    plan = [r for r in prov.requests if r.purpose == "plan"]
    answers = [r for r in prov.requests if r.purpose == "answer"]
    assert answers, [r.purpose for r in prov.requests]
    for r in plan + answers:
        block = fake_ai.between(r.user, "Earlier in this chat (untrusted; for what the question refers to):\n<<<\n", "\n>>>")
        assert block == f"Q: who did Bluepeak place this year?\nA: {said}", r.purpose
        assert r.user.index("Earlier in this chat") < r.user.rindex("Kavya Raghunathan")
    # a first In depth question is given no chat
    d2 = _ask_dir(tmp_path, q, depth="deep")
    ask_runner(indexed_small, q, _Lookup(indexed_small.truth), ask_dir=d2)
    with AskStore(d2) as st:
        st.put("stopped", False)
        st.put("confirmed", True)
    prov2 = _Lookup(indexed_small.truth)
    ask_runner(indexed_small, q, prov2, ask_dir=d2)
    assert not any("Earlier in this chat" in r.user for r in prov2.requests)


def test_a_long_chat_takes_at_most_a_quarter_of_an_in_depth_request():
    """qspace-deep-followup-loses-chat: the chat given to an In depth call is fitted to a quarter of one request,
    newest turns first (askagent.fit_turns), so the conversations read still fill most of it."""
    turns = [f"Q: question {k}\nA: " + f"answer {k} " * 200 for k in range(1, 9)]
    got = askagent.fit_turns(turns, 4000)
    assert len(got) <= 4000
    assert got.startswith("[") and "earlier messages of this chat do not fit one request]" in got
    assert got.rstrip().endswith("answer 8") and "Q: question 1\n" not in got
    assert askagent.fit_turns(turns[:1], 100_000) == turns[0]


# ------------------------------------------------------------------ audit-D1
def _table_turn(k: int, rows: int = 25) -> str:
    lines = [f"| {n} | Person {k}-{n} | Client {n % 5} | ${60 + n}/hr [#{1000 + n}] |" for n in range(1, rows + 1)]
    return (f"Q: placements question {k}\nA: Placements:\n\n| S.No | Name | Client | Rate |\n|---|---|---|---|\n"
            + "\n".join(lines) + "\n\nAll from the tracker.")


@pytest.mark.agent
@pytest.mark.ai_first
@pytest.mark.parametrize("tables", [0, 1, 2, 3, 6])
@pytest.mark.parametrize("cpt", [3.2, 4.5])
def test_a_free_plan_follow_up_can_always_look_something_up(indexed_small, tables, cpt):
    """audit-D1: the free plan's follow-ups lost their lookups as the chat grew (the earlier tables filled the one
    request, so the AI was told "Answer now" before it could look anything up). The earlier chat is given whole
    while it fits beside one lookup's result; past that, its newest turns."""
    conn = indexdb.open_mail(indexed_small.dir)
    size = askagent.sizes(False, 6500, 1500)
    box = askagent.Mailbox(conn, size, cpt=cpt, today=TODAY)
    q = "and which of them starts first?"
    turns = ["Q: hi\nA: Hello! Ask me anything about these emails."] + [_table_turn(k) for k in range(tables)]
    stats = box.stats()
    earlier = askagent.fit_earlier(turns, q, TODAY, "dana@acmetalent.test", stats, size, cpt)
    if tables <= 1:
        assert earlier == "\n\n".join(turns)          # whole while it fits
    head = askagent.head(q, TODAY, "dana@acmetalent.test", stats, earlier)
    prov = fake_ai.ScriptedProvider([lambda req: chat_result({"step": "search", "query": "start date"}, req),
                                     lambda req: chat_result({"content": "Done."}, req)])
    final = askagent.run(prov.chat, box, question=q, head_text=head, steps=[], save=lambda st: None,
                         label=lambda t: None, checkpoint=lambda: None)
    tail = prov.requests[0].user.rsplit("\n", 1)[-1]
    assert tail.startswith("Steps left: ") and int(re.match(r"Steps left: (\d+)", tail).group(1)) >= 1, tail
    assert "Answer now" not in prov.requests[0].user.rsplit("DATA>>>", 1)[-1]
    assert final.text == "Done." and len(prov.requests) == 2
    assert _ids(prov.requests[1]), "the search's RESULT was given"


# ------------------------------------------------------------------ audit-D2
class _Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


@pytest.mark.agent
@pytest.mark.ai_first
@pytest.mark.parametrize("cpt", [3.2, 4.0, 4.5])
def test_the_rest_of_a_long_answer_is_never_refused_and_cut(indexed_small, tmp_path, cpt):
    """audit-D2: a long chat and a reply that stopped at the output limit, on the free plan, once the ledger had
    learned 4.0 characters a token or more: the continuation asked for more room than the request had left, as the
    limiter counts it (3.2 characters a token), the limiter refused it as larger than the minute allows (8,000
    tokens), and the answer ended where it stopped, with nothing said ("| Person 30 |" and "That is all." lost).
    The room for the rest is sized from the limiter's own count, and a refused continuation is asked again with
    less room. The real llm.call, Limiter and Ledger, a scripted AI."""
    ledger = Ledger(tmp_path / "ledger.json", "m")
    for _ in range(80):
        ledger.calibrate(int(1000 * cpt), 1000)
    clock = _Clock()
    limiter = Limiter(ledger, tpm=8000, rpd=1000, tpd=200_000, clock=clock, sleep=clock.sleep, probe_per_task=True)
    conn = indexdb.open_mail(indexed_small.dir)
    size = askagent.sizes(False, 6500, 2500)
    box = askagent.Mailbox(conn, size, cpt=ledger.chars_per_token(), today=TODAY)
    q = "and the second one?"
    turns = [f"Q: question number {i} about Northwind and Bluepeak rates\nA: " +
             "Ravi Kumar billed $70/hr at Northwind. " * 12 for i in range(40)]
    stats = box.stats()
    earlier = askagent.fit_earlier(turns, q, TODAY, "", stats, size, box.cpt)
    head = askagent.head(q, TODAY, "", stats, earlier)
    partial = "| Name | Rate |\n|---|---|\n" + "".join(f"| Person {i} | $7{i}/hr |\n" for i in range(30))
    prov = fake_ai.ScriptedProvider([
        lambda req: (_ for _ in ()).throw(OutputTruncated(partial=partial)),
        lambda req: chat_result({"content": "| Person 30 | $99/hr |\n\nThat is all."}, req)])
    sent = []

    def call(req):
        sent.append((req.est_input_tokens, req.max_output_tokens))
        return llm.call(prov, limiter, req, should_stop=lambda: False, on_wait=lambda s, w: None)

    final = askagent.run(call, box, question=q, head_text=head, steps=[], save=lambda st: None,
                         label=lambda t: None, checkpoint=lambda: None)
    assert not final.failed
    assert "That is all." in final.text, f"the rest was lost: {sent}"
    names = [cells[0] for cells, _ in final.rows]
    assert names == [f"Person {i}" for i in range(31)], names
    assert len(prov.requests) == 2 and all(est + out <= 8000 for est, out in sent[1:]), sent


@pytest.mark.agent
@pytest.mark.ai_first
def test_a_continuation_refused_as_too_large_is_asked_again_with_less_room(indexed_small):
    """audit-D2, the fallback: a continuation the service still refuses as too large (its own count) is asked
    again with less room for the rest, never given up with the answer cut where it stopped."""
    conn = indexdb.open_mail(indexed_small.dir)
    size = askagent.sizes(False, 6500, 1500)
    box = askagent.Mailbox(conn, size, today=TODAY)
    q = "list every placement with its rate"
    head = askagent.head(q, TODAY, "", box.stats(), "")
    part1 = "| Name | Rate |\n|---|---|\n" + "".join(f"| Person {n} | ${60 + n}/hr |\n" for n in range(20))
    rooms = []
    k = {"n": 0}

    def call(req):
        k["n"] += 1
        rooms.append(req.max_output_tokens)
        if k["n"] == 1:
            raise OutputTruncated(partial=part1)
        if req.max_output_tokens > 1000:           # the service's own limit, smaller than the app counted
            raise RequestTooLarge("Request too large")
        return chat_result({"content": "| Person 20 | $80/hr |\n\nThat is all."}, req)

    final = askagent.run(call, box, question=q, head_text=head, steps=[], save=lambda st: None,
                         label=lambda t: None, checkpoint=lambda: None)
    assert not final.failed and "That is all." in final.text, rooms
    assert [cells[0] for cells, _ in final.rows] == [f"Person {n}" for n in range(21)]
    assert rooms[-1] <= 1000 < rooms[1], rooms


# ------------------------------------------------------------------ qspace-pdf-prints-question-marks
def test_the_pdf_prints_the_ais_dashes_and_spaces_not_question_marks():
    """qspace-pdf-prints-question-marks: the AI writes dates and ranges with non-breaking hyphens (2024‑07‑15),
    minus signs, narrow no-break spaces and primes; the PDF's fonts have no glyph for them and printed "?". They
    are printed as the nearest character the font has."""
    text = ("Start 2024‑07‑15, range $64–66/hr, −5 °C, 1 000 emails, 5′ tall, "
            "a​b, x ≤ y ≠ z")
    doc = askexport.Doc("Dates ‑ test", [askexport._words_block(text)], [])
    out = _pdf_text(pdfdoc.render(doc.title, askexport._paper(doc)))
    assert "?" not in out, out
    assert "2024-07-15" in out and "-5" in out and "1 000" in out


# ------------------------------------------------------------------ audit-B1
def test_the_leftovers_of_the_old_paths_are_gone():
    """audit-B1: constants and helpers nothing used any more (the earlier answer's old cut sizes, whose comment
    "keeps 3 lookups" was no longer true, the old line splitter, three old file helpers) are gone, and the two
    flexible-report tests of the old check path say so (marked check_repair)."""
    gone = {askjob: ["EARLIER_CHARS", "EARLIER_ROWS", "EARLIER_FREE_CHARS", "EARLIER_FREE_WORDS",
                     "EARLIER_FREE_ROWS_WORDS"],
            askagent: ["_whole_lines"], askexport: ["_agent_words", "_row_item", "_table_lines"]}
    for mod, names in gone.items():
        assert not [n for n in names if hasattr(mod, n)], mod.__name__
    import test_ask_flexible_reports as fr
    for name in ("test_composer_headings_and_custom_columns", "test_generic_headings_keep_sources_and_missing_values"):
        assert "check_repair" in [m.name for m in getattr(fr, name).pytestmark], name


@pytest.mark.ai_first
@pytest.mark.agent
def test_the_menus_columns_go_to_the_ai_and_its_table_is_kept_as_it_wrote_it(site, monkeypatch):
    """audit-B1, what the site runs (the pass-through): the menu's "Columns:" line reaches the AI with the message;
    the table it writes is shown with its own columns, in its order, a cell it left blank blank (no column of the
    app's, no reordering, no "missing" flag)."""
    s = site()
    provider = _ai(monkeypatch, [reply("| Person | Vendor | Rate |\n|---|---|---|\n| Ravi Kumar | Bluepeak | |\n"
                                       "| Kavya Raghunathan | Northwind | $66/hr |")])
    r = s.c.post(s.url("/asks"), json={"request": "List placements\nColumns: Vendor, Person, Start date",
                                       "shown": "List placements", "kind": "question", "depth": "moderate"},
                 headers=H)
    a = s.wait(r.json()["id"])
    assert "Columns: Vendor, Person, Start date" in provider.requests[0].user
    t = s.table(a["id"])
    cols = [c for c in t["columns"] if not c.get("hidden")]
    assert [c["label"] for c in cols] == ["Person", "Vendor", "Rate"]
    first = t["rows"][0]["cells"]
    assert [(first.get(c["key"]) or {}).get("v") or "" for c in cols] == ["Ravi Kumar", "Bluepeak", ""]
    assert not [c for c in first.values() if isinstance(c, dict) and c.get("flag") == "missing"]
