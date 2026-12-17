"""Real-browser check of the home page's drop box (S5): how many uploads one dropped file starts.

Run with a Python that has Playwright (and Google Chrome installed), against a running site:

    /usr/bin/python3 tests/speed7_drop_browser.py http://127.0.0.1:8834

It drops a small synthetic .pst (made up bytes, made in the browser) the way a person does: dragenter, dragover
and drop with a DataTransfer holding the file. Prints one JSON object: the POST /api/uploads count after each
kind of drop. tests/test_speed7.py runs it. No real mailbox is ever read."""
from __future__ import annotations

import base64
import json
import sys

from playwright.sync_api import sync_playwright

# A synthetic, tiny "PST": the format's magic number and zeros. Enough to start an upload; never a real mailbox.
FAKE_PST = base64.b64encode(b"!BDN" + bytes(64 * 1024 - 4)).decode()

DROP = """([selector, name, b64, times]) => {
  const target = selector ? document.querySelector(selector) : document.body;
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  const file = new File([bytes], name, { type: "application/vnd.ms-outlook", lastModified: 1700000000000 });
  for (let i = 0; i < times; i++) {
    const dt = new DataTransfer();
    dt.items.add(file);
    for (const type of ["dragenter", "dragover", "drop"]) {
      target.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt }));
    }
  }
}"""


def main(base: str) -> dict:
    out: dict = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page()
            posts: list[str] = []
            page.on("request", lambda r: posts.append(r.url)
                    if r.method == "POST" and r.url.split("?")[0].rstrip("/").endswith("/api/uploads") else None)
            page.goto(base.rstrip("/") + "/")
            page.wait_for_selector(".drop", timeout=20000)
            for key, selector, name, times in (("box", ".drop", "Synthetic-One.pst", 1),
                                               ("page", None, "Synthetic-Two.pst", 1),
                                               ("box_twice", ".drop", "Synthetic-Three.pst", 2)):
                before = len(posts)
                page.evaluate(DROP, [selector, name, FAKE_PST, times])
                page.wait_for_timeout(2500)
                out[key] = len(posts) - before
        finally:
            browser.close()
    return out


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8834")), flush=True)
