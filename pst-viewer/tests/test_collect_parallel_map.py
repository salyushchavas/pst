"""Table decisions (collect's MAP) sent several at once when the AI call is thread-safe: the same answers make the
same decisions and records as one request at a time, the requests really overlap, and a failed request is still
asked again in halves. Made-up mailboxes and a scripted AI only."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import date

from collect_mailbox import FakeAI, Mailbox, sheet, xlsx
from pstviewer import collect, workspace

N_LAYOUTS = 30          # 12 table kinds a request: three requests at least


def _mailbox(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    for k in range(N_LAYOUTS):
        head = ["Name", "Email", f"Note {k}"]          # a column of its own: a table kind of its own
        mb.mail(f"List {k}", "attached", date=f"2024-03-{1 + k % 28:02d}T09:00:00Z", files=[(f"l{k}.xlsx", "xlsx", xlsx(
            sheet("S", [head, [f"Person {k} Alpha", f"p{k}@contoso.test", "x"],
                        [f"Person {k} Beta", f"q{k}@contoso.test", "y"]])))])
    return mb.build()


SPEC = {"what": "contacts", "fields": ["Name", "Email"], "query": "", "match_on": ["Name"],
        "scope": {"sheets": True, "emails": False}}


class Slow(FakeAI):
    """The scripted AI, each table request taking a moment, counting how many are out at once."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.out_now = self.most_at_once = 0
        self.gate = threading.Lock()

    def __call__(self, req):
        if req.schema_name != "collect_map":
            return super().__call__(req)
        with self.gate:
            self.out_now += 1
            self.most_at_once = max(self.most_at_once, self.out_now)
        try:
            time.sleep(0.15)
            return super().__call__(req)
        finally:
            with self.gate:
                self.out_now -= 1


def _go(root, ai, chat, **kw):
    out = collect.run(SPEC, collect.Ctx(session_dir=root, chat=chat, call=ai, today=date(2026, 12, 1), memory=False,
                                        **kw))
    assert out.error is None, out.error
    ws = workspace.Workspace.open(root, chat, create=False)
    try:
        got = sorted(tuple(r.values) for r in ws.iter_rows(out.result))
    finally:
        ws.close()
    db = sqlite3.connect(str(root / "chats" / chat / "workspace.db"))
    decisions = sorted((sig, use, mp) for sig, use, mp in db.execute("SELECT sig, use, map FROM col_sigs"))
    db.close()
    return got, decisions


def test_tables_decided_several_at_once_make_the_same_decisions_and_records(tmp_path):
    root = _mailbox(tmp_path)
    one, many = Slow([]), Slow([])
    t0 = time.monotonic()
    rows1, dec1 = _go(root, one, "chat0001")
    t1 = time.monotonic() - t0
    t0 = time.monotonic()
    rows2, dec2 = _go(root, many, "chat0002", parallel=4, call_thread_safe=True)
    t2 = time.monotonic() - t0
    assert rows1 == rows2 and len(rows1) == 2 * N_LAYOUTS
    assert dec1 == dec2 and len(dec1) == N_LAYOUTS
    assert one.n("collect_map") == many.n("collect_map") >= 3
    assert one.most_at_once == 1 and many.most_at_once >= 2
    assert t2 < t1


def test_several_at_once_only_when_the_call_is_thread_safe(tmp_path):
    root = _mailbox(tmp_path)
    ai = Slow([])
    _go(root, ai, "chat0001", parallel=4)                    # not thread-safe: one at a time
    assert ai.most_at_once == 1


def test_a_failed_request_among_several_is_still_asked_again_in_halves(tmp_path):
    root = _mailbox(tmp_path)
    one, many = Slow([], fail={"Note 3": 2}), Slow([], fail={"Note 3": 2})
    rows1, dec1 = _go(root, one, "chat0001")
    rows2, dec2 = _go(root, many, "chat0002", parallel=4, call_thread_safe=True)
    assert rows1 == rows2 and dec1 == dec2
    assert many.n("collect_map") == one.n("collect_map") > 3            # the failed one was asked in halves
    assert all(use == "yes" for _sig, use, _mp in dec2)
