"""collect under a per-request size cap (the free plan refuses a request whose input plus allowed output is past
its minute's tokens): every request it sends fits, nothing is lost, and what could not be asked is said.

Made-up mailboxes and a scripted AI only: no real AI, no network."""

from __future__ import annotations

import json
from pathlib import Path

from pstviewer import collect
from pstviewer.llm import estimate_tokens

from collect_mailbox import FakeAI, Mailbox, email_of, person, sheet, xlsx
from test_collect import FIELDS, as_truth, go, rows, spec, values

CAP = 6500
CPT = 3.2


def size(req) -> int:
    """What the limiter counts: the request's input (with its schema) plus the output it may use."""
    return estimate_tokens(req.system + req.user + json.dumps(req.schema), CPT) + 400 + int(req.max_output_tokens)


def many_kinds(tmp_path: Path, kinds: int = 30, per: int = 4):
    """`kinds` spreadsheets, each with its own column names (so names alone map none of them) and wide extra
    columns that make every mapping request large; mails that write records in their text too."""
    mb = Mailbox(tmp_path / "mb")
    truth, aliases = [], {}
    for k in range(kinds):
        cols = [f"Person {k}", f"Mail {k}", f"Began {k}", f"Employer {k}"]
        for c, f in zip(cols, FIELDS):
            aliases[c] = f
        extra = [f"Remark column number {k}-{j} with a long heading" for j in range(12)]
        data = []
        for i in range(per):
            n = k * per + i
            rec = [person(n), email_of(person(n)), f"2024-{1 + n % 12:02d}-{1 + n % 28:02d}", "Contoso"]
            truth.append(rec)
            data.append(rec + [f"note {n}-{j} " + "x" * 40 for j in range(12)])
        mb.mail(f"Sheet {k}", "see attached", files=[(f"list{k}.xlsx", "xlsx", xlsx(sheet(f"Tab{k}", [cols + extra, *data])))])
    for n in range(kinds * per, kinds * per + 6):
        rec = [person(n), email_of(person(n)), f"2024-{1 + n % 12:02d}-{1 + n % 28:02d}", "Contoso"]
        truth.append(rec)
        mb.mail(f"Welcome {person(n)}", f"{person(n)} ({rec[1]}) starts at Contoso on {rec[2]}.\n" + "Body text. " * 300)
    return mb.build(), truth, aliases


def test_every_request_fits_the_cap_and_every_record_is_found(tmp_path):
    root, truth, aliases = many_kinds(tmp_path)
    ai = FakeAI([dict(zip(FIELDS, r)) for r in truth], aliases=aliases)
    out = go(root, spec(), ai, request_tokens=CAP, cpt=CPT)
    assert ai.requests, "collect asked nothing"
    sizes = [size(r) for r in ai.requests]
    assert max(sizes) <= CAP, sorted(sizes)[-5:]
    assert ai.n("collect_map") > 1                   # the table kinds were split over several mapping requests
    assert set(values(rows(root, out))) == as_truth(truth)
    assert "WARNING" not in out.result_text


def test_without_a_cap_requests_are_not_shrunk(tmp_path):
    root, truth, aliases = many_kinds(tmp_path)
    ai = FakeAI([dict(zip(FIELDS, r)) for r in truth], aliases=aliases)
    out = go(root, spec(), ai, cpt=CPT)
    assert ai.n("collect_map") == -(-30 // collect.SIGS_PER_REQUEST)   # only the fixed count per request
    assert max(r.max_output_tokens for r in ai.requests if r.schema_name == "collect_records") == 8_000
    assert set(values(rows(root, out))) == as_truth(truth)


def test_a_table_kind_too_big_for_any_request_is_said(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    header = ["Person"] + [f"Heading {j}" for j in range(2500)]
    data = [[person(n)] + [f"value {j}" for j in range(2500)] for n in range(3)]
    mb.mail("Huge", "see attached", files=[("huge.xlsx", "xlsx", xlsx(sheet("Wide", [header, *data])))])
    root = mb.build()
    ai = FakeAI([{"Name": person(n)} for n in range(3)], aliases={"Person": "Name"})
    out = go(root, spec(), ai, request_tokens=CAP, cpt=CPT)
    assert all(size(r) <= CAP for r in ai.requests)
    assert ai.n("collect_map") == 0                  # never sent to be refused
    assert "could not be judged by the AI" in out.result_text


def test_failed_mapping_requests_are_said(tmp_path):
    root, truth, aliases = many_kinds(tmp_path, kinds=3, per=2)
    ai = FakeAI([dict(zip(FIELDS, r)) for r in truth], aliases=aliases, fail={"tables_with_these_columns": -1})
    out = go(root, spec(), ai, request_tokens=CAP, cpt=CPT)
    assert "could not be judged by the AI" in out.result_text


class _CutOff(FakeAI):
    """Every mapping answer is cut off (the model's reasoning used the whole allowed output)."""

    def __call__(self, req):
        if req.schema_name == "collect_map":
            with self.lock:
                self.requests.append(req)
                self.kinds[req.schema_name] = self.kinds.get(req.schema_name, 0) + 1
            from pstviewer.aitypes import OutputTruncated
            raise OutputTruncated()
        return super().__call__(req)


def test_answers_that_keep_failing_stop_the_run_instead_of_spending_on_every_request(tmp_path):
    root, truth, aliases = many_kinds(tmp_path, kinds=60, per=1)         # 5 mapping requests' worth of tables
    ai = _CutOff([dict(zip(FIELDS, r)) for r in truth], aliases=aliases)
    out = go(root, spec(), ai, cpt=CPT)
    maps = [r for r in ai.requests if r.schema_name == "collect_map"]
    # a failing request of several tables is asked in halves (never with more room: a smaller answer is the
    # cure); a request of one table once more with twice the room, never a third identical try. Then the run
    # stops after a few failures in a row, before the other requests are sent at all
    many = [r for r in maps if r.user.count('"columns"') > 1]
    assert many and all(r.max_output_tokens <= many[0].max_output_tokens for r in many)
    one = [r for r in maps if r.user.count('"columns"') == 1]
    assert one and max(r.max_output_tokens for r in one) == 2 * min(r.max_output_tokens for r in one)
    assert len(maps) <= 12, len(maps)
    assert out.coverage.get("stopped") == "failing"
    assert "times in a row" in out.result_text
