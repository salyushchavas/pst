"""How answers look in the chat, in a real browser: made-up answers of the usual kinds (a one-line fact, what happened and
why, a small comparison, a long saved list, a file the user asked for, a request said back) on the real page, on a computer
and on a phone. The Ask routes are answered here in the browser (as in ui_v2_browser.py): no AI, no real mailbox.

    /usr/bin/python3 tests/ui_answer_browser.py http://127.0.0.1:8834 [--shots DIR] [--only light1440]

Prints one JSON object of findings; tests/test_ui_answer_browser.py runs it and checks them."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import sync_playwright

import ui_v2_browser as v2

SRC = [{"item_id": 41, "n": 1, "subject": "RE: Rate for Omar", "date": "2025-02-28T10:00:00Z", "sender": "Rhea Castellan <rhea@northwind.test>"},
       {"item_id": 42, "n": 2, "subject": "Purchase order 118", "date": "2025-03-03T10:00:00Z", "sender": "Rhea Castellan <rhea@northwind.test>"},
       {"item_id": 43, "n": 3, "subject": "Invoice 1007", "date": "2025-04-02T10:00:00Z", "sender": "Dana Whitfield <dana@bluepeak.test>"}]


def ans(text: str, **more) -> dict:
    return {"agent": True, "v": 2, "text": text, "failed": False, "estimate": None, "sources": SRC, "file": "none",
            "blocks": {"tables": {}, "charts": {}, "files": {}}, **more}


FACT = ans("Omar's bill rate at Northwind is **$92 an hour**, agreed by Rhea on 28 February [1].")
WHY = ans("Northwind held the April invoice because its hours did not match the timesheet they had. The invoice said 168 hours; "
          "the sheet Omar's manager had signed said 160 [3].\n\n"
          "Dana first answered that the eight hours were the Saturday support window Rhea had asked for by phone. Rhea agreed the "
          "work was done, but said their finance team would pay it only against a signed sheet [1]. Omar sent the corrected sheet "
          "on 9 April and Dana reissued the invoice the same day.\n\n"
          "What is still open:\n\n- Rhea wrote on 14 April that the payment was \"in process\". No later email says it arrived.\n"
          "- The extra eight hours have no purchase order of their own [2].")
COMPARE = ans("They differ in rate and in notice, not in the start date [1][2]:\n\n"
              "| | First offer | Final agreement |\n|---|---|---|\n| Bill rate | $88/hr | **$92/hr** [1] |\n| Start | 10 March | 10 March |\n"
              "| Notice | 2 weeks | 30 days [2] |\n\nRhea raised the rate herself after Omar's second interview.")
LONG = ans("There are 172 of them, and Bluepeak has the most.\n\n[[table:rs_mid]]\n\nTwo files from March are locked, so their rows are not in this list.")
LONG["blocks"]["tables"] = {"rs_mid": {"title": "Placements that ended early", "columns": v2.COLUMNS, "total": v2.MID, "flags": {}}}
SHORT_WHY = "This list is not complete: 10 of the 733 emails chosen for it were read."
SHORT = ans("[[table:rs_mid]]")
SHORT["blocks"]["tables"] = {"rs_mid": {**LONG["blocks"]["tables"]["rs_mid"], "unfinished": SHORT_WHY}}
EXCEL = ans("Here is the list as an Excel file.\n\n[[file:f_book]]", file="xlsx")
EXCEL["blocks"]["files"] = {"f_book": {"name": "Placements 2025.xlsx", "size": 48213, "summary": "",
                                       "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}}
MANY = ans("Omar started on 10 March [1][2], the rate was agreed the week before [3][4][5], and three people of Northwind wrote so on the same day in emails of their own "
           "[9][10][11][12].\n\n| | Source |\n|---|---|\n| Rate | $92/hr [1][2] |\n| Notice | 30 days [10][11] |")
MANY["sources"] = [{**SRC[k % 3], "item_id": 41 + k, "n": k + 1, "subject": f"Email number {k + 1}"} for k in range(12)]
ASKS = [("answer01", "whats omars rate at northwind", FACT, "done", None),
        ("answer02", "why didnt they pay the april invoice", WHY, "done", None),
        ("answer03", "how is that different from the first offer", COMPARE, "done", None),
        ("answer04", "list every placement that ended early", LONG, "done", None),
        ("answer05", "give me that in excel", EXCEL, "done", None),
        ("answer06", "everyone whose placement ended early", SHORT, "done", None),
        ("answer07", "who said so", MANY, "done", None)]


# the chat scrolls inside its own box: never the page around it (scrollIntoView moves both)
TO_TOP = "(n) => { const s = n.closest('.chat-scroll'); s.scrollTop += n.getBoundingClientRect().top - s.getBoundingClientRect().top - 12; }"


def look(page, ctx, sid: str, wide: bool) -> dict:
    """What a person sees under each answer, and whether anything is wider than the screen."""
    out: dict = {"turns": []}
    for k in range(len(ASKS)):
        body = v2.turn_body(page, k)
        body.evaluate(TO_TOP)
        page.wait_for_timeout(250)
        out["turns"].append(body.evaluate("""(n) => {
            const seen = (x) => !!(x.offsetWidth || x.offsetHeight) && getComputedStyle(x).visibility !== "hidden";
            const box = (x) => x.getBoundingClientRect();
            const first = n.querySelector(".chat-answer"), foot = n.lastElementChild;
            return { buttons: [...n.querySelectorAll("button, a.btn, summary")].filter(seen).map((x) => x.textContent.trim() || x.getAttribute("aria-label")),
              primary: [...n.querySelectorAll(".btn.primary")].filter(seen).map((x) => x.textContent.trim()),
              downloads: n.querySelectorAll("a[download]").length,
              open: [...n.querySelectorAll("a.chat-open-table")].filter(seen).map((a) => [a.textContent, a.target, a.getAttribute("href")]),
              warned: [...n.querySelectorAll(".chat-check")].filter(seen).map((x) => x.textContent), count: (n.querySelector(".chat-grid-count") || {}).textContent || "",
              prose: first ? { size: getComputedStyle(first).fontSize, line: getComputedStyle(first).lineHeight, width: Math.round(box(first).width) } : null,
              foot: Math.round(box(foot).height) }; }"""))
    out["overflow"] = page.evaluate("() => { const s = document.querySelector('.chat-scroll'); return s.scrollWidth - s.clientWidth; }")
    # the menu of file types opens in place and holds every type
    menu = v2.turn_body(page, 1).locator("details.chat-more-fmt")
    if menu.count():
        menu.locator("summary").click()
        out["menu"] = [x.strip() for x in v2.turn_body(page, 1).locator("a[download]").all_inner_texts()]
        menu.locator("summary").click()
    # a table in a tab of its own, and the chat still there
    pages = []
    for k in (3, 2, 5):
        link = v2.turn_body(page, k).locator("a.chat-open-table")
        if not link.count():
            continue
        link.first.scroll_into_view_if_needed()
        with ctx.expect_page() as new:
            link.first.click()
        tab = new.value
        pages.append(tab)
    out["chat_kept"] = page.locator(".chat-turn").count()
    out["tabs"] = pages
    return out


# where a click on each source number goes: its middle, two pixels to either side, and the Enter key. Nothing opens: the link is only written down
LINKS = """async (n) => {
    const out = [], links = [...n.querySelectorAll("a.chat-cite")], s = n.closest(".chat-scroll");
    let got = null;
    const note = (e) => { const a = e.target.closest("a.chat-cite"); if (a) { got = a; e.preventDefault(); e.stopPropagation(); } };
    document.addEventListener("click", note, true);
    for (const a of links) {
      a.scrollIntoView({ block: "center" });
      await new Promise((r) => setTimeout(r, 30));
      const b = a.getBoundingClientRect(), want = a.textContent, y = b.top + b.height / 2, hit = [];
      for (const dx of [0, -2, 2]) {
        got = null;
        const at = document.elementFromPoint(b.left + b.width / 2 + dx, y);
        if (at) at.click();
        hit.push(got ? got.textContent : "");
      }
      const next = links.find((x) => x !== a && Math.abs(x.getBoundingClientRect().top - b.top) < 4 && x.getBoundingClientRect().left >= b.left + 1);
      out.push({ want, hit, item: a.getAttribute("href"), source: a.getAttribute("aria-label"), apart: next ? next.getBoundingClientRect().left - b.left : null, tall: a.closest("p, li, td, div").getBoundingClientRect().height });
    }
    document.removeEventListener("click", note, true);
    return out; }"""


def links(page, narrow: bool) -> dict:
    """Every source number of the answers with several, at this width and, on a phone, on a small one as well."""
    out = {}
    size = page.viewport_size
    for width in [size["width"]] + ([320] if narrow else []):
        page.set_viewport_size({"width": width, "height": size["height"]})
        page.wait_for_timeout(300)
        out[str(width)] = [x for k in (1, 2, 6) for x in v2.turn_body(page, k).evaluate(LINKS)]
    first = v2.turn_body(page, 6).locator("a.chat-cite").nth(1)
    page.evaluate("() => { window.__key = ''; document.addEventListener('click', (e) => { const a = e.target.closest('a.chat-cite'); if (a) { window.__key = a.textContent; e.preventDefault(); } }, { capture: true, once: true }); }")
    first.focus()
    page.keyboard.press("Enter")
    out["key"] = page.evaluate("() => window.__key")
    page.set_viewport_size(size)
    return out


def full(tab, be, shots: Path | None, name: str) -> dict:
    tab.wait_for_selector(".table-page .chat-table tbody tr td:nth-child(2)", timeout=20000)
    tab.wait_for_timeout(700)
    if shots:
        tab.screenshot(path=str(shots / f"{name}.png"))
    return tab.evaluate("""() => { const w = document.querySelector(".table-page .chat-table-wrap");
        return { title: document.title, head: document.querySelector(".table-page h1").textContent,
          columns: [...document.querySelectorAll(".table-page th")].map((x) => x.textContent), foot: (document.querySelector(".table-page .chat-grid-foot") || {}).textContent || "",
          warned: [...document.querySelectorAll(".table-page .chat-check")].map((x) => x.textContent),
          above: (() => { const c = document.querySelector(".table-page .chat-check"); return c ? c.getBoundingClientRect().bottom <= w.getBoundingClientRect().top && c.getBoundingClientRect().height > 0 : null; })(),
          rows: document.querySelectorAll(".table-page tbody tr:not(.v2-pad)").length, share: w.getBoundingClientRect().width / innerWidth,
          height: w.getBoundingClientRect().height / innerHeight, wide: document.documentElement.scrollWidth - innerWidth,
          files: [...document.querySelectorAll(".table-page a[download]")].map((x) => x.textContent.trim()),
          links: document.querySelectorAll(".table-page a.chat-open-table").length }; }""")


SCREENS = (("light", 1440, 900), ("dark", 375, 812), ("light", 375, 812))


def run(base: str, shots: Path | None, only: str = "") -> dict:
    out: dict = {"errors": []}
    v2.ASKS = ASKS
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        try:
            for scheme, width, height in SCREENS:
                key = f"{scheme}{width}"
                if only and key != only:
                    continue
                ctx = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme, device_scale_factor=2 if width < 600 else 1)
                be = [None]
                ctx.route(re.compile(r".*/api/sessions/[^/]+/(ask/status|asks)(/.*)?(\?.*)?$"), lambda r: be[0].handle(r))
                page = ctx.new_page()
                be[0] = v2.Backend("x")
                errs = out["errors"]
                ctx.on("console", lambda m, k=key: errs.append(f"{k} console: {m.text}") if m.type == "error" else None)
                ctx.on("weberror", lambda e, k=key: errs.append(f"{k} error: {e.error}"))
                page.goto(base.rstrip("/") + "/dev-login")
                page.wait_for_url(re.compile(r"#/f/"), timeout=30000)
                sid = re.search(r"#/f/([^/?]+)", page.url).group(1)
                page.wait_for_selector(".ask-fab", timeout=30000)
                page.click(".ask-fab")
                page.wait_for_selector(f".chat-turn >> nth={len(ASKS) - 1}", timeout=20000)
                page.wait_for_timeout(1200)
                if shots:
                    shots.mkdir(parents=True, exist_ok=True)
                    for k in range(len(ASKS)):
                        page.locator(".chat-turn").nth(k).evaluate(TO_TOP)
                        page.wait_for_timeout(500)
                        page.screenshot(path=str(shots / f"{key}-{k + 1}.png"))
                found = links(page, width < 600)
                res = out[key] = look(page, ctx, sid, width > 600)
                res["links"] = found
                res["tabs"] = [full(t, be[0], shots, f"{key}-table-{k + 1}") for k, t in enumerate(res["tabs"])]
                ctx.close()
        finally:
            browser.close()
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("base", nargs="?", default="http://127.0.0.1:8834")
    ap.add_argument("--shots", type=Path, default=None)
    ap.add_argument("--only", default="", help="one screen: light1440, dark375 or light375")
    a = ap.parse_args()
    print(json.dumps(run(a.base, a.shots, a.only)), flush=True)
