"""Real-browser check of the Ask chat drawing answers of version 2 (docs/ask-answer-contract.md), against a fake
backend: the real site (tests/dev_server.py, a synthetic mailbox) with every Ask route answered here, in the
browser, by Playwright route handlers serving made-up answers. No AI is ever called and no real mailbox is read.

Run with a Python that has Playwright (and Google Chrome installed), against a running dev server:

    /usr/bin/python3 tests/ui_v2_browser.py http://127.0.0.1:8834 [--shots DIR] [--old-js PATH]

The made-up answers: an old answer (no "v") with a table in its words and one with its grid from /table; an
answer of version 2 holding three tables (one of 10,000 rows), charts, a file, a marker naming no block, a marker
of an unknown kind and a marker inside a code block; an answer with an estimate and a Continue button, and four
more chart types; and a question still being worked on, with real counts. Prints one JSON object of findings;
tests/test_ui_v2_browser.py runs it and checks them. With --old-js (the app.js from before version 2) it also
draws the old answers with that file and reports whether they are drawn exactly the same."""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

FIRST = ["Kavya", "Ravi", "Rhea", "Dana"]
LAST = ["Raghunathan", "Kumar", "Castellan", "Whitfield"]
COMPANIES = ["Northwind", "Bluepeak", "Contoso", "Fabrikam"]
BIG = 10_000
MID = 172
COLUMNS = ["Name", "Company", "Email", "Rate", "Start date", "Notes"]


def big_row(i: int) -> dict:
    """Row i (0-based) of the made-up tables: unique values, a long note now and then (rows of other heights),
    a quiet flag on some cells, and the email the row opens."""
    co = COMPANIES[i % 4]
    name = f"{FIRST[i % 4]} {LAST[(i // 4) % 4]} {i + 1}"
    note = ("Asked twice about the start date; the second email moved it a week later and added a parking pass "
            "for the first month." if i % 7 == 3 else "")
    cells = [name, co, f"person{i + 1}@{co.lower()}.test", f"${60 + i % 40}/hr", f"2025-{1 + i % 12:02d}-{1 + i % 28:02d}", note]
    flags = ["ok"] * 6
    also = [[] for _ in range(6)]
    if i % 50 == 1:
        flags[2] = "by_name"
    if i % 97 == 5:
        flags[3] = "conflict"
        also[3] = [f"${61 + i % 40}/hr"]
    if i % 131 == 7:
        flags[4] = "unverified"
    if not note:
        flags[5] = "missing"
    item = 1000 + i
    return {"cells": cells, "flags": flags, "items": [[item]] * 5 + [[]], "item": item, "also": also}


SMALL = [
    {"cells": ["Kavya Raghunathan", "Northwind", "kavya@northwind.test", "$72/hr"], "flags": ["ok", "ok", "by_name", "ok"],
     "items": [[11], [11], [], [11]], "item": 11},
    {"cells": ["Ravi Kumar", "Bluepeak", "", "$65/hr"], "flags": ["ok", "ok", "missing", "conflict"],
     "items": [[12], [12], [], [12, 13]], "item": 12, "also": [[], [], [], ["$68/hr"]]},
    {"cells": ["Rhea Castellan", "Contoso", "rhea@contoso.test", "$80/hr"], "flags": ["ok", "ok", "ok", "unverified"],
     "items": [[14], [14], [14], [14]], "item": 14},
    {"cells": ["Dana Whitfield", "Fabrikam", "dana@fabrikam.test", "$70/hr"], "flags": ["ok"] * 4,
     "items": [[15]] * 4, "item": 15},
    {"cells": ["Kavya Raghunathan", "Bluepeak", "kavya@northwind.test", "$75/hr"], "flags": ["ok"] * 4,
     "items": [[16]] * 4, "item": 16},
]
SMALL_COLS = ["Name", "Company", "Email", "Rate"]

