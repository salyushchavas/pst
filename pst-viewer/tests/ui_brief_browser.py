"""The chat asks "Do you want this?" and is answered by typing, in a real browser against the real site with a scripted AI
(tests/brief_server.py).   /usr/bin/python3 tests/ui_brief_browser.py http://127.0.0.1:8841 [--shots DIR]
Prints one JSON object of what was seen; tests/test_ui_brief_browser.py checks it."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import sync_playwright


def run(base: str, shots: Path | None) -> dict:
    out: dict = {"errors": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        try:
            for scheme, width in (("light", 1440), ("dark", 375)):
                page = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme).new_page()
                key = f"{scheme}{width}"
                page.on("console", lambda m, k=key: out["errors"].append(f"{k}: {m.text}") if m.type == "error" else None)
                page.on("pageerror", lambda x, k=key: out["errors"].append(f"{k}: {x}"))
                out[key] = visit(page, base.rstrip("/"), shots, key)
        finally:
            browser.close()
    return out


def visit(page, base: str, shots: Path | None, key: str) -> dict:
    res: dict = {}
    page.goto(base + "/dev-login")
    page.wait_for_url(re.compile(r"#/f/"), timeout=30000)
    page.wait_for_selector(".ask-fab", timeout=30000)
    page.click(".ask-fab")
    box = page.locator(".chat-composer textarea")
    box.wait_for(timeout=30000)
    res["start"] = page.locator(".chat-intro").inner_text().strip()

    def say(n: int, text: str, wait: str) -> None:
        box.fill(text)
        page.keyboard.press("Enter")
        page.wait_for_function("([n, w]) => { const t = document.querySelectorAll('.chat-turn')[n]; return t && t.innerText.includes(w); }",
                               arg=[n, wait], timeout=60000)
        page.wait_for_timeout(500)
        if shots:
            shots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shots / f"{n + 1}-{key}.png"))
        turn = page.locator(".chat-turn").nth(n)
        res[f"turn{n + 1}"] = turn.inner_text()
        res[f"boxes{n + 1}"] = turn.locator("input, fieldset, select, textarea, details:not(.chat-more-fmt)").count()
        res[f"files{n + 1}"] = turn.locator("a[download]").count()

    say(0, "pupils list", "Do you want this?")
    say(1, "yes", "Omar Haddad")
    page.click(".chat-composer .chat-new")
    say(2, "list every pupil who was enrolled, name email school fee", "Omar Haddad")
    res["overflow"] = page.evaluate("() => { const s = document.querySelector('.chat-scroll'); return s.scrollWidth - s.clientWidth; }")
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("base", nargs="?", default="http://127.0.0.1:8841")
    ap.add_argument("--shots", type=Path, default=None)
    a = ap.parse_args()
    print(json.dumps(run(a.base, a.shots)), flush=True)
