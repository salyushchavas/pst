"""Bounty h5: emails left out of a long conversation (units.select: MAX_MESSAGES=25 or MAX_PARTS*unit_tokens) are
recorded only in Unit.match ("; +N more messages not read"), which nothing shows. The ask says "read all N
matching conversations", the Not read tab is empty, and rows from the left-out emails are silently missing.
The cap is lowered here so the synthetic mailbox's threads reach it."""
import json

import pytest

pytest.importorskip("httpx")
import synth  # noqa: E402
from pstviewer import units  # noqa: E402
from test_ask_api import site  # noqa: E402,F401


@pytest.mark.planned
def test_messages_left_out_of_a_conversation_are_not_told(site, monkeypatch):
    s = site()
    full = s.ask(synth.Q_JAVA_2024).json()["id"]
    a_full = s.wait(full)
    rows_full = s.table(full, tab="answer", offset=0, limit=500)["total"]

    monkeypatch.setattr(units, "MAX_MESSAGES", 1)
    cut = s.ask(synth.Q_JAVA_2024 + " ").json()["id"]
    a = s.wait(cut)
    rows_cut = s.table(cut, tab="answer", offset=0, limit=500)["total"]
    assert rows_cut < rows_full                         # emails (and their rows) were left out
    unread = s.table(cut, tab="unread", offset=0, limit=500)["total"]
    said = json.dumps(a)
    # ... and the user is told somewhere: a note, the Not read tab, or the label
    assert unread or "not read" in said or "left out" in said, (a["label"], unread)