CHART_COL = {"kind": "chart", "type": "column", "stacked": False, "title": "Amount billed per month, 2025",
             "x": {"label": "Month", "kind": "category"}, "y": {"label": "Billed", "format": {"type": "currency", "decimals": None, "symbol": "$"}},
             "labels": ["Jan 2025", "Feb 2025", "Mar 2025", "Apr 2025", "May 2025", "Jun 2025"], "notes": [], "rows": 6, "agg": "none",
             "series": [{"name": "Northwind", "values": [12000, 15500, 9000, 17250.5, 14000, 16100], "color": "#257DE0", "color_dark": "#338CED", "other": False},
                        {"name": "Bluepeak", "values": [8000, 7600, 11200, None, 9900, 12800], "color": "#F47230", "color_dark": "#E76624", "other": False}]}
CHART_LINE = {"kind": "chart", "type": "line", "stacked": False, "title": "Emails a week",
              "x": {"label": "Week", "kind": "date"}, "y": {"label": "Emails", "format": {"type": "number", "decimals": None, "symbol": ""}},
              "labels": [f"Week {k}" for k in range(1, 27)], "notes": ["Weeks with no email are shown as 0."], "rows": 26, "agg": "count",
              "series": [{"name": "Emails", "values": [3, 5, 8, 6, 9, 12, 11, 7, 4, 6, 10, 14, 13, 9, 8, 7, 12, 15, 11, 10, 9, 6, 5, 8, 7, 4],
                          "color": "#257DE0", "color_dark": "#338CED", "other": False}]}
CHART_BAR = {"kind": "chart", "type": "bar", "stacked": False, "title": "Placements by client",
             "x": {"label": "Client", "kind": "category"}, "y": {"label": "Placements", "format": {"type": "number"}},
             "labels": ["Northwind Traders International", "Bluepeak", "Contoso", "Fabrikam", "Other"], "notes": ["4 smaller clients are summed in Other."],
             "rows": 172, "agg": "count",
             "series": [{"name": "Placements", "values": [64, 41, 33, 22, 12], "color": "#257DE0", "color_dark": "#338CED", "other": False}]}
CHART_PIE = {"kind": "chart", "type": "pie", "stacked": False, "title": "Share of hours by company",
             "x": {"label": "Company", "kind": "category"}, "y": {"label": "Hours", "format": {"type": "number"}},
             "labels": COMPANIES, "notes": [], "rows": 4, "agg": "sum",
             "series": [{"name": "Hours", "values": [420, 310, 150, 120], "color": "#257DE0", "color_dark": "#338CED", "other": False}],
             "colors": ["#257DE0", "#F47230", "#00B894", "#F2A600"], "colors_dark": ["#338CED", "#E76624", "#00A888", "#D28E05"]}
CHART_STACK = {"kind": "chart", "type": "column", "stacked": True, "title": "Invoices by quarter and status",
               "x": {"label": "Quarter", "kind": "category"}, "y": {"label": "Invoices", "format": {"type": "number"}},
               "labels": ["Q1", "Q2", "Q3", "Q4"], "notes": [], "rows": 40, "agg": "count",
               "series": [{"name": "Paid", "values": [10, 12, 9, 14], "color": "#257DE0", "color_dark": "#338CED", "other": False},
                          {"name": "Outstanding", "values": [3, 2, 5, 4], "color": "#F47230", "color_dark": "#E76624", "other": False},
                          {"name": "Disputed", "values": [1, 0, 2, 1], "color": "#00B894", "color_dark": "#00A888", "other": False}]}
CHART_SCATTER = {"kind": "chart", "type": "scatter", "stacked": False, "title": "Rate against years of experience",
                 "x": {"label": "Years", "kind": "number", "format": {"type": "number"}}, "y": {"label": "Rate", "format": {"type": "currency", "symbol": "$"}},
                 "labels": [], "notes": [], "rows": 30, "agg": "none",
                 "series": [{"name": "Contractors", "points": [[1 + k % 15, 50 + (k * 7) % 45] for k in range(30)],
                             "color": "#257DE0", "color_dark": "#338CED", "other": False}]}
CHART_AREA = {"kind": "chart", "type": "area", "stacked": False, "title": "Open requests over the year",
              "x": {"label": "Month", "kind": "category"}, "y": {"label": "Requests", "format": {"type": "percent", "decimals": 0}},
              "labels": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug"], "notes": [], "rows": 8, "agg": "none",
              "series": [{"name": "Share open", "values": [0.42, 0.38, 0.51, 0.47, 0.33, 0.29, 0.36, 0.4], "color": "#257DE0", "color_dark": "#338CED", "other": False}]}

