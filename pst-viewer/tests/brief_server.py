"""The real website over a small made-up mailbox, with a scripted AI, for the browser check of "Do you want this?"
(tests/ui_brief_browser.py). Never calls Groq.   PYTHONPATH=.:tests .venv/bin/python tests/brief_server.py --port 8841"""
from __future__ import annotations

import argparse
import shutil
import tempfile
import types
from pathlib import Path

import dev_server
import fake_ai
from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import app as app_module
from pstviewer import askjob
from pstviewer.sessions import manager
from test_ask_brief import CALL, FIELDS, GOOD, KEEP, ROWS, _statuses
from test_collect_map_v2 import _Says

BETTER = GOOD.replace("at a school", "at Northwind")


class Ai:
    name, model = "scripted", "scripted-model"

    def __init__(self):
        self.collect_ai = _Says({"State": _statuses})
        self.collect_ai.fact = "enrolled"

    def chat(self, req):
        if str(getattr(req, "schema_name", "")).startswith("collect_"):
            return self.collect_ai(req)
        if req.schema_name == "approve":
            return fake_ai.chat_result({"approves": req.user.rstrip().endswith("<<<yes>>>")}, req)
        if "The user said yes" in req.user:
            return fake_ai.chat_result({"content": "Here are the pupils who were enrolled."}, req)
        fixed = "only northwind" in req.user
        return fake_ai.chat_result({**CALL, "request": BETTER if fixed else GOOD, "ask": [] if fixed else [KEEP]}, req)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8841)
    args = ap.parse_args()
    base = Path(tempfile.mkdtemp(prefix="pstv-brief-"))
    dev_server.configure(base / "work")
    askjob._Job._paid = lambda self: True           # the paid way of answering, with the scripted AI in its place
    mb = Mailbox(base / "mailbox")
    mb.mail("Pupils", "Attached.", files=[("pupils.xlsx", "xlsx", xlsx(sheet("Pupils", [[*FIELDS, "State"], *ROWS])))])
    dev_server.install(app_module, manager, types.SimpleNamespace(dir=mb.build()), Ai())
    import uvicorn
    try:
        uvicorn.run(app_module.app, host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    main()