V2_TEXT = "\n".join([
    "## Placements in 2025",
    "I found **every placement** in the timesheets and the emails. Here are the five people who changed client:",
    "[[table:rs_small]]",
    "Billing went up in the spring, *except* for Bluepeak in April, which sent no invoice.",
    "[[chart:c_col]]",
    "The full list, one row per placement:",
    "[[table:rs_big]]",
    "  [[table:rs_missing]]",
    "[[video:clip_1]]",
    "The workbook has a sheet for each company:",
    "[[file:f_book]]",
    "A marker written as code stays as written:",
    "```",
    "[[table:rs_small]]",
    "```",
    "- Rates are as the newest email states them.",
    "- Ask me to split this by company.",
])

V2_ANSWER = {"agent": True, "v": 2, "text": V2_TEXT, "failed": False, "estimate": None,
             "blocks": {"tables": {"rs_small": {"title": "People who changed client", "columns": SMALL_COLS, "total": len(SMALL),
                                                "flags": {"by_name": 1, "conflict": 1, "unverified": 1},
                                                "coverage": "Read 1,640 rows in 21 spreadsheet versions and 185 of 185 matching emails"},
                                   "rs_big": {"title": "Every placement", "columns": COLUMNS, "total": BIG,
                                              "flags": {"by_name": 200, "conflict": 104, "unverified": 77},
                                              "coverage": "Read 10,000 rows in 3 spreadsheets and 412 of 412 matching emails"},
                                   "rs_mid": {"title": "Placements that ended early", "columns": COLUMNS, "total": MID, "flags": {},
                                              "coverage": "Read 172 rows in 1 spreadsheet"}},
                        "charts": {"c_col": CHART_COL, "c_line": CHART_LINE},
                        "files": {"f_book": {"name": "Placements 2025.xlsx", "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                             "size": 48213, "summary": "4 sheets, one per company, and a summary sheet with totals."}}}}

ESTIMATE_ANSWER = {"agent": True, "v": 2, "failed": False,
                   "text": "I read the first 400 matching emails. 412 more match.\n\n[[chart:c_bar]]\n\n[[chart:c_pie]]\n\n"
                           "[[chart:c_stack]]\n\n[[chart:c_scatter]]\n\n[[chart:c_area]]\n\nReading the rest needs about 1.2M tokens.",
                   "blocks": {"tables": {}, "charts": {"c_bar": CHART_BAR, "c_pie": CHART_PIE, "c_stack": CHART_STACK,
                                                       "c_scatter": CHART_SCATTER, "c_area": CHART_AREA}, "files": {}},
                   "estimate": {"what": "Read the other 412 matching emails", "tokens": 1234567, "cost_usd": 0.42, "seconds": 900}}

OLD_PIPE = {"agent": True, "text": "## Rates\n\nThe rates the emails give [1]:\n\n| Name | Rate |\n|---|---|\n| Ravi Kumar | $65/hr [1] |\n"
                                   "| Dana Whitfield | $70/hr [2] |\n\nBoth were confirmed in **March**.",
            "sources": [{"item_id": 21, "n": 1, "subject": "Rate for Ravi", "date": "2025-03-02T10:00:00Z", "sender": "Rhea Castellan <rhea@contoso.test>"},
                        {"item_id": 22, "n": 2, "subject": "Rate for Dana", "date": "2025-03-04T10:00:00Z", "sender": "Rhea Castellan <rhea@contoso.test>"}],
            "table": False, "file": "none"}
OLD_GRID_TEXT = "Here is everyone who sent a timesheet:\n\n| Name | Company |\n|---|---|\n| x | y |\n\nThat is all of them."
OLD_GRID = {"agent": True, "text": OLD_GRID_TEXT, "table": True, "table_at": OLD_GRID_TEXT.index("| Name"), "sources": [], "file": "none"}
OLD_GRID_TEXT2 = OLD_GRID_TEXT.replace("| Name | Company |\n|---|---|\n| x | y |\n\n", "")
OLD_GRID["text"] = OLD_GRID_TEXT2
OLD_GRID["table_at"] = OLD_GRID_TEXT2.index("That is")
OLD_TABLE = {"v": 1, "total": 3, "counts": {"answer": 3}, "rows_rev": 0, "tab": "answer", "filters": None, "note": None,
             "columns": [{"key": "c0", "label": "Name"}, {"key": "c1", "label": "Company"}],
             "rows": [{"src": [{"item_id": 31, "date": "2025-02-01T09:00:00Z", "subject": "Timesheet"}],
                       "cells": {"c0": {"v": n, "src": [{"item_id": 31 + k}]}, "c1": {"v": c}}}
                      for k, (n, c) in enumerate([("Kavya Raghunathan", "Northwind"), ("Ravi Kumar", "Bluepeak"), ("Dana Whitfield", "Fabrikam")])]}

NOW = time.time()
ASKS = [
    ("a1", "What rates did the emails give?", OLD_PIPE, "done", None),
    ("a2", "Who sent a timesheet?", OLD_GRID, "done", None),
    ("a3", "List every placement in 2025 with their rates", V2_ANSWER, "done", None),
    ("a4", "Read the rest of the emails about invoices", ESTIMATE_ANSWER, "done", None),
    ("a5", "Collect every invoice", None, "reading", {"rows": 1640, "emails_done": 120, "emails_total": 185, "step": "Reading emails"}),
]


def detail(aid: str, request: str, answer, state: str, counts) -> dict:
    return {"id": aid, "request": request, "shown": "", "kind": "question", "route": "answer", "row_kind": None,
            "state": state, "why": None, "label": "" if state == "done" else "Reading emails", "note": None, "round": 0,
            "resume_at": None, "not_narrowed": None, "progress": {"tokens": 0} if state != "done" else {"tokens": 23000},
            "understood": [], "assumptions": [], "ai_changed": False, "stages": [], "piles": {}, "columns": [], "filters": None,
            "current_v": 1, "parent_v": None, "undo_label": None, "rows_rev": 0, "found": None, "found_v": 1, "summary": [],
            "answer": answer, "chat": [], "left_out": "", "timeline": None, "read_more": 0, "deep_read": None, "also_found": None,
            "partial": state != "done", "stopped": False, "agent": True, "confirm": None, "empty_label": None, "count_by": None,
            "zips": {"emails": 0, "attachments": 0}, "label_words": None, "usage": {"requests": 3, "tokens": 23000},
            "queue": {"ahead": 0}}


class Backend:
    """The Ask routes, answered in the browser: every request seen is kept for the checks."""

    def __init__(self, sid: str):
        self.sid = sid
        self.results: list[tuple[str, str, int, int]] = []
        self.posts: list[tuple[str, dict]] = []
        self.files: list[str] = []

    def status(self) -> dict:
        asks = [{"id": aid, "request": req, "shown": "", "kind": "question", "state": state, "label": "",
                 "created": NOW - 600 + k * 60, "rows": 0} for k, (aid, req, _a, state, _c) in enumerate(ASKS)]
        return {"enabled": True, "unlocked": True, "ai_broken": None,
                "index": {"state": "ready", "stage": "", "done": 0, "total": 0, "label": ""},
                "asks": asks, "ai": {"busy": 0, "queued": 0}, "allowance": {"plan": "paid"}}

    def handle(self, route):
        req = route.request
        u = urlparse(req.url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        path = u.path
        js = lambda body, status=200: route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
        if path.endswith("/ask/status"):
            return js(self.status())
        if req.method == "POST" and path.endswith("/asks"):
            self.posts.append((path, json.loads(req.post_data or "{}")))
            return js({"id": "a3", "state": "done"})         # an ask the chat has: nothing new is drawn
        m = re.search(r"/asks/([^/]+)(/.*)?$", path)
        if not m:
            return js({"error": "Not found"}, 404)
        aid, rest = m.group(1), m.group(2) or ""
        ask = next((a for a in ASKS if a[0] == aid), None)
        if ask is None:
            return js({"error": "Not found", "code": "ask_gone"}, 404)
        _aid, request, answer, state, counts = ask
        st = {"state": state, "label": "Reading emails" if state != "done" else "", "tokens": 0}
        if counts:
            st["counts"] = counts
        if req.method == "POST":
            self.posts.append((rest, json.loads(req.post_data or "{}")))
            return js({"state": "queued"})
        if rest == "/events":
            return js({"events": [], "last": 0, "state": st})
        if rest == "":
            return js(detail(aid, request, answer, state, counts))
        if rest == "/table":
            if aid == "a2":
                return js(OLD_TABLE)
            return js({"columns": [], "rows": [], "total": 0, "v": 1, "rows_rev": 0, "tab": "answer", "filters": None,
                       "counts": {"answer": 0, "review": 0, "outside": 0, "unread": 0}, "note": None})
        r = re.match(r"/results/([^/]+)$", rest)
        if r:
            rs = r.group(1)
            offset, limit = int(q.get("offset", 0)), int(q.get("limit", 500))
            self.results.append((aid, rs, offset, limit))
            if limit > 2000:
                return js({"error": "limit is at most 2,000"}, 400)
            if rs == "rs_small":
                rows, total, cols = SMALL[offset:offset + limit], len(SMALL), SMALL_COLS
            elif rs in ("rs_big", "rs_mid"):
                total = BIG if rs == "rs_big" else MID
                rows, cols = [big_row(i) for i in range(offset, min(total, offset + limit))], COLUMNS
            else:
                return js({"error": "No such result."}, 404)
            return js({"columns": cols, "total": total, "offset": offset, "rows": rows})
        f = re.match(r"/files/([^/]+)$", rest)
        if f:
            self.files.append(f.group(1))
            return route.fulfill(status=200, headers={"Content-Type": "application/octet-stream",
                                                      "Content-Disposition": 'attachment; filename="Placements 2025.xlsx"'},
                                 body=b"PK\x03\x04 made-up workbook bytes")
        return js({"error": "Not found"}, 404)


SCROLL_ALL = """async (wrap) => {
  const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const seen = new Map(); let most = 0, steps = 0, worst = 0;
  wrap.scrollTop = 0; await frame();
  for (;;) {
    const t0 = performance.now();
    wrap.scrollTop += Math.max(200, wrap.clientHeight - 60);
    await frame();
    worst = Math.max(worst, performance.now() - t0);
    const trs = wrap.querySelectorAll("tbody tr:not(.v2-pad)");
    most = Math.max(most, trs.length);
    for (const tr of trs) {
      if (tr.classList.contains("v2-wait")) continue;
      const tds = tr.querySelectorAll("td");
      seen.set(tds[0].textContent, [...tds].slice(1).map((td) => (td.querySelector(".v2-flagged") || td).textContent));
    }
    steps++;
    if (wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 2 || steps > 5000) break;
  }
  return { seen: [...seen.entries()], most, steps, worst };
}"""


def turn_body(page, n: int):
    return page.locator(".chat-turn").nth(n).locator(".msg.bot .msg-body").first


def run(base: str, shots: Path | None, old_js: Path | None) -> dict:
    out: dict = {"errors": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        try:
            for scheme, width in (("light", 1440), ("dark", 1440), ("light", 375)):
                ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme, accept_downloads=True)
                page = ctx.new_page()
                errs = out["errors"]
                page.on("console", lambda m, e=errs, w=width, s=scheme: e.append(f"{s}{w} console: {m.text}") if m.type == "error" else None)
                page.on("pageerror", lambda ex, e=errs, w=width, s=scheme: e.append(f"{s}{w} pageerror: {ex}"))
                page.goto(base.rstrip("/") + "/dev-login")
                page.wait_for_url(re.compile(r"#/f/"), timeout=30000)
                sid = re.search(r"#/f/([^/?]+)", page.url).group(1)
                be = Backend(sid)
                page.route(re.compile(r".*/api/sessions/[^/]+/(ask/status|asks)(/.*)?(\?.*)?$"), be.handle)
                page.wait_for_selector(".ask-fab", timeout=30000)
                page.click(".ask-fab")
                page.wait_for_selector(".chat-turn >> nth=4", timeout=20000)
                page.wait_for_timeout(1500)
                key = f"{scheme}{width}"
                res = out.setdefault(key, {})
                res["depth_toggle"] = page.locator(".chat-depth, [data-depth]").count()
                if scheme == "light" and width == 1440:
                    res.update(check_desktop(page, be, ctx, sid))
                else:
                    res.update(check_quick(page, be))
                if shots:
                    shots.mkdir(parents=True, exist_ok=True)
                    # the chat scrolls inside its own box: each part is scrolled to the top of the view, then shot
                    parts = [("old", ".chat-turn >> nth=0"), ("v2-top", ".chat-turn >> nth=2"),
                             ("v2-big", ".chat-turn >> nth=2 >> .v2-grid >> nth=1"), ("v2-file", ".chat-turn >> nth=2 >> .v2-file"),
                             ("v2-end", ".chat-turn >> nth=2 >> .v2-grid >> nth=2"), ("charts-1", ".chat-turn >> nth=3"),
                             ("charts-2", ".chat-turn >> nth=3 >> .v2-chart >> nth=2"), ("charts-3", ".chat-turn >> nth=3 >> .v2-chart >> nth=4"),
                             ("working", ".chat-turn >> nth=4")]
                    for name, sel in parts:
                        page.locator(sel).first.evaluate("(n) => n.scrollIntoView({ block: 'start' })")
                        page.wait_for_timeout(350)
                        page.screenshot(path=str(shots / f"{name}-{key}.png"))
                ctx.close()
            if old_js:
                out["old_same"] = compare_old(browser, base, old_js)
        finally:
            browser.close()
    return out


def body_html(page, n: int) -> str:
    return turn_body(page, n).evaluate("(n) => n.innerHTML")


def check_quick(page, be) -> dict:
    res: dict = {}
    res["v2_tables"] = page.locator(".chat-turn >> nth=2").locator(".v2-grid").count()
    res["v2_charts"] = page.locator(".v2-chart svg").count()
    res["overflow_x"] = page.evaluate("() => document.querySelector('.chat-scroll').scrollWidth - document.querySelector('.chat-scroll').clientWidth")
    return res


def check_desktop(page, be, ctx, sid) -> dict:
    res: dict = {}
    body = turn_body(page, 2)
    # where each piece of the answer is: the words and the blocks, in order
    res["order"] = body.evaluate("""(b) => [...b.children].map((n) =>
        n.classList.contains('v2-grid') ? 'table:' + (n.querySelector('.v2-title') || {}).textContent
        : n.classList.contains('v2-chart') ? 'chart:' + n.querySelector('.v2-title').textContent
        : n.classList.contains('v2-file') ? 'file:' + n.querySelector('.v2-file-name').textContent
        : n.tagName.toLowerCase() + ':' + n.textContent.slice(0, 40))""")
    text = body.inner_text()
    res["markers_left_as_text"] = [m for m in ("[[table:rs_missing]]", "[[video:clip_1]]", "[[chart:c_col]]") if m in text]
    res["code_marker_kept"] = body.locator("pre").inner_text().strip()
    # the small table: S.No, every row, quiet flags with their words
    small = body.locator(".v2-grid").nth(0)
    res["small_rows_before_view"] = small.locator("tbody tr:not(.v2-pad)").count()
    small.scroll_into_view_if_needed()
    small.locator("tbody tr:not(.v2-pad)").first.wait_for()
    res["small_head"] = small.locator("thead th").all_inner_texts()
    res["small_rows"] = small.locator("tbody tr:not(.v2-pad)").evaluate_all(
        "(trs) => trs.map((tr) => [...tr.children].map((td) => (td.querySelector('.v2-flagged') || td).textContent))")
    res["flag_titles"] = small.locator("td.v2-flag").evaluate_all("(tds) => tds.map((td) => td.className + ' | ' + td.title)")
    res["small_cover"] = small.locator(".v2-cover").inner_text()
    # a row click opens that row's email, in a new tab
    with ctx.expect_page() as popup:
        small.locator("tbody tr:not(.v2-pad)").nth(1).locator("td").nth(1).click()
    newp = popup.value
    newp.wait_for_url(re.compile(r"item="), timeout=15000)
    res["row_click_url"] = newp.url
    newp.close()
    # the big table: one page at first; more as it scrolls; Show all; then every row is drawn as it scrolls past
    big = body.locator(".v2-grid").nth(1)
    big.scroll_into_view_if_needed()
    page.wait_for_function("() => document.querySelectorAll('.v2-grid')[1].querySelector('tbody tr:not(.v2-pad):not(.v2-wait)')")
    res["big_first_requests"] = [r for r in be.results if r[1] == "rs_big"]
    res["big_rows_in_page_at_first"] = big.locator("tbody tr:not(.v2-pad)").count()
    big.locator(".v2-wrap").evaluate("(w) => { w.scrollTop = w.scrollHeight; }")
    page.wait_for_timeout(800)
    res["big_requests_after_scroll"] = [r for r in be.results if r[1] == "rs_big"]
    res["big_count_before"] = big.locator(".chat-grid-count").inner_text()
    t0 = time.time()
    big.locator("button", has_text="Show all").click()
    page.wait_for_function("() => /All 10,000 rows/.test(document.querySelectorAll('.v2-grid')[1].querySelector('.chat-grid-count').textContent)", timeout=60000)
    res["show_all_seconds"] = round(time.time() - t0, 2)
    res["big_max_limit"] = max(r[3] for r in be.results)
    page.evaluate("""() => { window.__long = []; try { new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__long.push(e.duration); })
                     .observe({ type: 'longtask', buffered: false }); } catch (e) {} }""")
    scan = big.locator(".v2-wrap").evaluate(SCROLL_ALL)
    res["long_tasks_ms"] = page.evaluate("() => window.__long.slice().sort((a, b) => b - a).slice(0, 5)")
    seen = dict(scan["seen"])
    res["big_seen"] = len(seen)
    res["big_most_rows_in_page"] = scan["most"]
    res["big_scroll_steps"] = scan["steps"]
    res["big_worst_step_ms"] = round(scan["worst"], 1)
    want = {f"{i + 1:,}": big_row(i)["cells"] for i in range(BIG)}
    res["big_missing"] = [k for k in want if k not in seen][:10]
    res["big_wrong"] = [k for k, v in want.items() if k in seen and seen[k] != v][:10]
    # a row near the end opens its own email
    with ctx.expect_page() as popup:
        big.locator("tbody tr:not(.v2-pad):not(.v2-wait)").last.locator("td").nth(2).click()
    popup.value.wait_for_url(re.compile(r"item="), timeout=15000)
    res["big_row_click_url"] = popup.value.url
    res["big_row_click_sno"] = big.locator("tbody tr:not(.v2-pad):not(.v2-wait)").last.locator("td").first.inner_text()
    popup.value.close()
    # the table with no marker (after the words) loads its 172 rows in one page
    mid = body.locator(".v2-grid").nth(2)
    mid.scroll_into_view_if_needed()
    page.wait_for_function("() => /All 172 rows/.test(document.querySelectorAll('.v2-grid')[2].querySelector('.chat-grid-count').textContent)", timeout=20000)
    res["mid_count"] = mid.locator(".chat-grid-count").inner_text()
    # the file card downloads the file
    card = body.locator(".v2-file")
    res["file_card"] = card.inner_text()
    with page.expect_download() as dl:
        card.locator("a", has_text="Download").click()
    res["file_download_name"] = dl.value.suggested_filename
    res["file_download_url"] = urlparse(dl.value.url).path
    # a chart: SVG with a legend, a tooltip on hover, the Table switch shows its data
    chart = body.locator(".v2-chart").first
    chart.scroll_into_view_if_needed()
    res["chart_legend"] = chart.locator(".v2c-legend li").all_inner_texts()
    res["chart_aria"] = chart.locator(".v2c-plot").get_attribute("aria-label")
    hit = chart.locator("rect.v2c-hit").nth(3)
    hit.hover()
    res["chart_tip"] = chart.locator(".v2c-tip").inner_text()
    res["chart_text_fills"] = chart.locator("svg text").evaluate_all("(ts) => [...new Set(ts.map((t) => getComputedStyle(t).fill))]")
    res["chart_mark_fills"] = chart.locator("svg .v2c-fill").evaluate_all("(ps) => [...new Set(ps.map((t) => getComputedStyle(t).fill))]")
    chart.locator("button.v2c-flip").click()
    res["chart_table"] = chart.locator(".v2c-table tr").evaluate_all("(trs) => trs.map((tr) => [...tr.children].map((c) => c.textContent))")
    chart.locator("button.v2c-flip").click()
    res["chart_svg_back"] = chart.locator(".v2c-box").is_visible()
    # the estimate card: Continue posts /continue
    est = turn_body(page, 3)
    res["estimate"] = est.locator(".v2-estimate").inner_text()
    res["charts_drawn"] = est.locator(".v2-chart svg").count()
    res["chart_kinds"] = est.locator(".v2c-plot").evaluate_all("(ps) => ps.map((p) => p.getAttribute('aria-label').split(':')[0])")
    est.locator(".v2-estimate button", has_text="Continue").click()
    page.wait_for_timeout(500)
    res["posts"] = [x for x in be.posts]
    # progress from real counts
    work = turn_body(page, 4)
    res["working"] = work.inner_text()
    res["working_bar"] = work.locator("[role=progressbar]").get_attribute("aria-valuenow")
    # no depth in a new question (nor in a message to the last answer)
    page.fill(".chat-composer textarea", "And how many invoices are there?")
    page.keyboard.press("Enter")
    page.wait_for_timeout(600)
    page.click(".chat-composer .chat-new")
    page.fill(".chat-composer textarea", "How many invoices are there?")
    page.keyboard.press("Enter")
    page.wait_for_timeout(600)
    res["message_bodies"] = [b for path, b in be.posts if path.endswith("/asks") or path.endswith("/refine")]
    res["old_pipe_rows"] = turn_body(page, 0).locator("table tbody tr").count()
    res["old_grid_rows"] = turn_body(page, 1).locator("table tbody tr").count()
    return res


def compare_old(browser, base: str, old_js: Path) -> dict:
    """The old answers' drawing with today's app.js and with the one from before version 2: the same HTML."""
    html = {}
    for which in ("new", "old"):
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        if which == "old":
            page.route(re.compile(r".*/static/app\.js(\?.*)?$"), lambda r: r.fulfill(status=200, content_type="text/javascript",
                                                                                    body=old_js.read_text(encoding="utf-8")))
        page.goto(base.rstrip("/") + "/dev-login")
        page.wait_for_url(re.compile(r"#/f/"), timeout=30000)
        be = Backend(re.search(r"#/f/([^/?]+)", page.url).group(1))
        page.route(re.compile(r".*/api/sessions/[^/]+/(ask/status|asks)(/.*)?(\?.*)?$"), be.handle)
        page.wait_for_selector(".ask-fab", timeout=30000)
        page.click(".ask-fab")
        page.wait_for_selector(".chat-turn >> nth=1", timeout=20000)
        page.wait_for_selector(".chat-turn >> nth=1 >> table tbody tr", timeout=20000)
        page.wait_for_timeout(300)
        sid = re.search(r"#/f/([^/?]+)", page.url).group(1)
        html[which] = [body_html(page, 0).replace(sid, "SID"), body_html(page, 1).replace(sid, "SID")]
        ctx.close()
    diff = []
    for a, b in zip(html["new"], html["old"]):
        at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), None)
        if at is not None:
            diff.append([a[max(0, at - 80):at + 120], b[max(0, at - 80):at + 120]])
    return {"pipe": html["new"][0] == html["old"][0], "grid": html["new"][1] == html["old"][1], "diff": diff,
            "sizes": [len(x) for x in html["new"] + html["old"]]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("base", nargs="?", default="http://127.0.0.1:8834")
    ap.add_argument("--shots", type=Path, default=None)
    ap.add_argument("--old-js", type=Path, default=None)
    a = ap.parse_args()
    print(json.dumps(run(a.base, a.shots, a.old_js)), flush=True)
